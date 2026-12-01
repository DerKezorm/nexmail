"""Der Takt — nexmail sieht von selbst nach neuer Post.

⚠️ **Kurz aufmachen, nicht offen halten.** ``IDLE`` wäre schneller, hielte
aber je Postfach eine Verbindung dauerhaft belegt — bei iCloud ist das die
einzige, die es überhaupt gibt, und jede Handlung des Betreibers müsste sie
erst unterbrechen. Der Takt macht die Verbindung auf, gleicht ab und legt
wieder auf; dieselbe Verbindung, die auch ein Klick auf „Aktualisieren"
benutzt, und dasselbe Schloss. Wer den Preis zahlen will, schaltet IDLE je
Postfach ein (``postfachwache.py``); der Takt läuft trotzdem als Netz darunter.

⚠️ **Nur der Posteingang.** Ein voller Durchlauf über alle Ordner kostet bei
einem großen Postfach Sekunden — alle zwei Minuten wäre das eine dauerhafte
Last für nichts. Neue Post kommt in den Posteingang; alles andere holt der
Abgleich von Hand oder beim Öffnen des Ordners.

⚠️ **Ein Postfach, das klemmt, hält den Takt nicht auf.** Sonst bringt ein
falsch eingetragener Server alle anderen zum Stillstand.
"""

from __future__ import annotations

import logging
import threading

from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal
from ..models import Konto

logger = logging.getLogger("nexmail.takt")

_faden: threading.Thread | None = None
_halt = threading.Event()

_sicherungsfaden: threading.Thread | None = None
_sicherung_halt = threading.Event()

_versandfaden: threading.Thread | None = None
_versand_halt = threading.Event()

_aufraeumfaden: threading.Thread | None = None
_aufraeumen_halt = threading.Event()

_wiedervorlagefaden: threading.Thread | None = None
_wiedervorlage_halt = threading.Event()

_kalenderfaden: threading.Thread | None = None
_kalender_halt = threading.Event()

_pushfaden: threading.Thread | None = None
_push_halt = threading.Event()

#: Wie oft nach faelligen geplanten Sendungen gesehen wird. Eine Minute:
#: Der Zeitpunkt wird auf die Minute eingestellt - viel spaeter als eine
#: Minute darf „18:00" nicht hinausgehen.
VERSANDPLAN_NACHSEHEN_SEKUNDEN = 60

#: Wie oft die verbundenen Kalender nachgesehen werden.
#: ⚠️ **Seltener als die Post.** Ein Termin, der zehn Minuten spaeter
#: erscheint, faellt niemandem auf; eine Mail schon. Und das ``ctag`` macht
#: einen Lauf ohne Aenderung fast kostenlos — aber „fast" mal sechzig
#: Kalender waere trotzdem dauernde Last fuer nichts.
KALENDER_TAKT_SEKUNDEN = 600


def laeuft() -> bool:
    return _faden is not None and _faden.is_alive()


def starten() -> None:
    """Den Takt anwerfen. Bei ``takt_sekunden = 0`` passiert nichts."""
    global _faden

    takt = get_settings().takt_sekunden
    if takt <= 0:
        logger.info("Background sync is off (NEXMAIL_TAKT_SEKUNDEN=0).")
        return
    if laeuft():
        return

    _halt.clear()
    _faden = threading.Thread(target=_schleife, args=(takt,), name="nexmail-takt", daemon=True)
    _faden.start()
    logger.info("Background sync every %s seconds.", takt)


def _sicherungsschleife() -> None:
    """Der Zeitplan der Sicherungen (Modul sicherung, ``plan.run_job``): ein eigener Faden, jede Minute.

    ⚠️ **Bewusst nicht im Abgleich-Takt.** Der laesst sich mit ``NEXMAIL_TAKT_SEKUNDEN=0`` abschalten, und wer das
    tut, meint „nicht dauernd Post holen" — nicht „keine Sicherungen mehr".
    """
    from ..vendor import nexsicherung

    while not _sicherung_halt.wait(nexsicherung.plan.INTERVAL_SECONDS):
        try:
            if nexsicherung.plan.run_job():
                logger.info("A scheduled backup was made.")
        except Exception as fehler:  # noqa: BLE001
            logger.warning("The backup schedule failed a round: %s", fehler)


def sicherungsplan_starten() -> None:
    global _sicherungsfaden

    if _sicherungsfaden is not None and _sicherungsfaden.is_alive():
        return
    _sicherung_halt.clear()
    _sicherungsfaden = threading.Thread(
        target=_sicherungsschleife, name="nexmail-sicherungen", daemon=True
    )
    _sicherungsfaden.start()


