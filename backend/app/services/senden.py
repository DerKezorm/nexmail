"""Senden — und die Warteschlange, die einen Neustart übersteht.

Der Ablauf ist absichtlich in dieser Reihenfolge:

    1. Mail bauen und **auf die Platte legen**
    2. Zeile im Ausgang anlegen
    3. senden
    4. in „Gesendet" ablegen **und den Ordner abgleichen**
    5. Zeile auf „gesendet" setzen

⚠️ **Erst ablegen, dann senden.** Wer zuerst sendet und dann speichert,
verliert bei einem Absturz dazwischen keine Mail — sondern weiß nur nicht mehr,
dass sie draußen ist, und schickt sie beim nächsten Lauf ein zweites Mal.
Umgekehrt ist der schlimmste Fall eine Mail, die im Ausgang liegt und noch
einmal versucht wird.

⚠️ **``APPEND`` in „Gesendet" ist nicht optional.** Ohne ihn steht die
gesendete Mail nur in nexmail und in keinem anderen Client — auf dem Telefon
sieht es aus, als hätte man nie geantwortet.
"""

from __future__ import annotations

import json
import logging
import re
import smtplib
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header, make_header
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Ausgang, Konto, neue_id, utcnow
from . import abgleich, aliase as aliasdienst, imap as imapdienst, konten as kontendienst, postfachnetz
from .mime import LESEREGEL
from .verfassen import Entwurf, bauen
from email.utils import formatdate
from ..meldung import Meldung

if TYPE_CHECKING:
    from .entwuerfe import Fassung

logger = logging.getLogger("nexmail.senden")

#: Wie oft ein Versand wiederholt wird, bevor er als gescheitert gilt. Danach
#: bleibt die Mail im Ausgang stehen und wartet auf eine Hand.
MAX_VERSUCHE = 5

#: Um wie viele Minuten ein **geplanter** Versand nach einem Fehlschlag
#: verschoben wird — je Versuch der nächste Wert. ⚠️ Ohne die Verschiebung
#: griffe der Versandplan (Minutentakt) denselben Eintrag jede Minute wieder
#: und verbrennte alle fünf Versuche in fünf Minuten; ein zehnminütiger
#: SMTP-Schluckauf zur Planzeit ließe die Mail dann dauerhaft liegen.
GEPLANT_VERZOEGERUNG_MINUTEN = (2, 5, 15, 30)


class SendeFehler(Meldung, RuntimeError):
    pass


class AbbruchKollision(RuntimeError):
    """Der Eintrag ist nicht mehr abzubrechen — der Versand hat ihn schon."""


def ausgangsordner() -> Path:
    ordner = get_settings().data_dir / "ausgang"
    ordner.mkdir(parents=True, exist_ok=True)
    return ordner


def _datei(kennung: str) -> Path:
    return ausgangsordner() / f"{kennung}.eml"


def datei_wegwerfen(kennung: str) -> None:
    """Die vorbereitete Nachricht eines entfernten Eintrags wegwerfen."""
    _datei(kennung).unlink(missing_ok=True)


def einreihen(
    db: Session, konto: Konto, entwurf: Entwurf, senden_ab: datetime | None = None
) -> Ausgang:
    """Bauen, ablegen, in die Warteschlange stellen — noch nichts senden.

    ``senden_ab`` haelt den Eintrag bis zu diesem Zeitpunkt (UTC) zurueck.
    """
    roh, message_id = bauen(entwurf)

    kennung = neue_id()
    _datei(kennung).write_bytes(roh)

    alle_empfaenger = [
        *entwurf.an,
        *entwurf.kopie,
        *entwurf.blindkopie,
    ]
    zeile = Ausgang(
        id=kennung,
        benutzer_id=konto.benutzer_id,
        konto_id=konto.id,
        stand="wartet",
        an_json=json.dumps(alle_empfaenger, ensure_ascii=False),
        betreff=entwurf.betreff,
        message_id=message_id,
        senden_ab=senden_ab,
    )
    db.add(zeile)
    db.commit()
    logger.info("A message was queued for sending.")
    if senden_ab is not None:
        _versandplan_wecken()
    return zeile


def _versandplan_wecken() -> None:
    """Nach jedem neuen oder geänderten ``senden_ab``, erst nach dem Festschreiben (der Faden liest frisch)."""
    from . import takt

    takt.versandplan_wecken()


def naechster_zeitpunkt(db: Session) -> datetime | None:
    """Das früheste ``senden_ab`` aller Wartenden, über alle Benutzer und Postfächer (``takt._versandschleife``)."""
    return db.execute(
        select(func.min(Ausgang.senden_ab)).where(Ausgang.stand == "wartet", Ausgang.senden_ab.is_not(None))
    ).scalar_one_or_none()


def faellig_bedingung():
    """Nur was dran ist: ohne ``senden_ab``, oder mit einem in der Vergangenheit.

    ⚠️ **Diese Bedingung ist der ganze Aufschub.** Jede Abfrage, die Wartendes
    hinausschickt, muss sie tragen — ohne sie ginge eine fuer morgen geplante
    Mail beim naechsten Neustart sofort hinaus.
    """
    return or_(Ausgang.senden_ab.is_(None), Ausgang.senden_ab <= utcnow())


# --- Was der Mailserver ablehnte ------------------------------------------- #
#
# ⚠️ **Der Server benennt, die Oberfläche übersetzt, auch im Postausgang**
# (20.12.2026). Bis dahin stand in ``letzter_fehler`` ``str(Ausnahme)``, bei
# abgelehnten Empfängern also ein rohes Python-Wörterbuch wie
# ``{'x@example.com': (550, b'5.1.1 ...')}``. Jetzt steht dort für die
# Ablehnungen, die nexmail kennt, eine Art samt Werten (``_ablehnung_ablegen``);
# die Oberfläche setzt daraus ``ausgang.fehler_<art>`` zusammen. Ältere Zeilen
# und alle übrigen Fehler tragen weiter ihren Text, ``fehler_lesen`` kann beides.
#
# Ohne neue Spalte, mit Absicht: Der Text in der Spalte bleibt lesbar genug
# für jede Gegenstelle, die nur ``letzter_fehler`` kennt (die iPhone-App zeigt
# ihn wörtlich), denn ``text`` ist Adresse plus Antwort des Servers, ohne
# einen Satz in irgendeiner Sprache.

