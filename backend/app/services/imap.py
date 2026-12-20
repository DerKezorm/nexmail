"""Die Verbindung zum Postfach — und vor allem: was schiefgehen kann.

⚠️ **Der Verbindungstest ist die wichtigste Funktion in dieser Datei**, und
zwar nicht wegen des Erfolgsfalls. Ein Postfach, das nicht geht, kann aus fünf
Gründen nicht gehen, und die Antwort „Fehler" hilft bei keinem davon:

| Was ist los | Was der Betreiber tun muss |
|---|---|
| Server nicht erreichbar | Adresse prüfen, Netz prüfen |
| Keine Antwort auf dem Port | anderen Port oder andere Verschlüsselung |
| Verschlüsselung passt nicht | SSL statt STARTTLS oder umgekehrt |
| Anmeldung abgewiesen | Benutzername, Passwort — **oder ein app-spezifisches Passwort** |
| Server antwortet fremd | Ist das überhaupt ein IMAP-Server |

Der vierte Fall ist der teuerste: iCloud und Gmail weisen ein normales
Kontopasswort mit **derselben** Meldung ab wie einen Tippfehler. Wer das nicht
sagt, lässt den Betreiber zehn Minuten sein Passwort anzweifeln.
"""

from __future__ import annotations

import imaplib
import logging
import re
import smtplib
import socket
import ssl
from contextvars import ContextVar
from dataclasses import dataclass, field

from imapclient import IMAPClient as _RoherKlient
from imapclient import tls as _imapclient_tls
from imapclient.exceptions import IMAPClientError, LoginError

from .. import anfragesprache

logger = logging.getLogger("nexmail.imap")

#: Kurz genug, dass niemand vor einem hängenden Formular sitzt.
#:
#: ⚠️ **Das ist eine Frist je Lesevorgang, nicht für die ganze Verbindung.**
#: Ein Server, der alle paar Sekunden ein Byte schickt, hält einen Abgleich
#: damit beliebig lange fest. Für den Takt wacht deshalb ``takt`` zusätzlich
#: über die ganze Dauer (Issue #30) und kappt die Leitung über
#: ``VERBINDUNGEN_MERKEN``.
ZEITGRENZE = 15

#: Wer die IMAP-Verbindungen seines Fadens kennen will, legt hier eine Liste
#: hinein; ``verbinden`` trägt jede neue Verbindung ein, gleich nach dem
#: Aufbau und noch vor der Anmeldung. Der Takt nutzt das, um eine hängende
#: Verbindung von außen zu kappen (Issue #30).
VERBINDUNGEN_MERKEN: ContextVar[list | None] = ContextVar("verbindungen_merken", default=None)


class _TLSMitFrist(_imapclient_tls.IMAP4_TLS):
    """``IMAP4_TLS``, das seine Frist auch beim Aufbau einhält.

    ⚠️ **IMAPClient 3.1.0 vergisst die Frist bei SSL bis nach dem Gruß.**
    ``IMAP4_TLS.__init__`` merkt sie sich, ruft aber ``IMAP4.__init__(host,
    port)`` ohne ``timeout``; ``_create_socket`` bekommt ``None`` und baut
    einen Socket ohne Frist. TLS-Handschlag und Gruß des Servers warten dann
    ewig (die Variante ohne SSL, ``IMAP4WithTimeout``, fällt richtig auf
    ``self._timeout`` zurück). Live am 08.12.2026: All-Inkl nahm die
    Verbindung an und schwieg, der Takt hing sechs Tage in ``recv``, und die
    30-Minuten-Wache konnte nichts kappen, weil ``verbinden`` die Verbindung
    erst nach dem Konstruktor in ``VERBINDUNGEN_MERKEN`` einträgt. Kein
    Postfach wurde mehr im Hintergrund abgeglichen, und das Postfach-Schloss
    des hängenden Fadens sperrte auch das Nachziehen beim Öffnen.
    """

    def _create_socket(self, timeout=None):
        return super()._create_socket(timeout if timeout is not None else self._timeout)


