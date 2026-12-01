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
from dataclasses import dataclass, field

from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientError, LoginError

logger = logging.getLogger("nexmail.imap")

#: Kurz genug, dass niemand vor einem hängenden Formular sitzt.
ZEITGRENZE = 15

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


@dataclass
class Verbindungsfehler(Exception):
    art: str
    #: Ein Satz, der sagt, was zu tun ist - nicht, was schiefging.
    text: str
    #: Die Meldung des Servers, falls es eine gab. Fuer das Protokoll.
    roh: str = ""
    #: ⚠️ **Wahr nur, wenn ein Neuversuch sicher nichts aendert**: eine
    #: abgelaufene oder fehlende Zustimmung. Dann gilt die Marke sofort
    #: (``anmeldewache``). Eine Absage des Mailservers selbst ist das nie: Am
    #: 01.12.2026 wies All-Inkl waehrend einer Stoerung richtige Passwoerter ab.
    endgueltig: bool = False

    def __str__(self) -> str:
        return self.text


def _deuten(fehler: Exception, server: str, port: int) -> Verbindungsfehler:
    """Aus einer technischen Ausnahme eine brauchbare Auskunft machen."""
    roh = f"{type(fehler).__name__}: {fehler}"

    if isinstance(fehler, socket.gaierror):
        return Verbindungsfehler(
            Fehlerart.NICHT_ERREICHBAR,
            f"Der Server „{server}“ wurde nicht gefunden. Stimmt die Adresse?",
            roh,
        )
    if isinstance(fehler, ssl.SSLError):
        return Verbindungsfehler(
            Fehlerart.VERSCHLUESSELUNG,
            f"Auf Port {port} antwortet etwas, aber nicht in der erwarteten "
            "Verschlüsselung. Meist ist SSL/TLS und STARTTLS vertauscht.",
            roh,
        )
    if isinstance(fehler, (socket.timeout, TimeoutError)):
        return Verbindungsfehler(
            Fehlerart.KEINE_ANTWORT,
            f"„{server}“ antwortet auf Port {port} nicht. Blockiert eine "
            "Firewall, oder ist der Port ein anderer?",
            roh,
        )
    if isinstance(fehler, (ConnectionRefusedError, OSError)):
        return Verbindungsfehler(
            Fehlerart.KEINE_ANTWORT,
            f"„{server}“ nimmt auf Port {port} keine Verbindung an.",
            roh,
        )
    # ⚠️ **Hier landet auch, was gar nichts mit dem Server zu tun hat** - etwa
    # eine Bibliothek, die zur laufenden Python-Fassung nicht passt. Genau das
    # ist passiert: IMAPClient 3.0.1 warf unter Python 3.14 einen
    # AttributeError, und nexmail meldete "Unerwartete Antwort des Servers".
    # Der Betreiber sucht dann beim Anbieter, waehrend der Fehler im eigenen
    # Haus liegt. Deshalb wird hier unterschieden.
    if not isinstance(fehler, (OSError, IMAPClientError, imaplib.IMAP4.error, smtplib.SMTPException)):
        logger.error("Internal error while connecting to %s:%s - %s", server, port, roh)
        return Verbindungsfehler(
            Fehlerart.INTERN,
            "Fehler in nexmail selbst, nicht beim Server. Die Einzelheiten "
            "stehen im Protokoll des Containers.",
            roh,
        )
    return Verbindungsfehler(Fehlerart.UNERWARTET, "Unerwartete Antwort des Servers.", roh)


def _anmeldefehler(app_passwort_wo: str) -> Verbindungsfehler:
    """⚠️ Der teuerste Fall, deshalb mit Wegbeschreibung."""
    text = "Benutzername oder Passwort wurde abgewiesen."
    if app_passwort_wo:
        text += (
            f" Dieser Anbieter lässt fremde Programme **nur mit einem "
            f"app-spezifischen Passwort** herein — ein normales Kontopasswort "
            f"weist er mit genau dieser Meldung ab. Erzeuge eines auf "
            f"{app_passwort_wo} und trage es hier ein."
        )
    return Verbindungsfehler(Fehlerart.ANMELDUNG, text)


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
            "Die Ordnerliste ließ sich nicht lesen.",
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
            "Die Ordnerliste ließ sich nicht lesen.",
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
                Fehlerart.ANMELDUNG, "Die Zustimmung zu diesem Konto fehlt.", endgueltig=True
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
                    "Der Anmeldedienst des Anbieters antwortet gerade nicht.",
                    str(f),
                ) from f
            raise Verbindungsfehler(
                Fehlerart.ANMELDUNG,
                "Die Zustimmung zu diesem Konto gilt nicht mehr. Unter "
                "Mein Konto › Sicherheit neu verbinden.",
                str(f),
                endgueltig=True,
            ) from f
    return ""
