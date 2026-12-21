"""Der Abgleich mit dem Postfach.

⚠️ **Eine Verbindung je Konto, geteilt zwischen Abgleich und Oberfläche.**
Apple begrenzt gleichzeitige IMAP-Verbindungen und wirft darüber hinaus
einfach heraus. Deshalb der ``Verbindungshalter``: Wer etwas vom Server will,
leiht sich die eine Verbindung und gibt sie zurück.

⚠️ **``UIDVALIDITY`` ist der Fall, den fast jeder Eigenbau übersieht.** Ändert
der Server sie, sind sämtliche gespeicherten Nummern wertlos — sie zeigen dann
auf andere Nachrichten als gedacht. Wer das nicht prüft, zeigt irgendwann eine
Mail an, die es so nie gab. Hier wird der Ordner in diesem Fall lokal geleert
und neu geholt.

⚠️ **Kopfdaten in Blöcken, Texte auf Abruf.** Vierzigtausend Mails vollständig
zu holen dauert Stunden und sprengt die Datenbank. Geholt werden ``ENVELOPE``,
``FLAGS``, ``RFC822.SIZE``, ``BODYSTRUCTURE`` und ein kurzer Anriss — der Rest
erst beim Öffnen.
"""

from __future__ import annotations

import base64
import json
import logging
import quopri
import re
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

from sqlalchemy import delete, inspect, select, update
from sqlalchemy.exc import InvalidRequestError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from ..config import get_settings
from ..meldung import Meldung
from ..models import Anhang, Konto, Nachricht, Ordner, utcnow
from . import (
    abbestellen as abbestelldienst,
    absenderpruefung,
    abwesenheit as abwesenheitsdienst,
    bereinigen,
    ereignisse,
    imap as imapdienst,
    konten as kontendienst,
    mime,
    schlagworte as schlagwortdienst,
    straenge,
)

logger = logging.getLogger("nexmail.abgleich")

#: Wie viele UIDs je Runde geholt werden. 200 ist ein Kompromiss: Größer
#: heißt weniger Runden, aber auch eine längere Transaktion, während der
#: die Oberfläche wartet.
BLOCK = 200

#: Wie weit zurück Flags nachgezogen werden. Wer eine drei Jahre alte Mail auf
#: dem Telefon als gelesen markiert, sieht das hier nicht — dafür kostet der
#: Abgleich nicht bei jeder Runde das ganze Postfach.
FLAGS_FENSTER = 2000

#: ⚠️ **Fortschritt beim Nachholen, damit ein Stillstand von einem langsamen
#: Ordner zu unterscheiden ist** (Issue #9). Beim Melder stand über eine Stunde
#: nichts im Protokoll, und niemand konnte sagen, ob der Abgleich noch holte.
#: Ab so vielen fehlenden Mails meldet ein Ordner Beginn und Zwischenstände,
#: alle ``FORTSCHRITT_JE`` Mails einen.
FORTSCHRITT_AB = 2000
FORTSCHRITT_JE = 2000

#: Ein Ordner, der länger braucht, meldet am Ende seine Dauer.
LANGSAM_SEKUNDEN = 60.0


#: Wie lange eine Anfrage auf das Schloss eines Postfachs wartet. ``None`` heißt:
#: so lange es dauert, wie im Browser. Unter ``/api/app/1`` setzt die
#: ``AppFristMiddleware`` eine Frist.
SCHLOSS_FRIST: ContextVar[float | None] = ContextVar("schloss_frist", default=None)
#: Wie lange eine Anfrage auf den ersten Abruf einer Mail wartet.
KOERPER_FRIST: ContextVar[float | None] = ContextVar("koerper_frist", default=None)

#: So lange läuft ein Vorgang im Hintergrund, den keine Anfrage mehr abwartet.
HINTERGRUND_FRIST = 60.0

#: ⚠️ **Wie lange ein Abgleich, den niemand abwartet, das Schloss eines
#: Postfachs am Stück hält** (Issue #35). Der Takt holt seit 0.39.1 auch die
#: übrigen Ordner; beim ersten Mal sind das bei einem großen Postfach
#: Zehntausende Mails. Am Stück hielte das jedes Verschieben und Löschen
#: stundenlang auf. Nach dieser Zeit hört die Runde nach dem laufenden Block
#: auf, und die nächste macht weiter: Jeder Block ist schon festgeschrieben.
HINTERGRUND_RUNDE_SEKUNDEN = 30.0


class WartenFehler(Meldung):
    """Gerade geht es nicht, gleich wieder. Wird zu 503 samt ``Retry-After``.

    ⚠️ **Der Anlass ist der Nebenbefund aus Issue #9.** Beim Nachholen hält der
    Abgleich das Schloss eines Postfachs stundenlang. Ein Browser wartet dann,
    eine App auf dem Telefon darf das nicht: Dort hängt sonst der Spinner, bis
    iOS die Anfrage abschießt, und niemand erfährt warum.
    """


class NachrichtWeg(Exception):
    """Die Zeile der Mail ist fort, während auf Schloss oder Mailserver gewartet wurde.

    ⚠️ **Live-Protokoll seit 14.12.2026.** Wer den Text holt, markiert,
    verschiebt oder löscht, wartet: auf das Schloss des Postfachs, auf den
    Faden, auf den Mailserver. In der Zeit kann der Abgleich die Mail entfernen
    oder ein anderer Griff sie löschen. Danach warf ``db.refresh`` „Could not
    refresh instance" und das Festschreiben ``StaleDataError``, beides als 500.
    Für den, der fragt, ist das „gibt es nicht": 404 (``main._nachricht_weg``).
    """


class OrdnerWeg(NachrichtWeg):
    """Der Ordner ist fort, während auf das Schloss gewartet wurde (20.12.2026).

    Der Abgleich der Ordnerliste oder „Ordner entfernen“ kam dazwischen. Das
    Festschreiben der Zähler scheiterte danach mit ``StaleDataError`` (500);
    für den, der fragt, gibt es den Ordner nicht mehr: dieselbe Antwort wie
    bei ``NachrichtWeg`` (404).
    """


def ordner_noch_da(db: Session, ordner: Ordner) -> bool:
    """Die Zeile des Ordners frisch lesen. Falsch: Sie ist inzwischen weg.

    ⚠️ Unter dem Schloss rufen, bevor der Server einen Befehl bekommt.
    """
    try:
        db.refresh(ordner)
    except InvalidRequestError:
        return False
    return True


def _merkmal(nachricht: Nachricht) -> tuple | None:
    """Ordner, UID und Message-ID, wie die Sitzung sie geladen hat; ``None``, wenn nicht geladen.

    Die Message-ID gehört dazu, weil ein neu aufgebauter Ordner auch die UIDs
    wieder bei 1 beginnt: Dieselbe Kennung kann dann Ordner und UID der alten
    Zeile tragen und doch eine andere Mail sein.
    """
    geladen = inspect(nachricht).dict
    if any(feld not in geladen for feld in ("ordner_id", "uid", "message_id")):
        return None
    return geladen["ordner_id"], geladen["uid"], geladen["message_id"]


def noch_da(db: Session, nachricht: Nachricht) -> bool:
    """Die Zeile frisch lesen. Falsch: Sie ist inzwischen weg.

    ⚠️ **Auch weg ist eine Zeile, deren Kennung jetzt eine andere Mail trägt**
    (20.12.2026). Die Kennungen der Tabelle ``nachricht`` vergibt SQLite ohne
    ``AUTOINCREMENT``: Baut der Abgleich einen Ordner neu auf, dessen Zeilen
    die jüngsten waren, bekommen die neuen Zeilen dieselben Kennungen. Ein
    ``refresh`` lüde dann still die fremde Mail.
    """
    vorher = _merkmal(nachricht)
    try:
        db.refresh(nachricht)
    except InvalidRequestError:
        return False
    if vorher is not None and vorher != (nachricht.ordner_id, nachricht.uid, nachricht.message_id):
        logger.info("A message was replaced by another one while waiting.")
        return False
    return True


def noch_vorhanden(db: Session, nachrichten: list[Nachricht]) -> list[Nachricht]:
    """Die Mails der Auswahl, deren Zeile es noch gibt. Eine Abfrage je 500.

    ⚠️ **Unter dem Schloss rufen, vor dem ersten Befehl an den Server** (20.12.2026).
    Der Abgleich, der vor uns dran war, kann Zeilen entfernt haben, und nach
    einer neuen ``UIDVALIDITY`` meint ihre alte UID beim Server eine andere
    Mail. Ein ``MOVE``, ``STORE`` oder ``EXPUNGE`` damit träfe die falsche, und
    das Festschreiben danach scheiterte an der fehlenden Zeile.
    """
    # Die Kennung aus der Sitzung, nicht vom Attribut: Nach einem ``rollback``
    # lüde ``n.id`` die Zeile neu und würfe, wenn sie fort ist.
    kennungen = [inspect(n).identity[0] for n in nachrichten]
    da: dict[int, tuple] = {}
    for i in range(0, len(kennungen), 500):
        block = kennungen[i : i + 500]
        for kennung, *merkmal in db.execute(
            select(Nachricht.id, Nachricht.ordner_id, Nachricht.uid, Nachricht.message_id).where(
                Nachricht.id.in_(block)
            )
        ):
            da[kennung] = tuple(merkmal)
    # ⚠️ Dieselbe Kennung mit anderem Ordner, anderer UID oder anderer
    # Message-ID ist eine andere Mail (``noch_da``): SQLite vergibt Kennungen
    # nach einem Neuaufbau neu.
    bleiben = [
        n
        for n, kennung in zip(nachrichten, kennungen)
        if kennung in da and _merkmal(n) in (None, da[kennung])
    ]
    if len(bleiben) < len(nachrichten):
        logger.info("%s selected message(s) were gone after waiting.", len(nachrichten) - len(bleiben))
    return bleiben


@dataclass
class Geparkt:
    """Eine angemeldete Verbindung, die zwischen zwei Handlungen wartet."""

    #: Der rohe Klient (``imap.IMAPClient``), nie die geliehene Hülle.
    klient: object
    #: Woran die Zugangsdaten zu erkennen sind (``imap.zugangsmerkmal``).
    merkmal: str
    #: Wann sie aufgebaut wurde (Uhr ``Verbindungshalter.uhr``).
    aufgebaut: float
    #: Bis wann sie warm bleibt. Nur eine Handlung eines Menschen schiebt das hinaus.
    warm_bis: float
    #: Seit wann sie hier liegt.
    seit: float
    #: Welchen Ordner sie gewählt hat (``None``: keinen, oder unbekannt).
    gewaehlt: str | None = None


#: ⚠️ **Höchstalter einer geparkten Verbindung, gezählt ab dem Aufbau.** Wer
#: ununterbrochen klickt, hält sie sonst beliebig lange offen; Gmail brach
#: lange Verbindungen im Betrieb alle 15 bis 30 Minuten ab (Issue #9), und
#: ein OAuth-Zugriffstoken lebt eine Stunde. Zehn Minuten liegen weit davor.
HOECHSTALTER_SEKUNDEN = 600.0

#: Wie oft der Aufräumer nach abgelaufenen Verbindungen sieht.
AUFRAEUMEN_SEKUNDEN = 5.0

#: So lange darf das Abmelden einer abgelaufenen Verbindung höchstens dauern.
#: ⚠️ Der Aufräumer hält dabei das Schloss des Postfachs: Ein schweigender
#: Server darf damit niemanden länger aufhalten als diese Frist.
ABMELDEN_FRIST = 2.0