#: So viele abgelehnte Empfänger stehen im Text, der Rest als Zahl.
MAX_ABGELEHNTE_IM_TEXT = 20


def _antwort_text(code: int, antwort: bytes | str) -> str:
    """``550 5.1.1 User unknown``: Code und Antwort des Servers in einer Zeile."""
    if isinstance(antwort, bytes):
        antwort = antwort.decode("utf-8", errors="replace")
    zeile = " ".join(str(antwort).split())
    return f"{code} {zeile}".strip()[:200]


def _abgelehnte(empfaenger: dict) -> str:
    """``a@example.com (550 5.1.1 …); b@example.org (450 …)``"""
    teile = [
        f"{adresse} ({_antwort_text(code, antwort)})"
        for adresse, (code, antwort) in list(empfaenger.items())[:MAX_ABGELEHNTE_IM_TEXT]
    ]
    rest = len(empfaenger) - len(teile)
    if rest > 0:
        teile.append(f"+{rest}")
    return "; ".join(teile)


class Xoauth2NichtAngeboten(smtplib.SMTPNotSupportedError):
    """Der Server nennt nach dem EHLO kein ``AUTH XOAUTH2``."""


#: Etwas, das wie eine Mailadresse aussieht, in einer Antwort des Servers.
_ADRESSE_IN_ANTWORT = re.compile(r"[^\s<>()\[\]'\"]+@[^\s<>()\[\]'\"]+")


def _antwort_fuers_protokoll(code: int, antwort: bytes | str) -> str:
    """Code und Antwort des Servers, jede Adresse darin gekürzt."""
    from .protokoll import adresse_kuerzen

    return _ADRESSE_IN_ANTWORT.sub(lambda t: adresse_kuerzen(t.group(0)), _antwort_text(code, antwort))


def _warten(sekunden: float) -> None:
    """Eigene Stelle, damit die Tests die Wartezeit sehen, ohne sie abzusitzen."""
    time.sleep(sekunden)


def _im_eigenen_netz_verbergen(db: Session, konto: Konto, fehler: Exception) -> bool:
    """Muss der Grund vor dem Besitzer verborgen bleiben (``postfachnetz.verbergen``)?

    ⚠️ **Der Postausgang ist auch eine Tür** (20.12.2026): Wer die Adresse des Postausgangs auf ein Gerät im eigenen
    Netz stellt und sendet, las sonst an ``letzter_fehler`` ab, was dort lauscht (Port zu, TLS, ein Zertifikat, etwas,
    das kein SMTP spricht). Genau bleiben, wie an den anderen Türen, die abgewiesene Anmeldung und was ein
    angemeldeter Mailserver zur Mail sagt (Empfänger, Absender, Inhalt), denn dann steht dort einer. Ein
    ``Verbindungsfehler`` kommt hier nur vom Anmeldedienst des Anbieters, nicht vom Server des Postfachs.
    """
    if isinstance(
        fehler,
        (imapdienst.Verbindungsfehler, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError),
    ):
        return False
    from ..models import Benutzer

    art = imapdienst.Fehlerart.ANMELDUNG if isinstance(fehler, smtplib.SMTPAuthenticationError) else ""
    besitzer = db.get(Benutzer, konto.benutzer_id)
    return postfachnetz.verbergen(bool(besitzer and besitzer.ist_betreiber), art, konto.smtp_server)


def _ablehnung(
    fehler: Exception, oauth: bool = False, server: str = ""
) -> tuple[str, dict[str, str], bool] | None:
    """Art, Werte und ob es endgültig ist, für eine Ablehnung des Mailservers.

    ⚠️ **5xx ist endgültig, 4xx vorübergehend** (RFC 5321, 4.2.1). Bis
    20.12.2026 wurde ein ``550 User unknown`` wie ein Netzwackler behandelt und
    bei jedem Start und jedem Klick wieder versucht, bis die fünf Versuche
    verbraucht waren; an der Antwort ändert das nichts.

    ⚠️ **Eine abgelehnte Anmeldung (535) ist nie endgültig.** Sie behebt der
    Betreiber mit einem neuen Passwort oder einer neuen Zustimmung, und danach
    soll die liegen gebliebene Post hinausgehen. Bis 20.12.2026 stand sie roh
    als ``(535, b'…')`` im Postausgang; jetzt mit einer Art, die sagt, was zu
    tun ist, je nach Weg (Passwort oder Zustimmung). Die Antwort des Servers
    steht nicht im Satz (sie kann Adressen tragen), nur gekürzt im Protokoll.
    """
    if isinstance(fehler, smtplib.SMTPRecipientsRefused):
        empfaenger = fehler.recipients or {}
        endgueltig = bool(empfaenger) and all(500 <= code < 600 for code, _ in empfaenger.values())
        art = "empfaenger_abgelehnt" if endgueltig else "empfaenger_voruebergehend"
        return art, {"empfaenger": _abgelehnte(empfaenger)}, endgueltig
    if isinstance(fehler, smtplib.SMTPAuthenticationError):
        return ("anmeldung_oauth_abgewiesen" if oauth else "anmeldung_abgewiesen"), {}, False
    if isinstance(fehler, Xoauth2NichtAngeboten):
        return "oauth_nicht_angeboten", {}, False
    if isinstance(fehler, ssl.SSLCertVerificationError):
        # Behebt der Betreiber (Adresse, Zertifizierungsstelle): nicht endgültig.
        return "zertifikat_ungueltig", {"server": server}, False
    if isinstance(fehler, (smtplib.SMTPSenderRefused, smtplib.SMTPDataError)):
        code = int(fehler.smtp_code or 0)
        endgueltig = 500 <= code < 600
        art = "versand_abgelehnt" if endgueltig else "versand_voruebergehend"
        return art, {"antwort": _antwort_text(code, fehler.smtp_error)}, endgueltig
    return None