class IMAPClient(_RoherKlient):
    """IMAPClient mit Frist auch beim SSL-Aufbau (siehe ``_TLSMitFrist``).

    Heißt wie das Original, damit Tests ``imap.IMAPClient`` weiter ersetzen können.
    """

    def _create_IMAP4(self):
        if self.ssl and not self.stream:
            return _TLSMitFrist(
                self.host, self.port, self.ssl_context, getattr(self._timeout, "connect", None)
            )
        return super()._create_IMAP4()


def leitung_kappen(klient) -> bool:
    """Die Leitung einer Verbindung aus einem anderen Faden hart schließen.

    ⚠️ **``shutdown`` am rohen Socket, nicht ``close`` und nicht das
    ``shutdown`` von ``SSLSocket``.** ``close`` weckt einen Faden, der in
    ``recv`` wartet, unter Linux nicht auf; ``SSLSocket.shutdown`` räumt das
    TLS-Objekt weg, während der andere Faden noch damit liest. Das rohe
    ``shutdown(SHUT_RDWR)`` lässt dessen ``recv`` sofort mit dem Dateiende
    zurückkehren; ``imaplib`` meldet das als Abbruch, und der Abgleich geht
    seinen gewöhnlichen Fehlerweg.
    """
    try:
        sock = klient.socket()
    except Exception:  # noqa: BLE001 - noch nicht oder nicht mehr verbunden
        return False
    if not isinstance(sock, socket.socket):
        return False
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        return False
    return True

#: ⚠️ **Eine IMAP-Zeile darf viel länger sein als 1 MB.** ``imaplib`` bricht ab
#: Werk bei 1.000.000 Byte ab, und ``SEARCH ALL`` kommt als EINE Zeile: Bei
#: siebenstelligen UIDs ist das bei rund 125.000 Mails erreicht. Ein Gmail-
#: Postfach mit einigen Jahren Post scheiterte so an INBOX, Papierkorb und
#: All Mail (Issue #7, 12.10.2026). Die Grenze gilt für jede Verbindung, auch
#: Export und Ordner leeren; hier gesetzt, weil jede Verbindung hier durchgeht.
#: 100 MB reichen für über zehn Millionen UIDs und halten trotzdem einen
#: Server auf, der endlos ohne Zeilenende sendet.
ZEILE_HOECHSTENS = 100_000_000
imaplib._MAXLINE = max(imaplib._MAXLINE, ZEILE_HOECHSTENS)

#: ⚠️ **Eine Verbindung je Postfach.** Apple begrenzt die Zahl gleichzeitiger
#: IMAP-Verbindungen und wirft darüber hinaus einfach heraus. Der Wert steht
#: hier, damit später niemand „nur mal kurz" eine zweite aufmacht.
VERBINDUNGEN_JE_KONTO = 1


class Fehlerart:
    NICHT_ERREICHBAR = "nicht_erreichbar"
    KEINE_ANTWORT = "keine_antwort"
    VERSCHLUESSELUNG = "verschluesselung"
    ANMELDUNG = "anmeldung"
    UNERWARTET = "unerwartet"
    #: Kein Serverproblem - ein Fehler in nexmail oder seinen Abhaengigkeiten.
    INTERN = "intern"


