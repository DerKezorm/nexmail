"""Serverdaten finden, statt sie zu pflegen.

⚠️ **Eine handgeschriebene Anbietertabelle ist die falsche Antwort.** Sie
altert, deckt nie alle ab, und der Betreiber merkt es erst, wenn sein Postfach
nicht geht. Deshalb fragt nexmail zuerst dieselben Quellen ab wie Thunderbird:

1. ``https://autoconfig.<domaene>/mail/config-v1.1.xml`` — der Anbieter selbst
2. ``https://<domaene>/.well-known/autoconfig/...`` — dasselbe an der
   genormten Stelle
3. ``https://autoconfig.thunderbird.net/v1.1/<domaene>`` — die gepflegte
   Sammlung von Mozilla
4. der MX der Domaene: Mozillas Sammlung mit der Grunddomaene des Mailservers
   (eigene Domaene bei einem grossen Anbieter, ``_ueber_mx``)

Erst wenn alles vier nichts liefert, greift die kleine eingebaute Tabelle. Und
wenn auch die nichts weiss, traegt man die Daten von Hand ein — **das ist der
Hauptweg, nicht der Notausgang.** Jedes IMAP-Postfach muss ohne Vorwissen von
nexmail funktionieren.

⚠️ **Warum ``%EMAILLOCALPART%`` wichtig ist.** Autoconfig sagt nicht nur, wo
der Server steht, sondern auch, **was als Benutzername hineingehoert** - und
bei iCloud ist das beim Posteingang nur der Namensteil und beim Postausgang
die vollstaendige Adresse. Wer diese Felder ignoriert und ueberall die Adresse
eintraegt, kann bei iCloud lesen aber nicht senden, und die Fehlermeldung ist
in beiden Faellen dieselbe wie bei einem Tippfehler.
"""

from __future__ import annotations

import ipaddress
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from xml.etree import ElementTree

import httpx

from . import netzfreigabe
from .bildvermittler import Abgelehnt, adresse_pruefen

logger = logging.getLogger("nexmail.anbieter")

#: Kurz. Wer ein Postfach anlegt, wartet davor - und ein Anbieter, der nach
#: fuenf Sekunden nicht geantwortet hat, antwortet auch nach dreissig nicht.
ZEITGRENZE = 5.0

#: Wie vielen Weiterleitungen ``_holen`` folgt (jede geprueft wie die Adresse selbst).
MAX_SPRUENGE = 3

#: Wie gross ein Autoconfig-Dokument sein darf. Echte sind wenige Kilobyte; gelesen wird blockweise und beim
#: Ueberschreiten abgebrochen, damit ein fremder Server nexmail nicht mit einer endlosen Antwort fuellt (20.12.2026).
MAX_BYTES = 256 * 1024

#: Nur fuer Tests: ein eigener Transport statt eines echten Netzes.
TRANSPORT: httpx.BaseTransport | None = None


@dataclass
class Serverdaten:
    server: str
    port: int
    #: "ssl" oder "starttls"
    sicherheit: str
    #: "volle_adresse" oder "nur_name"
    benutzerform: str


@dataclass
class Vorschlag:
    imap: Serverdaten
    smtp: Serverdaten
    #: Woher die Angaben kommen - steht so in der Oberflaeche.
    quelle: str
    anbietername: str = ""
    #: Braucht dieser Anbieter zwingend ein app-spezifisches Passwort?
    app_passwort_noetig: bool = False
    app_passwort_wo: str = ""


@dataclass
class _Suche:
    """Was eine laufende Suche ueber das eigene Netz weiss (``autoconfig`` legt sie an, ``_holen`` liest sie)."""

    #: Sucht der Betreiber? Er darf immer ins eigene Netz (LAN, VPN), andere nur mit dem Schalter (``_darf``).
    eigenes_netz: bool = False
    #: Zeigte eine der Adressen der Domaene selbst ins eigene Netz? Dann wird Mozilla nicht gefragt.
    innen: bool = False


#: ⚠️ Eine ContextVar statt eines Parameters: Die Tests ersetzen ``_holen`` mit ``lambda url: …``.
_SUCHE: ContextVar[_Suche | None] = ContextVar("anbieter_suche", default=None)