def _ablehnung_ablegen(art: str, werte: dict[str, str]) -> str:
    """Was in ``letzter_fehler`` steht: Art, Werte und der Text für alle,
    die keine Art kennen (bei der Anmeldung der Satz des Servers,
    ``imap.SAETZE``, in der Sprache der Anfrage, ohne Anfrage englisch)."""
    text = werte.get("empfaenger") or werte.get("antwort") or imapdienst.satz(art, **werte)
    return json.dumps({"art": art, "werte": werte, "text": text}, ensure_ascii=False)


def fehler_lesen(spalte: str) -> tuple[str, str, dict[str, str]]:
    """``letzter_fehler`` auseinandernehmen: (Text, Art, Werte).

    Ältere Zeilen und Fehler ohne Art tragen nur einen Text; dann ist die Art
    leer und die Werte auch.
    """
    roh = spalte or ""
    if roh.startswith("{"):
        try:
            daten = json.loads(roh)
        except ValueError:
            daten = None
        if isinstance(daten, dict) and isinstance(daten.get("art"), str):
            werte = {str(k): str(v) for k, v in (daten.get("werte") or {}).items()}
            return str(daten.get("text") or ""), daten["art"], werte
    return roh, "", {}


#: Die Kopfzeile ``Date`` samt Folgezeilen, am Anfang einer Zeile.
_DATUMSZEILE = re.compile(rb"(?im)^Date:[^\r\n]*(?:\r?\n[ \t][^\r\n]*)*")


def mit_versanddatum(roh: bytes) -> bytes:
    """``Date`` auf jetzt setzen, unmittelbar vor dem Versand.

    ⚠️ **Gebaut wird beim Einreihen, gesendet oft später** (20.12.2026): Eine
    geplante Mail, eine mit „Senden rückholen" und eine, die nach einem
    Neustart hinausgeht, trugen den Zeitpunkt des Planens. Beim Empfänger
    stand sie dann Stunden zu tief in der Liste.

    ⚠️ **Nur die Kopfzeile wird ersetzt, nichts neu zusammengebaut**, wie bei
    ``_mit_blindkopie``: Ein erneutes Serialisieren könnte an Kodierungen nur
    verlieren. ``Message-ID`` bleibt, und dieselben Bytes gehen in „Gesendet".
    """
    neu = b"Date: " + formatdate(localtime=True).encode("ascii")
    trenner = re.search(rb"\r?\n\r?\n", roh)
    kopf_ende = trenner.start() if trenner else len(roh)
    kopf, rest = roh[:kopf_ende], roh[kopf_ende:]
    if _DATUMSZEILE.search(kopf):
        return _DATUMSZEILE.sub(lambda _: neu, kopf, count=1) + rest
    return neu + b"\r\n" + roh


#: ``To:`` und ``Cc:`` samt Folgezeilen und Zeilenende, am Anfang einer Zeile.
#: Die letzte Kopfzeile darf ohne Zeilenende dastehen (Nachricht ohne Rumpf).
_SICHTBARE_EMPFAENGER = re.compile(
    rb"(?im)^(?:To|Cc):[^\r\n]*(?:\r?\n[ \t][^\r\n]*)*(?:\r?\n|\Z)"
)


def _nur_an_die_abgelehnten(roh: bytes, abgelehnt: list[str]) -> bytes:
    """Der Entwurf aus einer Mail, die nicht alle bekamen: nur noch an sie.

    ⚠️ **Sonst bekämen die übrigen sie ein zweites Mal**, sobald jemand die
    Adresse im Entwurf berichtigt und ihn abschickt. Wer in ``To`` oder ``Cc``
    stand, bleibt dort; wer in keiner Kopfzeile stand, war Blindkopie und
    kommt über ``_mit_blindkopie`` dorthin zurück. Ersetzt werden nur diese
    beiden Kopfzeilen, der Rest der Bytes bleibt, wie er war.
    """
    # ⚠️ Der Kopf endet hinter dem Zeilenende seiner letzten Zeile, auch bei
    # CRLF: Sonst bliebe ein ``To`` in der letzten Kopfzeile stehen, und die
    # übrigen bekämen die Mail doch ein zweites Mal.
    trenner = re.search(rb"(\r?\n)\r?\n", roh)
    kopf_ende = trenner.end(1) if trenner else len(roh)
    kopf, rest = roh[:kopf_ende], roh[kopf_ende:]
    gelesen = message_from_bytes(kopf + b"\r\n")
    weg = {a.lower() for a in abgelehnt}

    def bleiben(feld: str) -> list[str]:
        return [a for _, a in getaddresses(gelesen.get_all(feld, [])) if a and a.lower() in weg]

    neu = b""
    for feld in ("To", "Cc"):
        adressen = bleiben(feld)
        if adressen:
            neu += f"{feld}: {', '.join(adressen)}\r\n".encode("utf-8")
    if not neu.startswith(b"To:"):
        neu = b"To: \r\n" + neu
    uebrig = _SICHTBARE_EMPFAENGER.sub(b"", kopf)
    if uebrig and not uebrig.endswith(b"\n"):
        uebrig += b"\r\n"
    return neu + uebrig + rest