class Verbindungshalter:
    """Das Schloss je Konto, und die eine Verbindung, die zwischen zwei Handlungen wartet.

    ⚠️ **Eine Verbindung je Postfach, auch mit dem Parken (20.12.2026).** Bis
    0.40.3 hielt der Halter trotz seines Namens keine Verbindung: Jede
    Handlung baute eine auf (TCP, TLS, Gruß, Anmeldung) und meldete sich
    danach ab, fünf bis acht Umläufe zum Mailserver je Klick. Jetzt legt
    ``imap.fuer_konto`` eine Verbindung nach einer Handlung hier ab, statt sie
    abzumelden, und die nächste Handlung desselben Postfachs nimmt sie. Es
    bleibt bei einer: Geparkt und geliehen wird nur unter dem Schloss des
    Postfachs, und eine geparkte Verbindung ist in dieser Zeit die einzige.

    ⚠️ **Im Ruhezustand hält nexmail keine Verbindung.** Warm bleibt sie nur
    ``NEXMAIL_IMAP_WARM_SEKUNDEN`` nach der letzten Handlung eines Menschen;
    Takt, Vorladen und Regeln benutzen eine geparkte, verlängern aber nicht.
    Danach meldet der Aufräumer sie ab (``aufraeumen``).

    Bewusst kein Vorrat mehrerer Verbindungen: Apple lässt genau eine zu, und
    ein Vorrat, der bei einem Anbieter funktioniert und beim nächsten zum
    Hinauswurf führt, ist schlimmer als keiner.
    """

    def __init__(self) -> None:
        self._schloesser: dict[str, Kontoschloss] = {}
        self._verwaltung = threading.Lock()
        self._geparkt: dict[str, Geparkt] = {}
        #: Die Uhr des Parkens; Tests stellen sie, statt zu warten.
        self.uhr = time.monotonic

    def schloss(self, konto_id: str) -> Kontoschloss:
        with self._verwaltung:
            return self._schloesser.setdefault(konto_id, Kontoschloss())

    def haelt_hier(self, konto_id: str) -> bool:
        """Hält dieser Faden gerade das Schloss dieses Postfachs?

        ⚠️ **Die Bedingung fürs Leihen und fürs Parken.** Wer ohne Schloss
        verbindet (die IDLE-Wache, der Verbindungstest beim Anlegen), bekommt
        nie eine geparkte Verbindung und parkt nie: Sonst wären es zwei, oder
        die eine ginge in ein IDLE, aus dem sie nie zurückkommt.
        """
        with self._verwaltung:
            schloss = self._schloesser.get(konto_id)
        return schloss is not None and schloss.gehalten_hier()

    def herausnehmen(self, konto_id: str) -> Geparkt | None:
        """Die geparkte Verbindung dieses Postfachs nehmen, falls es eine gibt."""
        with self._verwaltung:
            return self._geparkt.pop(konto_id, None)

    def parken(self, konto_id: str, eintrag: Geparkt) -> None:
        """Eine Verbindung für die nächste Handlung ablegen. Nur unter dem Schloss."""
        with self._verwaltung:
            alt = self._geparkt.pop(konto_id, None)
            self._geparkt[konto_id] = eintrag
        if alt is not None and alt.klient is not eintrag.klient:
            # Kann unter dem Schloss nicht vorkommen; wenn doch, nie zwei.
            imapdienst.wegwerfen(alt.klient)

    def verwerfen(self, konto_id: str) -> bool:
        """Die geparkte Verbindung eines Postfachs sofort kappen (entfernt, Zugang geändert)."""
        eintrag = self.herausnehmen(konto_id)
        if eintrag is None:
            return False
        imapdienst.wegwerfen(eintrag.klient)
        return True

    def geparkt(self) -> dict[str, Geparkt]:
        """Was gerade geparkt ist (für Tests und Protokoll), als Kopie."""
        with self._verwaltung:
            return dict(self._geparkt)

    def aufraeumen(self) -> int:
        """Abgelaufene geparkte Verbindungen abmelden. Gibt zurück, wie viele.

        ⚠️ **Stellt sich nie an.** Das Schloss nur mit ``wenn_frei``: Hält es
        gerade jemand, ist die Verbindung ohnehin nicht geparkt oder gleich
        wieder in Gebrauch; die nächste Runde sieht wieder hin. Abgemeldet wird
        außerhalb der Verwaltungssperre (sonst wartete jedes ``schloss`` auf
        den Mailserver) und mit der kurzen Frist ``ABMELDEN_FRIST``.
        """
        jetzt = self.uhr()
        with self._verwaltung:
            faellig = [
                konto_id
                for konto_id, e in self._geparkt.items()
                if e.warm_bis <= jetzt or jetzt - e.aufgebaut >= HOECHSTALTER_SEKUNDEN
            ]
        abgemeldet = 0
        for konto_id in faellig:
            schloss = self.schloss(konto_id)
            if not schloss.wenn_frei():
                continue
            try:
                with self._verwaltung:
                    e = self._geparkt.get(konto_id)
                    jetzt = self.uhr()
                    if e is None or (e.warm_bis > jetzt and jetzt - e.aufgebaut < HOECHSTALTER_SEKUNDEN):
                        continue
                    del self._geparkt[konto_id]
                imapdienst.abmelden(e.klient, frist=ABMELDEN_FRIST)
                abgemeldet += 1
            finally:
                schloss.__exit__(None, None, None)
        return abgemeldet

    def alle_kappen(self) -> int:
        """Beim Herunterfahren: jede geparkte Verbindung sofort kappen, ohne ``LOGOUT``.

        ⚠️ ``docker stop`` lässt zehn Sekunden (Falle „EREIGNIS_WARTEN = 8“);
        ein Abmelden je Postfach bei einem schweigenden Server kostete mehr.
        """
        with self._verwaltung:
            alle = list(self._geparkt.values())
            self._geparkt.clear()
        for e in alle:
            imapdienst.wegwerfen(e.klient)
        return len(alle)


_aufraeumfaden: threading.Thread | None = None
_aufraeumen_halt = threading.Event()


def _aufraeumschleife() -> None:
    while not _aufraeumen_halt.wait(AUFRAEUMEN_SEKUNDEN):
        try:
            HALTER.aufraeumen()
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben - sonst blieben warme Verbindungen offen.
            logger.warning("The IMAP connection sweep failed a round: %s", fehler)


def aufraeumer_starten() -> None:
    """Den Aufräumer der warmen Verbindungen anwerfen (``main.lebenslauf``)."""
    global _aufraeumfaden

    if imapdienst.warm_sekunden() <= 0:
        return
    if _aufraeumfaden is not None and _aufraeumfaden.is_alive():
        return
    _aufraeumen_halt.clear()
    _aufraeumfaden = threading.Thread(
        target=_aufraeumschleife, name="nexmail-verbindungen", daemon=True
    )
    _aufraeumfaden.start()


def aufraeumer_anhalten() -> int:
    """Den Aufräumer anhalten und alle geparkten Verbindungen kappen."""
    _aufraeumen_halt.set()
    return HALTER.alle_kappen()


#: Ab wie vielen Sekunden Warten auf das Schloss eines Postfachs ins Protokoll
#: kommt, wer es hielt.
WARTEN_MELDEN = 5.0


class Kontoschloss:
    """Das Schloss eines Postfachs, das weiß, wer es hält.

    ⚠️ **Der Anlass ist Issue #9.** Beim Nachholen von 144.000 Mails hielt der
    Abgleich das Schloss stundenlang, über alle Ordner. Alles, was dasselbe
    Postfach anfasst (gelesen setzen, verschieben, eine Mail öffnen), wartete
    so lange, und im Protokoll stand davon nichts. Jetzt sagt eine Zeile, wer
    wie lange gewartet hat und wer das Schloss hielt.
    """

    def __init__(self) -> None:
        self._schloss = threading.Lock()
        self._halter = ""
        self._seit = 0.0
        #: Wie viele gerade auf das Schloss warten (``wird_gewartet``).
        self._wartende = 0
        self._zaehlen = threading.Lock()
        #: Der Faden, der das Schloss hält (``threading.get_ident``), sonst ``None``.
        self._besitzer: int | None = None

    def gehalten_hier(self) -> bool:
        """Hält der laufende Faden dieses Schloss? Bedingung fürs Parken (``Verbindungshalter``)."""
        return self._besitzer == threading.get_ident() and self._schloss.locked()

    def wird_gewartet(self) -> bool:
        """Wartet gerade jemand auf dieses Schloss?

        ⚠️ **Wer Zeit hat, macht Platz.** Das Vorladen und die begrenzten Runden
        im Hintergrund fragen das zwischen zwei Schritten und hören dann auf:
        Wer eine Mail öffnet oder als gelesen markiert, soll nicht hinter einer
        Arbeit stehen, auf die niemand wartet (15.12.2026, im Live-Protokoll
        warteten Öffnen und Gelesen-Setzen fünf bis neun Sekunden).
        """
        return self._wartende > 0

    def wenn_frei(self) -> bool:
        """Das Schloss nehmen, aber nur, wenn es frei ist. Wahr: genommen.

        Danach mit ``__exit__`` wieder freigeben. Für Arbeit im Hintergrund,
        die beim nächsten Mal genauso gut läuft: Sie stellt sich nicht an und
        zählt deshalb auch nicht als Wartende.
        """
        if not self._schloss.acquire(blocking=False):
            return False
        self._besitzer = threading.get_ident()
        self._halter = _wer(sys._getframe(1))
        self._seit = time.monotonic()
        return True

    def __enter__(self) -> Kontoschloss:
        beginn = time.monotonic()
        if not self._schloss.acquire(blocking=False):
            # Vor dem Warten gemerkt: Danach hält es schon der Wartende selbst.
            halter, seit = self._halter, self._seit
            frist = SCHLOSS_FRIST.get()
            with self._zaehlen:
                self._wartende += 1
            try:
                if frist is None:
                    genommen = self._schloss.acquire()
                else:
                    genommen = self._schloss.acquire(timeout=frist)
            finally:
                with self._zaehlen:
                    self._wartende -= 1
            if not genommen:
                logger.info(
                    "%s gave up on the mailbox lock after %.0f s, held by %s.",
                    _wer(sys._getframe(1)),
                    frist,
                    halter or "?",
                )
                raise WartenFehler("postfach_beschaeftigt", sekunden=30)
            gewartet = time.monotonic() - beginn
            if gewartet >= WARTEN_MELDEN:
                logger.info(
                    "%s waited %.0f s for the mailbox lock, held by %s for %.0f s before.",
                    _wer(sys._getframe(1)),
                    gewartet,
                    halter or "?",
                    beginn - seit if seit else 0.0,
                )
        self._besitzer = threading.get_ident()
        self._halter = _wer(sys._getframe(1))
        self._seit = time.monotonic()
        return self

    def __exit__(self, *_fehler) -> None:
        self._besitzer = None
        self._halter = ""
        self._seit = 0.0
        self._schloss.release()


#: Rahmen, die ein Schloss nur weiterreichen; ``_wer`` nennt die Stelle darüber.
_DURCHREICHER = frozenset({"_schloss_nehmen"})


def _wer(rahmen) -> str:
    """Die Stelle samt Faden, an der ein Schloss genommen wird.

    Hüllen (``contextlib``, ``_schloss_nehmen``) werden übersprungen: Die Zeile
    über ein besetztes Schloss soll ``konto_abgleichen`` nennen, nicht
    ``enter_context``.
    """
    while rahmen.f_back is not None and (
        rahmen.f_code.co_filename.replace("\\", "/").endswith("/contextlib.py")
        or rahmen.f_code.co_name in _DURCHREICHER
    ):
        rahmen = rahmen.f_back
    datei = rahmen.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
    return f"{datei}:{rahmen.f_lineno} {rahmen.f_code.co_name} (thread {threading.current_thread().name})"


HALTER = Verbindungshalter()


@dataclass
class Runde:
    """Was eine Abgleichrunde bewegt hat — für Protokoll und Oberfläche."""

    neu: int = 0
    entfernt: int = 0
    geaendert: int = 0
    neu_aufgebaut: bool = False
    #: Ältere Post unter ``hoechste_uid``, die bisher fehlte (Issue #9). Sie
    #: zählt nicht zu ``neu``: Für Regeln und Meldungen ist sie nicht neu.
    nachgeholt: int = 0
    #: Die Kennungen der neu hinzugekommenen Nachrichten. ⚠️ Die Regeln
    #: brauchen sie: Sie sollen auf **Neues** laufen, nicht bei jedem Abgleich
    #: über den ganzen Ordner - sonst schiebt eine Regel Post zurück, die
    #: jemand von Hand woandershin geräumt hat.
    neue_ids: list[int] = field(default_factory=list)
    #: Die Runde hörte an ihrer Zeitgrenze auf; es fehlt noch Post (Issue #35).
    unfertig: bool = False
    #: Sie hörte auf, weil jemand auf das Postfach wartete (``unfertig`` ist dann
    #: auch gesetzt). ⚠️ Nicht dasselbe wie die Zeitgrenze: Gleich weiterzumachen
    #: hieße, dem nächsten Klick wieder im Weg zu stehen.
    platz_gemacht: bool = False
    #: Der Ordner, bei dem die nächste Runde weitermachen kann (nur in der
    #: letzten Runde eines Postfachs gesetzt, das aufhörte).
    weiter_bei: str | None = None


#: Was ``STATUS`` je Ordner gefragt wird (Issue #35).
STATUS_FELDER = [b"MESSAGES", b"UIDNEXT", b"UIDVALIDITY", b"UNSEEN"]


def status_lesen(klient, pfad: str) -> dict[bytes, int] | None:
    """``STATUS`` eines Ordners, ohne ihn zu öffnen. ``None``: nicht zu erfahren.

    ⚠️ Auf dem Ordner, den die Leitung gewählt hat, gilt ``STATUS`` nicht
    (``imap.status_verlaesslich``); kann sie ihn nicht abwählen, fragt
    ``konto_abgleichen`` gar nicht erst und gleicht ab.
    """
    try:
        roh = klient.folder_status(pfad, STATUS_FELDER)
    except Exception as fehler:  # noqa: BLE001 - dann eben kein Vorab-Blick
        logger.debug("STATUS of %s failed: %s", pfad, fehler)
        return None
    try:
        return {bytes(k): int(v) for k, v in roh.items()}
    except (TypeError, ValueError):
        return None


#: Je Ordner (``Ordner.id``): der ``STATUS`` samt ``HIGHESTMODSEQ``, den der
#: Server VOR dem letzten vollständigen Abgleich dieses Ordners meldete.
#: Nur im Speicher; nach einem Neustart gleicht der erste Takt voll ab.
_STAND_VOR_ABGLEICH: dict[int, dict[bytes, int]] = {}
_stand_schloss = threading.Lock()

#: Was ``STATUS`` dafür fragt; ``HIGHESTMODSEQ`` nur bei ``CONDSTORE``.
STAND_FELDER = [*STATUS_FELDER, b"HIGHESTMODSEQ"]


def stand_lesen(klient, pfad: str) -> dict[bytes, int] | None:
    """``STATUS`` mit ``HIGHESTMODSEQ``. ``None`` ohne ``CONDSTORE`` oder wenn es nicht geht.

    ⚠️ **Nie aus der Sicht einer Sitzung, die den Ordner gewählt hat**
    (``imap.status_verlaesslich``): Eine geparkte Leitung trägt den Ordner der
    Handlung davor, Dovecot nennt dann den alten Stand, und der Takt übersprang
    den Posteingang trotz neuer Post. Lässt er sich nicht abwählen, ``None``.
    """
    try:
        if not klient.has_capability("CONDSTORE"):
            return None
        if not imapdienst.status_verlaesslich(klient, pfad):
            return None
        roh = klient.folder_status(pfad, STAND_FELDER)
    except Exception as fehler:  # noqa: BLE001 - dann eben der volle Abgleich
        # Auch ein Abriss (``IMAP4.abort``): Dann merkt es der Abgleich des
        # Ordners gleich selbst und heilt wie bei jedem Abriss, statt dass die
        # Runde mit der rohen Ausnahme endet.
        logger.debug("STATUS with HIGHESTMODSEQ of %s failed: %s", pfad, fehler)
        return None
    try:
        stand = {bytes(k): int(v) for k, v in roh.items()}
    except (TypeError, ValueError):
        return None
    # ⚠️ **0 ist kein Stand** (RFC 7162, 3.1.2.1): So meldet ein Server einen
    # Ordner ohne dauerhafte Mod-Sequenzen, und ein Fähnchen vom Telefon hebt
    # ihn nicht. Dann bleiben nur die Zahlen, und die übersähen es.
    if stand.get(b"HIGHESTMODSEQ", 0) <= 0 or b"UIDVALIDITY" not in stand:
        return None
    return stand


