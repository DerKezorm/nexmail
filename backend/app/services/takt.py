"""Der Takt — nexmail sieht von selbst nach neuer Post.

⚠️ **Kurz aufmachen, nicht offen halten.** ``IDLE`` wäre schneller, hielte
aber je Postfach eine Verbindung dauerhaft belegt — bei iCloud ist das die
einzige, die es überhaupt gibt, und jede Handlung des Betreibers müsste sie
erst unterbrechen. Der Takt macht die Verbindung auf, gleicht ab und legt
wieder auf; dieselbe Verbindung, die auch ein Klick auf „Aktualisieren"
benutzt, und dasselbe Schloss. Wer den Preis zahlen will, schaltet IDLE je
Postfach ein (``postfachwache.py``); der Takt läuft trotzdem als Netz darunter.

⚠️ **Daran ändern die warmen Verbindungen nichts (20.12.2026,
``NEXMAIL_IMAP_WARM_SEKUNDEN``).** Warm bleibt eine Verbindung nur eine Minute
nach der letzten Handlung eines Menschen, und nur unter dem Schloss; der Takt
benutzt eine solche, wenn er sie vorfindet, verlängert sie aber nicht. Im
Ruhezustand ist also weiter keine offen, und eine Handlung muss nichts
unterbrechen: Wer sie hält, hält auch das Schloss. Jede Leitung behält ihre
Fristen (``imap.ZEITGRENZE``, die Probe ``imap.PROBE_FRIST``), eine geparkte
trägt sich beim Leihen in ``VERBINDUNGEN_MERKEN`` ein, damit die Wache unten
auch sie kappen kann.

⚠️ **Jede Runde der Posteingang, alle ``ORDNER_BLICK_SEKUNDEN`` auch der Rest**
(Issue #35). Bis 0.39.0 holte der Takt nur den Posteingang, und der Kommentar
hier versprach, dass „alles andere“ beim Öffnen des Ordners kommt. Das war nie
gebaut: Ordner blieben leer, bis jemand „Aktualisieren“ klickte, und was der
Mailserver selbst in Unterordner sortierte, kam nie an. Jetzt fragt der Takt
die übrigen abonnierten Ordner mit ``STATUS`` (ohne sie zu öffnen) und gleicht
nur die ab, an denen sich etwas getan hat, begrenzt auf
``abgleich.HINTERGRUND_RUNDE_SEKUNDEN`` je Postfach.

⚠️ **Hört eine Runde an der Grenze auf, geht es ohne Wartezeit weiter**
(20.12.2026). Bis 0.40.3 hieß „die nächste Runde“ der nächste Takt: Beim ersten
Abgleich eines großen Postfachs arbeitete nexmail 30 Sekunden und wartete dann
90 (52.000 Mails in 21,5 Minuten, die meiste Zeit Leerlauf). Jetzt holt der
Takt die unfertigen Postfächer reihum in begrenzten Runden nach (``nachholen``),
mit einer Sekunde Pause dazwischen, und jede Runde fängt bei dem Ordner an, an
dem die davor aufhörte (``Runde.weiter_bei``), nicht wieder beim Posteingang.
Was dabei gilt:

* **Wer wartet, geht vor.** Eine begrenzte Runde macht nach jedem Block Platz,
  sobald jemand auf das Postfach wartet (``Kontoschloss.wird_gewartet``), nicht
  erst zwischen zwei Ordnern; ein Klick wartet also höchstens einen Block.
* **Platz gemacht ist nicht fertig, aber auch nicht eilig.** Danach geht es
  erst nach ``NACHHOLEN_RUHE_SEKUNDEN`` weiter, sonst stünde das Nachholen dem
  nächsten Klick gleich wieder im Weg.
* **Ohne Fortschritt hört es auf.** Holt ein Durchgang nichts und kommt keinen
  Ordner weiter, fällt das Postfach bis zum nächsten Takt heraus; ebenso eines,
  das scheitert, dessen Server ruht (``anmeldewache``) oder dessen Schloss
  ``NACHHOLEN_BESETZT_HOECHSTENS`` Mal in Folge besetzt war.
* **Nur wen es betrifft.** Eine begrenzte Runde außerhalb des Takts (der Abruf
  der App, ein neues Postfach) merkt nur ihr eigenes Postfach vor
  (``nachholen_vormerken``), nicht alle.

⚠️ **Ein Postfach, das klemmt, hält den Takt nicht auf.** Sonst bringt ein
falsch eingetragener Server alle anderen zum Stillstand.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import traceback
from dataclasses import dataclass

from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal
from ..models import Konto

logger = logging.getLogger("nexmail.takt")

_faden: threading.Thread | None = None
_halt = threading.Event()
#: Weckt den Takt vor der Zeit (``wecken``), etwa für ein neues Postfach.
_wecken = threading.Event()

_sicherungsfaden: threading.Thread | None = None
_sicherung_halt = threading.Event()

_versandfaden: threading.Thread | None = None
_versand_halt = threading.Event()
#: Weckt den Versandplan, damit er neu rechnet, wann das Nächste fällig ist (``versandplan_wecken``).
_versand_wecken = threading.Event()

_aufraeumfaden: threading.Thread | None = None
_aufraeumen_halt = threading.Event()

_wiedervorlagefaden: threading.Thread | None = None
_wiedervorlage_halt = threading.Event()

_kalenderfaden: threading.Thread | None = None
_kalender_halt = threading.Event()

_pushfaden: threading.Thread | None = None
_push_halt = threading.Event()

#: Wie lange der Versandplan höchstens schläft. Bis zum nächsten fälligen ``senden_ab`` schläft er nur so lange, wie
#: es dauert; diese Minute ist das Nachsehen, wenn nichts geplant ist.
VERSANDPLAN_NACHSEHEN_SEKUNDEN = 60

#: Die kürzeste Pause, wenn nach einer Runde noch etwas Fälliges liegt (es ließ sich nicht senden, oder es wurde
#: während der Runde fällig). Ein Eintrag, der jedes Mal scheitert, dreht so keine enge Schleife.
VERSANDPLAN_MINDESTPAUSE_SEKUNDEN = 1.0

#: Wie oft die verbundenen Kalender nachgesehen werden.
#: ⚠️ **Seltener als die Post.** Ein Termin, der zehn Minuten spaeter
#: erscheint, faellt niemandem auf; eine Mail schon. Und das ``ctag`` macht
#: einen Lauf ohne Aenderung fast kostenlos — aber „fast" mal sechzig
#: Kalender waere trotzdem dauernde Last fuer nichts.
KALENDER_TAKT_SEKUNDEN = 600

# --- Wache über den Takt (Issue #30) ---------------------------------------- #
#
# ⚠️ **Ein Takt, der hängt, wirft keine Ausnahme.** Gemeldet aus dem Betrieb
# (0.29.1, drei Postfächer bei einem Anbieter): Nach einer kurzen Störung beim
# Anbieter brauchte jedes Postfach eine halbe Stunde, danach kam acht Tage
# lang keine Runde mehr, ohne eine Zeile im Protokoll, und der Healthcheck
# blieb grün. ``_schleife`` fängt Ausnahmen; ein Aufruf, der nie zurückkehrt,
# hält jede weitere Runde auf, und niemand erfährt es. Drei Riegel dagegen:
#
# * Der Takt wartet höchstens ``TAKT_SCHLOSS_FRIST`` auf das Schloss eines
#   Postfachs (sonst wartet er ewig auf eine Anfrage, die selbst hängt).
# * Die Wache sieht jede Minute nach. Hängt ein Postfach länger als
#   ``HAENGT_NACH``, schreibt sie einmal, wo der Takt steht, und kappt seine
#   IMAP-Leitung; der Lesevorgang scheitert dann, und die Runde läuft weiter.
# * ``zustand`` sagt ``/api/health``, ob der Takt lebt. Ohne Lebenszeichen seit
#   ``STILL_NACH`` plus einem Takt meldet der Healthcheck 503, und Docker zeigt
#   den Container als „unhealthy".

#: So lange wartet der Takt auf das Schloss eines Postfachs, das gerade jemand
#: anderes hält. Danach lässt er es für diese Runde aus.
TAKT_SCHLOSS_FRIST = 300.0

#: Ab dieser Dauer an einem Postfach gilt der Takt als hängend. Eine Runde über
#: den Posteingang braucht gewöhnlich Sekunden; auch das erste Nachholen eines
#: großen Posteingangs verliert nichts, wenn es hier abreißt: Jeder Block ist
#: schon festgeschrieben, die nächste Runde macht dort weiter.
HAENGT_NACH = 1800.0

#: Wie oft die Wache nachsieht.
WACHE_SEKUNDEN = 60

#: Ohne Lebenszeichen so lange (plus ein Takt) heißt: der Takt steht.
#: ⚠️ Größer als ``HAENGT_NACH`` plus ``TAKT_SCHLOSS_FRIST``: Ein Postfach, das
#: die Wache gerade kappt, darf den Healthcheck nicht schon rot machen.
STILL_NACH = 3600.0

_wachfaden: threading.Thread | None = None

#: Letztes Lebenszeichen des Takts (Beginn einer Runde, jedes fertige Postfach,
#: Ende einer Runde), auf der Uhr ``uhr``.
_lebenszeichen: float | None = None
#: Das Postfach, an dem der Takt gerade arbeitet: (Adresse gekürzt, seit, Faden).
_postfach: tuple[str, float, int] | None = None
#: Die IMAP-Verbindungen, die der Takt für dieses Postfach geöffnet hat.
_offen: list = []
#: Wofür die Wache schon gemeldet hat, damit eine Stelle nur einmal im
#: Protokoll steht: ``seit`` des Postfachs bzw. das Lebenszeichen.
_gemeldet_postfach: float | None = None
_gemeldet_still: float | None = None


def uhr() -> float:
    return time.monotonic()


def _leben() -> None:
    global _lebenszeichen
    _lebenszeichen = uhr()


def _stapel(faden_id: int | None) -> str:
    """Wo ein Faden gerade steht — der Abzug, den es im Fall von Issue #30 nicht gab."""
    if faden_id is None:
        return "  (thread unknown)"
    rahmen = sys._current_frames().get(faden_id)  # noqa: SLF001
    if rahmen is None:
        return "  (thread not running)"
    return "".join(traceback.format_stack(rahmen)).rstrip()