def _in_gesendet_ablegen(db: Session, konto: Konto, roh: bytes) -> bool:
    """Die gesendete Mail ins Postfach legen — **und gleich zurückholen**.

    Findet sich kein „Gesendet"-Ordner, wird nichts abgelegt und ``False``
    gemeldet — das ist kein Grund, den Versand als gescheitert zu behandeln.
    Die Mail ist draußen; sie fehlt nur in der Ablage.

    ⚠️ **Der Abgleich danach ist kein Beiwerk.** ``APPEND`` legt die Mail beim
    Anbieter ab, nicht in nexmails Datenbank. Ohne den Abgleich bleibt
    „Gesendet" leer, bis jemand von Hand aktualisiert — und wer gerade
    geantwortet hat, sieht seine Antwort nirgends und schickt sie ein zweites
    Mal. Genau das ist am 31.08.2026 passiert.

    Der Abgleich läuft **auf derselben Verbindung und unter demselben
    Schloss** wie der ``APPEND``. Das ist Vorgabe, nicht Bequemlichkeit: Apple
    erlaubt nur eine IMAP-Verbindung je Postfach.
    """
    gesendet = next((o for o in konto.ordner if o.rolle == "gesendet"), None)
    if gesendet is None:
        logger.info("No sent folder for this mailbox; the copy is skipped.")
        return False

    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.append(gesendet.pfad, roh, [rb"\Seen"], datetime.now(timezone.utc))
            abgleich.ordner_abgleichen(klient, db, konto, gesendet)
            db.commit()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass
    return True


def versenden(db: Session, zeile: Ausgang, nachfrist: bool = True) -> None:
    """Einen Eintrag der Warteschlange tatsächlich hinausschicken.

    ``nachfrist``: Wartet jemand auf die Antwort (eine Route), kommt ein verborgener Fehlschlag im eigenen Netz erst
    nach der vollen Frist (``postfachnetz.nachfrist``); die Läufe im Hintergrund warten nicht.
    """
    datei = _datei(zeile.id)
    if not datei.is_file():
        zeile.stand = "gescheitert"
        zeile.letzter_fehler = "Die vorbereitete Nachricht liegt nicht mehr auf der Platte."
        db.commit()
        raise SendeFehler(zeile.letzter_fehler)

    konto = db.get(Konto, zeile.konto_id)
    if konto is None:
        zeile.stand = "gescheitert"
        zeile.letzter_fehler = "Das Postfach gibt es nicht mehr."
        db.commit()
        raise SendeFehler(zeile.letzter_fehler)

    roh = datei.read_bytes()
    empfaenger = json.loads(zeile.an_json or "[]")
    _, smtp_pw = kontendienst.passwoerter_lesen(konto)

    # ⚠️ **Die Zeile wird beansprucht, nicht einfach beschrieben.** Ein
    # bedingtes UPDATE, das nur greift, wenn niemand dazwischenkam: Der
    # Abbruch (``abbrechen``) läuft in einem anderen Faden mit eigener
    # Session — ohne diese Bedingung konnten „Rückgängig" in letzter Sekunde
    # und der Versandplan **beide** gewinnen, und die Mail ging trotz eines
    # gemeldeten Abbruchs hinaus. SQLite serialisiert Schreiber; von zwei
    # bedingten UPDATEs greift damit genau eines.
    beansprucht = db.execute(
        update(Ausgang)
        .where(Ausgang.id == zeile.id, Ausgang.stand.in_(["wartet", "unterwegs", "gescheitert"]))
        .values(stand="unterwegs", versuche=Ausgang.versuche + 1)
    )
    db.commit()
    if not beansprucht.rowcount:
        # Abgebrochen oder schon von anderer Hand versandt — nichts mehr tun.
        db.expire_all()
        raise SendeFehler("eintrag_zurueckgenommen")
    db.refresh(zeile)
    # Dieselben Bytes gehen hinaus und in „Gesendet".
    roh = mit_versanddatum(roh)

    beginn = time.monotonic()
    try:
        # ⚠️ **Mit Zustimmung das Token, wie beim Empfangen.** Bis 0.23.2 ging
        # hier immer das Passwort hinaus (Issue #8); Google und Microsoft
        # nehmen beim Senden keines an, und ein verbundenes Postfach hat
        # meist gar keines. Frisch geholt je Versand: Es lebt eine Stunde.
        token = imapdienst.zugriffstoken_fuer_konto(db, konto)
        abgelehnt = _smtp_senden(konto, smtp_pw, empfaenger, roh, token=token)
    except Exception as fehler:  # noqa: BLE001
        # ⚠️ **Eine abgelaufene Zustimmung gehört an den roten Banner**, wie
        # beim Abgleich. Sonst stünde nur im Postausgang „gescheitert", und
        # niemand käme darauf, dass neu verbunden werden muss.
        #
        # ⚠️ **Aber erst die dritte Absage in Folge**, und nicht, wenn andere
        # Postfächer auf demselben Server gerade auch scheitern
        # (``anmeldewache``). Während der Störung bei All-Inkl am 01.12.2026
        # wies auch der Postausgang richtige Passwörter ab.
        if isinstance(fehler, imapdienst.Verbindungsfehler):
            from . import anmeldewache

            anmeldewache.fehler_melden(db, konto, fehler, anmeldewache.SMTP)
        ablehnung = _ablehnung(fehler, oauth=bool(konto.oauth_zugang_id), server=konto.smtp_server)
        verborgen = _im_eigenen_netz_verbergen(db, konto, fehler)
        if verborgen:
            ablehnung = (
                postfachnetz.EINHEITSSATZ,
                {"server": konto.smtp_server, "port": str(konto.smtp_port)},
                False,
            )
        endgueltig = ablehnung is not None and ablehnung[2]
        zeile.stand = "gescheitert" if endgueltig or zeile.versuche >= MAX_VERSUCHE else "wartet"
        zeile.letzter_fehler = (
            _ablehnung_ablegen(ablehnung[0], ablehnung[1]) if ablehnung else str(fehler)[:500]
        )
        # ⚠️ **Geplantes rueckt nach hinten statt sofort wieder dran zu sein.**
        # Der Versandplan sieht jede Minute nach; ohne Verschiebung waeren
        # alle fuenf Versuche nach fuenf Minuten verbraucht. Gewoehnliche
        # Sendungen (ohne ``senden_ab``) bleiben unangetastet — die wiederholt
        # ohnehin nur der Start oder ein Klick.
        if zeile.stand == "wartet" and zeile.senden_ab is not None:
            minuten = GEPLANT_VERZOEGERUNG_MINUTEN[
                min(zeile.versuche, len(GEPLANT_VERZOEGERUNG_MINUTEN)) - 1
            ]
            zeile.senden_ab = utcnow() + timedelta(minutes=minuten)
        db.commit()
        if zeile.senden_ab is not None:
            _versandplan_wecken()
        if isinstance(fehler, smtplib.SMTPAuthenticationError):
            logger.warning(
                "Sending failed (attempt %s): the mail server refused the sign-in: %s",
                zeile.versuche,
                _antwort_fuers_protokoll(fehler.smtp_code, fehler.smtp_error),
            )
        else:
            logger.warning("Sending failed (attempt %s): %s", zeile.versuche, fehler)
        if not verborgen:
            raise SendeFehler(str(fehler)) from fehler
        sendefehler = SendeFehler(fehler_lesen(zeile.letzter_fehler)[0])
        sendefehler.verborgen_seit = beginn
        if nachfrist:
            postfachnetz.nachfrist(sendefehler, _warten)
        raise sendefehler from fehler

    # Ab hier ist die Mail draußen. Alles Weitere darf sie nicht mehr
    # zurückholen - deshalb wird der Stand **zuerst** gesetzt.
    zeile.gesendet = utcnow()
    if abgelehnt:
        # ⚠️ **Draußen, aber nicht bei allen** (20.12.2026). ``sendmail`` wirft
        # nur, wenn der Server *jeden* Empfänger ablehnt; lehnt er einen von
        # mehreren ab, gibt es ihn zurück, und bis dahin wurde das verworfen:
        # „gesendet", Fenster zu, und niemand erfuhr, dass einer die Mail nie
        # bekam. Jetzt bleibt der Eintrag im Postausgang stehen, als
        # gescheitert (kein Lauf fasst ihn wieder an), mit ``gesendet`` als
        # Zeichen, dass die übrigen sie haben, und nur den Abgelehnten als
        # Empfängern: Ein Abbruch legt die Mail an genau sie als Entwurf ab.
        zeile.stand = "gescheitert"
        zeile.an_json = json.dumps(list(abgelehnt), ensure_ascii=False)
        zeile.letzter_fehler = _ablehnung_ablegen(
            "teilweise_zugestellt", {"empfaenger": _abgelehnte(abgelehnt)}
        )
        logger.warning(
            "The message was sent, but the mail server refused %s of %s recipient(s).",
            len(abgelehnt),
            len(empfaenger),
        )
    else:
        zeile.stand = "gesendet"
        zeile.letzter_fehler = ""
    db.commit()
    # Die Datei bleibt, solange der Eintrag steht: Aus ihr wird der Entwurf.
    wegwerfen = None if abgelehnt else datei
    # Die Reihe der Absagen am Postausgang fängt von vorn an.
    from . import anmeldewache

    anmeldewache.melden(db, konto, "", anmeldewache.SMTP)

    # ⚠️ **Mit Frist (die App) läuft die Ablage im Hintergrund.** Sie wartet auf
    # das Schloss des Postfachs, und das hält beim Nachholen der Abgleich. Die
    # Frist griffe hier, die Mail wäre draußen und fehlte im Gesendet-Ordner.
    if abgleich.SCHLOSS_FRIST.get() is not None:
        threading.Thread(
            target=_spaeter_ablegen,
            args=(konto.id, roh, wegwerfen),
            name="nexmail-gesendet",
            daemon=True,
        ).start()
        return

    try:
        _in_gesendet_ablegen(db, konto, roh)
    except Exception as fehler:  # noqa: BLE001
        # ⚠️ Kein Fehler nach außen: Die Mail ist versandt. Wer hier abbricht,
        # bringt den Benutzer dazu, sie ein zweites Mal zu schicken.
        logger.warning("The message was sent but could not be filed in Sent: %s", fehler)

    if wegwerfen is not None:
        wegwerfen.unlink(missing_ok=True)