#: Die Sätze der Verbindungsfehler, je Kennung in jeder Sprache des Servers.
#:
#: ⚠️ **Bis 0.37.2 standen sie fest auf Deutsch** (Issue #27): Wer die
#: Oberfläche auf Englisch hatte, las beim Verbindungstest „Benutzername oder
#: Passwort wurde abgewiesen.“ Der Server baut sie selbst, weil die iPhone-App
#: bei 502 einen ganzen Satz erwartet statt einer Kennung; die Sprache kommt aus
#: der Anfrage (``anfragesprache``), ohne Anfrage Englisch. Werte stehen als
#: ``{name}`` darin und kommen aus ``Verbindungsfehler.werte``.
SAETZE: dict[str, dict[str, str]] = {
    "server_unbekannt": {
        "de": "Der Server „{server}“ wurde nicht gefunden. Stimmt die Adresse?",
        "en": "The server “{server}” could not be found. Is the address right?",
    },
    "verschluesselung": {
        "de": "Auf Port {port} antwortet etwas, aber nicht in der erwarteten "
        "Verschlüsselung. Meist ist SSL/TLS und STARTTLS vertauscht.",
        "en": "Something answers on port {port}, but not with the expected "
        "encryption. Usually SSL/TLS and STARTTLS are swapped.",
    },
    "keine_antwort": {
        "de": "„{server}“ antwortet auf Port {port} nicht. Blockiert eine "
        "Firewall, oder ist der Port ein anderer?",
        "en": "“{server}” does not answer on port {port}. Is a firewall "
        "blocking it, or is it a different port?",
    },
    "verbindung_abgelehnt": {
        "de": "„{server}“ nimmt auf Port {port} keine Verbindung an.",
        "en": "“{server}” does not accept connections on port {port}.",
    },
    "intern": {
        "de": "Fehler in nexmail selbst, nicht beim Server. Die Einzelheiten "
        "stehen im Protokoll des Containers.",
        "en": "An error in nexmail itself, not at the server. The details are "
        "in the container log.",
    },
    "unerwartet": {
        "de": "Unerwartete Antwort des Servers.",
        "en": "Unexpected answer from the server.",
    },
    "anmeldung_abgewiesen": {
        "de": "Benutzername oder Passwort wurde abgewiesen.",
        "en": "The user name or password was rejected.",
    },
    "anmeldung_app_passwort": {
        "de": "Benutzername oder Passwort wurde abgewiesen. Dieser Anbieter "
        "lässt fremde Programme **nur mit einem app-spezifischen Passwort** "
        "herein — ein normales Kontopasswort weist er mit genau dieser Meldung "
        "ab. Erzeuge eines auf {wo} und trage es hier ein.",
        "en": "The user name or password was rejected. This provider only lets "
        "other apps in **with an app-specific password**; it rejects a normal "
        "account password with exactly this message. Create one at {wo} and "
        "enter it here.",
    },
    "ordnerliste_unlesbar": {
        "de": "Die Ordnerliste ließ sich nicht lesen.",
        "en": "The folder list could not be read.",
    },
    "zustimmung_fehlt": {
        "de": "Die Zustimmung zu diesem Konto fehlt.",
        "en": "Consent for this account is missing.",
    },
    "anmeldedienst_stumm": {
        "de": "Der Anmeldedienst des Anbieters antwortet gerade nicht.",
        "en": "The provider's sign-in service is not answering right now.",
    },
    "zustimmung_ungueltig": {
        "de": "Die Zustimmung zu diesem Konto gilt nicht mehr. Unter "
        "Mein Konto › Sicherheit neu verbinden.",
        "en": "Consent for this account is no longer valid. Reconnect it under "
        "My account › Security.",
    },
    "aenderung_abgelehnt": {
        "de": "Der Mailserver hat die Änderung nicht angenommen. Versuch es noch einmal.",
        "en": "The mail server did not accept the change. Please try again.",
    },
    "im_eigenen_netz_nicht_erreichbar": {
        "de": "„{server}“ ist auf Port {port} nicht erreichbar, oder dort antwortet kein Mailserver. Stimmen Adresse, "
        "Port und Verschlüsselung?",
        "en": "“{server}” cannot be reached on port {port}, or no mail server answers there. Are the address, the "
        "port and the encryption right?",
    },
    "passwort_neu_eingeben": {
        "de": "Für eine andere Serveradresse nimmt nexmail das gespeicherte "
        "Passwort nicht mit. Bitte das Passwort neu eingeben.",
        "en": "nexmail does not send the saved password to a different server "
        "address. Please enter the password again.",
    },
}


def satz(kennung: str, sprache: str | None = None, **werte: object) -> str:
    """Der Satz zu einer Kennung in ``sprache`` (ohne: die der Anfrage).

    Eine Kennung, die ``SAETZE`` nicht kennt, kommt unverändert zurück: So
    bleiben Fehler lesbar, die Tests mit einem fertigen Satz bauen.
    """
    texte = SAETZE.get(kennung)
    if texte is None:
        return kennung
    vorlage = texte.get(sprache or anfragesprache.aktuell()) or texte[anfragesprache.STANDARD]
    return vorlage.format(**werte)