#: Zeichen, die in einem Domaenennamen nichts verloren haben, in einer Adresse aber Port, Pfad oder Abfrage setzen.
_KEIN_NAME = frozenset("/\\:?#[]@% \t\r\n")


def domaene_von(adresse: str) -> str:
    return adresse.split("@")[-1].strip().lower()


def benutzer_bilden(adresse: str, form: str) -> str:
    return adresse.split("@")[0] if form == "nur_name" else adresse


# --- Autoconfig ---------------------------------------------------------- #


def _socket_typ(text: str | None) -> str:
    """``SSL`` oder ``STARTTLS`` aus dem Dokument in unsere zwei Woerter."""
    wert = (text or "").strip().upper()
    if wert == "SSL":
        return "ssl"
    if wert == "STARTTLS":
        return "starttls"
    # "plain" gibt es auch. nexmail bietet es nicht an: Ein Postfach ohne
    # Verschluesselung schickt das Passwort im Klartext ueber das Netz.
    return ""


def _benutzerform(text: str | None) -> str:
    wert = (text or "").strip().upper()
    if wert == "%EMAILLOCALPART%":
        return "nur_name"
    return "volle_adresse"


def _aus_xml(roh: bytes) -> Vorschlag | None:
    """Ein Autoconfig-Dokument auswerten.

    Genommen wird der **erste** Eintrag, der verschluesselt ist. Anbieter
    listen oft mehrere; die Reihenfolge ist ihre Empfehlung.
    """
    try:
        baum = ElementTree.fromstring(roh)
    except ElementTree.ParseError:
        return None

    anbieter = baum.find(".//emailProvider")
    if anbieter is None:
        return None

    imap = None
    for knoten in anbieter.findall("incomingServer"):
        if knoten.get("type") != "imap":
            continue
        sicherheit = _socket_typ(knoten.findtext("socketType"))
        if not sicherheit:
            continue
        imap = Serverdaten(
            server=(knoten.findtext("hostname") or "").strip(),
            port=int(knoten.findtext("port") or 993),
            sicherheit=sicherheit,
            benutzerform=_benutzerform(knoten.findtext("username")),
        )
        break

    smtp = None
    for knoten in anbieter.findall("outgoingServer"):
        if knoten.get("type") != "smtp":
            continue
        sicherheit = _socket_typ(knoten.findtext("socketType"))
        if not sicherheit:
            continue
        smtp = Serverdaten(
            server=(knoten.findtext("hostname") or "").strip(),
            port=int(knoten.findtext("port") or 587),
            sicherheit=sicherheit,
            benutzerform=_benutzerform(knoten.findtext("username")),
        )
        break

    if imap is None or smtp is None or not imap.server or not smtp.server:
        return None

    return Vorschlag(
        imap=imap,
        smtp=smtp,
        quelle="autoconfig",
        anbietername=(anbieter.findtext("displayName") or anbieter.get("id") or "").strip(),
    )


def _holen(adresse_url: str) -> bytes | None:
    """Ein Dokument holen. Eigene Funktion, damit die Tests sie ersetzen koennen.

    ⚠️ Tests duerfen nicht ins Netz. Sie tauschen diese Funktion aus - und
    genau deshalb macht sie **nur** das Holen und keine Auswertung. Die
    Adresspruefung steht deshalb auch hier und nicht davor.

    ⚠️ **Vor jedem Abruf und jedem Sprung dieselbe Wache wie bei Kalendern**
    (Befundsuche 28.11.2026). Die Adressen entstehen aus der Domaene einer
    eingetippten Mailadresse; eine Adresse bei ``evil.example`` leitete sonst per 302 auf
    ``127.0.0.1`` oder ``169.254.169.254`` um, und nexmails Server fragte dort
    nach. Weiterleitungen werden deshalb von Hand verfolgt, jede geprueft.
    """
    suche = _SUCHE.get() or _Suche()
    ziel = adresse_url
    with _klient() as klient:
        for sprung in range(MAX_SPRUENGE + 1):
            if not _darf(ziel, suche, merken=sprung == 0):
                return None
            try:
                with klient.stream("GET", ziel) as antwort:
                    weiter = antwort.headers.get("location")
                    if antwort.is_redirect and weiter:
                        ziel = str(httpx.URL(ziel).join(weiter))
                        continue
                    if antwort.status_code != 200:
                        return None
                    return _lesen(antwort)
            except httpx.HTTPError:
                return None
    return None