def _spaeter_ablegen(konto_id: str, roh: bytes, datei: Path | None) -> None:
    """Die Gesendet-Kopie ohne Anfrage dahinter; hier darf es dauern."""
    from ..db import SessionLocal

    try:
        with SessionLocal() as db:
            konto = db.get(Konto, konto_id)
            if konto is not None:
                _in_gesendet_ablegen(db, konto, roh)
    except Exception as fehler:  # noqa: BLE001
        logger.warning("The message was sent but could not be filed in Sent: %s", fehler)
    if datei is not None:
        datei.unlink(missing_ok=True)


def _xoauth2_anmelden(verbindung, benutzer: str, token: str) -> None:
    """``AUTH XOAUTH2`` von Hand — ``smtplib`` kennt das Verfahren nicht.

    ⚠️ **Base64 ohne Zeilenumbrueche.** ``encodebytes`` haengt alle 76 Zeichen
    ein ``
`` an; ein Zugriffstoken ist laenger als das, und der Server sieht
    dann eine abgeschnittene Zeile und meldet „Anmeldung fehlgeschlagen".

    ⚠️ **Erst EHLO, dann AUTH (Issue #37).** ``starttls()`` vergisst die
    Begrüßung (RFC 3207), bei SSL auf Port 465 gab es noch keine, und
    ``docmd`` holt sie anders als ``login()`` nicht nach. Bis 0.40.3 ging das
    AUTH deshalb ohne EHLO hinaus. Ein strenger Server lehnt das mit 503 ab,
    und die galt hier als Erfolg; so erklärt sich das gemeldete Bild (der
    Verbindungstest meldete Erfolg, das Senden scheiterte mit ``530 5.7.57
    Client not authenticated``). Nachgestellt mit einem strengen Nachbau
    (``test_smtp_anmeldung.py``), nicht am Server des Melders.

    ⚠️ **Nur 235 ist eine Anmeldung.** ``smtplib.auth`` nimmt auch 503 als
    „schon angemeldet“; auf einer frischen Verbindung heißt 503 aber immer
    „falsche Reihenfolge“.
    """
    import base64

    from .mailoauth import xoauth2

    verbindung.ehlo_or_helo_if_needed()
    angeboten = verbindung.esmtp_features.get("auth", "").upper().split()
    if "XOAUTH2" not in angeboten:
        # Kein Versuch ins Blaue: Das Token ginge an einen Server, der es gar
        # nicht erwartet, und die Absage sähe aus wie ein falsches Passwort.
        raise Xoauth2NichtAngeboten("The mail server does not offer AUTH XOAUTH2.")

    roh = base64.b64encode(xoauth2(benutzer, token).encode("utf-8")).decode("ascii")
    code, antwort = verbindung.docmd("AUTH", f"XOAUTH2 {roh}")
    if code == 235:
        return
    if code == 334:
        # ⚠️ Mit 334 schickt der Server die Fehlerangabe und wartet auf eine
        # leere Zeile, sonst hängt die Verbindung; erst danach kommt die
        # eigentliche Absage. Nach jeder anderen Antwort wäre die leere Zeile
        # ein Befehl, den er nicht kennt.
        code, antwort = verbindung.docmd("")
    raise smtplib.SMTPAuthenticationError(code, antwort)