@dataclass
class Verbindungsfehler(Exception):
    art: str
    #: Welcher Satz aus ``SAETZE``: einer, der sagt, was zu tun ist - nicht,
    #: was schiefging. Den Satz selbst gibt ``text`` in der Sprache der Anfrage.
    kennung: str
    #: Die Meldung des Servers, falls es eine gab. Fuer das Protokoll.
    roh: str = ""
    #: ⚠️ **Wahr nur, wenn ein Neuversuch sicher nichts aendert**: eine
    #: abgelaufene oder fehlende Zustimmung. Dann gilt die Marke sofort
    #: (``anmeldewache``). Eine Absage des Mailservers selbst ist das nie: Am
    #: 01.12.2026 wies All-Inkl waehrend einer Stoerung richtige Passwoerter ab.
    endgueltig: bool = False
    #: Was in den Satz gehört (``server``, ``port``, ``wo``).
    werte: dict[str, object] = field(default_factory=dict)

    def satz(self, sprache: str | None = None) -> str:
        return satz(self.kennung, sprache, **self.werte)

    @property
    def text(self) -> str:
        """Der Satz in der Sprache der laufenden Anfrage."""
        return self.satz()

    def __str__(self) -> str:
        return self.text


def _deuten(fehler: Exception, server: str, port: int) -> Verbindungsfehler:
    """Aus einer technischen Ausnahme eine brauchbare Auskunft machen."""
    roh = f"{type(fehler).__name__}: {fehler}"

    if isinstance(fehler, socket.gaierror):
        return Verbindungsfehler(Fehlerart.NICHT_ERREICHBAR, "server_unbekannt", roh, werte={"server": server})
    if isinstance(fehler, ssl.SSLError):
        return Verbindungsfehler(Fehlerart.VERSCHLUESSELUNG, "verschluesselung", roh, werte={"port": port})
    if isinstance(fehler, (socket.timeout, TimeoutError)):
        return Verbindungsfehler(
            Fehlerart.KEINE_ANTWORT, "keine_antwort", roh, werte={"server": server, "port": port}
        )
    if isinstance(fehler, (ConnectionRefusedError, OSError)):
        return Verbindungsfehler(
            Fehlerart.KEINE_ANTWORT, "verbindung_abgelehnt", roh, werte={"server": server, "port": port}
        )
    # ⚠️ **Hier landet auch, was gar nichts mit dem Server zu tun hat** - etwa
    # eine Bibliothek, die zur laufenden Python-Fassung nicht passt. Genau das
    # ist passiert: IMAPClient 3.0.1 warf unter Python 3.14 einen
    # AttributeError, und nexmail meldete "Unerwartete Antwort des Servers".
    # Der Betreiber sucht dann beim Anbieter, waehrend der Fehler im eigenen
    # Haus liegt. Deshalb wird hier unterschieden.
    if not isinstance(fehler, (OSError, IMAPClientError, imaplib.IMAP4.error, smtplib.SMTPException)):
        logger.error("Internal error while connecting to %s:%s - %s", server, port, roh)
        return Verbindungsfehler(Fehlerart.INTERN, "intern", roh)
    return Verbindungsfehler(Fehlerart.UNERWARTET, "unerwartet", roh)


def _anmeldefehler(app_passwort_wo: str) -> Verbindungsfehler:
    """⚠️ Der teuerste Fall, deshalb mit Wegbeschreibung."""
    if app_passwort_wo:
        return Verbindungsfehler(Fehlerart.ANMELDUNG, "anmeldung_app_passwort", werte={"wo": app_passwort_wo})
    return Verbindungsfehler(Fehlerart.ANMELDUNG, "anmeldung_abgewiesen")