def zustand() -> dict:
    """Für ``/api/health``: ``aus``, ``ok`` oder ``steht``, dazu das Alter des letzten Lebenszeichens.

    Ohne Datenbank, nur aus dem Arbeitsspeicher: Der Healthcheck soll auch bei
    einer langsamen Platte antworten.
    """
    takt = get_settings().takt_sekunden
    if takt <= 0:
        return {"abgleich": "aus", "letztes_lebenszeichen_vor": None}
    zeichen = _lebenszeichen
    vor = None if zeichen is None else max(0, int(uhr() - zeichen))
    if not laeuft():
        return {"abgleich": "steht", "letztes_lebenszeichen_vor": vor}
    if vor is not None and vor > STILL_NACH + takt:
        return {"abgleich": "steht", "letztes_lebenszeichen_vor": vor}
    return {"abgleich": "ok", "letztes_lebenszeichen_vor": vor}


def wache_runde() -> None:
    """Einmal nachsehen, ob der Takt hängt. Läuft im Faden der Wache, jede Minute."""
    global _gemeldet_postfach, _gemeldet_still

    from . import imap as imapdienst

    jetzt = uhr()
    postfach = _postfach
    if postfach is not None:
        adresse, seit, faden_id = postfach
        if jetzt - seit >= HAENGT_NACH:
            if _gemeldet_postfach != seit:
                _gemeldet_postfach = seit
                logger.warning(
                    "Background sync has been on %s for %.0f min without finishing; "
                    "its IMAP connection is cut now. Where it stands:\n%s",
                    adresse,
                    (jetzt - seit) / 60,
                    _stapel(faden_id),
                )
            for klient in list(_offen):
                imapdienst.leitung_kappen(klient)

    stand = zustand()
    if stand["abgleich"] == "steht":
        if _gemeldet_still != _lebenszeichen:
            _gemeldet_still = _lebenszeichen
            faden = _faden
            logger.error(
                "Background sync has stopped: no sign of life for %s s (thread %s). "
                "The healthcheck now reports it. Where it stands:\n%s",
                stand["letztes_lebenszeichen_vor"],
                "alive" if laeuft() else "gone",
                _stapel(faden.ident if faden is not None else None),
            )