def unveraendert_seit_abgleich(ordner: Ordner, stand: dict[bytes, int] | None) -> bool:
    """Ob der Server seit dem letzten vollständigen Abgleich dieses Ordners
    nichts verändert hat, und hier dieselben Zahlen stehen (20.12.2026).

    ⚠️ **``HIGHESTMODSEQ`` ist der Beweis, nicht die Zahlen.** Neue Post,
    Gelöschtes und jedes geänderte Flag (auch von einem anderen Gerät) heben
    ihn (RFC 7162). ``MESSAGES``, ``UIDNEXT`` und ``UNSEEN`` allein übersähen
    ein Fähnchen, das das Telefon gesetzt hat; deshalb ohne ``CONDSTORE``
    nie überspringen. Der Vergleichsstand ist der von VOR dem letzten
    Abgleich: Was während des Abgleichs geschah, hebt den Wert darüber, und
    die nächste Runde gleicht wieder ab.

    ⚠️ **Und die Zahlen hier müssen passen.** Ging ein ``STORE`` schief,
    nachdem die Datenbank schon „gelesen“ sagte, hat der Server nichts
    geändert; der volle Abgleich zöge den Stand zurück, und das soll er
    weiter tun.
    """
    if not stand or not ordner.uidvalidity:
        return False
    with _stand_schloss:
        vorher = _STAND_VOR_ABGLEICH.get(ordner.id)
    if vorher != stand:
        return False
    return not hat_sich_getan(ordner, stand)


def _stand_merken(ordner_id: int, stand: dict[bytes, int]) -> None:
    with _stand_schloss:
        _STAND_VOR_ABGLEICH[ordner_id] = dict(stand)


def hat_sich_getan(ordner: Ordner, status: dict[bytes, int] | None) -> bool:
    """Ob ein Ordner laut ``STATUS`` anders aussieht als hier (Issue #35).

    ⚠️ **Ohne ``STATUS`` heißt nein.** Ein Server, der die Frage nicht
    beantwortet, bekäme sonst bei jedem Blick einen vollen Abgleich jedes
    Ordners, und genau das sollte der Blick sparen. Der Klick auf
    „Aktualisieren“ und das Öffnen des Ordners holen ihn trotzdem.
    """
    if not status:
        return False
    if not ordner.uidvalidity:
        return True
    if status.get(b"UIDVALIDITY", ordner.uidvalidity) != ordner.uidvalidity:
        return True
    if status.get(b"MESSAGES", ordner.anzahl) != ordner.anzahl:
        return True
    if status.get(b"UIDNEXT", 0) - 1 > ordner.hoechste_uid:
        return True
    return status.get(b"UNSEEN", ordner.ungelesen) != ordner.ungelesen


def _personen_json(leute) -> str:
    return json.dumps([{"n": p.name, "a": p.adresse} for p in leute], ensure_ascii=False)


def _kodierung_aus_struktur(struktur) -> tuple[str, str | None]:
    """Wie das erste Textstück kodiert ist — aus ``BODYSTRUCTURE`` abgelesen.

    ⚠️ **Ohne das steht rohes Quoted-Printable in der Vorschau.** Ein Teilabruf
    (``BODY[1]<0.512>``) liefert die Bytes **so, wie sie in der Mail stehen** —
    der Server dekodiert nichts. In der Liste stand deshalb „f=C3=BCr deinen
    Apple=C2=A0Account" statt „für deinen Apple Account". Am 01.09.2026 an
    einem echten Postfach gesehen.

    Zurück kommt die Übertragungskodierung (``quoted-printable``, ``base64``,
    …) und der Zeichensatz, falls die Struktur ihn nennt.
    """
    if struktur is None:
        return "", None
    # Die Struktur ist verschachtelt und je Server anders geformt. Statt sie
    # zu zergliedern, wird flach gesucht - für zwei Angaben genügt das, und es
    # überlebt jede Sonderform.
    flach: list[object] = []

    def sammeln(wert) -> None:
        if isinstance(wert, (list, tuple)):
            for teil in wert:
                sammeln(teil)
        else:
            flach.append(wert)

    sammeln(struktur)
    stuecke = [w.decode("ascii", "replace").lower() if isinstance(w, bytes) else str(w).lower()
               for w in flach if w is not None]

    kodierung = next(
        (w for w in stuecke if w in ("quoted-printable", "base64", "7bit", "8bit", "binary")),
        "",
    )
    zeichensatz = next(
        (w for w in stuecke if w.startswith(("utf-", "iso-", "windows-", "us-ascii", "koi8"))),
        None,
    )
    return kodierung, zeichensatz


def _anriss_aus_teil(roh: bytes | None, struktur=None) -> str:
    """Aus dem ersten Textstück einen Anreißer machen.

    Geholt wird ``BODY.PEEK[1]<0.512>`` — der erste Teil, bei den allermeisten
    Mails der Text. Ist es HTML, werden die Marken entfernt. Das ist eine
    Näherung und darf eine sein: Es geht um drei Zeilen Vorschau, nicht um den
    Inhalt.

    ⚠️ **Erst dekodieren, dann kürzen.** Siehe ``_kodierung_aus_struktur``.
    """
    if not roh:
        return ""

    kodierung, zeichensatz = _kodierung_aus_struktur(struktur)
    if kodierung == "quoted-printable":
        roh = quopri.decodestring(roh)
    elif kodierung == "base64":
        # ⚠️ Ein Teilabruf schneidet mitten in einer Base64-Gruppe ab. Die
        # angebrochene Gruppe wegwerfen, sonst wirft der Dekoder alles weg.
        sauber = b"".join(roh.split())
        sauber = sauber[: len(sauber) - len(sauber) % 4]
        try:
            roh = base64.b64decode(sauber, validate=False)
        except Exception:  # noqa: BLE001
            return ""

    text = mime.text_entziffern(roh, zeichensatz)
    if "<" in text and ">" in text:
        return bereinigen.text_aus_html(text)
    return bereinigen.anreisser(text)


def _wichtigkeit_deuten(roh: bytes | None) -> str:
    """Aus ``Importance`` und ``X-Priority`` eine von drei Stufen machen.

    Zwei Kopfzeilen fuer dieselbe Sache, weil Clients verschieden lesen und
    schreiben: Outlook setzt ``Importance: high``, Thunderbird ``X-Priority: 1``
    — oft steht auch beides da. ``Importance`` gewinnt, wenn beide da sind und
    sich widersprechen: Es sagt woertlich, was gemeint ist, waehrend die Zahl
    eine Deutung braucht.

    ⚠️ **Die Zahl kommt selten allein.** ``X-Priority: 1 (Highest)`` ist der
    Normalfall — deshalb zaehlt nur die erste Ziffer. 1–2 heisst hoch, 4–5
    niedrig, alles andere (auch Unlesbares) normal: Eine kaputte Kopfzeile
    darf keine Mail rot anmalen.
    """
    if not roh:
        return "normal"

    importance = ""
    prioritaet = ""
    for zeile in roh.decode(errors="replace").splitlines():
        name, getrennt, wert = zeile.partition(":")
        if not getrennt:
            continue
        name = name.strip().lower()
        if name == "importance":
            importance = wert.strip().lower()
        elif name == "x-priority":
            prioritaet = wert.strip()

    if importance.startswith("high"):
        return "hoch"
    if importance.startswith("low"):
        return "niedrig"
    if prioritaet[:1] in ("1", "2"):
        return "hoch"
    if prioritaet[:1] in ("4", "5"):
        return "niedrig"
    return "normal"


def _alle_uids(klient, vorhanden: int, pfad: str) -> tuple[set[int], bool]:
    """Alle UIDs des gewählten Ordners, und ob die Liste vollständig ist.

    ⚠️ **Ein ``SEARCH ALL`` kann gekappt ankommen, ohne Fehler** (Issue #9).
    Ein Server mit Mengengrenze (RFC 9738, ``MESSAGELIMIT``) durchsucht nur
    die neuesten N Nachrichten, von der höchsten UID abwärts, und meldet das
    nur als Antwortcode am ``OK``, den ``imaplib`` nicht weiterreicht. Bei
    Gmail standen große Ordner danach auf genau 1000. Der Maßstab ist deshalb
    ``EXISTS`` aus dem ``SELECT``: So viele Nachrichten liegen im Ordner.

    Fehlen welche, wird abwärts weitergefragt (``UID SEARCH UID 1:<kleinste-1>``),
    wie es RFC 9738 vorsieht, bis die Zahl stimmt oder nichts mehr kommt.
    Im gewöhnlichen Fall kostet das nichts: Eine vollständige Antwort braucht
    keine zweite Frage.

    ⚠️ **Eine Liste, die auch danach nicht stimmt, gilt als unvollständig**,
    und der Abgleich entfernt dann nichts. Mehr als ``EXISTS`` ist dagegen
    harmlos (Post kam zwischen ``SELECT`` und ``SEARCH``).
    """
    alle = set(klient.search(["ALL"]))
    if len(alle) >= vorhanden:
        return alle, True

    logger.info(
        "SEARCH ALL in %s returned %d of %d messages; asking for the rest in slices.",
        pfad,
        len(alle),
        vorhanden,
    )
    runden = 0
    try:
        while alle and len(alle) < vorhanden and min(alle) > 1:
            runden += 1
            weitere = set(klient.search(["UID", f"1:{min(alle) - 1}"])) - alle
            if not weitere:
                break
            alle |= weitere
        # Ein Server, der von unten zählt statt von oben, bekommt dieselbe
        # Frage in die andere Richtung. ``n:*`` trifft immer die höchste UID,
        # auch wenn n darüber liegt; die schon bekannte fällt heraus.
        while alle and len(alle) < vorhanden:
            runden += 1
            weitere = set(klient.search(["UID", f"{max(alle) + 1}:*"])) - alle
            if not weitere:
                break
            alle |= weitere
    except Exception as fehler:  # noqa: BLE001 - dann eben unvollständig, nicht kaputt
        logger.warning("Listing the rest of %s failed: %s", pfad, fehler)

    vollstaendig = len(alle) >= vorhanden
    if vollstaendig:
        logger.info("Collected all %d UIDs of %s in %d more searches.", len(alle), pfad, runden)
    else:
        logger.warning(
            "Only %d of %d UIDs of %s could be listed; nothing is removed this round.",
            len(alle),
            vorhanden,
            pfad,
        )
    return alle, vollstaendig