def _umschlagabsender(konto: Konto, roh: bytes) -> str:
    """Die Adresse auf dem Umschlag — bei einem Alias dessen Adresse.

    ⚠️ **Der Umschlag muss zum ``From`` passen.** Steht auf dem Umschlag die
    Hauptadresse und im Kopf ein Alias, laufen zwei Dinge schief: Ein
    Rückläufer geht an die falsche Adresse, und DMARC prüft die Ausrichtung
    beider Angaben — auseinander laufen sie im Spamordner.

    ⚠️ **Gelesen wird aus der fertigen Nachricht, nicht aus einer Spalte.** So
    ist es dieselbe Angabe wie im Kopf, auch bei einer Nachricht, die vor
    diesem Umbau in die Warteschlange kam.

    ⚠️ **Und trotzdem noch einmal gegen das Konto gehalten.** Die Datei liegt
    auf der Platte; wer sie ändert, dürfte sonst über unsere Anmeldung unter
    fremdem Namen senden. Passt sie nicht, gilt die Hauptadresse — nicht ein
    Fehler, denn eine eingereihte Mail darf nicht steckenbleiben.
    """
    try:
        # ⚠️ Mit der Leseregel: ``compat32`` gibt bei rohen 8-Bit-Bytes ein
        # ``Header`` mit Ersatzzeichen zurück, und ein Alias mit Umlaut passte
        # bis zum 20.12.2026 nie (Rückfall auf die Hauptadresse).
        kopf = message_from_bytes(roh, policy=LESEREGEL)["From"] or ""
        adresse = parseaddr(str(kopf))[1].strip().lower()
    except Exception:  # noqa: BLE001
        return konto.adresse
    if not adresse:
        return konto.adresse
    if adresse == konto.adresse.strip().lower():
        return konto.adresse
    for alias in aliasdienst.lesen(konto):
        if alias.adresse == adresse:
            return alias.adresse
    logger.warning("Outgoing mail claimed an unknown sender; using the account address instead.")
    return konto.adresse


_ZEILENENDE = re.compile(rb"\r\n|\r(?!\n)|\n")


def mit_crlf(roh: bytes) -> bytes:
    """Jedes Zeilenende als CRLF, wie RFC 5321 und RFC 5322 es verlangen.

    ⚠️ **Issue #20.** ``bauen`` liefert ``as_bytes()`` mit der Vorgabe
    ``linesep`` = LF, und ``smtplib.sendmail`` korrigiert Zeilenenden nur bei
    ``str``, Bytes gehen unverändert hinaus. Strenge Server (Strato) weisen
    das mit ``554 5.6.0 … must be terminated by CRLF`` ab.

    ⚠️ **Hier, nicht in ``bauen``.** Die Warteschlange übersteht einen
    Neustart; Dateien, die vor dem Update eingereiht wurden, tragen noch LF und
    müssen trotzdem hinausgehen. Dieselbe Regel wie ``smtplib._fix_eols``.
    """
    return _ZEILENENDE.sub(b"\r\n", roh)


def smtp_tls_kontext():
    """Der TLS-Kontext für jede SMTP-Verbindung: prüft Zertifikat und Rechnernamen.

    ⚠️ **Auch für SSL auf Port 465.** ``smtplib.SMTP_SSL`` ohne ``context``
    nimmt ``ssl._create_stdlib_context()``, und der prüft gar nichts. Bis
    20.12.2026 ging das Passwort oder Zugriffstoken auf 465 deshalb an jeden,
    der sich dazwischenstellte; auf 587 (STARTTLS) wurde immer geprüft.
    Senden und Verbindungstest holen ihn beide hier, damit sie nicht
    auseinanderlaufen. Eine eigene Zertifizierungsstelle nimmt er über
    ``SSL_CERT_FILE`` an (``load_default_certs``).
    """
    import ssl

    return ssl.create_default_context()


def _smtp_senden(
    konto: Konto, passwort: str, empfaenger: list[str], roh: bytes, token: str = ""
) -> dict:
    """⚠️ **Mit ``token`` wird XOAUTH2 gesprochen.** Microsoft weist Basic Auth
    beim Senden seit Fruehjahr 2026 ab, Google laengst; ein ``login()`` mit
    Zugriffstoken bekaeme dieselbe Absage wie ein falsches Passwort.

    Gibt zurück, welche Empfänger der Server abgelehnt hat, obwohl er die Mail
    für die übrigen nahm (``{adresse: (code, antwort)}``); leer heißt: alle."""
    if konto.smtp_sicherheit == "ssl":
        verbindung = smtplib.SMTP_SSL(
            konto.smtp_server, konto.smtp_port, timeout=30, context=smtp_tls_kontext()
        )
    else:
        verbindung = smtplib.SMTP(konto.smtp_server, konto.smtp_port, timeout=30)
        verbindung.starttls(context=smtp_tls_kontext())
    try:
        if token:
            _xoauth2_anmelden(verbindung, konto.smtp_benutzer, token)
        else:
            verbindung.login(konto.smtp_benutzer, passwort)
        # ⚠️ Die Empfängerliste kommt hier her, nicht aus den Kopfzeilen -
        # sonst bekäme eine Blindkopie nie etwas.
        return verbindung.sendmail(_umschlagabsender(konto, roh), empfaenger, mit_crlf(roh)) or {}
    finally:
        try:
            verbindung.quit()
        except Exception:  # noqa: BLE001
            pass