def _versandschleife() -> None:
    """Der Versandplan — schickt Geplantes hinaus, sobald es faellig ist.

    ⚠️ **Ein eigener Faden, bewusst nicht im Abgleich-Takt.** Derselbe Grund
    wie beim Sicherungsplan: ``NEXMAIL_TAKT_SEKUNDEN=0`` heisst „nicht dauernd
    Post holen" - nicht „geplante Mails gehen nie hinaus". Hinge der Plan am
    Takt, laege eine fuer 18:00 geplante Mail am naechsten Morgen noch da.
    """
    from ..db import SessionLocal
    from . import senden as sendedienst

    while not _versand_halt.wait(VERSANDPLAN_NACHSEHEN_SEKUNDEN):
        try:
            with SessionLocal() as db:
                sendedienst.faellige_geplante(db)
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben - sonst bleibt Geplantes still
            # liegen, und niemand merkt es vor dem Nachfragen des Empfaengers.
            logger.warning("The scheduled-send check failed a round: %s", fehler)


def versandplan_starten() -> None:
    global _versandfaden

    if _versandfaden is not None and _versandfaden.is_alive():
        return
    _versand_halt.clear()
    _versandfaden = threading.Thread(
        target=_versandschleife, name="nexmail-versandplan", daemon=True
    )
    _versandfaden.start()


def _aufraeumschleife() -> None:
    """Papierkorb und Junk nach der eingestellten Aufbewahrung leeren.

    ⚠️ **Ein eigener Faden, bewusst nicht im Abgleich-Takt** — derselbe Grund
    wie beim Sicherungs- und Versandplan: ``NEXMAIL_TAKT_SEKUNDEN=0`` heisst
    „nicht dauernd Post holen", nicht „der Papierkorb waechst wieder ewig".
    Ob und wie oft je Benutzer geraeumt wird, entscheidet der Dienst selbst
    (hoechstens einmal am Tag, Merker ``aufraeumen_zuletzt``).
    """
    from . import aufraeumen

    while not _aufraeumen_halt.wait(aufraeumen.NACHSEHEN_SEKUNDEN):
        try:
            aufraeumen.runde()
            konten_endgueltig_loeschen()
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben - sonst hoert das Aufraeumen still
            # auf, und der Papierkorb waechst, obwohl eine Zahl eingestellt ist.
            logger.warning("The auto-clean check failed a round: %s", fehler)
        geraete_runde()


def geraete_runde() -> None:
    """geraete 0.1.1: Geräte, die 365 Tage nicht genutzt wurden, trennen (G27), und der stündliche Blick des Moduls
    updates (``look_once``, wie ``run_forever``): er fragt höchstens einmal am Tag und nur, solange ein Gerät eines
    Betreibers neue Versionen will (U24, G56). Jedes für sich abgesichert."""
    from . import aktualisierung, geraete_store

    try:
        weg = geraete_store.taeglich()
        if weg:
            logger.info("%s unused device(s) were disconnected.", weg)
    except Exception as fehler:  # noqa: BLE001
        logger.warning("The device sweep failed a round: %s", type(fehler).__name__)
    try:
        aktualisierung.im_hintergrund()
    except Exception as fehler:  # noqa: BLE001
        logger.warning("The update look failed a round: %s", type(fehler).__name__)


def konten_endgueltig_loeschen() -> list[str]:
    """konten 1.1.0: Konten, deren 30 Tage zum Zurueckholen um sind, endgueltig entfernen (``manage.purge_due``)."""
    from ..db import SessionLocal
    from ..vendor import nexkonten
    from . import konten_store

    with SessionLocal() as db:
        return [str(k) for k in nexkonten.manage.purge_due(konten_store.store_fuer(db))]


def aufraeumplan_starten() -> None:
    global _aufraeumfaden

    if _aufraeumfaden is not None and _aufraeumfaden.is_alive():
        return
    _aufraeumen_halt.clear()
    _aufraeumfaden = threading.Thread(
        target=_aufraeumschleife, name="nexmail-aufraeumen", daemon=True
    )
    _aufraeumfaden.start()


def _wiedervorlageschleife() -> None:
    """Die Wiedervorlage — legt Faelliges zurueck, sobald die Zeit da ist.

    ⚠️ **Ein eigener Faden, bewusst nicht im Abgleich-Takt.** Derselbe Grund
    wie beim Versandplan: ``NEXMAIL_TAKT_SEKUNDEN=0`` heisst „nicht dauernd
    Post holen" — nicht „weggelegte Mails kommen nie zurueck". Hinge das
    Aufwachen am Takt, laege eine fuer 18:00 weggelegte Mail am naechsten
    Morgen noch im Wiedervorlage-Ordner.
    """
    from . import wiedervorlage

    while not _wiedervorlage_halt.wait(wiedervorlage.NACHSEHEN_SEKUNDEN):
        try:
            wiedervorlage.runde()
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben - sonst wacht nichts mehr auf, und
            # niemand merkt es, bis eine Mail zu spaet wieder auffaellt.
            logger.warning("The snooze check failed a round: %s", fehler)