def verbinden(
    server: str,
    port: int,
    sicherheit: str,
    benutzer: str,
    passwort: str,
    app_passwort_wo: str = "",
    token: str = "",
) -> IMAPClient:
    """Anmelden und die offene Verbindung zurueckgeben. Der Aufrufer schliesst.

    ⚠️ **Mit ``token`` wird XOAUTH2 gesprochen, nicht LOGIN.** Google und
    Microsoft nehmen ein Passwort ueber IMAP nicht mehr an; ein ``login()`` mit
    Zugriffstoken scheitert dort mit derselben Meldung wie ein Tippfehler.
    """
    try:
        # ⚠️ **normalise_times=False, sonst stimmt jede Uhrzeit nur in UTC.**
        # Ab Werk rechnet IMAPClient jedes Datum in die Systemzeit um und
        # wirft dabei die Zeitzone weg — zurueck kommt ein *naives* Datum.
        # Der Abgleich stempelte darauf UTC, die Oberflaeche rechnete wieder
        # in Ortszeit um: Auf einem Rechner mit +02:00 stand an jeder Mail
        # 09:52 statt 07:52. Im Container (UTC) hob sich der Fehler zufaellig
        # auf — deshalb fiel er erst am 02.09.2026 im Entwicklungsbetrieb auf,
        # und deshalb traefe er jeden, der seinem Container eine TZ gibt.
        klient = IMAPClient(
            host=server, port=port, ssl=(sicherheit == "ssl"), timeout=ZEITGRENZE
        )
        merker = VERBINDUNGEN_MERKEN.get()
        if merker is not None:
            merker.append(klient)
        # ⚠️ **Als Attribut, nicht als Konstruktor-Argument.** Der Konstruktor
        # kennt den Namen nicht - als Schluesselwort uebergeben hiess
        # TypeError bei JEDEM Verbindungsaufbau, und der Umgebungs-Waechter
        # (test_umgebung) hat genau das gefangen, bevor es hinausging.
        klient.normalise_times = False
        if sicherheit == "starttls":
            klient.starttls()
    except Exception as fehler:  # noqa: BLE001 - hier wird bewusst alles gedeutet
        raise _deuten(fehler, server, port) from fehler

    try:
        if token:
            klient.oauth2_login(benutzer, token)
        else:
            klient.login(benutzer, passwort)
    except LoginError as fehler:
        _auflegen(klient)
        raise _anmeldefehler(app_passwort_wo) from fehler
    except Exception as fehler:  # noqa: BLE001
        _auflegen(klient)
        raise _deuten(fehler, server, port) from fehler

    return klient


def _auflegen(klient: IMAPClient) -> None:
    """⚠️ **Auflegen darf die Meldung nicht ersetzen.** Hat der Server die
    Leitung schon gekappt (``Connection reset``), wirft ``shutdown`` selbst
    einen ``OSError``. Bis 0.36.2 flog der statt der gedeuteten Meldung hinaus,
    und der Verbindungstest endete in „Das hat nicht geklappt." (All-Inkl,
    01.12.2026)."""
    try:
        klient.shutdown()
    except Exception:  # noqa: BLE001
        pass


def smtp_pruefen(
    server: str,
    port: int,
    sicherheit: str,
    benutzer: str,
    passwort: str,
    app_passwort_wo: str = "",
    token: str = "",
) -> None:
    """Nur anmelden und wieder auflegen — nichts senden.

    ⚠️ **Mit ``token`` wird XOAUTH2 gesprochen.** Ohne diesen Weg scheitert der
    Verbindungstest bei Google und Microsoft immer — und beim Anlegen ist er
    Pflicht, das Postfach liesse sich also gar nicht einrichten.
    """
    try:
        if sicherheit == "ssl":
            verbindung = smtplib.SMTP_SSL(server, port, timeout=ZEITGRENZE)
        else:
            verbindung = smtplib.SMTP(server, port, timeout=ZEITGRENZE)
            verbindung.starttls(context=ssl.create_default_context())
    except Exception as fehler:  # noqa: BLE001
        raise _deuten(fehler, server, port) from fehler

    try:
        if token:
            from .senden import _xoauth2_anmelden

            _xoauth2_anmelden(verbindung, benutzer, token)
        else:
            verbindung.login(benutzer, passwort)
    except smtplib.SMTPAuthenticationError as fehler:
        raise _anmeldefehler(app_passwort_wo) from fehler
    except Exception as fehler:  # noqa: BLE001
        raise _deuten(fehler, server, port) from fehler
    finally:
        try:
            verbindung.quit()
        except Exception:  # noqa: BLE001 - beim Auflegen ist alles verzeihlich
            pass


# --- Ordner ------------------------------------------------------------- #