def _lesen(antwort: httpx.Response) -> bytes | None:
    """Den Rumpf blockweise lesen und beim Ueberschreiten von ``MAX_BYTES`` aufhoeren (nichts zurueck)."""
    teile: list[bytes] = []
    gelesen = 0
    for stueck in antwort.iter_bytes():
        gelesen += len(stueck)
        if gelesen > MAX_BYTES:
            return None
        teile.append(stueck)
    return b"".join(teile)


def _klient() -> httpx.Client:
    """Der Klient der Suche.

    ⚠️ **Ohne Proxy aus der Umgebung** (``trust_env=False``, 20.12.2026, wie die Update-Pruefung). Mit
    ``HTTPS_PROXY`` im Container ging jede Suche samt Mailadresse im Abfrageteil ueber diesen Proxy, und die
    Adresspruefung in ``_darf`` sah nur das Ziel, nicht den Weg.
    """
    return httpx.Client(
        timeout=ZEITGRENZE,
        follow_redirects=False,
        transport=TRANSPORT,
        trust_env=False,
        headers={"user-agent": "nexmail-autoconfig"},
    )


def _darf(url: str, suche: _Suche, merken: bool) -> bool:
    """Der Riegel des Bildvermittlers: nur ``http(s)`` und nichts im eigenen Netz, ausser fuer den Betreiber oder mit
    dem Schalter ``netzfreigabe`` (dann LAN und VPN, nie der eigene Rechner oder ``169.254.…``).

    ⚠️ **Betreiber oder Schalter** (20.12.2026). Bis dahin entschied allein der Schalter, und dem Betreiber blieb die
    Suche im eigenen Netz ohne ihn zu. Der Betreiber verwaltet das Netz selbst (wie in ``postfachnetz.py``); mit dem
    Schalter erreicht jeder Benutzer das eigene Netz ohnehin ueber Kalender und Adressbuecher, und die Familie mit
    eigenem Mailserver braucht die Suche dort. Ohne beides loest ein gewoehnlicher Benutzer keinen Abruf ins eigene
    Netz aus und bekommt dieselbe Antwort wie bei einer Domaene ohne Angaben. Gefragt wird der Schalter erst hier,
    wenn eine Adresse wirklich innen liegt. ``merken``: nur die erste Adresse eines Abrufs sagt etwas ueber die
    Domaene, eine Weiterleitung waehlt der fremde Server.
    """
    try:
        adresse_pruefen(url)
        return True
    except Abgelehnt as f:
        if str(f) != "bild_adresse_im_eigenen_netz":
            return False
    if merken:
        suche.innen = True
    if not suche.eigenes_netz and not netzfreigabe.erlaubt_jetzt():
        return False
    try:
        adresse_pruefen(url, eigenes_netz=True)
        return True
    except Abgelehnt:
        return False


def _ist_ip(domaene: str) -> bool:
    try:
        ipaddress.ip_address(domaene)
    except ValueError:
        return False
    return True


def autoconfig(adresse: str, eigenes_netz: bool = False) -> Vorschlag | None:
    """Die drei Quellen der Reihe nach abfragen, danach den MX (``_ueber_mx``). ``eigenes_netz``: sucht der Betreiber
    (siehe ``_darf``).

    ⚠️ **Der Name einer Domaene, die innen liegt, geht nicht an Mozilla** (20.12.2026), auch nicht beim Betreiber,
    und eine IP-Adresse an Stelle der Domaene ebenso wenig: Sonst stuende der Name eines inneren Rechners in einem
    fremden Protokoll, und Mozillas Verzeichnis kennt ohnehin nur Anbieter im Internet.
    """
    domaene = domaene_von(adresse)
    if not domaene or "." not in domaene or not _KEIN_NAME.isdisjoint(domaene):
        return None
    suche = _Suche(eigenes_netz=eigenes_netz)
    marke = _SUCHE.set(suche)
    try:
        return _quellen_fragen(adresse, domaene, suche)
    finally:
        _SUCHE.reset(marke)