def ordner_abgleichen(
    klient,
    db: Session,
    konto: Konto,
    ordner: Ordner,
    *,
    bis: float | None = None,
    status: dict[bytes, int] | None = None,
    platz_je_block: bool = False,
) -> Runde:
    """Einen Ordner auf Stand bringen.

    ``bis`` ist ein Zeitpunkt auf ``time.monotonic()``: Danach hört das Holen
    nach dem laufenden Block auf (``Runde.unfertig``), mindestens ein Block
    kommt aber immer. ``platz_je_block`` (nur zusammen mit ``bis``): nach
    jedem Block Platz machen, wenn jemand auf das Postfach wartet
    (``Runde.platz_gemacht``); ein Block dauert Sekunden, die ganze Runde bis
    zur Grenze. Das tun die Runden von ``konto_abgleichen`` (Takt, Nachholen);
    das Öffnen eines Ordners (``ordner_nachziehen``) zählt seine Runden und
    macht keinen Platz. ``status`` ist, was ``STATUS`` vorher sagte; damit
    berichtigt der Abgleich die Ungelesenen auch jenseits von ``FLAGS_FENSTER``.
    """
    runde = Runde()
    beginn = time.monotonic()
    # ⚠️ **Ein Ordner, der hier noch nie stand, bringt keine neue Post**
    # (Issue #35). Bis 0.39.0 holte nur „Aktualisieren“ die übrigen Ordner, der
    # Takt nur den Posteingang. Holt der Takt jetzt ein Archiv mit 8.000 Mails
    # zum ersten Mal, wäre jede davon „neu“: Regeln liefen über den ganzen
    # Bestand und schöben bewusst Abgelegtes herum, und mit „Alle Ordner
    # melden“ käme eine Mitteilung je Mail. Der Posteingang bleibt, wie er war:
    # Sein erster Abgleich ist der des Postfachs, und den fängt ``_melden``.
    erstmals = not ordner.uidvalidity and ordner.rolle != "posteingang"

    zustand = klient.select_folder(ordner.pfad, readonly=True)
    gueltigkeit = int(zustand.get(b"UIDVALIDITY", 0))

    # ⚠️ Der Fall, der alles entwertet.
    if ordner.uidvalidity and gueltigkeit != ordner.uidvalidity:
        logger.warning(
            "UIDVALIDITY of %s changed (%s -> %s). The folder is rebuilt from scratch.",
            ordner.pfad,
            ordner.uidvalidity,
            gueltigkeit,
        )
        db.execute(delete(Nachricht).where(Nachricht.ordner_id == ordner.id))
        ordner.hoechste_uid = 0
        runde.neu_aufgebaut = True
    ordner.uidvalidity = gueltigkeit
    # ⚠️ **Festschreiben, bevor der Server wieder gefragt wird** (Issue #9).
    # Ein ``DELETE`` nimmt SQLites einzige Schreibsperre, und die bliebe bis
    # zum ersten fertigen Block stehen, also über alle Suchen und den ersten
    # Abruf hinweg. Jeder andere Schreiber scheitert nach ``busy_timeout``
    # mit „database is locked". Abreißen kann danach nichts: Ein geleerter
    # Ordner mit neuer UIDVALIDITY und Marke 0 ist ein gültiger Stand.
    if runde.neu_aufgebaut:
        db.commit()

    alle_uids, vollstaendig = _alle_uids(klient, int(zustand.get(b"EXISTS", 0) or 0), ordner.pfad)

    # --- Verschwundene entfernen ---------------------------------------- #
    bekannt = set(
        db.execute(select(Nachricht.uid).where(Nachricht.ordner_id == ordner.id)).scalars().all()
    )
    # ⚠️ **Nur aus einer vollständigen Liste.** Was in einer gekappten Liste
    # fehlt, ist nicht verschwunden. Issue #9: Gmail lieferte die neuesten
    # 1000, und jede neue Mail drückte eine alte aus der Datenbank, während
    # der Ordner auf genau 1000 stehen blieb.
    verschwunden = bekannt - alle_uids if vollstaendig else set()
    if verschwunden:
        db.execute(
            delete(Nachricht).where(
                Nachricht.ordner_id == ordner.id, Nachricht.uid.in_(verschwunden)
            )
        )
        runde.entfernt = len(verschwunden)
        # Aus demselben Grund wie oben: Der erste Abruf darf nicht unter der
        # Sperre auf den Server warten.
        db.commit()

    # --- Neue holen ------------------------------------------------------ #
    # ⚠️ **Was schon da ist, ist nicht neu, auch über ``hoechste_uid``.** Ein
    # Erstabgleich mit 100.000 Mails läuft Stunden; reißt er mittendrin ab,
    # liegen die fertigen Blöcke schon in der Datenbank. Ohne diesen Filter
    # wollte der nächste Lauf sie noch einmal anlegen, scheiterte an
    # ``uq_nachricht_uid`` und kam nie mehr voran (Issue #7).
    #
    # ⚠️ **Und neu ist auch, was UNTER ``hoechste_uid`` fehlt** (Issue #9).
    # Lieferte der Server einmal nur die neuesten UIDs, stand die Marke ganz
    # oben, und die ältere Post kam nie. Nachgeholtes ist aber keine neue
    # Post: Regeln, Abwesenheitsnotiz und Web Push sehen nur, was über der
    # Marke ankam.
    if erstmals and alle_uids:
        # Die Marke gleich ganz oben: Was darunter fehlt, ist nachgeholt, auch
        # in späteren Runden, falls diese an ihrer Zeitgrenze aufhört.
        ordner.hoechste_uid = max(ordner.hoechste_uid, max(alle_uids))
    grenze = ordner.hoechste_uid
    neue = sorted(u for u in alle_uids if u not in bekannt)
    melden = len(neue) >= FORTSCHRITT_AB
    naechste_meldung = FORTSCHRITT_JE
    if melden:
        logger.info("%s: fetching %d messages.", ordner.pfad, len(neue))
    schloss = HALTER.schloss(konto.id) if bis is not None and platz_je_block else None
    for start in range(0, len(neue), BLOCK):
        if schloss is not None and start and schloss.wird_gewartet():
            runde.unfertig = True
            runde.platz_gemacht = True
            logger.info(
                "%s: %d of %d messages fetched, made way for a waiting request.",
                ordner.pfad,
                start,
                len(neue),
            )
            break
        if bis is not None and start and time.monotonic() >= bis:
            runde.unfertig = True
            logger.info(
                "%s: %d of %d messages fetched, the rest follows in the next round.",
                ordner.pfad,
                start,
                len(neue),
            )
            break
        if melden and start >= naechste_meldung:
            naechste_meldung += FORTSCHRITT_JE
            logger.info(
                "%s: %d of %d messages fetched (%.0f s so far).",
                ordner.pfad,
                start,
                len(neue),
                time.monotonic() - beginn,
            )
        haufen = neue[start : start + BLOCK]
        antwort = klient.fetch(
            haufen,
            [
                "ENVELOPE",
                "FLAGS",
                "RFC822.SIZE",
                "BODYSTRUCTURE",
                b"BODY.PEEK[1]<0.512>",
                # ⚠️ ``References`` steht **nicht** im ENVELOPE — es ist eine
                # gewoehnliche Kopfzeile. Ohne sie zerfaellt ein Strang,
                # sobald die Nachricht dazwischen fehlt.
                b"BODY.PEEK[HEADER.FIELDS (REFERENCES)]",
                # Die Wichtigkeit steht ebenfalls nur in Kopfzeilen — und je
                # nach Absender in einer von zweien. Beide holen, sonst gilt
                # eine Outlook-Mail als normal und eine Thunderbird-Mail nicht.
                b"BODY.PEEK[HEADER.FIELDS (IMPORTANCE X-PRIORITY)]",
                # Die Absenderpruefung des empfangenden Servers, fuer das
                # Markenlogo (``services/absenderpruefung.py``). Im selben
                # Abruf, keine zusaetzliche Runde.
                b"BODY.PEEK[HEADER.FIELDS (AUTHENTICATION-RESULTS)]",
            ],
        )
        frische = []
        atome: set[str] = set()
        for uid, felder in antwort.items():
            # ⚠️ **Eine Mail, die sich nicht lesen lässt, hält den Ordner
            # nicht auf** (Issue #21). Vorher riss ein einziger kaputter Kopf
            # den ganzen Abgleich mit: Der Junk-Ordner des Melders blieb bei
            # null, und jedes Verschieben dorthin endete mit 500. Die Mail
            # fehlt dann hier, aber nicht für immer: Sie ist nicht bekannt,
            # also fragt die nächste Runde sie wieder an.
            #
            # ⚠️ **Datenbankfehler gehen weiter hinaus.** Nach einem
            # gescheiterten ``flush`` ist die Sitzung gesperrt; weiterzumachen
            # hiesse, den echten Fehler gegen einen Folgefehler zu tauschen.
            try:
                zeile = _aus_fetch(db, konto, ordner, uid, felder)
            except SQLAlchemyError:
                raise
            except Exception:  # noqa: BLE001
                _unlesbar_melden(ordner, uid)
                continue
            db.add(zeile)
            if uid > grenze:
                frische.append(zeile)
                runde.neu += 1
            else:
                runde.nachgeholt += 1
            atome.update(schlagwortdienst.atome_lesen(zeile))
        # ⚠️ **Fremde Atome legen ihre Definition selbst an.** Was Thunderbird
        # oder das Telefon als Keyword vergeben hat, soll hier als Schlagwort
        # erscheinen — nicht unsichtbar an der Mail kleben.
        schlagwortdienst.definitionen_sicherstellen(db, konto.benutzer_id, atome)
        # ⚠️ **Der Fortschritt geht mit jedem Block fest, nicht erst am Ende.**
        # Dieselbe Lehre wie oben: Reißt der Lauf ab, setzt der nächste hier
        # an, statt den Ordner von vorn zu holen.
        ordner.hoechste_uid = max(ordner.hoechste_uid, haufen[-1])
        db.commit()
        runde.neue_ids.extend(z.id for z in frische)

        # ⚠️ **Die Abwesenheitsnotiz haengt hier, nicht am Takt.** Sie soll
        # genau die Post beantworten, die GERADE hereinkam — und nur die.
        # Ein eigener Durchlauf ueber den Bestand koennte nach einem Neustart
        # drei Wochen Post rueckwirkend beantworten.
        #
        # ⚠️ **Und sie darf den Abgleich nicht mitreissen.** Post holen ist
        # wichtiger als Post beantworten.
        if konto.abwesenheit_aktiv:
            try:
                abwesenheitsdienst.erledigen(klient, db, konto, ordner, frische)
            except Exception:  # noqa: BLE001
                logger.exception("The out-of-office check failed for one batch.")

    # --- Flags der jüngsten Nachrichten nachziehen ----------------------- #
    juengste = sorted(alle_uids)[-FLAGS_FENSTER:]
    if juengste:
        if not ordner.wichtigkeit_nachgezogen:
            # ⚠️ **Einmaliger Nachzug des Bestands.** Die Spalte
            # ``wichtigkeit`` kam nach den ersten Abgleichen dazu; alle
            # Zeilen davor standen auf „normal", während identische neue
            # Mails ihr „!" bekamen. Nachgeholt wird im selben Fenster wie
            # die Flags — dieselbe bewusste Grenze: Was älter ist, heilt
            # erst das Öffnen (``koerper_holen``).
            flags = klient.fetch(
                juengste,
                ["FLAGS", b"BODY.PEEK[HEADER.FIELDS (IMPORTANCE X-PRIORITY)]"],
            )
            runde.geaendert = _flags_uebernehmen(db, ordner, flags, mit_wichtigkeit=True)
            ordner.wichtigkeit_nachgezogen = True
        else:
            flags = klient.fetch(juengste, ["FLAGS"])
            runde.geaendert = _flags_uebernehmen(db, ordner, flags)

    if status and not runde.unfertig and b"UNSEEN" in status:
        runde.geaendert += _ungelesene_berichtigen(klient, db, ordner, status[b"UNSEEN"])

    # Die Zähler kommen aus den Nachrichten, nicht aus dem, was der Server
    # gemeldet hat: Sonst stimmen sie nach einem lokalen Verschieben nicht mehr.
    ordner.anzahl = db.query(Nachricht).filter(Nachricht.ordner_id == ordner.id).count()
    ordner.ungelesen = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == ordner.id, Nachricht.gelesen.is_(False))
        .count()
    )
    db.commit()
    dauer = time.monotonic() - beginn
    if dauer >= LANGSAM_SEKUNDEN:
        logger.info(
            "%s synced in %.0f s: %d new, %d caught up, %d removed.",
            ordner.pfad,
            dauer,
            runde.neu,
            runde.nachgeholt,
            runde.entfernt,
        )
    return runde


def _ungelesene_berichtigen(klient, db: Session, ordner: Ordner, soll: int) -> int:
    """Gelesen/ungelesen jenseits von ``FLAGS_FENSTER`` nachziehen (Issue #35).

    Der Abgleich liest die Flags nur der jüngsten ``FLAGS_FENSTER`` Mails.
    Wer im Spam-Ordner mit 10.000 Mails ältere anderswo liest, sah hier
    dauerhaft eine falsche Zahl, und der Takt hielte den Ordner bei jedem
    Blick für geändert. ``SEARCH UNSEEN`` nennt die ungelesenen UIDs auf
    einmal.

    ⚠️ **Nur wenn die Antwort zu ``STATUS`` passt.** Ein Server mit
    Mengengrenze kappt die Suche ohne Fehler (Issue #9); eine gekappte Liste
    machte ungelesene Mails hier zu gelesenen. Kam zwischen ``STATUS`` und
    der Suche etwas dazu, passt es nicht, und die nächste Runde versucht es.
    """
    hier = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == ordner.id, Nachricht.gelesen.is_(False))
        .count()
    )
    if hier == soll:
        return 0
    try:
        ungelesen = set(klient.search(["UNSEEN"]))
    except Exception as fehler:  # noqa: BLE001 - dann bleibt die Zahl, wie sie war
        logger.debug("SEARCH UNSEEN in %s failed: %s", ordner.pfad, fehler)
        return 0
    if len(ungelesen) != soll:
        return 0
    geaendert = 0
    for zeile in db.query(Nachricht).filter(Nachricht.ordner_id == ordner.id):
        gelesen = zeile.uid not in ungelesen
        if zeile.gelesen != gelesen:
            zeile.gelesen = gelesen
            geaendert += 1
    if geaendert:
        # Die Zähler darunter fragen die Datenbank, nicht diese Objekte.
        db.flush()
        logger.info("%s: read state of %d older message(s) corrected.", ordner.pfad, geaendert)
    return geaendert


#: Welche unlesbaren Mails schon mit Rückverfolg gemeldet wurden, als
#: ``(ordner_id, uid)``. Die Mail wird jede Runde neu angefragt; ohne das
#: stünde alle zwei Minuten derselbe Rückverfolg im Protokoll.
_UNLESBAR_GEMELDET: set[tuple[int, int]] = set()


def _unlesbar_melden(ordner: Ordner, uid: int) -> None:
    """Eine Mail, die ``_aus_fetch`` nicht lesen konnte, ins Protokoll."""
    schluessel = (ordner.id, uid)
    if schluessel in _UNLESBAR_GEMELDET:
        logger.debug("%s: message UID %d still cannot be read, skipped.", ordner.pfad, uid)
        return
    _UNLESBAR_GEMELDET.add(schluessel)
    logger.exception(
        "%s: message UID %d could not be read and is skipped. "
        "The rest of the folder syncs; the message is tried again next round.",
        ordner.pfad,
        uid,
    )


def _datum_aus_umschlag(wert) -> "datetime":
    """Das ENVELOPE-Datum nach UTC — ohne die Zeitzone zu verlieren.

    ⚠️ **Naiv heisst hier UTC, nicht Ortszeit.** Seit ``normalise_times=False``
    (siehe ``imap.verbinden``) liefert der Server das Datum samt Zeitzone, und
    ``astimezone`` rechnet richtig um. Ein naives Datum kommt nur noch von
    einem Server, der gar keine Zeitzone nennt — es als Ortszeit zu deuten
    hiesse, die Zeitzone des **nexmail-Rechners** zu raten, und genau dieses
    Raten hat den Fehler verursacht: Auf einem +02:00-Rechner stand an jeder
    Mail 09:52 statt 07:52, waehrend derselbe Code im UTC-Container zufaellig
    stimmte.

    ⚠️ **Ein unmöglicher Versatz ist kein Absturz** (Issue #21). Spam trägt
    Köpfe wie ``Date: … +7000`` (70 Stunden). IMAPClient nimmt das an, aber
    Python erlaubt nur Versätze unter 24 Stunden, und ``astimezone`` warf
    ``ValueError`` — der ganze Ordner kam nie mehr auf Stand. Dann gilt die
    Uhrzeit aus dem Kopf als UTC, wie bei einem Datum ohne Zone: falsch um
    Stunden, aber am richtigen Tag. „Jetzt" hiesse, der Spam steht als
    neueste Mail ganz oben.
    """
    from datetime import datetime, timezone

    if wert is None:
        return utcnow()
    if wert.tzinfo is None:
        return wert.replace(tzinfo=timezone.utc)
    try:
        return wert.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return wert.replace(tzinfo=timezone.utc)