def wiedervorlage_starten() -> None:
    global _wiedervorlagefaden

    if _wiedervorlagefaden is not None and _wiedervorlagefaden.is_alive():
        return
    _wiedervorlage_halt.clear()
    _wiedervorlagefaden = threading.Thread(
        target=_wiedervorlageschleife, name="nexmail-wiedervorlage", daemon=True
    )
    _wiedervorlagefaden.start()


def kalender_starten() -> None:
    """Die verbundenen Kalender im Takt nachsehen.

    ⚠️ **Ein eigener Faden, nicht am Post-Takt.** Wer den mit
    ``NEXMAIL_TAKT_SEKUNDEN=0`` abschaltet, meint „nicht dauernd Post holen",
    nicht „meine Kalender einfrieren" — dieselbe Ueberlegung wie beim
    Sicherungsplan.
    """
    global _kalenderfaden

    if _kalenderfaden is not None and _kalenderfaden.is_alive():
        return
    _kalender_halt.clear()
    _kalenderfaden = threading.Thread(
        target=_kalenderschleife, name="nexmail-kalender", daemon=True
    )
    _kalenderfaden.start()


def kalender_runde(db) -> None:
    """Kalender und Adressbücher jedes Benutzers einmal.

    ⚠️ **Die Bücher hängen am Kalender-Takt, nicht am Post-Takt**, aus
    demselben Grund wie die Kalender: Wer die Post abschaltet, meint nicht
    seine Kontakte. Ein eigener Faden dafür wäre ein dritter Faden für
    dieselbe Sorte Arbeit. Erst die Liste, dann die Arbeit; ein Buch, das
    klemmt, hält weder die anderen noch die Kalender auf.
    """
    from ..models import Benutzer, konto_drin
    from .adressbuchabgleich import alle_abgleichen as buecher_abgleichen
    from .kalenderabgleich import alle_abgleichen

    # konten 1.1.0 (E38): ein gesperrtes oder geloeschtes Konto wird nicht abgeglichen; zurueckgeholt laeuft es mit
    # der naechsten Runde wieder an.
    for person in list(db.scalars(select(Benutzer).where(konto_drin()))):
        alle_abgleichen(db, person)
        buecher_abgleichen(db, person)

    # ⚠️ **Die Todo-Apps auch hier**, aus demselben Grund: Ein erledigter
    # Haken auf dem Telefon soll ankommen, auch wenn niemand die Post holt.
    # Zehn Minuten reichen; beim Oeffnen der Aufgabenliste wird zusaetzlich
    # nachgesehen.
    from .aufgabenziele import alle_abgleichen as aufgaben_abgleichen

    aufgaben_abgleichen(db)


def _kalenderschleife() -> None:
    while not _kalender_halt.wait(KALENDER_TAKT_SEKUNDEN):
        try:
            with SessionLocal() as db:
                kalender_runde(db)
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben — sonst hoert nexmail still auf,
            # nach Terminen zu sehen, und niemand merkt es.
            logger.warning("A calendar sync round failed: %s", fehler)


def push_starten() -> None:
    """Faellige Terminerinnerungen an angemeldete Geraete schicken.

    ⚠️ **Ein eigener Faden, und der engste von allen** (eine Minute). Eine
    Erinnerung „fuenf Minuten vorher" bei einem Nachsehen alle zehn Minuten
    kaeme im schlechtesten Fall **nach** dem Termin — und damit waere die
    ganze Funktion wertlos. Er kostet trotzdem fast nichts: Wer kein Geraet
    angemeldet hat, wird uebersprungen, bevor irgendetwas gerechnet wird.

    ⚠️ **Nicht am Kalender-Takt.** Der sieht alle zehn Minuten beim fremden
    Server nach, was es Neues gibt; das hier feuert, was laengst in der
    Datenbank steht. Zwei verschiedene Fragen, zwei Frequenzen.
    """
    global _pushfaden

    if _pushfaden is not None and _pushfaden.is_alive():
        return
    _push_halt.clear()
    _pushfaden = threading.Thread(target=_pushschleife, name="nexmail-push", daemon=True)
    _pushfaden.start()


def _pushschleife() -> None:
    from . import push

    while not _push_halt.wait(push.NACHSEHEN_SEKUNDEN):
        try:
            # Die Outbox der Systemmails (Mailmodul) im selben Minutentakt: Versuche nach 1, 5, 15, 60, 180 Minuten.
            from . import post_store

            post_store.abarbeiten()
        except Exception as fehler:  # noqa: BLE001
            logger.warning("A round of the mail outbox failed: %s", fehler)
        try:
            push.erinnerungen_runde()
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben — sonst hoeren die Meldungen still
            # auf, und man merkt es erst an einem verpassten Termin.
            logger.warning("A push round failed: %s", fehler)