#: Die Kennzeichen aus RFC 6154. **Das ist der erste Weg**, weil er
#: sprachunabhaengig ist.
KENNZEICHEN = {
    rb"\Sent": "gesendet",
    rb"\Drafts": "entwuerfe",
    rb"\Trash": "papierkorb",
    rb"\Junk": "junk",
    rb"\Archive": "archiv",
}

#: ⚠️ **Die Namensliste ist die Rueckfallebene, und sie ist der Grund, warum
#: iCloud hier ueberhaupt auftaucht:** Dort heissen die Ordner „Sent Messages"
#: und „Deleted Messages", nicht „Sent" und „Trash". Wer nur auf die englischen
#: Kurzformen prueft, zeigt bei iCloud fuenf Ordner als „eigen" an.
#:
#: ⚠️ **Nur Namen, die ein Anbieter selbst vergibt.** Die Liste entscheidet,
#: welchen Ordner das Aufraeumen endgueltig leert; ein Name, den sich auch ein
#: Mensch fuer seine Ablage ausdenkt, gehoert nicht hinein. Was hier fehlt,
#: weist man von Hand zu („Verwenden als", ``ordner.rolle_zuweisen``). Am
#: 18.09.2026 erweitert, nachdem bei einem Server ohne SPECIAL-USE weder
#: „Löschen" noch „Archivieren" ein Ziel fand: Exchange und Outlook.com
#: sagen „Deleted" und „Gelöschte Elemente", GMX und WEB.DE „Gelöscht" und
#: „Spamverdacht".
NAMEN: dict[str, tuple[str, ...]] = {
    "gesendet": (
        "sent", "sent messages", "sent items", "sent mail",
        "gesendet", "gesendete objekte", "gesendete elemente",
    ),
    "entwuerfe": ("drafts", "draft", "entwürfe", "entwuerfe"),
    "papierkorb": (
        "trash", "deleted", "deleted messages", "deleted items",
        "papierkorb", "gelöscht", "gelöschte objekte", "gelöschte elemente",
    ),
    "junk": (
        "junk", "spam", "junk e-mail", "junk email", "junk-e-mail", "bulk mail",
        "spamverdacht",
    ),
    "archiv": ("archive", "archiv", "archives"),
}


@dataclass
class Ordnerangabe:
    pfad: str
    name: str
    rolle: str
    waehlbar: bool = True
    kennzeichen: list[str] = field(default_factory=list)


def _rolle_bestimmen(pfad: str, kennzeichen: list[bytes]) -> str:
    if pfad.upper() == "INBOX":
        return "posteingang"

    for kennung, rolle in KENNZEICHEN.items():
        if kennung in kennzeichen:
            return rolle

    # ⚠️ **Die Namensheuristik gilt nur auf oberster Ebene** (ein einzelnes
    # Segment, ein INBOX-Vorbau zählt nicht mit). Ein selbst angelegter
    # „Archiv/Spam" ist ein Ablageordner, kein zweiter Junk-Ordner — mit der
    # Rolle würde er zum Ziel von „Junk melden" und zum stillen Löschziel des
    # Aufräumens (``services/aufraeumen.py`` leert **alle** Ordner der Rolle,
    # mit endgültigem EXPUNGE). Die SPECIAL-USE-Kennzeichen oben gelten
    # weiterhin in jeder Tiefe: Sie sagt der Server, nicht ein Namensraten.
    segmente = [s for s in re.split(r"[/.]", pfad) if s.strip()]
    if segmente and segmente[0].upper() == "INBOX":
        segmente = segmente[1:]
    if len(segmente) != 1:
        return "eigen"

    letzter = segmente[0].strip().lower()
    for rolle, namen in NAMEN.items():
        if letzter in namen:
            return rolle
    return "eigen"