def _aus_fetch(db: Session, konto: Konto, ordner: Ordner, uid: int, felder: dict) -> Nachricht:
    umschlag = felder.get(b"ENVELOPE")
    flags = felder.get(b"FLAGS", ())
    struktur = felder.get(b"BODYSTRUCTURE")

    def person(liste):
        if not liste:
            return []
        raus = []
        for eintrag in liste:
            name = mime.kopf_lesen(
                eintrag.name.decode(errors="replace") if eintrag.name else ""
            )
            adresse = ""
            if eintrag.mailbox and eintrag.host:
                adresse = (
                    eintrag.mailbox.decode(errors="replace")
                    + "@"
                    + eintrag.host.decode(errors="replace")
                ).lower()
            # ⚠️ **Gruppenmarken sind keine Empfänger** (20.12.2026): Aus
            # ``To: undisclosed-recipients:;`` macht der Umschlag eine Anfangs-
            # und eine Endmarke ohne Wirt (RFC 3501), hier also zwei Einträge
            # ohne Name und Adresse. Die gehören nicht in die Liste, die
            # ``/api/app/1``, ``/api/v1``, MCP und „Allen antworten“ lesen.
            if not name and not adresse:
                continue
            raus.append(mime.Person(name=name, adresse=adresse))
        return raus

    von = person(getattr(umschlag, "from_", None))
    betreff = mime.kopf_lesen(
        umschlag.subject.decode(errors="replace") if umschlag and umschlag.subject else ""
    )

    datum = _datum_aus_umschlag(getattr(umschlag, "date", None))

    message_id = (
        umschlag.message_id.decode(errors="replace") if umschlag and umschlag.message_id else ""
    )

    # ⚠️ **Der Strang wird beim Schreiben bestimmt**, nicht beim Lesen — sonst
    # muesste jede Listenabfrage Ketten aufloesen. Siehe services/straenge.py.
    kern = mime.betreff_kern(betreff).lower()
    in_reply_to = (
        umschlag.in_reply_to.decode(errors="replace")
        if umschlag and getattr(umschlag, "in_reply_to", None)
        else ""
    )
    roh_refs = felder.get(b"BODY[HEADER.FIELDS (REFERENCES)]") or b""
    references = [
        w
        for w in roh_refs.decode(errors="replace").replace("References:", " ").split()
        if w.startswith("<")
    ]

    an = _personen_json(person(getattr(umschlag, "to", None)))
    kopie = _personen_json(person(getattr(umschlag, "cc", None)))
    beteiligte = {von[0].adresse.lower()} if von else set()
    for feld in (an, kopie):
        import json as _json

        for eintrag in _json.loads(feld or "[]"):
            if eintrag.get("adresse"):
                beteiligte.add(eintrag["adresse"].lower())

    von_adresse = von[0].adresse if von else ""
    pruefer, dmarc_bestanden = absenderpruefung.deuten(
        absenderpruefung.oberste_zeile(
            felder.get(b"BODY[HEADER.FIELDS (AUTHENTICATION-RESULTS)]") or b""
        ),
        von_adresse.rpartition("@")[2],
    )

    thread = straenge.schluessel(
        db,
        konto,
        message_id=message_id,
        references=references,
        in_reply_to=in_reply_to,
        betreff_kern=kern,
        beteiligte=beteiligte,
        datum=datum,
    )

    return Nachricht(
        benutzer_id=konto.benutzer_id,
        konto_id=konto.id,
        ordner_id=ordner.id,
        uid=uid,
        message_id=message_id,
        thread_key=thread,
        referenzen=" ".join([*references, in_reply_to]).strip(),
        betreff_kern=kern,
        von_name=von[0].name if von else "",
        von_adresse=von[0].adresse if von else "",
        an_json=an,
        kopie_json=kopie,
        betreff=betreff,
        datum=datum,
        groesse=int(felder.get(b"RFC822.SIZE", 0) or 0),
        gelesen=rb"\Seen" in flags,
        markiert=rb"\Flagged" in flags,
        beantwortet=rb"\Answered" in flags,
        # ⚠️ Alle Nicht-Systemflags werden als Schlagwort-Atome uebernommen —
        # das ist der Interop-Gewinn (siehe services/schlagworte.py).
        schlagworte=json.dumps(schlagwortdienst.atome_aus_flags(flags), ensure_ascii=False),
        hat_anhang=_hat_anhang(struktur),
        hat_kalender=_hat_kalender(struktur),
        wichtigkeit=_wichtigkeit_deuten(
            felder.get(b"BODY[HEADER.FIELDS (IMPORTANCE X-PRIORITY)]")
        ),
        anreisser=_anriss_aus_teil(felder.get(b"BODY[1]<0>"), struktur),
        pruefer=pruefer[:255],
        dmarc_bestanden=dmarc_bestanden,
    )


def _hat_anhang(struktur) -> bool:
    """Aus der Struktur ablesen, ob etwas dranhängt — ohne sie zu holen."""
    if struktur is None:
        return False
    text = str(struktur).lower()
    return "attachment" in text or "'name'" in text or "filename" in text


def _hat_kalender(struktur) -> bool:
    """Steckt ein ``text/calendar`` darin? Aus der Struktur, ohne sie zu holen.

    ⚠️ **Absichtlich grob.** Ein falsches Ja kostet einen Abruf, ein falsches
    Nein eine verlorene Zusage. Der Tausch ist eindeutig.
    """
    if struktur is None:
        return False
    return "calendar" in str(struktur).lower()


def _flags_uebernehmen(
    db: Session, ordner: Ordner, antwort: dict, mit_wichtigkeit: bool = False
) -> int:
    """Gelesen, markiert, beantwortet und die Schlagworte aus dem Fenster.

    ⚠️ **Geschrieben wird nur, was sich wirklich geaendert hat.** Bis zum
    03.09.2026 lief hier je UID ein ``UPDATE``, ohne den alten Wert
    anzusehen — bei ``FLAGS_FENSTER = 2000`` also zweitausend Schreibvorgaenge
    je Ordner und Taktrunde, auch wenn sich seit zwei Minuten nichts getan hat.
    Gemessen: 740,7 ms je Fenster gegen 16,8 ms, wenn vorher verglichen wird.
    Bei fuenf Postfaechern und einem Takt von 120 Sekunden waren das rund
    111 Sekunden Rechenzeit je Stunde, ohne dass ein Mensch etwas tut.

    ⚠️ **Und die Rueckgabe stimmt jetzt.** Vorher war es die Zahl der
    getroffenen Zeilen, also die Fenstergroesse — die Oberflaeche meldete nach
    jedem Abgleich „2000 geaendert", und das war schlicht falsch.
    """
    geaendert = 0
    gesehene_atome: set[str] = set()

    # ⚠️ **Der Bestand des Fensters in EINER Abfrage.** Je UID einzeln
    # nachzusehen waere derselbe Fehler in gruen: zweitausend Abfragen statt
    # zweitausend Schreibvorgaengen.
    vorher = {
        n.uid: n
        for n in db.execute(
            select(Nachricht).where(
                Nachricht.ordner_id == ordner.id,
                Nachricht.uid.in_(list(antwort)),
            )
        ).scalars()
    }

    for uid, felder in antwort.items():
        flags = felder.get(b"FLAGS", ())
        atome = schlagwortdienst.atome_aus_flags(flags)
        gesehene_atome.update(atome)
        werte: dict = {
            "gelesen": rb"\Seen" in flags,
            "markiert": rb"\Flagged" in flags,
            "beantwortet": rb"\Answered" in flags,
            # ⚠️ Auch das Flags-Fenster zieht Schlagworte nach: Wer am Telefon
            # eine Marke setzt oder nimmt, sieht das hier ohne Neuabgleich.
            "schlagworte": json.dumps(atome, ensure_ascii=False),
        }
        if mit_wichtigkeit:
            # Nur beim einmaligen Nachzug — siehe ``ordner_abgleichen``.
            werte["wichtigkeit"] = _wichtigkeit_deuten(
                felder.get(b"BODY[HEADER.FIELDS (IMPORTANCE X-PRIORITY)]")
            )

        zeile = vorher.get(uid)
        if zeile is None:
            # Die UID kennt nexmail (noch) nicht — dann gibt es auch nichts
            # zu aendern. Das Holen neuer Nachrichten macht ``_aus_fetch``.
            continue
        if all(getattr(zeile, feld) == wert for feld, wert in werte.items()):
            continue
        db.execute(
            update(Nachricht)
            .where(Nachricht.ordner_id == ordner.id, Nachricht.uid == uid)
            .values(**werte)
        )
        geaendert += 1
    # Fremde Atome aus dem Fenster bekommen ebenfalls ihre Definition.
    schlagwortdienst.definitionen_sicherstellen(
        db, ordner.konto.benutzer_id, gesehene_atome
    )
    return geaendert


# --- Körper auf Abruf ---------------------------------------------------- #


#: ⚠️ **``BODY.PEEK[]``, nicht ``RFC822``.** Zwei Gründe, beide gemessen:
#:
#: 1. **iCloud liefert auf ``RFC822`` gar nichts** — die Antwort enthält nur
#:    die laufende Nummer, kein Byte Inhalt. Beim All-Inkl-Postfach ging es,
#:    bei iCloud blieb jede geöffnete Mail leer. Am 01.09.2026 nachgemessen:
#:    ``RFC822`` → nur ``SEQ``; ``BODY.PEEK[]`` → 20 240 Bytes.
#: 2. ``RFC822`` setzt nebenbei ``\Seen``. nexmail entscheidet selbst, wann
#:    eine Mail als gelesen gilt (zwei Sekunden im Lesebereich) — der Server
#:    soll ihm da nicht vorgreifen.
#:
#: Der Schlüssel in der Antwort heißt dann ``BODY[]``, nicht ``BODY.PEEK[]``.
GANZE_MAIL = "BODY.PEEK[]"
GANZE_MAIL_SCHLUESSEL = b"BODY[]"


def roh_holen(db: Session, konto: Konto, nachricht: Nachricht) -> bytes | None:
    """Die eine Roh-Mail einer Nachricht beim Anbieter abholen.

    Der gemeinsame Abruf für den ``.eml``-Download, die Antwort-Vorlage und
    das Weiterleiten als Anhang — drei Stellen, ein Weg. Wer hier etwas
    ändert (etwa den Fetch-Schlüssel), ändert es damit für alle drei.

    ⚠️ **Unter dem Schloss des Kontos**, wie jede eigene Verbindung: Apple
    lässt genau eine zu und wirft darüber hinaus einfach heraus.

    ``None`` heißt: Der Server kennt die Nachricht nicht mehr — die Meldung
    dazu formuliert der Aufrufer, denn sie klingt beim Download anders als
    beim Antworten.
    """
    with HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder(nachricht.ordner.pfad, readonly=True)
            antwort = klient.fetch([nachricht.uid], [GANZE_MAIL])
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass
    return antwort.get(nachricht.uid, {}).get(GANZE_MAIL_SCHLUESSEL) or None


def koerper_holen(klient, db: Session, nachricht: Nachricht, *, waehlen: bool = True) -> None:
    """Die ganze Mail holen, zerlegen, bereinigen und ablegen.

    ⚠️ Erst hier werden Anhänge auf die Platte geschrieben — beim Abgleich
    wäre das die Gigabyte-Falle. Das Vorladen (``services/vorladen.py``)
    holt deshalb nur die neuesten und nur bis zu einer Größe.

    ``waehlen=False``: Der Ordner ist auf dieser Verbindung schon gewählt
    (das Vorladen holt mehrere Mails aus demselben).
    """
    roh = koerper_abrufen(klient, nachricht, waehlen=waehlen)
    if roh:
        koerper_ablegen(db, nachricht, roh)


def koerper_abrufen(klient, nachricht: Nachricht, *, waehlen: bool = True) -> bytes | None:
    """Der Teil von ``koerper_holen``, der mit dem Server spricht: die rohe Mail.

    ⚠️ Getrennt vom Ablegen (20.12.2026), damit das Vorladen unterscheiden
    kann: Scheitert DAS hier, kann die Leitung Reste tragen; scheitert das
    Zerlegen, ist sie heil, und es geht mit der nächsten Mail weiter.
    """
    ordner = nachricht.ordner
    if waehlen:
        klient.select_folder(ordner.pfad, readonly=True)
    antwort = klient.fetch([nachricht.uid], [GANZE_MAIL])
    roh = antwort.get(nachricht.uid, {}).get(GANZE_MAIL_SCHLUESSEL)
    if not roh:
        logger.warning("Message %s is gone from %s.", nachricht.uid, ordner.pfad)
        return None
    return roh


def koerper_ablegen(db: Session, nachricht: Nachricht, roh: bytes) -> None:
    """Der Teil von ``koerper_holen`` ohne Server: zerlegen, bereinigen, ablegen."""
    zerlegt = mime.zerlegen(roh)
    html, geblockt = bereinigen.fuer_anzeige(zerlegt.html) if zerlegt.html else ("", 0)

    nachricht.koerper_text = zerlegt.text
    nachricht.koerper_html = html
    nachricht.geblockte_bilder = geblockt
    nachricht.koerper_geholt = utcnow()
    # Die Wichtigkeit noch einmal aus den echten Kopfzeilen — Zeilen von vor
    # der Spalte stehen sonst fuer immer auf „normal". Nur der Kopfteil: Im
    # Rumpf kann ein zitiertes „Importance: high" stehen, das keines ist.
    kopfteil = roh.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
    nachricht.wichtigkeit = _wichtigkeit_deuten(kopfteil)
    nachricht.abbestellen = abbestelldienst.lesen(kopfteil)
    # ⚠️ **Immer überschreiben, nicht nur wenn leer.** Der Anreißer aus dem
    # Teilabruf ist eine Näherung; hier liegt die ganze, dekodierte Mail vor.
    # Vorher blieb eine einmal falsch gebaute Vorschau für immer stehen — auch
    # nachdem der Fehler behoben war.
    besser = (
        bereinigen.anreisser(zerlegt.text)
        if zerlegt.text
        else bereinigen.text_aus_html(zerlegt.html)
    )
    if besser:
        nachricht.anreisser = besser

    blobs = get_settings().blob_dir
    blobs.mkdir(parents=True, exist_ok=True)

    nachricht.anhaenge.clear()
    for teil in zerlegt.anhaenge:
        pruefsumme = teil.hash()
        ziel = blobs / pruefsumme
        if not ziel.exists():
            ziel.write_bytes(teil.inhalt)
        nachricht.anhaenge.append(
            Anhang(
                teil_id=teil.teil_id,
                dateiname=teil.dateiname,
                mime=teil.mime,
                groesse=teil.groesse,
                cid=teil.cid,
                blob_hash=pruefsumme,
            )
        )
    nachricht.hat_anhang = any(not a.eingebettet(zerlegt.html) for a in zerlegt.anhaenge)
    kennung = nachricht.id
    try:
        db.commit()
    except StaleDataError as fehler:
        # Während der Server lieferte, ist die Zeile verschwunden (20.12.2026).
        db.rollback()
        raise NachrichtWeg(kennung) from fehler


