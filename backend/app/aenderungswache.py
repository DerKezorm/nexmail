"""Wessen Post hat dieser Commit geändert, und welches Gerät war es?

Für die Widgets der App (``services/widget_push.py``): Sie sollen hören, wenn
sich etwas ändert, das sie zeigen.

⚠️ **Am Commit, nicht an den Stellen im Code.** ``ereignisse.melden`` rufen nur
der Abgleich und das Verschieben; gelesen, markiert und gelöscht wird an vielen
Stellen, und jede vergessene wäre ein Widget, das stehen bleibt. Was sich
geändert hat, schreiben die Trigger aus ``services/aenderungen.py`` ohnehin in
``aenderung``, gleich ob der Browser, eine Regel, der Abgleich oder ein anderes
Mailprogramm dahintersteckt. Hier wird vor jedem Commit nachgesehen, was seit
dem letzten dazukam.

⚠️ **SQLite hat genau einen Schreiber.** Wer committen will, hält die
Schreibsperre; jede Nummer über dem letzten Stand stammt deshalb aus genau
diesem Vorgang. Daran hängt, dass das Gerät stimmt.

⚠️ **Das Gerät steht an der Sitzung der Datenbank** (``geraet_merken``, gerufen
von ``deps._geraet``), nicht in einer Kontextvariable: FastAPI führt Abhängigkeit
und Handler in verschiedenen Kontexten aus, die Variable käme nie an.

⚠️ **Kein Fehler hier darf einen Commit kosten.** Ein Widget, das zu spät
hört, ist ärgerlich; eine verlorene Handlung ist schlimmer.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger("nexmail.aenderungen")

_GERAET = "nexmail_geraet"
_VORHER = "nexmail_stand_vorher"

#: Wer es hören will: ``(benutzer, geraet)``; ``geraet`` ist ``None`` für Browser, Abgleich und Regeln.
MELDEN: list[Callable[[set[str], str | None], None]] = []

_schloss = threading.Lock()
#: Die höchste Nummer, die schon gemeldet ist. ``None``: noch nie nachgesehen (nach dem Start).
_stand: int | None = None


def geraet_merken(db: Session, geraet_id: str) -> None:
    """Ab hier handelt in dieser Sitzung der Datenbank ein gekoppeltes Gerät."""
    db.info[_GERAET] = geraet_id
    db.connection().info[_GERAET] = geraet_id


def _nachsehen(verbindung: Connection) -> None:
    global _stand
    roh = verbindung.connection.dbapi_connection
    # Ohne Schreiben kein offener Vorgang: Lesende Anfragen kosten hier nichts.
    if roh is None or not MELDEN or not roh.in_transaction:
        return
    zeiger = roh.cursor()
    try:
        zeile = zeiger.execute("SELECT seq FROM sqlite_sequence WHERE name = 'aenderung'").fetchone()
        jetzt = int(zeile[0]) if zeile else 0
        with _schloss:
            vorher = _stand
            if vorher == jetzt:
                return
            _stand = jetzt
        verbindung.info[_VORHER] = (vorher, jetzt)
        # Kleiner als bekannt heißt: eine Sicherung kam zurück. Dann gilt alles als neu.
        ab = vorher if vorher is not None and vorher < jetzt else 0
        benutzer = {z[0] for z in zeiger.execute("SELECT DISTINCT benutzer_id FROM aenderung WHERE seq > ?", (ab,))}
    finally:
        zeiger.close()
    if benutzer:
        for melden in list(MELDEN):
            melden(benutzer, verbindung.info.get(_GERAET))


def _vor_dem_commit(verbindung: Connection) -> None:
    try:
        verbindung.info.pop(_VORHER, None)
        _nachsehen(verbindung)
    except Exception:  # noqa: BLE001 - siehe oben
        logger.exception("Looking at what a commit changed failed")


def _zurueckgerollt(verbindung: Connection) -> None:
    """Scheitert der Commit selbst, vergibt SQLite dieselben Nummern noch einmal."""
    global _stand
    gemerkt = verbindung.info.pop(_VORHER, None)
    if gemerkt is None:
        return
    with _schloss:
        if _stand == gemerkt[1]:
            _stand = gemerkt[0]


def einrichten(engine: Engine, sitzungen: sessionmaker[Any]) -> None:
    """Einmal, gleich nach dem Anlegen der Engine (``db.py``)."""

    @event.listens_for(sitzungen, "after_begin")
    def _beginn(db: Session, _vorgang: Any, verbindung: Connection) -> None:
        # ⚠️ Auch ``None`` setzen: Die Verbindung kommt aus dem Vorrat und trüge sonst das Gerät der vorigen Anfrage.
        verbindung.info[_GERAET] = db.info.get(_GERAET)
        # Der vorige Commit dieser Verbindung ging durch; ein Zurückrollen ab hier betrifft ihn nicht mehr.
        verbindung.info.pop(_VORHER, None)

    event.listen(engine, "commit", _vor_dem_commit)
    event.listen(engine, "rollback", _zurueckgerollt)


def vergessen() -> None:
    """Wie nach einem Start (für die Tests, die die Datenbank leeren)."""
    global _stand
    with _schloss:
        _stand = None


__all__ = ["MELDEN", "einrichten", "geraet_merken", "vergessen"]