def ordner_lesen(klient: IMAPClient) -> list[Ordnerangabe]:
    """Die Ordner des Postfachs, mit erkannten Sonderrollen.

    ⚠️ **Nur abonnierte Ordner.** iCloud und Gmail legen Ordner an, die
    niemand sehen will (Gmails „All Mail" doppelt jede Nachricht). Was der
    Betreiber vermisst, kann er einblenden - was ihn beim ersten Blick
    erschlaegt, kommt nicht wieder weg.

    ⚠️ **Der Posteingang ist von dieser Regel ausgenommen** - siehe unten.
    """
    try:
        roh = klient.list_folders()
        abonniert = {name for _, _, name in klient.list_sub_folders()}
    except IMAPClientError as fehler:
        raise Verbindungsfehler(
            Fehlerart.UNERWARTET,
            "ordnerliste_unlesbar",
            str(fehler),
        ) from fehler
    except OSError as fehler:
        # ⚠️ **Auch ein Abriss der Leitung ist ein Verbindungsfehler.** Bis
        # 0.30.1 fing diese Stelle nur ``IMAPClientError``; ein Timeout oder
        # „Connection reset" bei ``LIST`` stieg roh auf, riss die ganze Runde
        # des Postfachs ab und stand im Live-Log als ERROR mit Rückverfolg
        # („Background sync hit an unexpected error", 7 Mal vom 19. bis
        # 22.11.2026, Gmail bei kurzen Netzaussetzern). ``TimeoutError`` und
        # ``socket.timeout`` sind beide ``OSError``.
        raise Verbindungsfehler(
            Fehlerart.KEINE_ANTWORT,
            "ordnerliste_unlesbar",
            f"{type(fehler).__name__}: {fehler}",
        ) from fehler

    ergebnis: list[Ordnerangabe] = []
    for kennzeichen, trenner, pfad in roh:
        # Reine Zwischenknoten tragen nur Unterordner und lassen sich nicht
        # oeffnen. Sie kommen mit, damit der Baum stimmt - aber als nicht
        # waehlbar.
        waehlbar = rb"\Noselect" not in kennzeichen
        teil = trenner.decode() if isinstance(trenner, bytes) else (trenner or "/")
        name = pfad.split(teil)[-1] if teil else pfad
        ergebnis.append(
            Ordnerangabe(
                pfad=pfad,
                name=name or pfad,
                rolle=_rolle_bestimmen(pfad, list(kennzeichen)),
                waehlbar=waehlbar,
                kennzeichen=[k.decode(errors="replace") for k in kennzeichen],
            )
        )

    # Posteingang immer zuerst, danach Sonderordner, dann der Rest.
    rang = {
        "posteingang": 0,
        "gesendet": 1,
        "entwuerfe": 2,
        "archiv": 3,
        "junk": 4,
        "papierkorb": 5,
        "eigen": 6,
    }
    ergebnis.sort(key=lambda o: (rang[o.rolle], o.pfad.lower()))

    # Abonnement-Angabe anhaengen, ohne die Liste zu kuerzen: Die Entscheidung,
    # was angezeigt wird, faellt in der Oberflaeche.
    #
    # ⚠️ **Der Posteingang gilt immer als abonniert.** Viele Server fuehren
    # ``INBOX`` gar nicht erst in ``LSUB`` - er ist immer da und laesst sich
    # nicht abonnieren. Wer die Abonnementliste woertlich nimmt, blendet
    # ausgerechnet den einen Ordner aus, wegen dem die Anwendung existiert.
    # Bei All-Inkl ist genau das passiert: Gesendet, Entwuerfe, Archiv, Spam
    # und Papierkorb standen da, der Posteingang fehlte.
    for eintrag in ergebnis:
        ist_dabei = eintrag.pfad in abonniert or eintrag.rolle == "posteingang"
        eintrag.kennzeichen.append("abonniert" if ist_dabei else "nicht_abonniert")

    return ergebnis


def namensraum_lesen(klient: IMAPClient) -> str | None:
    """Der Präfix des persönlichen Namensraums (RFC 2342), etwa ``INBOX.``.

    ``None`` heißt: nicht zu erfahren (kein ``NAMESPACE``, Fehler). Dann
    bleibt, was gemerkt ist; ein Aussetzer soll keinen bekannten Präfix
    löschen. Leer heißt: Der Server hat keinen.
    """
    try:
        antwort = klient.namespace()
    except Exception as fehler:  # noqa: BLE001 - ohne Antwort gilt der alte Stand
        logger.info("The server did not name its namespace: %s", fehler)
        return None
    for eintrag in getattr(antwort, "personal", None) or ():
        praefix = eintrag[0] if eintrag else ""
        if isinstance(praefix, bytes):
            praefix = praefix.decode(errors="replace")
        return str(praefix or "")[:100]
    return ""