_unterwegs: dict[int, threading.Thread] = {}
_unterwegs_fehler: dict[int, Exception] = {}
_unterwegs_schloss = threading.Lock()


def _koerper_im_faden(nachricht_id: int, warm: bool = False) -> None:
    from ..db import SessionLocal

    SCHLOSS_FRIST.set(HINTERGRUND_FRIST)
    # Auf diesen Faden wartet ein Mensch: Seine Verbindung bleibt danach warm.
    imapdienst.WARM_HALTEN.set(warm)
    try:
        with SessionLocal() as db:
            nachricht = db.get(Nachricht, nachricht_id)
            if nachricht is None:
                raise NachrichtWeg(nachricht_id)
            if nachricht.koerper_geholt is not None:
                return
            konto = db.get(Konto, nachricht.konto_id)
            with HALTER.schloss(konto.id):
                # ⚠️ Wer das Schloss vor uns hatte, kann die Mail schon geholt
                # haben (das Vorladen); dann nicht ein zweites Mal.
                if not noch_da(db, nachricht):
                    raise NachrichtWeg(nachricht_id)
                if nachricht.koerper_geholt is not None:
                    return
                klient = imapdienst.fuer_konto(db, konto)
                try:
                    koerper_holen(klient, db, nachricht)
                finally:
                    try:
                        klient.logout()
                    except Exception:  # noqa: BLE001
                        pass
    except Exception as fehler:  # noqa: BLE001 - die wartende Anfrage bekommt ihn
        _unterwegs_fehler[nachricht_id] = fehler


def koerper_mit_frist(nachricht_id: int, frist: float) -> None:
    """Den ersten Abruf einer Mail abwarten, aber nicht länger als ``frist``.

    ⚠️ **Ein Faden, weil sich ein IMAP-Abruf nicht abbrechen lässt.** Eine große
    Mail braucht auf einer schlechten Leitung Minuten. Die Anfrage kommt nach
    der Frist mit „gleich noch einmal" zurück, der Faden läuft weiter und legt
    die Mail ab. Der nächste Versuch findet sie fertig vor, statt von vorn
    anzufangen. Fragt die App erneut, solange er läuft, wartet sie auf denselben.
    """
    with _unterwegs_schloss:
        faden = _unterwegs.get(nachricht_id)
        if faden is None or not faden.is_alive():
            _unterwegs_fehler.pop(nachricht_id, None)
            faden = threading.Thread(
                target=_koerper_im_faden,
                args=(nachricht_id, imapdienst.WARM_HALTEN.get()),
                name="nexmail-koerper",
                daemon=True,
            )
            _unterwegs[nachricht_id] = faden
            faden.start()
    faden.join(frist)
    if faden.is_alive():
        raise WartenFehler("nachricht_laedt", sekunden=5)
    with _unterwegs_schloss:
        _unterwegs.pop(nachricht_id, None)
        fehler = _unterwegs_fehler.pop(nachricht_id, None)
    if fehler is not None:
        raise fehler


_laufende_abgleiche: set[str] = set()


def im_hintergrund(
    konto_id: str,
    nur_posteingang: bool = True,
    *,
    nur_geaenderte: bool = False,
    begrenzt: bool = False,
) -> bool:
    """Einen Abgleich anstoßen und nicht auf ihn warten. Falsch: läuft schon.

    ⚠️ **Für das Ziehen in der App und ein neues Postfach.** Ein voller
    Abgleich dauert beim ersten Mal Stunden, und mehr als einer je Postfach
    hilft nichts. Das Ergebnis kommt über den Änderungs-Feed. ``begrenzt``
    hört nach ``HINTERGRUND_RUNDE_SEKUNDEN`` auf (Issue #35).
    """
    from ..db import SessionLocal

    with _unterwegs_schloss:
        if konto_id in _laufende_abgleiche:
            return False
        _laufende_abgleiche.add(konto_id)

    def lauf() -> None:
        SCHLOSS_FRIST.set(HINTERGRUND_FRIST)
        try:
            with SessionLocal() as db:
                konto = db.get(Konto, konto_id)
                if konto is not None:
                    runden = konto_abgleichen(
                        db,
                        konto,
                        nur_posteingang=nur_posteingang,
                        nur_geaenderte=nur_geaenderte,
                        bis=time.monotonic() + HINTERGRUND_RUNDE_SEKUNDEN if begrenzt else None,
                    )
                    if begrenzt and any(r.unfertig for r in runden.values()):
                        # ⚠️ Der Rest gleich, nicht erst mit dem nächsten Takt
                        # (20.12.2026): Der Takt holt dieses Postfach ohne
                        # Wartezeit nach, ab dem Ordner, an dem es aufhörte,
                        # und nur dieses (``takt.nachholen_vormerken``).
                        from . import takt

                        takt.nachholen_vormerken(konto_id, runden)
        except Exception as fehler:  # noqa: BLE001 - niemand wartet darauf
            logger.info("A background sync did not finish: %s", type(fehler).__name__)
        finally:
            with _unterwegs_schloss:
                _laufende_abgleiche.discard(konto_id)

    threading.Thread(target=lauf, name="nexmail-app-abgleich", daemon=True).start()
    return True


#: Ob ``ordner_nachziehen`` und ``neues_postfach`` im eigenen Faden laufen.
#: Die Tests stellen es ab (``conftest.py``): Dann läuft es gleich, und kein
#: Faden fasst die Datenbank nach dem Test noch an.
IM_FADEN = True

#: So lange fragt das Öffnen desselben Ordners nicht noch einmal (Issue #35).
ORDNER_OEFFNEN_ABSTAND = 30.0
#: Höchstens so viele begrenzte Runden nacheinander, wenn ein Ordner beim
#: Öffnen zum ersten Mal kommt; den Rest holt der Takt.
ORDNER_OEFFNEN_RUNDEN = 120

_ordner_zuletzt: dict[int, float] = {}
_ordner_unterwegs: set[int] = set()


def _starten(ziel, name: str) -> None:
    if IM_FADEN:
        threading.Thread(target=ziel, name=name, daemon=True).start()
    else:
        ziel()


def ordner_nachziehen(konto_id: str, ordner_id: int) -> bool:
    """Einen Ordner beim Öffnen im Hintergrund nachziehen (Issue #35).

    Der Kommentar im Takt versprach das seit 0.1.0 („alles andere holt der
    Abgleich beim Öffnen des Ordners“), gebaut war es nie. Falsch heißt: läuft
    schon, oder gerade erst gefragt.

    ⚠️ **In begrenzten Runden mit Pause dazwischen.** Ein Ordner, der zum
    ersten Mal kommt, kann Zehntausende Mails haben. Am Stück hielte das
    Schloss jedes Verschieben und Löschen auf; zwischen zwei Runden kommt eine
    wartende Handlung dran. Nach jeder Runde mit Bewegung lädt die Liste nach
    (``ereignisse``), so wächst sie, während geholt wird.

    ⚠️ **Neue Post wird behandelt wie die des Takts** (``_neue_post_behandeln``):
    Regeln, Antworten auf Einladungen, Mitteilung.
    """
    with _unterwegs_schloss:
        jetzt = time.monotonic()
        zuletzt = _ordner_zuletzt.get(ordner_id)
        if ordner_id in _ordner_unterwegs or (
            zuletzt is not None and jetzt - zuletzt < ORDNER_OEFFNEN_ABSTAND
        ):
            return False
        _ordner_unterwegs.add(ordner_id)
        _ordner_zuletzt[ordner_id] = jetzt

    # Wer den Ordner öffnet, ist ein Mensch: Die Verbindung danach bleibt warm.
    warm = imapdienst.WARM_HALTEN.get()

    def lauf() -> None:
        from ..db import SessionLocal

        token = SCHLOSS_FRIST.set(HINTERGRUND_FRIST)
        warm_marke = imapdienst.WARM_HALTEN.set(warm)
        try:
            for _ in range(ORDNER_OEFFNEN_RUNDEN):
                with SessionLocal() as db:
                    konto = db.get(Konto, konto_id)
                    ordner = db.get(Ordner, ordner_id)
                    if konto is None or ordner is None or not konto.aktiv:
                        return
                    pfad = ordner.pfad
                    with HALTER.schloss(konto.id):
                        if not ordner_noch_da(db, ordner):
                            return
                        klient = imapdienst.fuer_konto(db, konto)
                        try:
                            runde = ordner_abgleichen(
                                klient,
                                db,
                                konto,
                                ordner,
                                bis=time.monotonic() + HINTERGRUND_RUNDE_SEKUNDEN,
                            )
                        finally:
                            try:
                                klient.logout()
                            except Exception:  # noqa: BLE001
                                pass
                    db.commit()
                    # ⚠️ **Nach jeder Runde, und erst nach dem Schloss** (21.12.2026):
                    # Was hier neu ankam, ist für den Takt danach nicht mehr neu.
                    # Regeln, Antworten auf Einladungen und Mitteilung laufen
                    # also hier oder nie; die Oberfläche erfährt es danach.
                    _neue_post_behandeln(db, konto, {pfad: runde}, ganzes_postfach=False)
                if not runde.unfertig:
                    return
                time.sleep(1.0 if IM_FADEN else 0)
        except Exception as fehler:  # noqa: BLE001 - niemand wartet darauf
            logger.info("Bringing folder %s up to date did not finish: %s", ordner_id, fehler)
        finally:
            imapdienst.WARM_HALTEN.reset(warm_marke)
            SCHLOSS_FRIST.reset(token)
            with _unterwegs_schloss:
                _ordner_unterwegs.discard(ordner_id)

    _starten(lauf, "nexmail-ordner-nachziehen")
    return True


def neues_postfach(konto_id: str) -> None:
    """Ein frisch angelegtes Postfach gleich abgleichen, alle Ordner (Issue #35).

    Bis 0.39.0 kam danach nur der Posteingang, und die übrigen Ordner blieben
    leer, bis jemand „Aktualisieren“ klickte. Begrenzt wie im Takt: Der
    nächste Takt macht weiter, solange etwas fehlt.
    """
    if IM_FADEN:
        im_hintergrund(konto_id, nur_posteingang=False, nur_geaenderte=True, begrenzt=True)


#: So beginnt ein Anreißer, der aus einem ``<style>``-Block entstand.
#: ⚠️ **Hinter der Klammer ein einzelnes Wort samt Doppelpunkt**, wie jede
#: CSS-Eigenschaft. „Der Preis {inkl. Steuer: 19 %}" bleibt so stehen.
_CSS_ANFANG = re.compile(r"\s*[@#.*:a-zA-Z][^{}]{0,120}\{\s*[a-zA-Z-]+\s*:")


def anrisse_heilen(db: Session) -> int:
    """Vorschauen ersetzen, die aus Stylesheet-Text bestehen. Einmal, beim Start.

    Bis 0.24.7 stand in der Liste bei Newslettern ``#outlook a { padding:0; }``.
    Neue Mails sind jetzt in Ordnung, die gespeicherten bleiben sonst, bis jemand
    sie öffnet. ⚠️ **Der Vorfilter ist ``LIKE``**, damit nicht jede Zeile durch
    Python muss. Lässt sich aus dem Körper nichts bauen, bleibt die Vorschau
    leer; das ist besser als CSS.
    """
    geheilt = 0
    for nachricht in db.scalars(select(Nachricht).where(Nachricht.anreisser.like("%{%:%"))):
        if not _CSS_ANFANG.match(nachricht.anreisser):
            continue
        nachricht.anreisser = (
            bereinigen.anreisser(nachricht.koerper_text)
            if nachricht.koerper_text
            else bereinigen.text_aus_html(nachricht.koerper_html or "")
        )
        geheilt += 1
    if geheilt:
        db.commit()
        logger.info("Rebuilt the preview of %s message(s).", geheilt)
    return geheilt


def textteile_heilen(db: Session) -> int:
    """Mails neu holen lassen, deren Text als Anhang abgelegt ist. Einmal, beim Start.

    Bis 0.38.0 machte eine Content-ID auch Text- und HTML-Teile zum Anhang
    (Issue #28, LinkedIn): Der Lesebereich war leer, die Leiste zeigte
    „Anhang-1.txt" und „Anhang-2.html". Der Körper ist gespeichert und würde
    nie wieder geholt. ⚠️ **Nur zurücksetzen, nicht holen:** Beim Start ist kein
    Postfach offen; die Mail holt ihren Körper beim nächsten Öffnen selbst,
    die Zeilen räumt ``koerper_holen`` dann ab.
    """
    betroffen = select(Anhang.nachricht_id).where(
        Anhang.mime.in_(("text/plain", "text/html")),
        Anhang.cid != "",
        Anhang.dateiname.like("Anhang-%"),
    )
    geheilt = db.execute(
        update(Nachricht)
        .where(Nachricht.id.in_(betroffen), Nachricht.koerper_geholt.is_not(None))
        .values(koerper_geholt=None)
    ).rowcount
    if geheilt:
        db.commit()
        logger.info("Message text stored as attachments, fetched again when opened: %s message(s).", geheilt)
    return geheilt