def warteschlange_abarbeiten(db: Session) -> dict[str, int]:
    """Alles Wartende noch einmal versuchen. Beim Start und nach Bedarf.

    ⚠️ Auch „unterwegs" wird wieder aufgenommen: Dieser Stand bedeutet, dass
    der Prozess mitten im Versand abgebrochen ist. Die Mail könnte draußen
    sein - deshalb zählt der Versuch mit, und nach MAX_VERSUCHE bleibt sie
    liegen, statt endlos wiederholt zu werden.
    """
    # ⚠️ „abgebrochen" ist ein Zwischenstand von ``abbrechen`` und lebt nur
    # Sekunden. Steht er beim Start noch da, ist der Prozess mitten im Abbruch
    # gestorben — ob der Entwurf schon abgelegt wurde, weiss niemand. Deshalb
    # zurueck auf „gescheitert": Der Eintrag bleibt sichtbar liegen und wartet
    # auf eine Hand, statt entweder stumm zu verschwinden oder doch noch
    # hinauszugehen.
    haengen = db.execute(
        update(Ausgang)
        .where(Ausgang.stand == "abgebrochen")
        .values(stand="gescheitert", letzter_fehler="Der Abbruch wurde unterbrochen.")
    )
    db.commit()
    if haengen.rowcount:
        logger.warning("Recovered %s entry(ies) from an interrupted cancellation.", haengen.rowcount)

    offen = (
        db.execute(
            select(Ausgang).where(
                Ausgang.stand.in_(["wartet", "unterwegs"]),
                # ⚠️ Geplantes bleibt liegen, bis es dran ist - sonst hebelte
                # jeder Neustart „morgen 08:00" aus.
                faellig_bedingung(),
            )
        )
        .scalars()
        .all()
    )
    ergebnis = {"versucht": 0, "gesendet": 0, "liegen": 0}
    for zeile in offen:
        ergebnis["versucht"] += 1
        try:
            versenden(db, zeile, nachfrist=False)
            ergebnis["gesendet"] += 1
        except SendeFehler:
            # Der erwartete Fall: Der Mailserver nimmt sie gerade nicht.
            ergebnis["liegen"] += 1
        except Exception:  # noqa: BLE001
            # ⚠️ **Alles andere darf die Schleife nicht abbrechen.** Bis
            # zum 03.09.2026 stand hier nur ``except SendeFehler``. Ein
            # anderer Fehler bei der k-ten Mail liess die uebrigen liegen —
            # und beim Start noch mehr: ``warteschlange_abarbeiten`` laeuft im
            # Lebenslauf ohne eigenes ``try``, eine Ausnahme dort haette also
            # nexmail gar nicht erst hochkommen lassen. Genau dieselbe Falle
            # wie beim Abgleich am 03.09.2026, nur einen Dienst weiter.
            #
            # Zurueckgerollt wird zuerst: Sonst laeuft die naechste Zeile in
            # dieselbe gesperrte Sitzung.
            db.rollback()
            ergebnis["liegen"] += 1
            logger.exception("Sending queue entry %s hit an unexpected error.", zeile.id)
    return ergebnis


def faellige_geplante(db: Session) -> int:
    """Geplante Eintraege hinausschicken, deren Zeit gekommen ist.

    Laeuft im Takt des Versandplans (``takt.versandplan_starten``). Bewusst
    **nur** Eintraege mit ``senden_ab``: Ein gewoehnlicher Versand, der
    liegen blieb, wird wie bisher beim Start und auf Klick wiederholt - ihn
    hier alle paar Sekunden erneut zu versuchen wuerde seine fuenf Versuche
    in Minuten verbrennen.
    """
    faellige = (
        db.execute(
            select(Ausgang).where(
                Ausgang.stand == "wartet",
                Ausgang.senden_ab.is_not(None),
                Ausgang.senden_ab <= utcnow(),
            )
        )
        .scalars()
        .all()
    )
    raus = 0
    for zeile in faellige:
        try:
            versenden(db, zeile, nachfrist=False)
            raus += 1
        except SendeFehler:
            # Steht schon in der Zeile - und der Eintrag bleibt sichtbar
            # liegen, samt dem Satz des Servers.
            pass
    if raus:
        logger.info("Sent %s scheduled message(s).", raus)
    return raus


def _mit_blindkopie(roh: bytes, empfaenger: list[str]) -> bytes:
    """Blindkopien in den kuenftigen Entwurf zurueckschreiben.

    ⚠️ **Die fertige Mail traegt absichtlich keine ``Bcc``-Kopfzeile** — sonst
    waere „blind" nie blind gewesen. Beim Abbrechen kehrt sich das um: Ein
    Entwurf soll seine Blindkopie kennen, sonst verloere der Abbruch
    stillschweigend Empfaenger. Wer in der Empfaengerliste steht, aber in
    keiner Kopfzeile, war Blindkopie.
    """
    # ⚠️ Mit der Leseregel, sonst galt ein sichtbarer Empfänger mit rohem
    # UTF-8 im Kopf als Blindkopie (``Header`` statt Text, bis 20.12.2026).
    nachricht = message_from_bytes(roh, policy=LESEREGEL)
    sichtbar = {
        _vergleichsform(adresse)
        for _, adresse in getaddresses(
            [str(z) for z in nachricht.get_all("To", []) + nachricht.get_all("Cc", [])]
        )
        if adresse
    }
    # ⚠️ **Verglichen wird die Adresse, nicht der Eintrag** (20.12.2026): „Kim <kim@example.com>“ in der Liste ist
    # dieselbe Person wie ``kim@example.com`` im Kopf, und ``jörg@…`` steht im Kopf als ``=?utf-8?q?j=C3=B6rg?=@…``.
    blind = [a for a in empfaenger if _vergleichsform(parseaddr(a)[1] or a) not in sichtbar]
    if not blind:
        return roh
    # Vor die uebrigen Kopfzeilen gestellt statt neu zusammengebaut: Ein
    # erneutes Serialisieren koennte an Kodierungen nur verlieren.
    # ⚠️ **UTF-8, nicht ASCII mit „ignore“**: Das warf jedes Zeichen außerhalb von ASCII weg, aus ``jörg@…`` wurde eine
    # fremde Adresse ``jrg@…``. Rohes UTF-8 im Kopf liest nexmail (``LESEREGEL``) wie jeder Leser nach RFC 6532.
    return b"Bcc: " + ", ".join(blind).encode("utf-8") + b"\r\n" + roh