def _wachschleife() -> None:
    while not _halt.wait(WACHE_SEKUNDEN):
        try:
            wache_runde()
        except Exception as fehler:  # noqa: BLE001
            # Die Wache darf nie sterben - sonst wacht niemand mehr.
            logger.warning("The background sync watch failed a round: %s", fehler)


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

    global _wachfaden

    _halt.clear()
    _leben()
    _faden = threading.Thread(target=_schleife, args=(takt,), name="nexmail-takt", daemon=True)
    _faden.start()
    # Die Wache hängt am Takt: Wer ihn abschaltet, braucht sie nicht.
    if _wachfaden is None or not _wachfaden.is_alive():
        _wachfaden = threading.Thread(target=_wachschleife, name="nexmail-takt-wache", daemon=True)
        _wachfaden.start()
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

    ⚠️ **Er schläft bis zum nächsten fälligen ``senden_ab``, nicht eine feste Minute** (20.12.2026). Mit dem festen
    Nachsehen ging „Senden rückholen“ mit 30 Sekunden erst nach 37 bis 76 Sekunden hinaus, eine Abwesenheitsnotiz oder
    eine geplante Mail bis zu einer Minute nach ihrer Zeit. Wer etwas mit ``senden_ab`` einreiht, weckt ihn
    (``versandplan_wecken``), damit er neu rechnet. In Ruhe wacht er wie bisher einmal je Minute auf. Die erste Runde
    kommt nach dem ersten Warten: Beim Start hat ``warteschlange_abarbeiten`` das Fällige schon geschickt.
    """
    from ..db import SessionLocal
    from . import senden as sendedienst

    pause = _versandpause(SessionLocal, sendedienst, senden=False)
    while not _versand_halt.is_set():
        _versand_wecken.wait(pause)
        if _versand_halt.is_set():
            return
        pause = _versandpause(SessionLocal, sendedienst, senden=True)


def _versandpause(sitzung_bauen, sendedienst, senden: bool) -> float:
    """Eine Runde des Versandplans (wenn ``senden``), dann: wie lange bis zur nächsten.

    ⚠️ **Die Sitzung ist vor dem Warten zu** (``with``): Sie hielte sonst bis zu einer Minute eine Verbindung.
    ⚠️ **Das Wecken wird vor der Abfrage gelöscht**, nicht danach: Wer zwischen Abfrage und Warten einreiht, weckt
    die nächste Runde, statt verloren zu gehen.
    """
    _versand_wecken.clear()
    try:
        with sitzung_bauen() as db:
            if senden:
                sendedienst.faellige_geplante(db)
            naechster = sendedienst.naechster_zeitpunkt(db)
    except Exception as fehler:  # noqa: BLE001
        # Der Faden darf nie sterben - sonst bleibt Geplantes still
        # liegen, und niemand merkt es vor dem Nachfragen des Empfaengers.
        logger.warning("The scheduled-send check failed a round: %s", fehler)
        return VERSANDPLAN_NACHSEHEN_SEKUNDEN
    if naechster is None:
        return VERSANDPLAN_NACHSEHEN_SEKUNDEN
    rest = (naechster - sendedienst.utcnow()).total_seconds()
    if rest <= 0:
        return VERSANDPLAN_MINDESTPAUSE_SEKUNDEN
    # Ein Hauch darüber: ``senden_ab <= jetzt`` soll beim Aufwachen schon gelten.
    return min(rest + 0.01, VERSANDPLAN_NACHSEHEN_SEKUNDEN)


def versandplan_wecken() -> None:
    """Der Versandplan soll neu rechnen: Es gibt ein neues oder geändertes ``senden_ab``. Kostet nichts, wenn der
    Faden nicht läuft."""
    _versand_wecken.set()


def versandplan_starten() -> None:
    global _versandfaden

    if _versandfaden is not None and _versandfaden.is_alive():
        return
    _versand_halt.clear()
    _versand_wecken.clear()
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
    _versand_wecken.set()
    _sicherung_halt.set()
    _halt.set()
    _wecken.set()


#: Wie oft der Takt auch die übrigen Ordner eines Postfachs ansieht (Issue #35).
ORDNER_BLICK_SEKUNDEN = 300.0

#: Je Postfach: ab wann (``time.monotonic()``) der nächste Blick fällig ist.
#: Nach einem Neustart sofort, ein Neustart kostet so einen Blick mehr.
_ordnerblick_faellig: dict[str, float] = {}

@dataclass
class Nachholen:
    """Was der Takt über ein unfertiges Postfach weiß."""

    #: Hier fängt der nächste Durchgang an (``Runde.weiter_bei``).
    weiter_bei: str | None = None
    #: Vorher nicht (``uhr()``): nach Platzmachen oder besetztem Schloss.
    nicht_vor: float = 0.0
    #: In Folge besetzt vorgefunden (``WartenFehler``).
    besetzt: int = 0


#: Postfächer, deren letzte begrenzte Runde aufhörte, bevor alles da war:
#: ``nachholen`` macht ohne Wartezeit weiter. Nur unter ``_unfertig_schloss``.
_unfertig: dict[str, Nachholen] = {}
_unfertig_schloss = threading.Lock()

#: Pause zwischen zwei Nachhol-Durchgängen: Darin kommt eine Handlung dran,
#: die auf das Schloss wartet.
NACHHOLEN_PAUSE_SEKUNDEN = 1.0

#: So lange wartet das Nachholen höchstens auf das Schloss eines Postfachs.
#: ⚠️ Kurz: Hält es jemand, ist das Postfach nach ``NACHHOLEN_RUHE_SEKUNDEN``
#: wieder dran, höchstens ``NACHHOLEN_BESETZT_HOECHSTENS`` Mal in Folge.
NACHHOLEN_SCHLOSS_FRIST = 5.0

#: So lange ruht das Nachholen eines Postfachs, nachdem es Platz gemacht hat
#: oder sein Schloss besetzt fand.
NACHHOLEN_RUHE_SEKUNDEN = 10.0

#: Nach so vielen besetzten Versuchen in Folge erst wieder mit dem Takt
#: (Import, Export: Sie halten das Schloss Minuten).
NACHHOLEN_BESETZT_HOECHSTENS = 3


def nachholen_vormerken(konto_id: str, runden: dict) -> None:
    """Ein Postfach, dessen begrenzte Runde außerhalb des Takts aufhörte, nachholen lassen.

    Nur dieses eine (``Nachholen``), und der Takt wacht dafür auf.
    """
    if _nachholen_merken(konto_id, runden, None):
        _wecken.set()


def _nachholen_merken(konto_id: str, runden: dict, vorher: Nachholen | None) -> bool:
    """Nach einer begrenzten Runde: weiter nachholen oder nicht. Wahr: vorgemerkt.

    ⚠️ **Ohne Fortschritt nicht noch einmal.** Fängt ein Durchgang dort an, wo
    der davor aufhörte, und hört wieder dort auf, ohne etwas zu holen (der
    Vorlauf frisst die ganze Zeit, ein Ordner klemmt), hülfe ein weiterer
    nicht: Er kostete eine Anmeldung und das Schloss, rund um die Uhr. Dann
    erst wieder mit dem Takt.
    """
    unfertig = [r for r in runden.values() if r.unfertig]
    if not unfertig:
        with _unfertig_schloss:
            _unfertig.pop(konto_id, None)
        return False
    weiter_bei = next((r.weiter_bei for r in unfertig if r.weiter_bei), None)
    platz = any(r.platz_gemacht for r in unfertig)
    geholt = sum(r.neu + r.nachgeholt for r in runden.values())
    if vorher is not None and not platz and not geholt and weiter_bei == vorher.weiter_bei:
        logger.info("Catching up stopped: a round got no further; the regular sync goes on.")
        with _unfertig_schloss:
            _unfertig.pop(konto_id, None)
        return False
    with _unfertig_schloss:
        _unfertig[konto_id] = Nachholen(
            weiter_bei=weiter_bei,
            nicht_vor=uhr() + NACHHOLEN_RUHE_SEKUNDEN if platz else 0.0,
        )
    return True


def _nachholen_bereit(jetzt: float) -> bool:
    with _unfertig_schloss:
        return any(e.nicht_vor <= jetzt for e in _unfertig.values())


def _naechstes_nachholen() -> float | None:
    with _unfertig_schloss:
        return min((e.nicht_vor for e in _unfertig.values()), default=None)


def _schleife(takt: int) -> None:
    # ⚠️ **Erst warten, dann arbeiten.** Beim Start läuft ohnehin schon genug
    # (Schemapflege, Warteschlange); ein Abgleich obendrauf verzögert die
    # erste Antwort des Servers.
    faellig = uhr() + takt
    while not _halt.is_set():
        jetzt = uhr()
        if jetzt < faellig and _nachholen_bereit(jetzt):
            # Nachholen bis zum nächsten Takt, Durchgang für Durchgang.
            try:
                einmal(nachholen=True)
            except Exception as fehler:  # noqa: BLE001
                logger.warning("A background catch-up round failed: %s", fehler)
                # ⚠️ **Scheitert der Durchgang als Ganzes** (die Datenbank
                # antwortet nicht), hat er keinen Eintrag geändert, und alle
                # wären gleich wieder fällig: eine Warnung je Sekunde. So ruhen
                # sie bis zum Takt, und es bleibt bei einer Zeile je Takt.
                with _unfertig_schloss:
                    for eintrag in _unfertig.values():
                        eintrag.nicht_vor = max(eintrag.nicht_vor, faellig)
            _leben()
            _halt.wait(NACHHOLEN_PAUSE_SEKUNDEN)
            continue
        # Warten bis zum Takt, oder bis ein ruhendes Postfach wieder dran ist,
        # oder bis jemand eines vormerkt (``_wecken``).
        bis = faellig
        naechstes = _naechstes_nachholen()
        if naechstes is not None and naechstes > jetzt:
            bis = min(bis, naechstes)
        _wecken.wait(max(0.0, bis - uhr()))
        _wecken.clear()
        if _halt.is_set():
            break
        if uhr() < faellig:
            continue
        try:
            einmal()
        except Exception as fehler:  # noqa: BLE001
            # Der Faden darf nie sterben - sonst hört nexmail still auf,
            # nach Post zu sehen, und niemand merkt es.
            logger.warning("A background sync round failed: %s", fehler)
        # ⚠️ **Der Takt zählt ab dem Ende der Runde**, wie bis 0.40.3: Nach
        # einer langen Runde (ein Import hält ein Schloss, ein Server
        # schweigt, viele Postfächer) kommt die nächste nicht ohne Pause.
        faellig = uhr() + takt
        # Auch nach einer gescheiterten Runde: Der Faden lebt, nur die Runde
        # ging schief. Steht er, kommt diese Zeile nie (Issue #30).
        _leben()


def einmal(nachholen: bool = False) -> dict[str, int]:
    """Eine Runde: jedes Postfach einmal, der Posteingang und, wenn fällig, der Rest.

    ``nachholen``: nur die unfertigen Postfächer (``_unfertig``), die jetzt dran
    sind, je eine begrenzte Runde ab ``Nachholen.weiter_bei``.
    """
    from . import abgleich
    from . import imap as imapdienst

    # ⚠️ **Frist und Verbindungsliste nur für die Dauer der Runde.** ``einmal``
    # läuft auch im Haupt-Faden (Tests, „Aktualisieren"); stehen gelassen,
    # wartete danach jede Anfrage dort nur noch fünf Minuten auf ein Schloss.
    # Das Nachholen wartet nur um das Schloss seiner Runde kurz
    # (``NACHHOLEN_SCHLOSS_FRIST`` an ``konto_abgleichen``), nicht für das,
    # was danach im selben Faden das Schloss neu nimmt.
    frist = abgleich.SCHLOSS_FRIST.set(TAKT_SCHLOSS_FRIST)
    merker = imapdienst.VERBINDUNGEN_MERKEN.set(_offen)
    _leben()
    try:
        return _runde(nachholen)
    finally:
        imapdienst.VERBINDUNGEN_MERKEN.reset(merker)
        abgleich.SCHLOSS_FRIST.reset(frist)


def _runde(nachholen: bool = False) -> dict[str, int]:
    global _postfach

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

        vorgemerkt: dict[str, Nachholen] = {}
        if nachholen:
            jetzt = uhr()
            with _unfertig_schloss:
                # Wer nicht mehr aktiv ist, fällt heraus.
                for weg in set(_unfertig) - {k.id for k in konten}:
                    _unfertig.pop(weg)
                vorgemerkt = {i: e for i, e in _unfertig.items() if e.nicht_vor <= jetzt}
            konten = [k for k in konten if k.id in vorgemerkt]
        for konto in konten:
            if _halt.is_set():
                break
            # ⚠️ **Ein markiertes Postfach nur noch stündlich**, nach einem
            # Neustart sofort einmal (``anmeldewache``). Bis 0.36.2 jedes Mal:
            # Ein Server, der ein falsches Passwort alle zwei Minuten sieht,
            # sperrt den Absender.
            if not anmeldewache.von_selbst_faellig(konto):
                if nachholen:
                    # Der Server ruht: Nachholen hieße, jede Sekunde nachzusehen,
                    # ob die Pause um ist. Der gewöhnliche Takt merkt es.
                    with _unfertig_schloss:
                        _unfertig.pop(konto.id, None)
                continue
            stand["postfaecher"] += 1
            # ⚠️ **Die Adresse VOR der Arbeit merken.** Wird das Postfach
            # waehrenddessen entfernt, ist die Sitzung nach dem gescheiterten
            # Schreibvorgang gesperrt — und dann wirft schon ``konto.adresse``
            # erneut, mitten im ``except``. Die Ausnahme reisst die ganze Runde
            # mit, samt aller uebrigen Postfaecher. Am 03.09.2026 aus dem
            # Betrieb gemeldet.
            adresse = konto.adresse
            _offen.clear()
            _postfach = (kurz(adresse), uhr(), threading.get_ident())
            try:
                blick = nachholen or time.monotonic() >= _ordnerblick_faellig.get(konto.id, 0.0)
                if blick:
                    vorher = vorgemerkt.get(konto.id)
                    runden = abgleich.konto_abgleichen(
                        db,
                        konto,
                        nur_geaenderte=True,
                        bis=time.monotonic() + abgleich.HINTERGRUND_RUNDE_SEKUNDEN,
                        ab=vorher.weiter_bei if vorher else None,
                        schloss_frist=NACHHOLEN_SCHLOSS_FRIST if nachholen else None,
                    )
                    unfertig = any(r.unfertig for r in runden.values())
                    _ordnerblick_faellig[konto.id] = (
                        0.0 if unfertig else time.monotonic() + ORDNER_BLICK_SEKUNDEN
                    )
                    _nachholen_merken(konto.id, runden, vorher)
                else:
                    runden = abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
                stand["neu"] += sum(r.neu for r in runden.values())
            except abgleich.WartenFehler:
                # Das Schloss hielt jemand anderes länger als die Frist; wer,
                # steht schon in der Zeile von ``Kontoschloss``. Nächste Runde.
                # Beim Nachholen bleibt das Postfach unfertig, aber erst nach
                # einer Ruhe wieder dran, und nur ein paar Mal in Folge: Ein
                # Import hält das Schloss Minuten.
                stand["gescheitert"] += 1
                db.rollback()
                logger.info("Background sync skipped %s: the mailbox stayed busy.", kurz(adresse))
                if nachholen:
                    with _unfertig_schloss:
                        eintrag = _unfertig.get(konto.id)
                        if eintrag is not None:
                            eintrag.besetzt += 1
                            eintrag.nicht_vor = uhr() + NACHHOLEN_RUHE_SEKUNDEN
                            if eintrag.besetzt >= NACHHOLEN_BESETZT_HOECHSTENS:
                                _unfertig.pop(konto.id)
            except Exception as fehler:  # noqa: BLE001
                stand["gescheitert"] += 1
                # ⚠️ Ein Postfach, das scheitert, fällt aus dem Nachholen bis
                # zum nächsten Takt: Sonst bestürmte nexmail den Server jede Sekunde.
                with _unfertig_schloss:
                    _unfertig.pop(konto.id, None)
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
            finally:
                _postfach = None
                _offen.clear()
                _leben()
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
    "wache_runde",
    "nachholen_vormerken",
    "wiedervorlage_starten",
    "zustand",
]