def unzerlegte_neu_holen(db: Session) -> int:
    """Mails, deren Rumpf vor dem 20.12.2026 als „Anhang-1.mixed“ abgelegt wurde, beim nächsten Öffnen neu holen.

    Ein multipart, das sich nicht zerlegen ließ (keine ``boundary``, eine
    Grenze, die nie kommt), landete bis dahin als Anhang mit dem Typ
    ``multipart/…`` in ``anhang``, und der Lesebereich blieb leer. Seitdem wird
    es Text; die schon geholten Mails behielten aber ihren gespeicherten Stand.
    Erkennbar sind sie genau daran: Einen Anhang vom Typ ``multipart/…`` legt
    ``mime.zerlegen`` heute nie mehr an.

    Die Körper werden nur verworfen, nicht geholt (``koerper_geholt`` leer, wie
    bei einer nie geöffneten Mail); das Öffnen oder das Vorladen holt sie neu.
    Ein Lauf über die Zeilen von ``anhang``, nicht über die Nachrichten, und
    nur einmal (Marke in ``main.lebenslauf``). Die Dateien der verworfenen
    Anhänge räumt ``blobs_aufraeumen`` danach weg.
    """
    betroffen = list(
        db.execute(
            select(Anhang.nachricht_id).where(Anhang.mime.like("multipart/%")).distinct()
        ).scalars()
    )
    if not betroffen:
        return 0
    for i in range(0, len(betroffen), 500):
        block = betroffen[i : i + 500]
        db.execute(delete(Anhang).where(Anhang.nachricht_id.in_(block)))
        db.execute(
            update(Nachricht)
            .where(Nachricht.id.in_(block))
            .values(koerper_geholt=None, koerper_text="", koerper_html="")
        )
    db.commit()
    logger.info("%s message(s) with an unsplit multipart body will be fetched again.", len(betroffen))
    return len(betroffen)


def blobs_aufraeumen(db: Session) -> int:
    """Anhangsdateien wegwerfen, auf die keine Zeile mehr zeigt. Einmal beim Start.

    ⚠️ **Bis zum 03.09.2026 loeschte sie niemand.** Geschrieben werden sie
    hier, ein paar Zeilen weiter oben; einen Loeschweg gab es im ganzen Backend
    nicht. Verwaist eine Datei auf zwei Wegen: Beim Neuholen einer Nachricht
    raeumt ``nachricht.anhaenge.clear()`` die Zeilen weg, und beim Loeschen
    einer Nachricht nimmt die Kaskade sie mit — beides in der Datenbank, ohne
    dass eine Datei angefasst wird.

    Gemessen an ``data-dev`` am 03.09.2026: 6 von 13 Dateien ohne Zeile,
    1.741.577 von 1.903.636 Byte, also 91,5 Prozent. Hochgerechnet auf ein
    Postfach mit 20.000 Nachrichten waeren das Hunderte Megabyte, die nie
    wieder weggehen.

    ⚠️ **Die Pruefsumme ist der Dateiname, und sie ist geteilt.** Dieselbe
    Anlage in zwei Mails liegt einmal da. Deshalb wird gegen **alle**
    ``anhang``-Zeilen geprueft und nicht gegen die eines Benutzers; wer je nach
    Benutzer aufraeumte, loeschte dem anderen seinen Anhang weg.

    ⚠️ **Nur beim Start.** Waehrend des Betriebs liegt zwischen dem Schreiben
    der Datei und dem ``commit`` ihrer Zeile ein Moment, in dem sie verwaist
    aussieht. Beim Hochfahren nimmt niemand Anfragen entgegen, und der Fall
    kann nicht eintreten.
    """
    blobs = get_settings().blob_dir
    if not blobs.is_dir():
        return 0

    bekannt = {
        h for h in db.execute(select(Anhang.blob_hash)).scalars() if h
    }
    weg = 0
    frei = 0
    for datei in blobs.iterdir():
        if not datei.is_file() or datei.name in bekannt:
            continue
        try:
            groesse = datei.stat().st_size
            datei.unlink()
        except OSError:  # pragma: no cover - Windows haelt die Datei manchmal
            logger.warning("The orphaned attachment %s could not be removed.", datei.name)
            continue
        weg += 1
        frei += groesse
    if weg:
        logger.info("Removed %s orphaned attachment file(s), %s bytes.", weg, frei)
    return weg


# --- Ein ganzes Konto ---------------------------------------------------- #


def _stoerung_merken(db: Session, konto: Konto, fehler: "imapdienst.Verbindungsfehler | None") -> None:
    """Das Ergebnis der Anmeldung an ``anmeldewache`` weitergeben.

    ⚠️ **Nur die Anmeldung zaehlt als Stoerung, und erst die dritte Absage in
    Folge.** Ein Server, der gerade nicht erreichbar ist, heilt von selbst; ein
    geaendertes Passwort heilt nie von selbst. Und ein Server mitten in einer
    Stoerung weist auch richtige Passwoerter ab (All-Inkl, 01.12.2026). Die
    Regeln stehen in ``anmeldewache``.
    """
    from . import anmeldewache

    if fehler is None:
        anmeldewache.melden(db, konto, "")
    else:
        anmeldewache.fehler_melden(db, konto, fehler)


def _ordnerliste_nachziehen(klient, db: Session, konto: Konto) -> None:
    """Die Ordnerliste des Servers uebernehmen, bevor abgeglichen wird.

    Bis zum 18.09.2026 las nexmail sie nur beim Anlegen des Postfachs und
    wenn HIER ein Ordner angelegt, umbenannt oder entfernt wurde. Ein Ordner
    vom Telefon oder aus dem Webmail tauchte nie auf, und einer, der dort
    geloescht wurde, blieb stehen und scheiterte bei jedem Abgleich. Die
    Meldung „lege ihn auf dem Server an" war damit ein Rat, der nicht half.

    Es kostet ``LIST`` und ``LSUB`` auf der Verbindung, die ohnehin offen ist;
    Apple laesst je Postfach nur eine zu, eine zweite waere ein Rauswurf.

    ⚠️ **Uebernehmen heisst auch loeschen.** ``ordner_uebernehmen`` wirft die
    Zeile eines verschwundenen Ordners weg, samt ihren Nachrichten. Das ist
    richtig, wenn der Ordner wirklich fort ist, und ein Datenverlust auf Zeit,
    wenn der Server nur gerade Unsinn antwortet. Deshalb zwei Riegel:

    * **Ein Fehler beim Lesen laesst alles, wie es ist.** Der Abgleich laeuft
      mit den bekannten Ordnern weiter.
    * **Eine Liste ohne Posteingang ist keine Liste.** ``INBOX`` gibt es auf
      jedem Server; fehlt er, stimmt mit der Antwort etwas nicht, und nach ihr
      wird nichts geloescht.

    ⚠️ **Eine Zuweisung von Hand uebersteht das**, siehe
    ``konten.rollen_setzen``. Ohne das haette jeder Takt die Rolle
    zurueckgesetzt, die jemand einem Ordner gegeben hat.
    """
    try:
        angaben = imapdienst.ordner_lesen(klient)
    except imapdienst.Verbindungsfehler as fehler:
        logger.info(
            "The folder list could not be read (%s); the known folders stay.", fehler.art
        )
        return

    if not any(a.rolle == "posteingang" for a in angaben):
        logger.warning(
            "The server listed %d folder(s) and no inbox among them; "
            "the known folders stay as they are.",
            len(angaben),
        )
        return

    bekannt = {o.pfad for o in konto.ordner}
    gelesen = {a.pfad for a in angaben}
    # Auf derselben Verbindung, eine Frage mehr: Die Oberfläche braucht den
    # Präfix, um ``INBOX.Name`` oben zu zeigen statt unter dem Posteingang.
    kontendienst.namensraum_merken(konto, klient)
    kontendienst.ordner_uebernehmen(db, konto, angaben)
    # ⚠️ Ohne das sieht ``konto.ordner`` weder den neuen Ordner noch das
    # Fehlen des alten: Die Sitzung laeuft mit ``expire_on_commit=False``.
    db.refresh(konto)
    if bekannt != gelesen:
        logger.info(
            "Folder list refreshed: %d new, %d gone.",
            len(gelesen - bekannt),
            len(bekannt - gelesen),
        )


def _verbindung_heilen(db: Session, konto: Konto, klient):
    """Nach einem gescheiterten Ordner: die Verbindung prüfen, sonst neu aufbauen.

    ⚠️ **``NOOP`` ist die Probe, nicht der Fehlertext.** Eine abgerissene
    Antwort meldet ``imaplib`` als gewöhnlichen ``IMAP4.error``, genau wie
    ein ``NO`` des Servers für einen Ordner, den es nicht gibt. Am Text lässt
    sich das nicht trennen; daran, ob die Leitung danach noch sauber
    antwortet, schon. Ein ``NOOP`` kostet eine Runde, eine neue Anmeldung nur
    dann, wenn sie wirklich nötig ist.
    """
    try:
        klient.noop()
        return klient
    except Exception:  # noqa: BLE001 - jede Absage heißt: diese Leitung ist hin
        pass
    logger.info("The IMAP connection was left unusable; reconnecting.")
    try:
        klient.shutdown()
    except Exception:  # noqa: BLE001
        pass
    return imapdienst.fuer_konto(db, konto)


@contextmanager
def _schloss_nehmen(konto_id: str, frist: float | None):
    """``HALTER.schloss``, mit ``frist`` nur fürs Nehmen statt der des Aufrufers."""
    if frist is None:
        with HALTER.schloss(konto_id) as schloss:
            yield schloss
        return
    stapel = ExitStack()
    marke = SCHLOSS_FRIST.set(frist)
    try:
        schloss = stapel.enter_context(HALTER.schloss(konto_id))
    finally:
        SCHLOSS_FRIST.reset(marke)
    with stapel:
        yield schloss