def _vergleichsform(adresse: str) -> str:
    """Eine Adresse zum Vergleichen: klein, ein kodiertes Wort vor dem ``@`` (so schreibt Python ``jörg@…``) gelesen."""
    lokal, at, domain = adresse.strip().rpartition("@")
    if "=?" in lokal:
        try:
            lokal = str(make_header(decode_header(lokal)))
        except (ValueError, LookupError, UnicodeDecodeError):
            pass
    return f"{lokal}{at}{domain}".lower() if at else adresse.strip().lower()


def abbrechen(db: Session, zeile: Ausgang) -> Fassung:
    """Einen wartenden Eintrag zuruecknehmen — der Inhalt wird Entwurf.

    Gibt die UID des abgelegten Entwurfs samt UIDVALIDITY zurueck (beides 0,
    wenn nichts mehr aufzubewahren war). ⚠️ Ohne sie hinge der wieder geoeffnete Inhalt an
    keiner Entwurfs-UID — jedes „Rueckgaengig" hinterliesse dauerhaft eine
    Sicherheits-Fassung im Entwurfsordner, die niemand mehr wegraeumt.

    ⚠️ **Zuerst wird die Zeile beansprucht** — dasselbe bedingte UPDATE wie in
    ``versenden``, nur in die andere Richtung. Der Versandfaden laeuft mit
    eigener Session: Wer nur den in der Request-Session gelesenen Stand
    prueft, kann „wartet" sehen, waehrend der Faden die Zeile schon auf
    „unterwegs" hebt — dann gingen Versand und Abbruch **beide** durch, die
    Mail waere draussen und der Aufrufer bekaeme trotzdem ein „zurueckgeholt".
    Greift das UPDATE nicht, fliegt ``AbbruchKollision``.

    ⚠️ **Erst der Entwurf, dann das Entfernen.** Umgekehrt kostet ein Absturz
    dazwischen die Nachricht. So ist der schlimmste Fall ein Entwurf, dessen
    Ausgangseintrag noch dasteht — aergerlich, aber nichts ist weg.

    Scheitert das Ablegen (etwa: kein Entwurfsordner), bekommt der Eintrag
    seinen alten Stand zurueck und der Fehler geht nach oben.
    """
    from . import entwuerfe as entwurfsdienst

    vorher = zeile.stand
    beansprucht = db.execute(
        update(Ausgang)
        .where(Ausgang.id == zeile.id, Ausgang.stand.in_(["wartet", "gescheitert"]))
        .values(stand="abgebrochen")
    )
    db.commit()
    if not beansprucht.rowcount:
        db.expire_all()
        raise AbbruchKollision(
            "Die Nachricht ist schon unterwegs und lässt sich nicht mehr zurückholen."
        )

    konto = db.get(Konto, zeile.konto_id)
    datei = _datei(zeile.id)
    entwurf_uid = entwurfsdienst.Fassung(0, 0)
    if konto is not None and datei.is_file():
        roh = datei.read_bytes()
        if zeile.gesendet is not None:
            # Schon bei den übrigen: Der Entwurf geht nur an die Abgelehnten.
            roh = _nur_an_die_abgelehnten(roh, json.loads(zeile.an_json or "[]"))
        roh = _mit_blindkopie(roh, json.loads(zeile.an_json or "[]"))
        try:
            entwurf_uid = entwurfsdienst.roh_ablegen(db, konto, roh)
        except Exception:
            # Der Eintrag bleibt liegen, mit seinem alten Stand — ihn im
            # Beanspruchungs-Stand zu lassen hiesse, dass ihn weder der
            # Versandplan noch ein zweiter Abbruchversuch je wieder anfasst.
            db.execute(
                update(Ausgang).where(Ausgang.id == zeile.id).values(stand=vorher)
            )
            db.commit()
            raise
    else:
        # Ohne Datei oder Postfach gibt es nichts mehr aufzubewahren - dann
        # ist Entfernen alles, was der Abbruch noch tun kann.
        logger.warning("A queued message was cancelled without content to preserve.")

    db.delete(zeile)
    db.commit()
    datei.unlink(missing_ok=True)
    logger.info("A queued message was cancelled; its content was stored as a draft.")
    return entwurf_uid


def aufraeumen(db: Session) -> int:
    """Verwaiste Dateien im Ausgang wegwerfen.

    Eine ``.eml`` ohne Zeile in der Datenbank gehört zu nichts mehr - etwa
    nach einer Wiederherstellung aus einer älteren Sicherung.
    """
    bekannt = {
        f"{kennung}.eml"
        for kennung in db.execute(select(Ausgang.id)).scalars().all()
    }
    weg = 0
    for datei in ausgangsordner().glob("*.eml"):
        if datei.name not in bekannt:
            datei.unlink(missing_ok=True)
            weg += 1
    if weg:
        logger.info("Removed %s orphaned message file(s) from the outbox.", weg)
    return weg