def faehigkeiten(klient: IMAPClient) -> list[str]:
    """Was der Server kann. Gebraucht wird davon spaeter vor allem ``MOVE``."""
    return [k.decode(errors="replace") for k in klient.capabilities()]


__all__ = [
    "Fehlerart",
    "Ordnerangabe",
    "Verbindungsfehler",
    "faehigkeiten",
    "namensraum_lesen",
    "ordner_lesen",
    "smtp_pruefen",
    "verbinden",
]


def fuer_konto(db, konto, app_passwort_wo: str = "") -> IMAPClient:
    """Die Verbindung zu einem Postfach — mit Passwort **oder** mit Token.

    ⚠️ **Jede IMAP-Verbindung geht hier durch, und das ist der Punkt.** Vorher
    stand an sechsundzwanzig Stellen dasselbe fuenfzeilige Muster; eine davon
    haette den OAuth-Weg vergessen, und der Fehler waere „Anmeldung
    fehlgeschlagen" gewesen — dieselbe Meldung wie bei einem Tippfehler, nur
    an einer einzigen Stelle im Programm.

    ⚠️ **Das Zugriffstoken wird hier frisch geholt**, nicht im Aufrufer. Es
    lebt eine Stunde; wer es weiterreicht, faehrt bei einem langen Vorgang
    (Import, Export) irgendwann mit einem abgelaufenen.
    """
    from . import konten as kontendienst

    token = zugriffstoken_fuer_konto(db, konto)
    if token:
        return verbinden(
            konto.imap_server, konto.imap_port, konto.imap_sicherheit,
            konto.imap_benutzer, "", app_passwort_wo, token=token,
        )

    imap_pw, _ = kontendienst.passwoerter_lesen(konto)
    return verbinden(
        konto.imap_server, konto.imap_port, konto.imap_sicherheit,
        konto.imap_benutzer, imap_pw, app_passwort_wo,
    )


def zugriffstoken_fuer_konto(db, konto) -> str:
    """Das Zugriffstoken eines Postfachs mit Zustimmung, sonst leer.

    ⚠️ **Empfangen und Senden holen es hier, an EINER Stelle.** Bis 0.23.2
    holte es nur der Weg zum IMAP-Server; der Versand meldete sich mit dem
    gespeicherten Passwort an, und das gibt es bei einem Google- oder
    Microsoft-Postfach gar nicht. Kein solches Postfach hat je eine Mail
    verschickt (Issue #8).
    """
    from . import mailoauth

    if konto.oauth_zugang_id:
        from ..models import OauthZugang

        zugang = db.get(OauthZugang, konto.oauth_zugang_id)
        if zugang is None:
            raise Verbindungsfehler(
                Fehlerart.ANMELDUNG, "zustimmung_fehlt", endgueltig=True
            )
        # ⚠️ **Eine abgelaufene Zustimmung ist eine abgewiesene Anmeldung,
        # kein Programmfehler.** Jeder Weg zum Postfach kennt als erwarteten
        # Fehler nur ``Verbindungsfehler``; eine ``OauthFehler`` flog an allen
        # vorbei. Am 16.09.2026 nach einem geänderten Google-Passwort: Der
        # Takt schrieb alle zwei Minuten einen Rückverfolg, „Aktualisieren"
        # gab 500, und die Postfächer dahinter kamen nicht mehr dran. Nur ein
        # unerreichbarer Anbieter ist vorübergehend; alles andere braucht
        # jemanden, der neu zustimmt, und gehört damit an den roten Banner.
        try:
            return mailoauth.zugriffstoken(db, zugang)
        except mailoauth.OauthFehler as f:
            if str(f) == "oauth_nicht_erreichbar":
                raise Verbindungsfehler(
                    Fehlerart.NICHT_ERREICHBAR,
                    "anmeldedienst_stumm",
                    str(f),
                ) from f
            raise Verbindungsfehler(
                Fehlerart.ANMELDUNG,
                "zustimmung_ungueltig",
                str(f),
                endgueltig=True,
            ) from f
    return ""