def _quellen_fragen(adresse: str, domaene: str, suche: _Suche) -> Vorschlag | None:

    quellen = [
        f"https://autoconfig.{domaene}/mail/config-v1.1.xml?emailaddress={adresse}",
        f"https://{domaene}/.well-known/autoconfig/mail/config-v1.1.xml?emailaddress={adresse}",
        f"https://autoconfig.thunderbird.net/v1.1/{domaene}",
    ]

    for url in quellen:
        if "thunderbird.net" in url and (suche.innen or _ist_ip(domaene)):
            continue
        roh = _holen(url)
        if roh is None:
            continue
        vorschlag = _aus_xml(roh)
        if vorschlag is not None:
            # ⚠️ **Ohne den Abfrageteil.** Zwei der drei Adressen tragen die
            # Mailadresse als Parameter (``?emailaddress=…``), und das Protokoll
            # wird weitergereicht. Welche der drei Quellen geantwortet hat,
            # steht weiterhin da — mehr braucht die Fehlersuche nicht.
            logger.info(
                "Autoconfig found settings for %s at %s.", domaene, url.split("?")[0]
            )
            return vorschlag
    return _ueber_mx(domaene, suche)


# --- Der MX als vierte Quelle -------------------------------------------- #

#: Endungen, unter denen die Grunddomaene drei Teile hat (``anbieter.co.uk``). Bewusst klein und ohne die
#: Public-Suffix-Liste (keine neue Abhaengigkeit): Eine fehlende Endung kostet nur einen leeren Abruf bei Mozilla.
_ZWEISTUFIG = frozenset(
    {
        "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk", "plc.uk",
        "com.au", "net.au", "org.au", "co.nz", "net.nz", "org.nz",
        "co.jp", "ne.jp", "or.jp", "co.za", "co.in", "co.il", "co.kr",
        "com.br", "com.ar", "com.mx", "com.tr", "com.cn", "com.tw", "com.hk", "com.sg",
    }
)  # fmt: skip


def grunddomaene(rechner: str) -> str:
    """``mx1.mail.anbieter.example`` -> ``anbieter.example``; bei bekannten zweistufigen Endungen drei Teile."""
    teile = rechner.strip(".").lower().split(".")
    if len(teile) < 2:
        return ""
    n = 3 if ".".join(teile[-2:]) in _ZWEISTUFIG else 2
    return ".".join(teile[-n:]) if len(teile) >= n else ""


def _mx_rechner(domaene: str) -> str:
    """Der MX mit der kleinsten Praeferenz, oder ``""``. Fragt den Namensdienst des Systems (wie BIMI).

    ⚠️ **Frist ``ZEITGRENZE``** fuer die ganze Abfrage samt Wiederholungen (``lifetime``); jeder DNS-Fehler, auch
    Zeitablauf, ``NoAnswer`` und ``NXDOMAIN``, heisst still: kein MX.
    """
    import dns.exception
    import dns.resolver

    try:
        antwort = dns.resolver.resolve(domaene, "MX", lifetime=ZEITGRENZE)
    except (dns.exception.DNSException, OSError):
        return ""
    eintraege = sorted((r.preference, str(r.exchange).rstrip(".").lower()) for r in antwort)
    return eintraege[0][1] if eintraege else ""


def _ueber_mx(domaene: str, suche: _Suche) -> Vorschlag | None:
    """Die vierte Quelle wie in Thunderbird: Mozillas Sammlung mit der Grunddomaene des MX-Rechners.

    ⚠️ **Nur Mozilla, nur die Grunddomaene, nie die Adresse** (20.12.2026): kein ``autoconfig.<mx-domaene>`` mit
    ``?emailaddress=``, sonst ginge die Mailadresse an einen weiteren fremden Rechner. Eine Domaene, die innen liegt,
    oder eine IP wird gar nicht erst im DNS nachgeschlagen; ein MX-Rechner, der eine IP ist oder ins eigene Netz
    aufloest, loest keinen Abruf aus (auch beim Betreiber nicht: Sein Name gehoert nicht in Mozillas Protokoll).
    """
    if suche.innen or _ist_ip(domaene):
        return None
    rechner = _mx_rechner(domaene)
    if not rechner or "." not in rechner or not _KEIN_NAME.isdisjoint(rechner) or _ist_ip(rechner):
        return None
    try:
        adresse_pruefen(f"https://{rechner}/")
    except Abgelehnt:
        return None
    grund = grunddomaene(rechner)
    if not grund or grund == domaene:
        return None
    url = f"https://autoconfig.thunderbird.net/v1.1/{grund}"
    roh = _holen(url)
    vorschlag = _aus_xml(roh) if roh is not None else None
    if vorschlag is not None:
        logger.info("Autoconfig found settings for %s at %s (via its MX).", domaene, url)
    return vorschlag


