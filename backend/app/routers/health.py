"""Der Healthcheck.

Bewusst ohne Anmeldung und ohne Datenbankzugriff: Er beantwortet die Frage
"laeuft der Prozess und nimmt er Anfragen an". Wer ihn an die Datenbank
haengt, bekommt bei einer langsamen Platte einen neu startenden Container.

⚠️ **Und die Frage „holt nexmail noch Post“** (Issue #30). Bis 0.38.1 meldete
er „ok“, während der Takt acht Tage lang still stand. ``takt.zustand`` liest
nur den Arbeitsspeicher; steht der Takt, antwortet der Healthcheck mit 503,
und Docker zeigt den Container als „unhealthy“. Ist der Takt abgeschaltet
(``NEXMAIL_TAKT_SEKUNDEN=0``), zählt er nicht.
"""

from __future__ import annotations

from fastapi import APIRouter, Response
from pydantic import BaseModel

from .. import __version__
from ..services import takt

router = APIRouter(prefix="/api", tags=["health"])


#: Nach außen englisch, wie jede Meldung.
_WORT = {"ok": "ok", "aus": "off", "steht": "stalled"}


class Gesundheit(BaseModel):
    status: str
    version: str
    #: ``ok``, ``off`` (Takt abgeschaltet) oder ``stalled``.
    sync: str
    #: Sekunden seit dem letzten Lebenszeichen des Takts, ``None`` ohne Takt.
    sync_last_seen_seconds: int | None = None


@router.get("/health", response_model=Gesundheit)
def health(response: Response) -> Gesundheit:
    stand = takt.zustand()
    steht = stand["abgleich"] == "steht"
    if steht:
        response.status_code = 503
    return Gesundheit(
        status="sync_stalled" if steht else "ok",
        version=__version__,
        sync=_WORT[stand["abgleich"]],
        sync_last_seen_seconds=stand["letztes_lebenszeichen_vor"],
    )
