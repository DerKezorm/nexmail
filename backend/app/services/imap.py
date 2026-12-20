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

import dataclasses
import imaplib
import logging
import re
import smtplib
import socket
import ssl
import sys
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
#: hier, damit später niemand „nur mal kurz" eine zweite aufmacht. Das gilt
#: auch für die warmen Verbindungen (20.12.2026, ``GelieheneVerbindung``):
#: Geparkt wird die eine, nur unter dem Schloss des Postfachs, nie eine
#: zweite daneben. Die einzige bewusste Ausnahme ist die IDLE-Wache
#: (``postfachwache.py``), ab Werk aus.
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
    "zertifikat_ungueltig": {
        "de": "Das Zertifikat von „{server}“ ist nicht gültig oder passt nicht zum Namen des Servers. Stimmt die "
        "Adresse? Hat dein eigener Server eine eigene Zertifizierungsstelle, muss der Container sie kennen.",
        "en": "The certificate of “{server}” is not valid or does not match the server's name. Is the address "
        "right? If your own server has its own certificate authority, the container has to know it.",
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
    # Seit 20.12.2026: Absagen am Postausgang für Postfächer mit Zustimmung.
    "anmeldung_oauth_abgewiesen": {
        "de": "Der Anbieter hat die Anmeldung zum Senden abgelehnt. Erlaube beim Anbieter das Senden über SMTP "
        "für dieses Konto, oder verbinde das Postfach unter Mein Konto › Sicherheit neu.",
        "en": "The provider refused the sign-in for sending. Allow sending over SMTP for this account at the "
        "provider, or reconnect the mailbox under My account › Security.",
    },
    "oauth_nicht_angeboten": {
        "de": "Dieser Server bietet keine Anmeldung mit OAuth an. Stimmen Server und Port für den Postausgang?",
        "en": "This server does not offer signing in with OAuth. Are the server and port for outgoing mail right?",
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
    #: Gesetzt, wenn der genaue Grund vor dem Besitzer verborgen ist (``postfachnetz.einheitsfehler``): wann der
    #: Versuch begann, für die Nachfrist (``postfachnetz.nachfrist``).
    verborgen_seit: float | None = None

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
    # ⚠️ Ein abgelehntes Zertifikat ist kein vertauschter Port (seit 20.12.2026,
    # als SMTP auf 465 zu prüfen begann). Erkannt an der Ausnahme, nie am Text.
    if isinstance(fehler, ssl.SSLCertVerificationError):
        return Verbindungsfehler(
            Fehlerart.VERSCHLUESSELUNG, "zertifikat_ungueltig", roh, werte={"server": server}
        )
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
            from .senden import smtp_tls_kontext

            verbindung = smtplib.SMTP_SSL(server, port, timeout=ZEITGRENZE, context=smtp_tls_kontext())
        else:
            verbindung = smtplib.SMTP(server, port, timeout=ZEITGRENZE)
            verbindung.starttls(context=ssl.create_default_context())
    except Exception as fehler:  # noqa: BLE001
        raise _deuten(fehler, server, port) from fehler

    from .senden import Xoauth2NichtAngeboten, _xoauth2_anmelden

    try:
        if token:
            _xoauth2_anmelden(verbindung, benutzer, token)
        else:
            verbindung.login(benutzer, passwort)
    except smtplib.SMTPAuthenticationError as fehler:
        # Mit Zustimmung hilft kein Passwort: eigener Satz (seit 20.12.2026).
        if token:
            raise Verbindungsfehler(Fehlerart.ANMELDUNG, "anmeldung_oauth_abgewiesen") from fehler
        raise _anmeldefehler(app_passwort_wo) from fehler
    except Xoauth2NichtAngeboten as fehler:
        raise Verbindungsfehler(Fehlerart.ANMELDUNG, "oauth_nicht_angeboten", str(fehler)) from fehler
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


# --- Warme Verbindungen (20.12.2026) ------------------------------------ #
#
# ⚠️ **Wozu.** Bis 0.40.3 baute jede Handlung eine Verbindung auf (TCP, TLS,
# Gruß, Anmeldung, Befehl, ``LOGOUT``): fünf bis acht Umläufe zum Mailserver
# je Klick, bei 50 ms Netzlaufzeit 0,4 bis 0,6 s, davon 80 bis 90 % Netz. Wer
# gerade arbeitet, benutzt jetzt dieselbe eine Verbindung weiter.
#
# Die Regeln, alle an dieser Stelle durchgesetzt, nicht in den Aufrufern:
#
# * Geliehen und geparkt wird nur, wer das Schloss des Postfachs hält
#   (``abgleich.Verbindungshalter.haelt_hier``). Also nie zwei Verbindungen
#   je Postfach, nie zwei Fäden an derselben.
# * Jede Ausnahme, die den Block verlässt, und jeder Abriss der Leitung
#   unterwegs wirft die Verbindung weg (gekappt, ohne ``LOGOUT``-Umlauf).
#   Eine Absage des Servers (``NO``/``BAD``) lässt sie heil: Antwort und
#   Befehl gehörten zusammen.
# * Eine geparkte Verbindung, die der Server inzwischen geschlossen hat
#   (Leerlauf-Frist, Neustart, Netz weg), wird beim ersten Befehl erkannt und
#   einmal still ersetzt, nie zu einem Fehler für den Benutzer. Die Probe hat
#   eine kurze Frist (``PROBE_FRIST``), damit nichts in ihr hängt.
# * Kein ``CLOSE``: Auf einem schreibend gewählten Ordner löschte es still
#   alles mit ``\Deleted``. Jeder Aufrufer wählt seinen Ordner selbst.

#: ⚠️ **Ob gerade ein Mensch handelt.** Setzt ``middleware.WarmMiddleware``
#: für jede HTTP-Anfrage (Browser, ``/api/app/1``, ``/api/v1``, MCP). Nur dann
#: wird eine Verbindung danach ``warm_sekunden()`` warm gehalten. Fäden im
#: Hintergrund (Takt, Vorladen, Regeln) haben den Wert nicht: Sie benutzen eine
#: geparkte Verbindung, verlängern ihre Frist aber nicht, sonst hielte der Takt
#: sie ewig offen.
WARM_HALTEN: ContextVar[bool] = ContextVar("imap_warm_halten", default=False)

#: So lange darf das ``NOOP`` als Probe einer geparkten Verbindung höchstens
#: warten. ⚠️ Kurz, weil hinter ihr ein Mensch wartet: Ist die Leitung still weg
#: (Netz, Router), wartete er sonst die volle ``ZEITGRENZE``. Scheitert sie, wird
#: neu aufgebaut, mit der gewöhnlichen Frist.
#:
#: ⚠️ **Nur für das ``NOOP``, nie für einen echten Befehl.** Ein ``SELECT`` auf
#: einen großen Ordner darf länger schweigen, ohne dass die Leitung tot ist;
#: mit dieser Frist wurde sie weggeworfen, und warm war langsamer als kalt.
#: Eine still gestorbene Leitung erkennt beim Parken der Kern
#: (``_lebenszeichen_an``), der erste Befehl läuft mit der gewöhnlichen Frist.
PROBE_FRIST = 5.0

#: TCP-Keepalive einer geparkten Leitung: nach so vielen Sekunden Stille die
#: erste Probe des Kerns, dann im Abstand ``KEEPALIVE_ABSTAND``, und nach
#: ``KEEPALIVE_ANZAHL`` Proben ohne Antwort gilt sie als tot. Auf der Leitung
#: ist das ``_etwas_angekommen`` (ein Fehler ist lesbar), ohne Umlauf beim Leihen.
KEEPALIVE_NACH = 5
KEEPALIVE_ABSTAND = 2
KEEPALIVE_ANZAHL = 2

#: Ab so langer Parkzeit geht vor einem Befehl, der nicht wiederholbar ist,
#: ein ``NOOP`` als Probe hinaus.
PROBE_AB_SEKUNDEN = 1.0

#: Befehle, die sich nach einem Abriss gefahrlos auf einer neuen Verbindung
#: wiederholen lassen. Ist der erste Befehl auf einer geparkten Verbindung
#: einer davon, ist er selbst die Probe: kein zusätzlicher Umlauf. ``APPEND``,
#: ``STORE``, ``MOVE`` und ``EXPUNGE`` gehören ausdrücklich nicht dazu: Ein
#: Abriss nach dem Senden ließe offen, ob der Server sie schon ausgeführt hat.
WIEDERHOLBAR = frozenset(
    {
        "select_folder",
        "folder_status",
        "folder_exists",
        "list_folders",
        "list_sub_folders",
        "namespace",
        "capabilities",
        "noop",
        "search",
        "fetch",
        "get_flags",
    }
)


#: Was IMAPClient aus seinem Zwischenspeicher beantwortet (die Fähigkeiten
#: kamen mit der Anmeldung): kein Befehl, also auch keine Probe.
OHNE_LEITUNG = frozenset({"has_capability"})

#: Befehle, die eine neue Verbindung nicht braucht: Sie hat nichts gewählt.
#: Reißt die geparkte Leitung dabei, ist nach dem Neuaufbau alles getan.
NACH_NEUAUFBAU_ERLEDIGT = frozenset({"unselect_folder"})


def warm_sekunden() -> int:
    """``NEXMAIL_IMAP_WARM_SEKUNDEN``: 0 heißt Verhalten wie bis 0.40.3."""
    from ..config import get_settings

    return get_settings().imap_warm_sekunden


def zugangsmerkmal(konto) -> str:
    """Woran eine geparkte Verbindung erkennt, dass die Zugangsdaten noch gelten.

    Server, Port, Verschlüsselung, Benutzer und ein Hash des Passworts (bzw.
    die Zustimmung, über die angemeldet wurde). Ändert sich eins davon, wird
    die alte Verbindung nicht wiederverwendet. Nur im Speicher.
    """
    import hashlib

    if konto.oauth_zugang_id:
        geheim = f"oauth:{konto.oauth_zugang_id}"
    else:
        from . import konten as kontendienst

        geheim = "pw:" + kontendienst.passwoerter_lesen(konto)[0]
    teile = (konto.imap_server, str(konto.imap_port), konto.imap_sicherheit, konto.imap_benutzer, geheim)
    return hashlib.sha256("\0".join(str(t) for t in teile).encode()).hexdigest()


def wegwerfen(klient) -> None:
    """Eine Verbindung sofort aufgeben: Leitung kappen und schließen, ohne ``LOGOUT``-Umlauf."""
    leitung_kappen(klient)
    try:
        klient.shutdown()
    except Exception:  # noqa: BLE001 - beim Wegwerfen ist alles verzeihlich
        pass


def abmelden(klient, frist: float | None = None) -> None:
    """``LOGOUT`` mit kurzer Frist; scheitert es, wird gekappt."""
    try:
        if frist is not None:
            _frist_setzen(klient, frist)
        klient.logout()
    except Exception:  # noqa: BLE001 - abmelden ist Höflichkeit, kein Muss
        wegwerfen(klient)


def _frist_setzen(klient, frist: float | None) -> float | None:
    """Die Lesefrist der Leitung setzen; gibt die alte zurück (``None``: nicht möglich)."""
    try:
        sock = klient.socket()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(sock, socket.socket):
        return None
    alt = sock.gettimeout()
    sock.settimeout(frist)
    return alt


def _etwas_angekommen(klient) -> bool:
    """Liegt auf der geparkten Leitung schon etwas (``BYE``, Dateiende, Abriss)?

    Ohne Umlauf: ein ``select`` mit Frist 0. Ein Server, der eine ruhende
    Verbindung schließt, schickt ``BYE`` oder das Dateiende; beides ist hier
    lesbar, bevor ein Befehl hinausgeht.
    """
    try:
        sock = klient.socket()
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(sock, socket.socket):
        return False
    try:
        if isinstance(sock, ssl.SSLSocket) and sock.pending():
            return True
        import select as _select

        lesbar, _, kaputt = _select.select([sock], [], [sock], 0)
    except (OSError, ValueError):
        return True
    return bool(lesbar or kaputt)


def _leitung_heil_nach(fehler: BaseException) -> bool:
    """Ist die Verbindung nach dieser Ausnahme noch brauchbar?

    Nur bei einer Absage des Servers (``NO``/``BAD``, ``imaplib.IMAP4.error``
    ohne ``abort``): Dann kam die Antwort vollständig. Alles andere (Abriss,
    Frist, Fehler beim Lesen) kann Reste in der Leitung lassen.

    ⚠️ **``IMAP4.readonly`` erbt von ``abort`` und ist doch keiner.** imaplib
    wirft es nach einem vollständigen ``SELECT`` auf einen Ordner, der nur
    lesbar ist, oder vor dem Senden; die Leitung ist heil.
    """
    if isinstance(fehler, imaplib.IMAP4.readonly):
        return True
    return isinstance(fehler, imaplib.IMAP4.error) and not isinstance(fehler, imaplib.IMAP4.abort)


def _lebenszeichen_an(klient) -> None:
    """TCP-Keepalive für eine geparkte Leitung (``KEEPALIVE_NACH``).

    Stirbt sie still (Router, NAT), merkt es der Kern während des Parkens, und
    ``_etwas_angekommen`` sieht den Fehler vor dem ersten Befehl. Wo es die
    Optionen nicht gibt, bleibt es beim Versuch.
    """
    try:
        sock = klient.socket()
    except Exception:  # noqa: BLE001
        return
    if not isinstance(sock, socket.socket):
        return
    for ebene, name, wert in (
        (socket.SOL_SOCKET, "SO_KEEPALIVE", 1),
        (socket.IPPROTO_TCP, "TCP_KEEPIDLE", KEEPALIVE_NACH),
        (socket.IPPROTO_TCP, "TCP_KEEPINTVL", KEEPALIVE_ABSTAND),
        (socket.IPPROTO_TCP, "TCP_KEEPCNT", KEEPALIVE_ANZAHL),
    ):
        option = getattr(socket, name, None)
        if option is None:
            continue
        try:
            sock.setsockopt(ebene, option, wert)
        except OSError:
            return


def _ohne_offene_befehle(klient) -> bool:
    """Wartet die Verbindung noch auf eine Antwort? Dann ist sie nicht zu parken."""
    roh = getattr(klient, "_imap", None)
    if roh is None:
        return True
    if getattr(roh, "state", "") == "LOGOUT":
        return False
    return not getattr(roh, "tagged_commands", None)


class GelieheneVerbindung:
    """Eine Verbindung aus ``fuer_konto``, die beim ``logout()`` parkt statt abzumelden.

    Reicht jeden Befehl an den rohen Klienten durch. Was sie dabei ändert:

    * **Erster Befehl auf einer geparkten Verbindung:** Ist er wiederholbar
      (``WIEDERHOLBAR``), ist er selbst die Probe, mit der gewöhnlichen
      Frist; reißt die Leitung, wird einmal neu aufgebaut und wiederholt.
      Sonst geht nach mehr als ``PROBE_AB_SEKUNDEN`` Parkzeit ein ``NOOP``
      mit ``PROBE_FRIST`` voraus. Lag schon etwas auf der Leitung (``BYE``,
      ein Fehler aus dem Keepalive), immer erst die Probe.
    * **Ein Abriss unterwegs** (alles außer einer Absage des Servers) merkt
      sich die Verbindung als kaputt; sie wird danach nicht geparkt.
    * **Scheitert der Neuaufbau**, hat die Hülle keine Leitung mehr; jeder
      weitere Befehl wirft denselben ``Verbindungsfehler`` (``anmeldung``).
    * ``logout()``: parkt, wenn der Block ohne Ausnahme endet, dieser Faden das
      Schloss hält und die Frist es erlaubt; sonst wie bisher abmelden, nach
      einer Ausnahme kappen.
    * ``shutdown()``: kappt und gibt sie auf.
    """

    def __init__(self, klient, konto_id, merkmal, aufgebaut, warm_bis, seit, aufbauen, gewaehlt=None) -> None:
        d = self.__dict__
        d["_leih_klient"] = klient
        d["_leih_konto"] = konto_id
        d["_leih_merkmal"] = merkmal
        d["_leih_aufgebaut"] = aufgebaut
        d["_leih_warm_bis"] = warm_bis
        d["_leih_seit"] = seit
        d["_leih_aufbauen"] = aufbauen
        #: Noch kein Befehl seit dem Herausnehmen aus dem Park.
        d["_leih_ungeprueft"] = seit is not None
        d["_leih_kaputt"] = False
        d["_leih_zu"] = False
        #: Der Ordner, den diese Leitung gerade gewählt hat (nur, was über die Hülle lief).
        d["_leih_gewaehlt"] = gewaehlt
        #: Eine Anmeldung, die für diese Hülle wirklich stattfand: ``"frisch"``
        #: (neu aufgebaut statt geliehen), ``"neu"`` (die geparkte war tot, der
        #: Neuaufbau gelang) oder der ``Verbindungsfehler`` eines gescheiterten
        #: Neuaufbaus. ``None``: geliehen, keine Anmeldung.
        d["_leih_anmeldung"] = "frisch" if seit is None else None

    # -- Durchreichen ------------------------------------------------------ #

    def __getattr__(self, name):
        klient = self.__dict__["_leih_klient"]
        if klient is None:
            fehler = self.__dict__.get("_leih_anmeldung")
            if isinstance(fehler, Verbindungsfehler) and not name.startswith("_"):
                # ⚠️ **Die Hülle ohne Leitung meldet weiter den Grund**, nicht
                # ``AttributeError(<Befehl>)``: Ein Aufrufer, der den ersten
                # Fehler schluckt (``ordner.entfernen``), zeigte sonst den
                # Namen des Befehls als Grund.
                def gescheitert(*_args, **_kwargs):
                    raise dataclasses.replace(fehler)

                return gescheitert
            raise AttributeError(name)
        wert = getattr(klient, name)
        if name.startswith("_") or not callable(wert):
            return wert

        def befehl(*args, **kwargs):
            return self._leih_befehl(name, args, kwargs)

        return befehl

    def __setattr__(self, name, wert) -> None:
        if name.startswith("_leih_"):
            self.__dict__[name] = wert
        else:
            setattr(self._leih_klient, name, wert)

    def __repr__(self) -> str:
        return f"<GelieheneVerbindung {self._leih_konto} {self._leih_klient!r}>"

    def _leih_befehl(self, name, args, kwargs):
        if name in ("delete_folder", "rename_folder") and args and self._leih_gewaehlt == args[0]:
            # ⚠️ **Eine frische Verbindung hätte nichts gewählt**; eine geparkte
            # trägt den Ordner der Handlung davor. Den gewählten Ordner zu
            # löschen oder umzubenennen weisen manche Server ab. Abwählen ohne
            # ``CLOSE`` (das löschte alles mit ``\Deleted``): ``UNSELECT``, sonst
            # den Posteingang nur lesend wählen.
            self._leih_abwaehlen()
        if name in ("select_folder", "unselect_folder", "close_folder"):
            self._leih_gewaehlt = None
        if name in OHNE_LEITUNG:
            return self._leih_durch(name, args, kwargs)
        if self._leih_ungeprueft:
            self._leih_ungeprueft = False
            ergebnis = self._leih_erster_befehl(name, args, kwargs)
        else:
            ergebnis = self._leih_durch(name, args, kwargs)
        if name == "select_folder":
            self._leih_gewaehlt = args[0] if args else kwargs.get("folder")
        return ergebnis

    def _leih_abwaehlen(self) -> None:
        kann = False
        try:
            kann = bool(self._leih_befehl("has_capability", ("UNSELECT",), {}))
        except Exception:  # noqa: BLE001
            kann = False
        if kann:
            self._leih_befehl("unselect_folder", (), {})
        else:
            self._leih_befehl("select_folder", ("INBOX",), {"readonly": True})

    def _leih_durch(self, name, args, kwargs):
        try:
            return getattr(self._leih_klient, name)(*args, **kwargs)
        except BaseException as fehler:
            if not _leitung_heil_nach(fehler):
                self._leih_kaputt = True
            raise

    def _leih_erster_befehl(self, name, args, kwargs):
        from . import abgleich

        klient = self._leih_klient
        angekommen = _etwas_angekommen(klient)
        if (name in WIEDERHOLBAR or name in NACH_NEUAUFBAU_ERLEDIGT) and not angekommen:
            # Selbst die Probe, mit der gewöhnlichen Frist (nicht ``PROBE_FRIST``).
            try:
                return getattr(klient, name)(*args, **kwargs)
            except imaplib.IMAP4.readonly:
                raise
            except (imaplib.IMAP4.abort, OSError) as fehler:
                self._leih_ersetzen(fehler)
                if name in NACH_NEUAUFBAU_ERLEDIGT:
                    return None
                return self._leih_durch(name, args, kwargs)
            except BaseException as fehler:
                if not _leitung_heil_nach(fehler):
                    self._leih_kaputt = True
                raise
        gelegen = abgleich.HALTER.uhr() - self._leih_seit
        if angekommen or gelegen > PROBE_AB_SEKUNDEN:
            alt = _frist_setzen(klient, PROBE_FRIST)
            try:
                klient.noop()
            except Exception as fehler:  # noqa: BLE001 - jede Absage heißt: diese Leitung ist hin
                self._leih_ersetzen(fehler)
                if name in NACH_NEUAUFBAU_ERLEDIGT:
                    return None
            else:
                if alt is not None:
                    _frist_setzen(klient, alt)
        return self._leih_durch(name, args, kwargs)

    def _leih_ersetzen(self, fehler: BaseException) -> None:
        """Die geparkte Leitung war tot: einmal still neu aufbauen."""
        from . import abgleich

        logger.info("A parked IMAP connection was gone (%s); reconnecting.", type(fehler).__name__)
        alt = self._leih_klient
        self._leih_klient = None
        self._leih_kaputt = True
        self._leih_gewaehlt = None
        wegwerfen(alt)
        # Eine Verbindungsfehler-Ausnahme geht hinaus wie bei einem frischen
        # Aufbau, und die Hülle merkt sie sich: Jeder weitere Befehl wirft sie
        # wieder, und ``abgleich.konto_abgleichen`` gibt sie an die Anmeldewache.
        try:
            self._leih_klient = self._leih_aufbauen()
        except Verbindungsfehler as gescheitert:
            self._leih_anmeldung = gescheitert
            raise
        self._leih_anmeldung = "neu"
        self._leih_kaputt = False
        self._leih_aufgebaut = abgleich.HALTER.uhr()

    # -- Ende -------------------------------------------------------------- #

    def logout(self):
        """Parken, wenn alles dafür spricht; sonst abmelden wie bisher (nach einer Ausnahme: kappen)."""
        from . import abgleich

        if self._leih_zu:
            return None
        self._leih_zu = True
        klient = self._leih_klient
        if klient is None:
            return None
        if self._leih_kaputt or sys.exception() is not None:
            wegwerfen(klient)
            return None
        halter = abgleich.HALTER
        sekunden = warm_sekunden()
        if sekunden <= 0 or not halter.haelt_hier(self._leih_konto) or not _ohne_offene_befehle(klient):
            return klient.logout()
        jetzt = halter.uhr()
        warm_bis = jetzt + sekunden if WARM_HALTEN.get() else self._leih_warm_bis
        if (
            warm_bis is None
            or warm_bis <= jetzt
            or jetzt - self._leih_aufgebaut >= abgleich.HOECHSTALTER_SEKUNDEN
        ):
            return klient.logout()
        # ⚠️ **Aus der Liste der Takt-Wache**: Sie kappt nach 30 Minuten, was ihr
        # Faden offen hat; geparkt gehört die Leitung dem nächsten Menschen.
        merker = VERBINDUNGEN_MERKEN.get()
        if merker is not None:
            try:
                merker.remove(klient)
            except ValueError:
                pass
        _lebenszeichen_an(klient)
        halter.parken(
            self._leih_konto,
            abgleich.Geparkt(
                klient=klient,
                merkmal=self._leih_merkmal,
                aufgebaut=self._leih_aufgebaut,
                warm_bis=warm_bis,
                seit=jetzt,
                gewaehlt=self._leih_gewaehlt,
            ),
        )
        return None

    def shutdown(self) -> None:
        if self._leih_zu:
            return
        self._leih_zu = True
        klient = self._leih_klient
        if klient is not None:
            wegwerfen(klient)


def anmeldung(klient) -> "str | Verbindungsfehler | None":
    """Welche Anmeldung hinter dieser Verbindung steht (``GelieheneVerbindung._leih_anmeldung``).

    Ein roher Klient ist frisch angemeldet. ⚠️ **Geliehen heißt nicht
    angemeldet**: Für die Anmeldewache zählt nur, was wirklich beim Server
    angemeldet hat, sonst hebt eine geparkte Leitung die Pause eines
    gestörten Servers auf.
    """
    if isinstance(klient, GelieheneVerbindung):
        return klient.__dict__["_leih_anmeldung"]
    return "frisch"


def status_verlaesslich(klient, pfad: str) -> bool:
    """Darf ``STATUS`` auf ``pfad`` über diese Leitung als Auskunft gelten?

    ⚠️ **Nicht auf dem Ordner, den die Leitung gewählt hat** (RFC 3501,
    6.3.10). Dovecot beantwortet es dann aus der Sicht der Sitzung, und die
    ist seit dem letzten Befehl nicht abgeglichen: dieselben Zahlen, obwohl
    neue Post da ist. Eine frische Verbindung hat nichts gewählt; eine
    geparkte trägt den Ordner der Handlung davor. Dann erst abwählen, mit
    ``UNSELECT`` (nie ``CLOSE``: das räumte alles mit ``\\Deleted`` weg). Kann
    der Server das nicht, ``False``: dann ohne Vorab-Blick abgleichen.
    """
    if not isinstance(klient, GelieheneVerbindung):
        return True
    gewaehlt = klient.__dict__["_leih_gewaehlt"]
    if gewaehlt is None or not _gleicher_ordner(gewaehlt, pfad):
        return True
    try:
        if not klient.has_capability("UNSELECT"):
            return False
        klient.unselect_folder()
    except IMAPClientError:  # ist ``imaplib.IMAP4.error``, samt ``abort``
        return False
    return True


def _gleicher_ordner(a: str, b: str) -> bool:
    return a == b or (a.upper() == "INBOX" and b.upper() == "INBOX")


def fuer_konto(db, konto, app_passwort_wo: str = ""):
    """Die Verbindung zu einem Postfach — mit Passwort **oder** mit Token.

    ⚠️ **Jede IMAP-Verbindung geht hier durch, und das ist der Punkt.** Vorher
    stand an sechsundzwanzig Stellen dasselbe fuenfzeilige Muster; eine davon
    haette den OAuth-Weg vergessen, und der Fehler waere „Anmeldung
    fehlgeschlagen" gewesen — dieselbe Meldung wie bei einem Tippfehler, nur
    an einer einzigen Stelle im Programm.

    ⚠️ **Das Zugriffstoken wird hier frisch geholt**, nicht im Aufrufer. Es
    lebt eine Stunde; wer es weiterreicht, faehrt bei einem langen Vorgang
    (Import, Export) irgendwann mit einem abgelaufenen.

    ⚠️ **Unter dem Schloss des Postfachs kommt eine warme Verbindung zurück**
    (20.12.2026, ``NEXMAIL_IMAP_WARM_SEKUNDEN``): Liegt eine geparkte bereit,
    gibt es die statt einer neuen Anmeldung, und ``logout()`` der Rückgabe
    parkt sie wieder, statt abzumelden. Die Aufrufer bleiben, wie sie sind
    (``klient = fuer_konto(…)`` … ``finally: klient.logout()``). Wer das
    Schloss nicht hält, bekommt wie bisher eine eigene, frische Verbindung;
    Einzelheiten bei ``GelieheneVerbindung``.
    """

    def aufbauen():
        return _aufbauen(db, konto, app_passwort_wo)

    if warm_sekunden() <= 0:
        return aufbauen()
    from . import abgleich

    halter = abgleich.HALTER
    if not halter.haelt_hier(konto.id):
        return aufbauen()
    merkmal = zugangsmerkmal(konto)
    eintrag = halter.herausnehmen(konto.id)
    if eintrag is not None:
        alter = halter.uhr() - eintrag.aufgebaut
        if eintrag.merkmal != merkmal or alter >= abgleich.HOECHSTALTER_SEKUNDEN:
            wegwerfen(eintrag.klient)
            eintrag = None
    if eintrag is not None:
        # ⚠️ **Wie eine neue gemerkt**, damit die Takt-Wache auch eine
        # wiederverwendete Verbindung kappen kann (Issue #30).
        merker = VERBINDUNGEN_MERKEN.get()
        if merker is not None:
            merker.append(eintrag.klient)
        logger.debug("Reusing the parked IMAP connection (parked %.1f s).", halter.uhr() - eintrag.seit)
        return GelieheneVerbindung(
            eintrag.klient, konto.id, merkmal, eintrag.aufgebaut, eintrag.warm_bis, eintrag.seit, aufbauen,
            eintrag.gewaehlt,
        )
    klient = aufbauen()
    return GelieheneVerbindung(klient, konto.id, merkmal, halter.uhr(), None, None, aufbauen)


def _aufbauen(db, konto, app_passwort_wo: str = "") -> IMAPClient:
    """Eine neue, angemeldete Verbindung zu einem Postfach (der Weg bis 0.40.3).

    ⚠️ **Hier wird verborgen, was ein gewöhnlicher Benutzer über sein Netz nicht erfahren darf** (20.12.2026,
    ``postfachnetz.verbergen``): Jeder Weg zum Postfach baut hier auf, Takt, Routen und App bekommen denselben Fehler.
    """
    import time

    from ..models import Benutzer
    from . import konten as kontendienst, postfachnetz

    token = zugriffstoken_fuer_konto(db, konto)
    imap_pw = "" if token else kontendienst.passwoerter_lesen(konto)[0]
    beginn = time.monotonic()
    try:
        return verbinden(
            konto.imap_server, konto.imap_port, konto.imap_sicherheit,
            konto.imap_benutzer, imap_pw, app_passwort_wo, token=token,
        )
    except Verbindungsfehler as fehler:
        besitzer = db.get(Benutzer, konto.benutzer_id)
        if postfachnetz.verbergen(bool(besitzer and besitzer.ist_betreiber), fehler.art, konto.imap_server):
            raise postfachnetz.einheitsfehler(fehler, konto.imap_server, konto.imap_port, beginn) from fehler
        raise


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