# --- Die kleine Rueckfallebene ------------------------------------------- #

#: ⚠️ **Das ist die Rueckfallebene, nicht die Wahrheit.** Nur iCloud ist
#: belegt: Apples eigene Anleitung, support.apple.com/102525, nachgesehen am
#: 31.08.2026. Die uebrigen stehen aus dem Gedaechtnis und sind als solche
#: gekennzeichnet - sie werden nur benutzt, wenn Autoconfig nichts liefert,
#: und die Oberflaeche sagt dann, woher die Werte kommen.
TABELLE: dict[str, dict] = {
    "icloud.com": {
        "name": "iCloud",
        "auch": ["me.com", "mac.com"],
        # Die beiden Benutzerformen sind der Grund, warum dieser Eintrag
        # ueberhaupt noch dasteht.
        "imap": ("imap.mail.me.com", 993, "ssl", "nur_name"),
        "smtp": ("smtp.mail.me.com", 587, "starttls", "volle_adresse"),
        "app_passwort": "account.apple.com",
        "quelle": "support.apple.com/102525, nachgesehen 31.08.2026",
    },
    "gmail.com": {
        "name": "Gmail",
        "auch": ["googlemail.com"],
        "imap": ("imap.gmail.com", 993, "ssl", "volle_adresse"),
        "smtp": ("smtp.gmail.com", 587, "starttls", "volle_adresse"),
        "app_passwort": "myaccount.google.com",
        "quelle": "ungeprueft",
    },
    "gmx.de": {
        "name": "GMX",
        "auch": ["gmx.net", "gmx.at", "gmx.ch"],
        "imap": ("imap.gmx.net", 993, "ssl", "volle_adresse"),
        "smtp": ("mail.gmx.net", 587, "starttls", "volle_adresse"),
        "quelle": "ungeprueft",
    },
    "web.de": {
        "name": "WEB.DE",
        "auch": [],
        "imap": ("imap.web.de", 993, "ssl", "volle_adresse"),
        "smtp": ("smtp.web.de", 587, "starttls", "volle_adresse"),
        "quelle": "ungeprueft",
    },
    "mailbox.org": {
        "name": "mailbox.org",
        "auch": [],
        "imap": ("imap.mailbox.org", 993, "ssl", "volle_adresse"),
        "smtp": ("smtp.mailbox.org", 587, "starttls", "volle_adresse"),
        "quelle": "ungeprueft",
    },
}


def aus_tabelle(adresse: str) -> Vorschlag | None:
    domaene = domaene_von(adresse)
    for haupt, eintrag in TABELLE.items():
        if domaene == haupt or domaene in eintrag["auch"]:
            i = eintrag["imap"]
            s = eintrag["smtp"]
            return Vorschlag(
                imap=Serverdaten(i[0], i[1], i[2], i[3]),
                smtp=Serverdaten(s[0], s[1], s[2], s[3]),
                quelle=f"eingebaut ({eintrag['quelle']})",
                anbietername=eintrag["name"],
                app_passwort_noetig=bool(eintrag.get("app_passwort")),
                app_passwort_wo=eintrag.get("app_passwort", ""),
            )
    return None


def vorschlagen(adresse: str, eigenes_netz: bool = False) -> Vorschlag | None:
    """Autoconfig zuerst, Tabelle danach. Nichts davon ist Pflicht. ``eigenes_netz``: sucht der Betreiber."""
    gefunden = autoconfig(adresse, eigenes_netz)
    if gefunden is not None:
        # Die Tabelle weiss zusaetzlich, ob ein app-spezifisches Passwort
        # noetig ist - das steht in keinem Autoconfig-Dokument, kostet den
        # Betreiber aber sonst einen Abend.
        ergaenzung = aus_tabelle(adresse)
        if ergaenzung is not None and ergaenzung.app_passwort_noetig:
            gefunden.app_passwort_noetig = True
            gefunden.app_passwort_wo = ergaenzung.app_passwort_wo
            if not gefunden.anbietername:
                gefunden.anbietername = ergaenzung.anbietername
        return gefunden
    return aus_tabelle(adresse)
