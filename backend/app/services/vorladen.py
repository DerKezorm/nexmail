"""Die Texte der neuesten Mails vorladen, damit sie sich sofort öffnen.

Anlass (15.12.2026, gemeldet): „Das Öffnen von Mails dauert manchmal mehrere
Sekunden, in anderen Mail-Programmen ist das nicht so.“ Bis hierher holte
nexmail den Text einer Mail erst beim ersten Öffnen: eigene Verbindung samt
Anmeldung, und vorher Warten auf das Schloss des Postfachs, solange ein
Abgleich lief. Im Live-Protokoll standen dafür fünf bis neun Sekunden.

Jetzt holt der Server die Texte im Hintergrund nach jedem Abgleich, wie es
Outlook oder Apple Mail tun. Geöffnet wird dann aus der eigenen Datenbank.

⚠️ **Nur die neuesten, nur bis zu einer Größe.** Der Grundsatz „Kopfdaten
immer, Texte auf Abruf“ (``models.Nachricht``) bleibt für den Bestand: Wer
alles holte, hätte bei vierzigtausend Mails Gigabyte auf der Platte. Geholt
werden die jüngsten ``POSTEINGANG_ANZAHL`` je Posteingang und alles der
letzten ``TAGE`` Tage in den übrigen Ordnern, außer Papierkorb und Spam.
Größere Mails als ``MAX_GROESSE`` holt weiter erst das Öffnen.

⚠️ **Wer Zeit hat, macht Platz.** Das Vorladen stellt sich nicht an das
Schloss des Postfachs (``Kontoschloss.wenn_frei``), und es hört nach jeder
Mail auf, sobald jemand wartet (``wird_gewartet``). Den Rest holt die
nächste Runde.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..models import Konto, Nachricht, Ordner, utcnow
from . import abgleich
from . import imap as imapdienst

logger = logging.getLogger("nexmail.vorladen")

#: Ob nach einem Abgleich vorgeladen wird. Die Tests stellen es ab
#: (``conftest.py``): Ihre Doppelgänger zählen jeden Abruf mit.
AN = True

#: Größere Mails (``RFC822.SIZE``) holt erst das Öffnen.
MAX_GROESSE = 5 * 1024 * 1024
#: So viele der neuesten Mails je Posteingang, gleich wie alt.
POSTEINGANG_ANZAHL = 200
#: In den übrigen Ordnern: was so jung ist.
TAGE = 7
#: Diese Ordner nie: Was dort liegt, öffnet kaum jemand.
NICHT_IN = ("papierkorb", "junk")
#: Höchstens so lange hält eine Runde das Postfach.
SEKUNDEN = 20.0
#: Höchstens so viele Mails je Runde.
JE_RUNDE = 100

#: Mails, deren Abruf nichts brachte oder scheiterte: nicht in jeder Runde
#: wieder. Das Öffnen versucht es trotzdem.
_gescheitert: set[int] = set()
#: Postfächer, für die gerade eine Runde läuft.
_unterwegs: set[str] = set()
#: Einzelne Mails, die gerade vorgeladen werden (``einzeln_anstossen``).
_einzeln_unterwegs: set[int] = set()
_schloss = threading.Lock()


def kandidaten(db: Session, konto_id: str) -> list[int]:
    """Welche Mails dieses Postfachs vorgeladen werden, die neueste zuerst."""
    gefunden: dict[int, object] = {}
    eingaenge = db.scalars(
        select(Ordner.id).where(Ordner.konto_id == konto_id, Ordner.rolle == "posteingang")
    ).all()
    for ordner_id in eingaenge:
        juengste = db.execute(
            select(Nachricht.id, Nachricht.datum, Nachricht.koerper_geholt, Nachricht.groesse)
            .where(Nachricht.ordner_id == ordner_id)
            .order_by(Nachricht.datum.desc())
            .limit(POSTEINGANG_ANZAHL)
        ).all()
        for kennung, datum, geholt, groesse in juengste:
            if geholt is None and groesse <= MAX_GROESSE:
                gefunden[kennung] = datum

    seit = utcnow() - timedelta(days=TAGE)
    uebrige = db.execute(
        select(Nachricht.id, Nachricht.datum)
        .join(Ordner, Ordner.id == Nachricht.ordner_id)
        .where(
            Nachricht.konto_id == konto_id,
            Nachricht.koerper_geholt.is_(None),
            Nachricht.groesse <= MAX_GROESSE,
            Nachricht.datum >= seit,
            Ordner.rolle.not_in((*NICHT_IN, "posteingang")),
        )
        .order_by(Nachricht.datum.desc())
        .limit(JE_RUNDE)
    ).all()
    for kennung, datum in uebrige:
        gefunden[kennung] = datum

    reihe = sorted(
        (k for k in gefunden if k not in _gescheitert),
        key=lambda k: gefunden[k],
        reverse=True,
    )
    return reihe[:JE_RUNDE]


def holen(db: Session, konto: Konto, kennungen: list[int], *, anstellen: bool = False) -> int:
    """Die Texte dieser Mails holen, solange niemand wartet. Gibt die Zahl zurück.

    ``anstellen``: auf das Schloss warten (eine einzelne Mail, die gleich
    jemand öffnen will). Sonst nur, wenn es frei ist.
    """
    if not kennungen:
        return 0
    schloss = abgleich.HALTER.schloss(konto.id)
    if anstellen:
        schloss.__enter__()
    elif not schloss.wenn_frei():
        return 0
    geholt = 0
    ende = time.monotonic() + SEKUNDEN
    try:
        klient = imapdienst.fuer_konto(db, konto)
        try:
            gewaehlt = None
            for kennung in kennungen:
                if schloss.wird_gewartet() or time.monotonic() >= ende:
                    break
                nachricht = db.get(Nachricht, kennung)
                if nachricht is None or nachricht.koerper_geholt is not None:
                    continue
                pfad = nachricht.ordner.pfad
                try:
                    roh = abgleich.koerper_abrufen(klient, nachricht, waehlen=pfad != gewaehlt)
                except Exception as fehler:  # noqa: BLE001 - das Öffnen versucht es wieder
                    db.rollback()
                    _gescheitert.add(kennung)
                    logger.info("Preloading message %s failed: %s", kennung, type(fehler).__name__)
                    # Die Verbindung kann jetzt Reste in der Leitung haben.
                    break
                gewaehlt = pfad
                if roh:
                    # ⚠️ **Eine Mail, die sich nicht zerlegen lässt, hält die
                    # übrigen nicht auf** (20.12.2026). Bis dahin endete die
                    # ganze Runde an ihr, auch wenn die Leitung heil war: Die
                    # Antwort des Servers ist da vollständig gelesen.
                    #
                    # ⚠️ **Ein Datenbankfehler ist kein Fehler der Mail**
                    # („database is locked“, volle Platte): Er träfe jede
                    # weitere genauso, und gemerkt wären sie alle bis zum
                    # Neustart. Er geht hinaus wie in ``ordner_abgleichen``.
                    try:
                        abgleich.koerper_ablegen(db, nachricht, roh)
                    except SQLAlchemyError:
                        db.rollback()
                        raise
                    except Exception as fehler:  # noqa: BLE001 - das Öffnen versucht es wieder
                        db.rollback()
                        _gescheitert.add(kennung)
                        logger.info(
                            "Preloading message %s failed: %s", kennung, type(fehler).__name__
                        )
                        continue
                if nachricht.koerper_geholt is None:
                    _gescheitert.add(kennung)
                else:
                    geholt += 1
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass
    finally:
        schloss.__exit__(None, None, None)
    return geholt


def runde(db: Session, konto: Konto) -> int:
    """Eine Runde für ein Postfach: die Kandidaten holen, so weit es geht."""
    kennungen = kandidaten(db, konto.id)
    if not kennungen:
        return 0
    geholt = holen(db, konto, kennungen)
    if geholt:
        logger.info("Preloaded %s of %s messages.", geholt, len(kennungen))
    return geholt


def anstossen(konto_id: str) -> None:
    """Nach einem Abgleich eine Runde im eigenen Faden. Läuft schon eine: nichts."""
    if not AN:
        return
    with _schloss:
        if konto_id in _unterwegs:
            return
        _unterwegs.add(konto_id)

    def lauf() -> None:
        from ..db import SessionLocal

        try:
            with SessionLocal() as db:
                konto = db.get(Konto, konto_id)
                if konto is not None and konto.aktiv:
                    runde(db, konto)
        except Exception as fehler:  # noqa: BLE001 - niemand wartet darauf
            logger.info("Preloading did not finish: %s", type(fehler).__name__)
        finally:
            with _schloss:
                _unterwegs.discard(konto_id)

    abgleich._starten(lauf, "nexmail-vorladen")


def einzeln_anstossen(nachricht_id: int, konto_id: str) -> bool:
    """Eine Mail vorladen, die gleich jemand öffnen wird (die nächste der Liste).

    Falsch: Da ist nichts zu tun, oder es läuft schon. ⚠️ **Mit derselben
    Größengrenze:** Wer nur weiterblättert, soll keinen großen Anhang auf die
    Platte ziehen.
    """
    with _schloss:
        if nachricht_id in _einzeln_unterwegs:
            return False
        _einzeln_unterwegs.add(nachricht_id)

    def lauf() -> None:
        from ..db import SessionLocal

        token = abgleich.SCHLOSS_FRIST.set(abgleich.HINTERGRUND_FRIST)
        try:
            with SessionLocal() as db:
                konto = db.get(Konto, konto_id)
                if konto is not None and konto.aktiv:
                    holen(db, konto, [nachricht_id], anstellen=True)
        except Exception as fehler:  # noqa: BLE001 - das Öffnen versucht es wieder
            logger.info("Preloading message %s did not finish: %s", nachricht_id, type(fehler).__name__)
        finally:
            abgleich.SCHLOSS_FRIST.reset(token)
            with _schloss:
                _einzeln_unterwegs.discard(nachricht_id)

    abgleich._starten(lauf, "nexmail-vorladen-einzeln")
    return True