def konto_abgleichen(
    db: Session,
    konto: Konto,
    nur_posteingang: bool = False,
    *,
    nur_geaenderte: bool = False,
    bis: float | None = None,
    ab: str | None = None,
    schloss_frist: float | None = None,
) -> dict[str, Runde]:
    """Alle (oder nur den wichtigsten) Ordner eines Kontos abgleichen.

    ``schloss_frist``: so lange höchstens auf das Schloss des Postfachs warten,
    nur für diese Runde (das Nachholen im Takt wartet kurz). ⚠️ Nicht für das,
    was danach das Schloss neu nimmt (Regeln, Antworten auf Einladungen): Das
    behält die Frist des Aufrufers, sonst bliebe eine Regel für neue Post
    liegen, weil gerade jemand anderes das Postfach hält.

    ``ab``: erst bei diesem Ordner anfangen (``Runde.weiter_bei`` der Runde
    davor), für das Nachholen im Takt. Die Ordner davor, auch der
    Posteingang, kamen in der Runde davor dran; den Posteingang hält der
    gewöhnliche Takt aktuell. Gibt es den Ordner nicht mehr, von vorn.

    ``nur_geaenderte`` (Issue #35): der Posteingang immer, die übrigen
    abonnierten Ordner nur, wenn ``STATUS`` sagt, dass sich dort etwas getan
    hat. So bleiben auch Ordner aktuell, in die der Mailserver selbst
    einsortiert, ohne dass jede Runde jeden Ordner öffnet. ``bis`` begrenzt
    die Runde (``HINTERGRUND_RUNDE_SEKUNDEN``); was fehlt, holt die nächste.
    """

    ergebnis: dict[str, Runde] = {}
    with _schloss_nehmen(konto.id, schloss_frist) as schloss:
        # ⚠️ **Wartet die Anmeldewache auf einen Beweis, keine geparkte
        # Leitung** (20.12.2026): Über sie gelänge der Abgleich, ohne dass es
        # als Anmeldung zählt; die Pause des Servers stiege weiter, die Marke
        # bliebe, solange jemand klickt. Also frisch anmelden: Erfolg und
        # Absage zählen dann wie bis 0.40.3. Gilt für Takt, IDLE-Wache und
        # „Aktualisieren“ gleich, sie kommen alle hier durch.
        from . import anmeldewache

        if anmeldewache.wartet_auf_anmeldung(konto) and HALTER.verwerfen(konto.id):
            logger.info("A parked connection was dropped: the sign-in has to prove itself.")
        try:
            klient = imapdienst.fuer_konto(db, konto)
        except imapdienst.Verbindungsfehler as fehler:
            _stoerung_merken(db, konto, fehler)
            raise
        verbunden_seit = time.monotonic()
        # ⚠️ **Nur eine echte Anmeldung zählt** (``imap.anmeldung``): Eine
        # geliehene Leitung beweist nicht, dass der Server wieder annimmt, und
        # höbe sonst die Pause eines gestörten Servers auf. Ein Neuaufbau
        # unterwegs wird am Ende gemeldet, gelungen oder nicht.
        if imapdienst.anmeldung(klient) == "frisch":
            _stoerung_merken(db, konto, None)
        geliehen = klient
        try:
            _ordnerliste_nachziehen(klient, db, konto)
            ordner = [o for o in konto.ordner if o.waehlbar and o.abonniert]
            # Der Posteingang zuerst: Hört eine begrenzte Runde auf, dann
            # nicht ausgerechnet vor ihm.
            ordner.sort(key=lambda o: o.rolle != "posteingang")
            if nur_posteingang:
                ordner = [o for o in ordner if o.rolle == "posteingang"]
            if ab is not None:
                stelle = next((i for i, o in enumerate(ordner) if o.pfad == ab), 0)
                ordner = ordner[stelle:]
            # ⚠️ **Platz je Block nur, wenn jemand nachholt.** Den Rest einer
            # gekürzten Runde holt der Takt nach 10 s Ruhe; ist er abgeschaltet
            # (``NEXMAIL_TAKT_SEKUNDEN=0``), liest niemand den Vormerker, und
            # der Abruf der App oder ein neues Postfach liefe nach einem Block
            # aus. Dann bleibt es beim Platz an der Ordnergrenze.
            from . import takt  # kreisfrei erst hier

            je_block = takt.laeuft()
            for eintrag in ordner:
                # Vorher gemerkt: Nach dem Zurückrollen ist die Zeile abgelaufen.
                pfad = eintrag.pfad
                if bis is not None and ergebnis and time.monotonic() >= bis:
                    logger.info("A sync round stopped at its time limit before %s.", pfad)
                    # Die letzte Runde trägt es; der Takt fragt danach.
                    letzte = next(reversed(ergebnis.values()))
                    letzte.unfertig = True
                    letzte.weiter_bei = letzte.weiter_bei or pfad
                    break
                # ⚠️ **Eine begrenzte Runde macht nach dem Posteingang Platz**,
                # wenn jemand auf das Postfach wartet (15.12.2026): Wer eine
                # Mail öffnet, soll nicht hinter dem Blick über alle Ordner
                # stehen. Die nächste Runde macht weiter.
                if bis is not None and ergebnis and schloss.wird_gewartet():
                    logger.info("A sync round made way for a waiting request before %s.", pfad)
                    letzte = next(reversed(ergebnis.values()))
                    letzte.unfertig = True
                    letzte.platz_gemacht = True
                    letzte.weiter_bei = letzte.weiter_bei or pfad
                    break
                status = None
                if (
                    nur_geaenderte
                    and eintrag.rolle != "posteingang"
                    and imapdienst.status_verlaesslich(klient, pfad)
                ):
                    status = status_lesen(klient, pfad)
                    if not hat_sich_getan(eintrag, status):
                        continue
                # ⚠️ **Der Takt überspringt einen Posteingang, an dem sich
                # nichts getan hat** (20.12.2026), statt ihn alle zwei Minuten
                # ganz zu lesen: ``SEARCH ALL`` nennt jede UID (bei 50.000
                # Mails rund 300 kB), dazu die Flags der jüngsten 500. Nur
                # mit ``CONDSTORE`` (``unveraendert_seit_abgleich``) und nur
                # im schlichten Takt: Der Blick über alle Ordner, „Aktualisieren“
                # und das Öffnen gleichen weiter voll ab.
                stand = None
                if nur_posteingang and not nur_geaenderte and eintrag.rolle == "posteingang":
                    stand = stand_lesen(klient, pfad)
                    if unveraendert_seit_abgleich(eintrag, stand):
                        continue
                ordner_seit = time.monotonic()
                try:
                    ergebnis[pfad] = ordner_abgleichen(
                        klient, db, konto, eintrag, bis=bis, status=status, platz_je_block=je_block
                    )
                    if ergebnis[pfad].unfertig:
                        # Mitten im Ordner aufgehört: Dort geht es weiter.
                        ergebnis[pfad].weiter_bei = pfad
                    # Auch nach einer unfertigen Runde: Dann fehlen hier
                    # Zeilen, ``MESSAGES`` passt nicht, und die nächste gleicht ab.
                    if stand is not None:
                        _stand_merken(eintrag.id, stand)
                except Exception as fehler:  # noqa: BLE001
                    gescheitert = imapdienst.anmeldung(klient)
                    if isinstance(gescheitert, imapdienst.Verbindungsfehler):
                        # Die geparkte Leitung war tot und der Neuaufbau
                        # scheiterte: wie eine frische Anmeldung, die scheitert.
                        db.rollback()
                        raise gescheitert from fehler
                    # ⚠️ Ein Ordner, der klemmt, darf nicht den ganzen Abgleich
                    # abbrechen. Sonst hält ein einziger kaputter Ordner das
                    # Postfach dauerhaft leer.
                    #
                    # ⚠️ **Und er darf die folgenden nicht mitreißen.** Zwei
                    # Dinge können nach dem Fehler kaputt sein: die Sitzung
                    # (ein gescheitertes Festschreiben sperrt sie, bis jemand
                    # zurückrollt) und die Verbindung (bricht eine Antwort
                    # mittendrin ab, liegt ihr Rest noch in der Leitung, und
                    # der nächste Befehl liest ihn als Antwort). Issue #7:
                    # Nach INBOX scheiterten Trash, All Mail und Sent an den
                    # Resten der INBOX-Antwort, nicht an sich selbst.
                    db.rollback()
                    # ⚠️ **Mit beiden Dauern** (Issue #9). Gmail brach dort
                    # alle 15 bis 30 Minuten mit EOF ab, und ob das an der
                    # Länge der Verbindung hängt oder am Ordner, sagte das
                    # Protokoll nicht.
                    jetzt = time.monotonic()
                    logger.warning(
                        "Folder %s could not be synced after %.0f s, on a connection open "
                        "for %.0f s: %s",
                        pfad,
                        jetzt - ordner_seit,
                        jetzt - verbunden_seit,
                        fehler,
                    )
                    geheilt = _verbindung_heilen(db, konto, klient)
                    if geheilt is not klient:
                        verbunden_seit = time.monotonic()
                    klient = geheilt
            # ⚠️ **Eine tote Leitung ist keine fertige Runde.** Scheiterte der
            # Neuaufbau einer geparkten Leitung in einem Vorab-Blick (Liste,
            # STATUS), schluckt der den Fehler, und jeder Ordner sähe
            # „unverändert“ aus; ab einem Ordner ohne Posteingang käme kein
            # Abgleich mehr, der ihn bemerkte.
            gescheitert = imapdienst.anmeldung(geliehen)
            if isinstance(gescheitert, imapdienst.Verbindungsfehler):
                db.rollback()
                raise replace(gescheitert)
            konto.zuletzt_geprueft = utcnow()
            konto.letzter_fehler = ""
            konto.letzter_fehler_art = ""
            db.commit()
        finally:
            try:
                nachher = imapdienst.anmeldung(geliehen)
                if isinstance(nachher, imapdienst.Verbindungsfehler):
                    _stoerung_merken(db, konto, nachher)
                elif nachher == "neu":
                    _stoerung_merken(db, konto, None)
            finally:
                # Auch wenn das Melden scheitert (Sitzung nach einem
                # Datenbankfehler): die Leitung nie offen liegen lassen.
                try:
                    klient.logout()
                except Exception:  # noqa: BLE001
                    pass

    _neue_post_behandeln(db, konto, ergebnis)

    # ⚠️ **Nach allem anderen, im eigenen Faden** (15.12.2026): Die Texte der
    # neuesten Mails holen, damit sie sich sofort öffnen. Wer „Aktualisieren"
    # klickt, wartet nicht darauf.
    from . import vorladen  # kreisfrei erst hier

    vorladen.anstossen(konto.id)
    return ergebnis


def _neue_post_behandeln(
    db: Session, konto: Konto, ergebnis: dict[str, Runde], *, ganzes_postfach: bool = True
) -> None:
    """Was nach einer Runde mit neuer Post geschieht, gleich auf welchem Weg sie kam.

    ⚠️ **Eine Stelle für den Abgleich des Postfachs und für das Öffnen eines
    Ordners** (21.12.2026). Von 0.39.1 bis 0.41.0 tat das nur
    ``konto_abgleichen``: Post, die ``ordner_nachziehen`` holte, lief an
    Regeln, Antworten auf Einladungen und Mitteilung vorbei, und der Takt holte
    es nie nach, weil die Mail für ihn nicht mehr neu war.

    ``ganzes_postfach`` falsch (das Öffnen eines Ordners): Der erste Abgleich
    eines Postfachs meldet nichts, und ob er durch ist, entscheidet nur der
    Abgleich des ganzen Postfachs. Fiele die Marke schon beim Klick in einen
    Unterordner, wäre der erste Abgleich danach eine Meldung über den ganzen
    Posteingang.
    """
    # ⚠️ **Regeln laufen hier, nach dem Abgleich — und nur auf Neues.**
    # Innerhalb des Schlosses ginge es nicht: Eine Regel, die verschiebt,
    # braucht selbst eine IMAP-Verbindung, und die bekäme sie nicht (eine je
    # Postfach). Und nur auf Neues, weil eine Regel sonst bei jedem Abgleich
    # Post zurückschöbe, die jemand von Hand woandershin geräumt hat.
    #
    # ⚠️ **Und nie auf den Wiedervorlage-Ordner.** Was dort liegt, hat ein
    # Mensch bewusst weggelegt — auch von einem anderen Gerät aus, das legt
    # die Mail dort hinein, ohne dass nexmail sie vorher kannte. Für den
    # Abgleich ist sie dann „neu", und eine Regel schöbe die bewusste Ablage
    # beim nächsten Takt wieder heraus.
    from .wiedervorlage import ist_ordner as ist_wiedervorlage  # kreisfrei erst hier

    neue = [
        kennung
        for pfad, runde in ergebnis.items()
        if not ist_wiedervorlage(pfad, konto)
        for kennung in runde.neue_ids
    ]
    if neue:
        _regeln_laufen_lassen(db, konto, neue)

    # ⚠️ **Hier, nicht im Ordner-Abgleich.** Das Nachschlagen holt die Roh-Mail
    # ueber ``roh_holen``, und das nimmt sich das Schloss des Kontos — waehrend
    # des Abgleichs ist es noch belegt.
    _antworten_einsammeln(db, konto, neue)

    if ganzes_postfach or konto.erstabgleich_durch:
        _melden(db, konto, neue, ergebnis)

    # ⚠️ **Zuletzt, nach den Regeln.** Sonst lädt ein offenes Fenster eine
    # Liste, aus der die Regel die Mail gleich wieder herausräumt.
    if any(r.neu or r.nachgeholt or r.entfernt or r.geaendert for r in ergebnis.values()):
        ereignisse.melden(konto.benutzer_id)


def _antworten_einsammeln(db: Session, konto: Konto, kennungen: list[int]) -> None:
    """Antworten auf eigene Einladungen an den Terminen nachtragen.

    ⚠️ **Nur Mails mit Kalenderteil.** Ohne die Vorauswahl aus
    ``BODYSTRUCTURE`` muesste jede eingegangene Mail heruntergeladen werden,
    nur um nachzusehen.

    ⚠️ **Ein Fehlschlag darf den Abgleich nicht kosten.** Er laeuft am Ende
    einer Runde; eine kaputte Einladung darf nicht die ganze Runde umwerfen —
    dieselbe Lehre wie bei den Regeln daneben.
    """
    from . import terminantwort as antwortdienst

    for kennung in kennungen:
        nachricht = db.get(Nachricht, kennung)
        if nachricht is None or not nachricht.hat_kalender:
            continue
        try:
            roh = roh_holen(db, konto, nachricht)
            if roh:
                antwortdienst.verarbeiten(db, konto, nachricht, roh)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("A calendar reply could not be processed.")


def _melden(
    db: Session, konto: Konto, kennungen: list[int], ergebnis: dict[str, Runde]
) -> None:
    """Web Push, wenn wirklich neue Post da ist.

    ⚠️ **NACH den Regeln, und das ist der ganze Grund, warum es hier steht und
    nicht in ``ordner_abgleichen``.** Eine Regel raeumt Sekundenbruchteile
    spaeter ins Archiv oder in den Junk; wer davor meldet, sagt „neu im
    Posteingang" ueber eine Mail, die dort nie lag.

    ⚠️ **Beim ersten Abgleich eines Postfachs wird nichts gemeldet.** Da ist
    jede Mail neu — bei einem frisch eingerichteten Postfach mit
    achttausend Nachrichten waere das eine Meldung „8.000 neue Nachrichten"
    oder, ohne Buendelung, achttausend Meldungen. Die Marke wird auch dann
    gesetzt, wenn der Abgleich gar nichts brachte: Ein leeres Postfach ist
    danach genauso „bekannt" wie ein volles.

    ⚠️ **Und der erste Abgleich ist erst durch, wenn der Posteingang ganz da
    ist** (21.12.2026). Seit 0.39.1 kommt ein neues Postfach in begrenzten
    Runden; bis 0.41.0 fiel die Marke schon nach der ersten, und jede weitere
    Runde meldete ihren Teil des Bestands als neue Post.

    ⚠️ **Und jeder Fehler bleibt hier.** Eine misslungene Meldung darf keine
    Post aufhalten — dieselbe Haltung wie bei den Regeln daneben.
    """
    from . import push as pushdienst

    try:
        erstmalig = not konto.erstabgleich_durch
        if erstmalig:
            if _posteingang_ganz_da(db, konto, ergebnis):
                konto.erstabgleich_durch = True
                db.commit()
            return
        if not kennungen:
            return
        pushdienst.neue_mail_melden(
            db,
            konto,
            kennungen,
            {pfad for pfad, runde in ergebnis.items() if runde.neu_aufgebaut},
        )
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Push notification failed after a sync round.")


def _posteingang_ganz_da(db: Session, konto: Konto, ergebnis: dict[str, Runde]) -> bool:
    """Hat diese Runde den Posteingang bis zum Ende geholt?

    Ohne Posteingang gibt es nichts abzuwarten. Kam er in dieser Runde nicht
    dran (das Nachholen fängt bei einem späteren Ordner an) oder klemmte er,
    bleibt die Frage offen: Die nächste Runde, die ihn holt, beantwortet sie.
    """
    pfade = set(
        db.scalars(
            select(Ordner.pfad).where(Ordner.konto_id == konto.id, Ordner.rolle == "posteingang")
        )
    )
    if not pfade:
        return True
    runden = [runde for pfad, runde in ergebnis.items() if pfad in pfade]
    return bool(runden) and not any(runde.unfertig for runde in runden)


def _regeln_laufen_lassen(db: Session, konto: Konto, kennungen: list[int]) -> None:
    from ..models import Benutzer
    from . import regeln as regeldienst

    person = db.get(Benutzer, konto.benutzer_id)
    if person is None:
        return
    nachrichten = [n for n in (db.get(Nachricht, k) for k in kennungen) if n is not None]
    try:
        regeldienst.anwenden(db, person, nachrichten)
    except Exception as fehler:  # noqa: BLE001
        # ⚠️ Eine krumme Regel darf keine Post aufhalten. Der Abgleich ist an
        # dieser Stelle schon durch; was die Regel nicht schafft, bleibt eben
        # im Posteingang liegen.
        logger.warning("Rules could not be applied after sync: %s", fehler)
