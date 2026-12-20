"""Web Push — Meldungen, wenn nexmail gar nicht offen ist.

Zwei Anlaesse: eine faellige Terminerinnerung und neue Post. Beide gehen
denselben Weg — verschluesselt an die Adresse, die der Browser beim Push-Dienst
seines Herstellers gezogen hat (Mozilla, Google, Apple).

⚠️ **Das ist die einzige Stelle neben der Abwesenheitsnotiz, an der nexmail von
sich aus etwas hinausschickt.** Anders als dort geht es aber nicht an Fremde,
sondern an Geraete, die sich selbst angemeldet haben. Der Schaden bei einem
Fehler ist deshalb kein Verteiler voller Antworten, sondern ein klingelndes
Telefon — laestig, nicht peinlich. Trotzdem gilt dieselbe Haltung: lieber eine
Meldung zu wenig als eine falsche.

Zwei Normen, und beide sind Pflicht, nicht Kuer:

* **RFC 8291** — der Rumpf ist mit einem Schluessel verschluesselt, den nur der
  Browser hat. Der Push-Dienst leitet weiter, ohne mitzulesen. Deshalb steht in
  einer Meldung auch ruhig ein Betreff.
* **RFC 8292** — nexmail weist sich beim Push-Dienst mit einer Unterschrift
  aus (VAPID). Der Browser hat das Abonnement mit unserem oeffentlichen
  Schluessel angelegt; eine Meldung ohne die passende Unterschrift nimmt der
  Dienst gar nicht erst an.

Die iPhone-App nimmt denselben Weg bis ``an_benutzer`` und biegt dort zum
Push-Relay ab: Apples Schluessel kann nicht in einem oeffentlichen Abbild liegen.
Das Verfahren steht im Vertrag ``nexmail-ios/docs/vertrag-push.md``, und ein
Pruefwert in ``test_push_relay.py`` haelt es gegen die Swift-Seite. Seit 0.35.0
schickt das Geraetemodul (``nexgeraete.push.tell``, Arten ``mail`` und ``event``
je Geraet, G16, G25); versiegelt wird Byte fuer Byte wie hier (``_versiegeln``),
der Klartext ist weiter ``_klartext``.

⚠️ **Der private VAPID-Schluessel ist das einzige echte Geheimnis hier.** Er
liegt verschluesselt in den Einstellungen (Kontext ``push-vapid``). Wer ihn
verliert, verliert alle Abonnements auf einmal: Sie haengen am oeffentlichen
Gegenstueck, und ein neues Paar heisst, dass sich jedes Geraet neu anmelden
muss. Er wird deshalb **einmal** erzeugt und danach nie wieder angefasst.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit
from datetime import datetime, time, timedelta
from typing import NoReturn

import http_ece
import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from py_vapid import Vapid02
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import crypto
from . import adressbindung
from ..config import get_settings
from ..db import SessionLocal, einstellung_lesen, einstellung_schreiben
from ..meldung import Meldung as Kennung
from ..models import Benutzer, Konto, Nachricht, Ordner, PushAnmeldung, konto_drin, utcnow
from .zeit import zone_der_anwendung

logger = logging.getLogger("nexmail.push")

#: Wie oft der Faden nachsieht, ob eine Erinnerung faellig ist.
#:
#: ⚠️ **Enger als der Post-Takt, und das muss so sein.** Eine Erinnerung „fuenf
#: Minuten vorher" bei einem Nachsehen alle zehn Minuten ist im schlechtesten
#: Fall fuenf Minuten zu spaet, also nach dem Termin. Eine Minute kostet
#: nichts: Wer nichts angemeldet hat, wird uebersprungen, bevor irgendetwas
#: gerechnet wird.
NACHSEHEN_SEKUNDEN = 60

#: Der Kanalname in ``Erinnerungszustellung``. ⚠️ Er steht im eindeutigen
#: Schluessel — wer ihn aendert, stellt jede schon gemeldete Erinnerung erneut
#: zu.
KANAL = "push"

#: Wie lange der Push-Dienst eine Meldung aufheben soll, wenn das Geraet gerade
#: aus ist. ⚠️ **Nicht laenger.** Eine Terminerinnerung, die zwoelf Stunden
#: spaeter aufpoppt, ist keine Erinnerung mehr, sondern Verwirrung.
TTL_SEKUNDEN = 3600

#: Der Schluessel in der Einstellungstabelle, unter dem das VAPID-Paar liegt.
SCHLUESSEL = "push_vapid_privat"

#: ⚠️ **Der Rumpf ist gedeckelt.** Die Push-Dienste nehmen rund 4 kB an, und
#: was darueber liegt, weisen sie mit 413 ab — nicht mit einer Meldung, die
#: irgendwo auffiele. Ein Betreff kann beliebig lang sein, deshalb wird hier
#: gekuerzt und nicht gehofft.
RUMPF_GRENZE = 3000

#: Ein Betreff laenger als das liest auf einem Sperrbildschirm ohnehin niemand.
TEXT_GRENZE = 120

#: Was in einer Meldung an die App hoechstens steht, vor dem Verschluesseln.
APP_TITEL_GRENZE = 100
APP_TEXT_GRENZE = 200
APP_VORSCHAU_GRENZE = 120

#: ⚠️ **In Byte, nicht in Zeichen.** Der Relay nimmt 3000 Zeichen ``enc``, also
#: 2250 Byte, und davon gehen 60 an Wegwerfschluessel, Nonce und Tag.
APP_KLARTEXT_GRENZE = 2190

#: Der Relay nimmt hoechstens so viele Zeichen fuer ``collapse``.
MARKE_GRENZE = 64

#: Wie lange der Relay antworten darf.
RELAY_SEKUNDEN = 8.0

#: ⚠️ **Steht wortgleich in der iOS-App.** Wer das aendert, macht jede Meldung
#: unlesbar. Eine neue Fassung bekommt eine neue Kennung.
HKDF_INFO = b"nexmail-push-v1"

_schloss = threading.Lock()


class Zustellfehler(RuntimeError):
    """Der Push-Dienst hat die Meldung nicht angenommen."""


@dataclass(frozen=True)
class Meldung:
    """Was auf dem Bildschirm erscheint."""

    titel: str
    text: str
    #: Wohin ein Klick fuehrt, relativ zur Anwendung.
    ziel: str
    #: Ersetzt eine gleichnamige Meldung, statt sie daneben zu stellen.
    marke: str
    #: Die Mail, die ein Antippen in der App oeffnet. Leer bei einem Buendel und
    #: bei einer Erinnerung.
    kennung: int | None = None
    #: Der Anfang der Mail, die dritte Zeile in der App. Der Browser zeigt ihn nicht.
    vorschau: str = ""
    #: Die Art an der App (geraete 0.1.0): ``mail`` oder ``event``; je Geraet abschaltbar.
    art: str = "mail"


# --------------------------------------------------------------------------- #
# Der Schluessel
# --------------------------------------------------------------------------- #


def _paar(db: Session) -> Vapid02:
    """Das VAPID-Paar, beim ersten Aufruf erzeugt.

    ⚠️ **Unter einem Schloss.** Zwei Anfragen zugleich beim allerersten Mal
    erzeugten sonst zwei Paare, und das zweite ueberschriebe das erste — jedes
    Geraet, das sich in der Zwischenzeit angemeldet hat, waere still taub.
    """
    with _schloss:
        verpackt = einstellung_lesen(db, SCHLUESSEL)
        if verpackt:
            pem = crypto.entschluesseln(verpackt, "push-vapid").encode()
            return Vapid02.from_pem(pem)

        frisch = Vapid02()
        frisch.generate_keys()
        pem = frisch.private_pem()
        einstellung_schreiben(
            db, SCHLUESSEL, crypto.verschluesseln(pem.decode(), "push-vapid")
        )
        db.commit()
        logger.info("A new VAPID key pair was generated for web push.")
        return frisch


def oeffentlicher_schluessel(db: Session) -> str:
    """Was der Browser als ``applicationServerKey`` braucht.

    ⚠️ **Der rohe Punkt, nicht das PEM.** Die Push-API des Browsers will die
    65 Byte des unkomprimierten P-256-Punktes in base64url ohne Polster. Wer
    hier ein PEM oder DER hinschickt, bekommt vom Browser ein
    ``InvalidCharacterError`` — und das liest sich wie ein Fehler im eigenen
    JavaScript.
    """
    punkt = _paar(db).public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return base64.urlsafe_b64encode(punkt).rstrip(b"=").decode()


# --------------------------------------------------------------------------- #
# Zustellen
# --------------------------------------------------------------------------- #


def _absender(db: Session) -> str:
    """Der ``sub``-Anspruch der Unterschrift: wer im Zweifel erreichbar ist.

    RFC 8292 laesst dafuer ``mailto:`` oder ``https:`` zu, und der Push-Dienst
    will damit einen Betreiber erreichen koennen, wenn eine Installation ihn
    zumuellt.

    ⚠️ **Nur die Herkunft, ohne Pfad.** Die Pruefung in ``py_vapid`` verankert
    ihre Regex am Ende des Hostnamens; ``https://beispiel.de/nexmail`` faellt
    damit durch, und die Meldung („Missing 'sub' from claims") zeigt auf ein
    fehlendes Feld statt auf ein zu langes. nexmail laeuft ausdruecklich auch
    unter einem Unterpfad, das trifft also nicht nur Sonderfaelle.

    ⚠️ **Keine Adresse eines Menschen.** nexmail speichert am Konto ohnehin
    keine, und eine erfundene gehoert nicht in eine Kopfzeile, die an Google
    und Mozilla geht. Die Herkunft der Installation ist beides: echt und
    unpersoenlich. Steht keine, ist die Installation nicht oeffentlich
    erreichbar — dann sagt ``localhost`` genau das.
    """
    adresse = (einstellung_lesen(db, "oeffentliche_adresse") or "").strip()
    if adresse.startswith("https://"):
        herkunft = httpx.URL(adresse)
        if herkunft.host:
            return f"https://{herkunft.netloc.decode()}"
    return "mailto:admin@localhost"


def _rumpf(meldung: Meldung) -> bytes:
    daten = json.dumps(
        {
            "titel": meldung.titel[:TEXT_GRENZE],
            "text": meldung.text[:TEXT_GRENZE],
            "ziel": meldung.ziel,
            "marke": meldung.marke,
        },
        ensure_ascii=False,
    ).encode()
    return daten[:RUMPF_GRENZE]


class EndpunktFehler(Kennung):
    """Ein Mitteilungs-Endpunkt, an den nexmail nicht sendet (``endpunkt_pruefen``)."""


def endpunkt_pruefen(url: str) -> None:
    """Darf nexmail an diesen Mitteilungs-Endpunkt POSTen? Wirft sonst ``EndpunktFehler`` mit der Kennung.

    ⚠️ **Der Endpunkt kommt aus dem Browser, also vom Benutzer** (20.12.2026). Bis 0.40.3 nahm nexmail jede Adresse
    und schickte bei jeder Meldung (und bei „Probe“, so oft man wollte) einen POST dorthin, auch ``http://`` in das
    eigene Netz des Betreibers oder an den Container selbst. Echte Endpunkte sind ``https`` bei den Push-Diensten der
    Browser (Google, Mozilla, Apple, Microsoft), also im Internet. Darum derselbe Riegel wie beim Bildvermittler:
    ``https``, kein Benutzer in der Adresse, und jede Adresse, auf die der Name zeigt, liegt draußen. Geprüft beim
    Anmelden und vor jedem Senden (ein Name kann später woanders hinzeigen); Weiterleitungen folgt ``zustellen`` nicht.
    Beim Senden geht die Verbindung nur auf die Adressen, die dabei geprüft wurden (``adressbindung``, gegen
    DNS-Rebinding).
    Der Weg der iPhone-App geht über ``NEXMAIL_PUSH_RELAY`` und ist davon nicht berührt."""
    from . import bildvermittler

    teile = urlsplit(url)
    if teile.scheme != "https" or not teile.hostname or teile.username or teile.password:
        raise EndpunktFehler("push_endpunkt_unerlaubt")
    try:
        bildvermittler.adresse_pruefen(url)
    except bildvermittler.Abgelehnt as fehler:
        _endpunkt_abgelehnt(fehler.kennung)


def _endpunkt_abgelehnt(kennung: str) -> NoReturn:
    if kennung == "bild_adresse_im_eigenen_netz":
        raise EndpunktFehler("push_endpunkt_im_eigenen_netz")
    if kennung == "bild_nicht_erreichbar":
        raise EndpunktFehler("push_endpunkt_nicht_erreichbar")
    raise EndpunktFehler("push_endpunkt_unerlaubt")


def _beim_verbinden_abgelehnt(kennung: str) -> NoReturn:
    """Beim Verbinden zeigt der Name nicht mehr nur nach draußen (``adressbindung``): wie die Prüfung davor, nicht
    senden, nicht löschen."""
    try:
        _endpunkt_abgelehnt(kennung)
    except EndpunktFehler as absage:
        logger.warning("A push endpoint was refused before sending (%s).", absage)
        raise Zustellfehler(str(absage)) from absage


def zustellen(db: Session, anmeldung: PushAnmeldung, meldung: Meldung) -> None:
    """Eine Meldung an genau ein Geraet.

    Wirft ``Zustellfehler`` bei einem voruebergehenden Problem — Netz weg,
    Push-Dienst ueberlastet. **Ist das Abonnement dagegen erloschen (404 oder
    410), wird die Zeile geloescht und nichts geworfen:** Das ist kein Fehler,
    sondern der vorgesehene Weg, auf dem ein geloeschter Browserzustand hier
    ankommt. Wer beides gleich behandelt, raeumt entweder nie auf oder
    versucht es ewig weiter.
    """
    fluechtig = ec.generate_private_key(ec.SECP256R1())
    verschluesselt = http_ece.encrypt(
        _rumpf(meldung),
        private_key=fluechtig,
        dh=_roh(anmeldung.p256dh),
        auth_secret=_roh(anmeldung.auth),
        version="aes128gcm",
    )

    herkunft = httpx.URL(anmeldung.endpunkt)
    kopf = _paar(db).sign(
        {
            "aud": f"{herkunft.scheme}://{herkunft.netloc.decode()}",
            "sub": _absender(db),
            "exp": int(utcnow().timestamp()) + 12 * 3600,
        }
    )
    kopf.update(
        {
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(TTL_SEKUNDEN),
            "Urgency": "normal",
        }
    )

    try:
        endpunkt_pruefen(anmeldung.endpunkt)
    except EndpunktFehler as absage:
        # Eine Zeile von vor dem 20.12.2026 oder ein Name, der inzwischen ins eigene Netz zeigt: nicht senden, nicht
        # löschen (ein Namensdienst, der gerade nicht antwortet, ist kein erloschenes Abonnement).
        logger.warning("A push endpoint was refused before sending (%s).", absage)
        raise Zustellfehler(str(absage)) from absage

    try:
        # ``follow_redirects=False`` ausdrücklich: Eine Weiterleitung käme am Riegel oben vorbei. Die Umgebung
        # (ausgehender Proxy über ``HTTPS_PROXY``) gilt weiter wie bei jedem anderen Abruf von nexmail.
        # Verbunden wird nur auf die Adressen, die beim Verbinden geprüft wurden (``adressbindung``).
        with adressbindung.klient(
            eigenes_netz=False, absage=_beim_verbinden_abgelehnt, timeout=10.0, follow_redirects=False
        ) as klient:
            antwort = klient.post(anmeldung.endpunkt, content=verschluesselt, headers=kopf)
    except httpx.HTTPError as fehler:
        raise Zustellfehler(str(fehler)) from fehler

    if antwort.status_code in (404, 410):
        # ⚠️ Der Browser hat sein Abonnement weggeworfen. Nur diese beiden
        # Nummern heissen das; ein 403 heisst „falsche Unterschrift" und waere
        # ein Fehler bei uns, den wir nicht wegraeumen duerfen.
        logger.info("A push subscription is gone (%s); removing it.", antwort.status_code)
        db.delete(anmeldung)
        db.commit()
        return

    if antwort.status_code >= 400:
        raise Zustellfehler(f"HTTP {antwort.status_code}: {antwort.text[:200]}")

    anmeldung.zuletzt_erreicht = utcnow()
    db.commit()


def _roh(base64url: str) -> bytes:
    """base64url ohne Polster, wie der Browser es liefert."""
    return base64.urlsafe_b64decode(base64url + "=" * (-len(base64url) % 4))


# --------------------------------------------------------------------------- #
# Die iPhone-App, ueber den Relay
# --------------------------------------------------------------------------- #


def relay_adresse() -> str:
    """Die Adresse des Relays. Leer: Der Betreiber will nichts nach aussen."""
    return get_settings().push_relay.strip().rstrip("/")


def schluessel_gueltig(wert: str) -> bool:
    """Ist das ein oeffentlicher X25519-Schluessel, gegen den sich rechnen laesst?

    Die Probe ist ein echter Austausch: Eine falsche Laenge lehnt schon
    ``from_public_bytes`` ab.

    ⚠️ **Auch mit genau 32 Byte nicht immer.** Punkte kleiner Ordnung ergeben ein
    gemeinsames Geheimnis aus lauter Nullen, und ``exchange`` lehnt sie ab. Besser
    hier mit einer Antwort als spaeter bei jeder Meldung.
    """
    try:
        roh = base64.b64decode(wert, validate=True)
        X25519PrivateKey.generate().exchange(X25519PublicKey.from_public_bytes(roh))
    except (binascii.Error, ValueError):
        return False
    return True


def _geraete(db: Session, person: Benutzer, art: str = "") -> list:
    """Die Geraete, die gerade Meldungen bekommen koennen (``Store.devices_of`` mit Ticket), mit ``art`` nur die, die
    diese Art verstehen und an haben. Ohne Relay oder mit zugesperrter App: keines.

    ⚠️ **Dasselbe Ticket gehoert genau einem Geraet dieser Person** (``nexgeraete.push.register``): Wer die App neu
    installiert und neu koppelt, bringt sein Ticket mit, und jede Mail kaeme sonst doppelt."""
    from ..vendor.nexgeraete import push as geraetepush
    from . import geraete_store

    if not relay_adresse():
        return []
    store = geraete_store.store_fuer(db)
    if not store.switch("app"):
        return []
    geraete = [g for g in store.devices_of(person.id) if g.push is not None]
    if not art or not geraete:
        return geraete
    inhaber = store.holder(person.id)
    if inhaber is None:
        return []
    konfiguration = geraete_store.KONFIGURATION
    return [
        g
        for g in geraete
        if geraetepush.understood(konfiguration, g, art) and geraetepush.wanted(konfiguration, g, inhaber, art)
    ]


def draussen(person: Benutzer) -> bool:
    """Gesperrt oder geloescht (konten 1.1.0, E38): dann geht keine Meldung hinaus. Die Abos bleiben gespeichert;
    nach dem Entsperren oder Zurueckholen kommt alles wieder an, ohne dass jemand einen Browser neu anmeldet."""
    return person.gesperrt_seit is not None or person.geloescht_am is not None


def hat_empfaenger(db: Session, person: Benutzer, art: str = "") -> bool:
    """Gibt es irgendwo jemanden, der eine Meldung (der Art ``art`` an der App) annimmt? Fuer ein Konto, das draussen
    ist: nein."""
    if draussen(person):
        return False
    return bool(person.push_anmeldungen) or bool(_geraete(db, person, art))


def _kompakt(daten: dict[str, object]) -> bytes:
    return json.dumps(daten, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _klartext(meldung: Meldung) -> bytes:
    """Was die App entschluesselt. ⚠️ **Kompakt, Feldnamen aus dem Vertrag.**

    ⚠️ **``vorschau`` weicht, nicht die Meldung.** Titel und Text passen immer,
    das haelt ein Test fest. Mit dem Anfang der Mail dazu kann es zu viel werden:
    Ein Steuerzeichen ist im JSON sechs Byte lang, und ein zu langes ``enc`` weist
    der Relay ab.
    """
    daten: dict[str, object] = {
        "titel": meldung.titel[:APP_TITEL_GRENZE],
        "text": meldung.text[:APP_TEXT_GRENZE],
        "id": meldung.kennung,
    }
    vorschau = meldung.vorschau[:APP_VORSCHAU_GRENZE].strip()
    if vorschau:
        mit_vorschau = _kompakt({**daten, "vorschau": vorschau})
        if len(mit_vorschau) <= APP_KLARTEXT_GRENZE:
            return mit_vorschau
    return _kompakt(daten)


def _modulform(meldung: Meldung, person_id: str) -> dict[str, object]:
    """Was eine App auf dem Geraetemodul entschluesselt (geraete 0.1.7, ``push.message``): Absender als ``title``, mit
    dem Anfang der Mail der Betreff als ``subtitle`` und der Anfang als ``text`` (wie Apple Mail), ohne ihn der Betreff
    als ``text``; ``id`` oeffnet die Mail. ``type``, ``account`` ergaenzt ``push.tell``.

    ⚠️ **Der Anfang weicht, nicht die Meldung** (wie ``_klartext``): passt die Form mit ``type`` und ``account`` nicht
    unter ``APP_KLARTEXT_GRENZE``, geht sie ohne ihn hinaus."""
    from ..vendor.nexgeraete import push as geraetepush
    from . import geraete_store

    titel = meldung.titel[:APP_TITEL_GRENZE]
    betreff = meldung.text[:APP_TEXT_GRENZE]
    ohne = geraetepush.message(meldung.art, titel, betreff, id=meldung.kennung)
    vorschau = meldung.vorschau[:APP_VORSCHAU_GRENZE].strip()
    if vorschau:
        mit = geraetepush.message(meldung.art, titel, vorschau, subtitle=betreff, id=meldung.kennung)
        voll = geraetepush.common(geraete_store.KONFIGURATION, person_id, meldung.art, mit)
        if len(geraetepush.plaintext(voll)) <= APP_KLARTEXT_GRENZE:
            return mit
    return ohne


def _versiegeln(klartext: bytes, geraeteschluessel: str) -> str:
    """Fuer genau ein Geraet verschluesseln.

    ⚠️ **Wegwerfschluessel und Nonce sind je Aufruf neu.** ChaCha20-Poly1305 mit
    demselben Schluessel und derselben Nonce verraet beide Klartexte. Der
    Wegwerfschluessel allein machte den Schluessel schon einmalig; die Nonce
    verlangt das Verfahren trotzdem so, damit beide Seiten dasselbe rechnen.
    """
    wegwerf = X25519PrivateKey.generate()
    geteilt = wegwerf.exchange(
        X25519PublicKey.from_public_bytes(base64.b64decode(geraeteschluessel, validate=True))
    )
    schluessel = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=HKDF_INFO).derive(geteilt)
    nonce = os.urandom(12)
    oeffentlich = wegwerf.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    geheim = ChaCha20Poly1305(schluessel).encrypt(nonce, klartext, None)
    return base64.b64encode(oeffentlich + nonce + geheim).decode("ascii")


def _ungelesen_im_posteingang(db: Session, person: Benutzer) -> int | None:
    """Die Zahl am App-Symbol. ⚠️ **Lieber keine als eine falsche.**"""
    try:
        return db.scalar(
            select(func.count())
            .select_from(Nachricht)
            .join(Ordner, Nachricht.ordner_id == Ordner.id)
            .where(
                Nachricht.benutzer_id == person.id,
                Nachricht.gelesen.is_(False),
                Ordner.rolle == "posteingang",
            )
        )
    except SQLAlchemyError:
        db.rollback()
        return None


def an_benutzer(db: Session, person: Benutzer, meldung: Meldung) -> bool:
    """An alle Geraete dieses Benutzers. Wahr, wenn mindestens eines es nahm.

    ⚠️ **Ein stummes Geraet darf die anderen nicht aufhalten.** Dieselbe Lehre
    wie in der Aufraeumrunde: Der Fehler beim k-ten riss sonst alle folgenden
    mit — und hier heisst das, dass das Telefon schweigt, weil ein alter
    Browser auf dem Zweitrechner klemmt.
    """
    if draussen(person):
        return False
    angekommen = False
    for anmeldung in list(person.push_anmeldungen):
        try:
            zustellen(db, anmeldung, meldung)
            angekommen = True
        except Zustellfehler as fehler:
            db.rollback()
            logger.info("Push delivery failed for one device: %s", fehler)

    return _an_die_app(db, person, meldung) or angekommen


def _an_die_app(db: Session, person: Benutzer, meldung: Meldung) -> bool:
    """An die gekoppelten Geraete ueber den Relay, durch das Geraetemodul (``push.tell``): nur Geraete, die die Art
    verstehen und an haben, nichts bei zugesperrter App. Wahr, wenn der Relay sie fuer mindestens eines nahm.

    ⚠️ **Nur 410 loescht** Ticket und Schluessel; 429, 502 und ein Netzfehler lassen das Ticket, und diese Meldung
    wird nicht wiederholt. ⚠️ **Ein verbogener Schluessel trifft nur sein Geraet**, ein stummes Geraet haelt das
    naechste nicht auf. Im Protokoll steht nur die Art des Fehlers, nie das Ticket."""
    from ..vendor.nexgeraete import push as geraetepush
    from . import geraete_store

    if not _geraete(db, person, meldung.art):
        return False
    badge = _ungelesen_im_posteingang(db, person)
    # geraete 0.1.7 (V5): die Modulform an Apps, die sagen, was sie verstehen; nexmail-ios 1.1.x (ohne
    # ``understands``) bekommt genau die alte Form ``{titel, text, id, vorschau}``, solange sie im Umlauf ist.
    erzaehlt = geraetepush.tell(
        geraete_store.store_fuer(db),
        geraete_store.KONFIGURATION,
        person.id,
        meldung.art,
        _modulform(meldung, person.id),
        collapse=meldung.marke[:MARKE_GRENZE],
        badge=badge,
        send=_relay_senden,
        legacy=_klartext(meldung),
    )
    return erzaehlt.sent > 0


def _relay_senden(url: str, rumpf: dict) -> int:
    """Der Versand (``geraete_store.senden``), und ein Fehlschlag genau einmal im Protokoll von ``nexmail.push``: nur
    die Art des Fehlers oder die Nummer, nie das Ticket."""
    from . import geraete_store

    try:
        stand = geraete_store.senden(url, rumpf)
    except OSError as fehler:
        logger.info("Push delivery failed for one app device: %s", fehler)
        raise
    if stand == 410:
        logger.info("A push ticket is gone; removing it.")
    elif stand != 200:
        logger.info("Push delivery failed for one app device: HTTP %s", stand)
    return stand


# --------------------------------------------------------------------------- #
# Ruhezeit
# --------------------------------------------------------------------------- #


def _uhr(wert: str, vorgabe: time) -> time:
    try:
        stunde, minute = wert.split(":")
        return time(int(stunde), int(minute))
    except (ValueError, AttributeError):
        # ⚠️ Eine krumme Uhrzeit darf keine Meldung kosten. Sie kann nur durch
        # eine alte Zeile oder einen Eingriff von Hand entstehen.
        return vorgabe


def ruhezeit_jetzt(db: Session, person: Benutzer, jetzt: datetime | None = None) -> bool:
    """Ob gerade Ruhe herrscht.

    ⚠️ **In der Zone des Betreibers, nicht in UTC.** „Ab 22 Uhr" ist eine
    Aussage ueber die Uhr an der Wand. In UTC gerechnet begaenne die Ruhe im
    Sommer um 23 Uhr Ortszeit, und niemand braechte das mit der
    Zeitumstellung in Verbindung.

    ⚠️ **Der Zeitraum geht ueber Mitternacht**, und das ist der Normalfall:
    22:00 bis 07:00. Ein Vergleich ``von <= jetzt <= bis`` waere fuer genau
    diesen Fall falsch und fuer den seltenen richtig.
    """
    if not person.push_ruhezeit:
        return False
    ortszeit = (jetzt or utcnow()).astimezone(zone_der_anwendung(db)).time()
    von = _uhr(person.push_ruhezeit_von, time(22, 0))
    bis = _uhr(person.push_ruhezeit_bis, time(7, 0))
    if von == bis:
        return False
    if von < bis:
        return von <= ortszeit < bis
    return ortszeit >= von or ortszeit < bis


# --------------------------------------------------------------------------- #
# Anlass 1: Terminerinnerungen
# --------------------------------------------------------------------------- #


def _uhrzeit(beginn: datetime, ganztaegig: bool, db: Session) -> str:
    if ganztaegig:
        return ""
    return beginn.astimezone(zone_der_anwendung(db)).strftime("%H:%M")


def erinnerungen_runde() -> int:
    """Eine Runde ueber alle, die Terminmeldungen wollen."""
    hinaus = 0
    with SessionLocal() as db:
        leute = db.scalars(
            select(Benutzer).where(Benutzer.push_termine.is_(True), konto_drin())
        ).all()
        for person in leute:
            # Der Name VOR der Arbeit, wie in der Aufraeumrunde: Ist die
            # Sitzung nach einem Fehler gesperrt, wirft schon der Zugriff
            # darauf erneut — mitten im ``except``.
            wer = person.benutzername
            try:
                hinaus += _erinnerungen_fuer(db, person)
            except Exception:  # noqa: BLE001
                db.rollback()
                logger.exception("Reminder push failed for %s.", wer)
                continue
    return hinaus


def _erinnerungen_fuer(db: Session, person: Benutzer) -> int:
    from . import erinnerungen as erinnerungsdienst

    # ⚠️ **Vor ``faellige``, nicht danach.** Der Rechner bucht die Zustellung
    # beim Ermitteln, nicht beim Senden. Wer ohne angemeldetes Geraet fragt,
    # verbraucht damit Erinnerungen, die nie irgendwo ankamen — und wer sich
    # eine Minute spaeter anmeldet, bekommt sie nie.
    if not hat_empfaenger(db, person, "event"):
        return 0

    faellig = erinnerungsdienst.faellige(db, person, kanal=KANAL, nur_einmal=True)
    if not faellig:
        return 0

    ruhig = ruhezeit_jetzt(db, person)
    hinaus = 0
    for eintrag in faellig:
        # ⚠️ **Vorlauf 0 kommt durch die Ruhezeit.** „Jetzt gleich" ist keine
        # Vorwarnung, sondern der Termin selbst; wer den verschlaeft, hatte
        # von der Ruhezeit keinen Gewinn. Alles andere wird **verschluckt**,
        # nicht aufgeschoben: Eine Erinnerung, die um sieben Uhr nachgereicht
        # wird, meldet einen Termin, der um elf Uhr abends war.
        if ruhig and eintrag.vorlauf != 0:
            continue

        uhr = _uhrzeit(eintrag.beginn, eintrag.ganztaegig, db)
        teile = [t for t in (uhr, eintrag.ort) if t]
        angekommen = an_benutzer(
            db,
            person,
            Meldung(
                titel=eintrag.titel,
                text=" · ".join(teile) or eintrag.kalender,
                ziel="/kalender",
                marke=f"termin-{eintrag.termin_id}-{int(eintrag.beginn.timestamp())}",
                art="event",
            ),
        )
        if angekommen:
            hinaus += 1
        else:
            _buchung_zuruecknehmen(db, person, eintrag.id)
    return hinaus


def _buchung_zuruecknehmen(db: Session, person: Benutzer, zustellung_id: int) -> None:
    """Nach einem misslungenen Versuch: die Buchung wieder loeschen.

    ⚠️ **Der Rechner bucht beim Ermitteln, nicht beim Senden.** ``faellige``
    schreibt die Zustellung und schreibt sie fest, bevor hier auch nur ein
    Byte hinausgeht — das muss es, sonst stellten zwei Runden nebeneinander
    doppelt zu. Faellt der Push-Dienst also fuer eine Minute aus, waere die
    Erinnerung ohne diese Stelle **still verloren**: ``nur_einmal`` uebergeht
    sie beim naechsten Mal, und niemand erfaehrt davon.

    ⚠️ **Nur, solange noch ein Geraet dasteht.** Sind alle Abonnements gerade
    mit 404 herausgefallen, gibt es nichts zu wiederholen — die Buchung bleibt
    dann stehen, statt jede Minute erneut ins Leere zu laufen.
    """
    from ..models import Erinnerungszustellung

    if not hat_empfaenger(db, person, "event"):
        return
    zeile = db.get(Erinnerungszustellung, zustellung_id)
    if zeile is not None:
        db.delete(zeile)
        db.commit()


# --------------------------------------------------------------------------- #
# Anlass 2: neue Post
# --------------------------------------------------------------------------- #

#: Ordnerrollen, die nie melden. ⚠️ Junk und Papierkorb sind selbsterklaerend;
#: „gesendet" und „entwuerfe" fuellt man selbst.
STUMME_ROLLEN = ("junk", "papierkorb", "gesendet", "entwuerfe")


def neue_mail_melden(
    db: Session,
    konto: Konto,
    kennungen: list[int],
    neu_aufgebaute_pfade: set[str],
) -> None:
    """Meldet, was der Abgleich gerade wirklich neu geholt hat.

    ⚠️ **Aufgerufen NACH den Regeln, nicht davor.** Eine Regel raeumt eine
    Sekunde spaeter ins Archiv oder in den Junk; wer vorher meldet, sagt „neu
    im Posteingang" ueber eine Mail, die dort nie lag. Deshalb wird der Ordner
    hier auch frisch aus der Zeile gelesen und nicht aus dem Abgleich
    uebernommen.

    ⚠️ **Und der Aufrufer faengt jeden Fehler.** Eine misslungene Meldung darf
    keine Post aufhalten — dieselbe Haltung wie bei ``_regeln_laufen_lassen``
    daneben.
    """
    person = db.get(Benutzer, konto.benutzer_id)
    if person is None or not person.push_mail or not hat_empfaenger(db, person, "mail"):
        return
    if ruhezeit_jetzt(db, person):
        return

    nachrichten = [n for n in (db.get(Nachricht, k) for k in kennungen) if n is not None]
    treffer = [
        n for n in nachrichten if _meldenswert(db, n, person, neu_aufgebaute_pfade)
    ]
    if not treffer:
        return

    if person.push_mail_buendeln and len(treffer) > 1:
        an_benutzer(
            db,
            person,
            Meldung(
                titel=f"{len(treffer)} neue Nachrichten",
                text=konto.adresse,
                ziel="/",
                marke=f"mail-{konto.id}",
            ),
        )
        return

    for nachricht in treffer:
        an_benutzer(
            db,
            person,
            Meldung(
                titel=nachricht.von_name or nachricht.von_adresse or konto.adresse,
                text=nachricht.betreff or "(kein Betreff)",
                ziel="/",
                marke=f"mail-{nachricht.id}",
                kennung=nachricht.id,
                vorschau=nachricht.anreisser,
            ),
        )


def _meldenswert(
    db: Session,
    nachricht: Nachricht,
    person: Benutzer,
    neu_aufgebaute_pfade: set[str],
) -> bool:
    if person.push_mail_nur_ungelesen and nachricht.gelesen:
        return False

    # ⚠️ **Frisch aus der Zeile gelesen, nicht aus dem Abgleich uebernommen.**
    # Zwischen dem Abgleich und dieser Stelle sind die Regeln gelaufen; die
    # Mail kann inzwischen woanders liegen.
    ordner = db.get(Ordner, nachricht.ordner_id)
    if ordner is None:
        return False

    # ⚠️ **Ein neu aufgebauter Ordner ist komplett „neu".** Wechselt die
    # UIDVALIDITY, wirft der Abgleich den ganzen Ordner weg und holt ihn
    # wieder; jede Zeile darin ist frisch, obwohl sich beim Anbieter nichts
    # getan hat.
    if ordner.pfad in neu_aufgebaute_pfade:
        return False

    # ⚠️ **Der Wiedervorlage-Ordner meldet sich nie.** Was dort liegt, hat ein
    # Mensch bewusst weggelegt — auch von einem anderen Geraet aus. Fuer den
    # Abgleich ist es dann „neu". Dieselbe Ausnahme wie bei den Regeln, und
    # dort steht die lange Begruendung.
    from .wiedervorlage import ist_ordner as ist_wiedervorlage

    if ist_wiedervorlage(ordner.pfad, ordner.konto):
        return False

    if person.push_mail_alle_ordner:
        return ordner.rolle not in STUMME_ROLLEN
    return ordner.rolle == "posteingang"
