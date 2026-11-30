"""Die Zahl am Aufgaben-Knopf: was heute fällig oder überfällig ist, aus allen Quellen der Aufgabenseite.

⚠️ **Dieselbe Menge wie die Ansicht „Heute und überfällig"** (gewünscht am 30.11.2026, Befund N1): Vorher zählte der
Knopf nur nexmails eigene Aufgaben aus Mails und zeigte 1, während in nextasks 17 offen waren. Jetzt zählt der
Server, damit Browser, iPhone und iPad dieselbe Zahl zeigen:

- **nextasks** wie ``sammlung=heute`` (``nextasksansicht._filter``): offen, fällig vor morgen im Tag des
  nextasks-Kontos, nur oberste Aufgaben, nur gewählte Listen.
- **Aufgaben aus Mails** (``Aufgabe``) wie die Liste ``GET /api/aufgaben``: offen, nicht nur gesendet, mit Datum bis
  heute; nexmails eigene nur, solange die eigene Liste an ist.

⚠️ **Nichts doppelt**: Antwortet nextasks, stehen dessen Aufgaben live da, und die Zeilen der Mails, die dorthin
gingen (``fern_art == "nextasks"``), fallen weg, wie in der Ansicht. Antwortet es nicht, zählen diese Zeilen mit
ihrem letzten Stand; die Zahl ist Beiwerk und darf an nextasks nicht scheitern.

⚠️ **„Heute" ist ein Tag**: im Tag des nextasks-Kontos, ohne nextasks in der Zeitzone der Anwendung. Fristen aus
Mails tragen Mitternacht UTC, also zählt ihr Datumsteil.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..meldung import Meldung
from ..models import Aufgabe, Benutzer
from . import nextasks, zeit
from . import nextasksansicht as ansicht


def _nextasks_heute(db: Session, person: Benutzer) -> tuple[int, tzinfo]:
    """Wie viele nextasks-Aufgaben die Ansicht „Heute und überfällig" zeigt, und der Tag, in dem sie rechnet."""
    v, zugang = ansicht.gebraucht(db, person)
    ohne = ansicht._ohne(v)  # noqa: SLF001 - derselbe Dienstkreis
    zone = ansicht._zeitzone(zugang)  # noqa: SLF001
    params = ansicht._filter("heute", zugang)  # noqa: SLF001
    params["limit"] = str(nextasks.SEITE)
    zahl = 0
    weiter = ""
    # ⚠️ Ein Deckel wie beim Lesen: Ein Cursor, der nie leer wird, liefe sonst ewig.
    for _ in range(nextasks.MAX_SEITEN):
        if weiter:
            params["cursor"] = weiter
        zeilen, weiter = nextasks.aufgaben_seite(zugang, params)
        zahl += sum(1 for z in zeilen if not z.get("parent_id") and ansicht._text(z.get("list_id")) not in ohne)  # noqa: SLF001
        if not weiter:
            break
    return zahl, zone


def faellig(db: Session, person: Benutzer) -> int:
    """Alle offenen Aufgaben, die heute fällig oder überfällig sind."""
    fern = 0
    live = False
    zone: tzinfo | None = None
    if ansicht.verbindung(db, person) is not None:
        try:
            fern, zone = _nextasks_heute(db, person)
            live = True
        except Meldung as fehler:
            ansicht.fehler_merken(db, person, fehler)
    if zone is None:
        zone = zeit.zone(zeit.zonenname_der_anwendung(db))
    morgen = datetime.now(zone).date() + timedelta(days=1)
    grenze = datetime(morgen.year, morgen.month, morgen.day, tzinfo=UTC)

    abfrage = (
        select(func.count())
        .select_from(Aufgabe)
        .where(
            Aufgabe.benutzer_id == person.id,
            Aufgabe.nur_gesendet.is_(False),
            Aufgabe.erledigt.is_(None),
            Aufgabe.faellig.is_not(None),
            Aufgabe.faellig < grenze,
        )
    )
    if not person.aufgaben_eigene:
        abfrage = abfrage.where(Aufgabe.fern_art != "")
    if live:
        abfrage = abfrage.where(Aufgabe.fern_art != "nextasks")
    return int(db.execute(abfrage).scalar_one()) + fern