def anhalten() -> None:
    _push_halt.set()
    _kalender_halt.set()
    _wiedervorlage_halt.set()
    _aufraeumen_halt.set()
    _versand_halt.set()
    _sicherung_halt.set()
    _halt.set()


def _schleife(takt: int) -> None:
    # ⚠️ **Erst warten, dann arbeiten.** Beim Start läuft ohnehin schon genug
    # (Schemapflege, Warteschlange); ein Abgleich obendrauf verzögert die
    # erste Antwort des Servers.
    while not _halt.wait(takt):
        try:
            einmal()
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben - sonst hört nexmail still auf,
            # nach Post zu sehen, und niemand merkt es.
            logger.warning("A background sync round failed: %s", fehler)


def einmal() -> dict[str, int]:
    """Eine Runde: jedes Postfach einmal, nur der Posteingang."""
    from . import abgleich

    from . import protokoll

    from . import imap as imapdienst
    from .protokoll import adresse_kuerzen as kurz

    stand = {"postfaecher": 0, "neu": 0, "gescheitert": 0}
    with SessionLocal() as db:
        # ⚠️ **Hier läuft die Selbstabschaltung der Protokollstufe.** Sie
        # braucht einen regelmäßigen Puls; einen eigenen Faden dafür wäre ein
        # zweiter, der dasselbe tut.
        protokoll.ablauf_pruefen(db)

        # konten 1.1.0 (E38): die Postfaecher eines gesperrten oder geloeschten Kontos halten an, bis es zurueck ist.
        from ..models import Benutzer, konto_drin

        konten = (
            db.execute(
                select(Konto)
                .join(Benutzer, Konto.benutzer_id == Benutzer.id)
                .where(Konto.aktiv.is_(True), konto_drin())
            )
            .scalars()
            .all()
        )
        from . import anmeldewache

        for konto in konten:
            if _halt.is_set():
                break
            # ⚠️ **Ein markiertes Postfach nur noch stündlich**, nach einem
            # Neustart sofort einmal (``anmeldewache``). Bis 0.36.2 jedes Mal:
            # Ein Server, der ein falsches Passwort alle zwei Minuten sieht,
            # sperrt den Absender.
            if not anmeldewache.von_selbst_faellig(konto):
                continue
            stand["postfaecher"] += 1
            # ⚠️ **Die Adresse VOR der Arbeit merken.** Wird das Postfach
            # waehrenddessen entfernt, ist die Sitzung nach dem gescheiterten
            # Schreibvorgang gesperrt — und dann wirft schon ``konto.adresse``
            # erneut, mitten im ``except``. Die Ausnahme reisst die ganze Runde
            # mit, samt aller uebrigen Postfaecher. Am 03.09.2026 aus dem
            # Betrieb gemeldet.
            adresse = konto.adresse
            try:
                runden = abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
                stand["neu"] += sum(r.neu for r in runden.values())
            except Exception as fehler:  # noqa: BLE001
                stand["gescheitert"] += 1
                # Erst zurueckrollen, dann berichten: Sonst laeuft schon die
                # naechste Abfrage in dieselbe gesperrte Sitzung.
                db.rollback()
                # ⚠️ **Ein abgewiesenes Passwort ist etwas anderes als ein
                # Fehler im Programm.** Bis zum 03.09.2026 ging beides als INFO
                # mit demselben Satz hinaus. In der Protokolldatei stand
                # deshalb neun Mal ``module 'app.services.imap' has no
                # attribute 'ANMELDUNG'`` — ein ``AttributeError`` — neben 139
                # abgewiesenen Anmeldungen, ohne Rueckverfolg und ohne dass
                # irgendetwas ihn von einem Betriebszustand unterschied.
                #
                # Unterschieden wird an der Ausnahmeart, nicht am Text: Was
                # ``imap`` selbst als Verbindungsfehler meldet, ist erwartet.
                # Alles andere ist unerwartet und bekommt seinen Rueckverfolg.
                if isinstance(fehler, imapdienst.Verbindungsfehler):
                    # ``roh`` dazu: Der Satz allein sagt bei jedem ``OSError`` „nimmt
                    # keine Verbindung an", auch bei einem Reset mitten im Gespräch.
                    logger.info(
                        "Background sync skipped %s: %s (%s)", kurz(adresse), fehler, fehler.roh
                    )
                else:
                    logger.exception(
                        "Background sync hit an unexpected error on %s.", kurz(adresse)
                    )
    if stand["neu"]:
        logger.info("Background sync brought %s new message(s).", stand["neu"])
    return stand


__all__ = [
    "anhalten",
    "aufraeumplan_starten",
    "einmal",
    "laeuft",
    "push_starten",
    "starten",
    "versandplan_starten",
    "wiedervorlage_starten",
]
