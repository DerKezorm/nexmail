"""Die Wege des gemeinsamen Moduls immich: „Aus Immich“ an der Büroklammer des Verfassen-Fensters, für die Seite und
die iPhone-App.

- ``/api/immich/…`` mit der Sitzung des Browsers (``deps.angemeldet``), samt Verbinden und der Karte des Betreibers;
- ``/api/app/1/immich/…`` mit dem Schlüssel des Geräts (``deps.nur_geraet`` am Router, ``deps._sitzung`` trennt am
  Pfad), genannt in ``faehigkeiten`` und ``hello.features`` als ``immich``: nur Lesen, der Dialog und Übernehmen
  (Entscheidung 9: eingerichtet wird im Browser). Sie stehen nicht in ``app1.ZUGESAGT`` (``test_app_zusage``), wie
  die Wege von teilen in nextasks; der Vertrag des Moduls (``tests/neximmich``) hält sie fest.

Was sie tun, ist Sache des Moduls (``vendor/neximmich/api.py``); der Store über nexmails Tabellen ist
``services/immich_store.py``. ⚠️ **Eine Ablehnung hat die Form des Moduls** (``{"detail": {"code", "message", …}}``),
wie bei verbinden; die Oberfläche liest beide Formen über ``api.modulAnfrage``. Was nexmail selbst ablehnt (ein
fremdes Postfach, zu groß), kommt in nexmails Form (``MeldungHttp``) mit nexmails Kennungen.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from ..deps import DbSession, angemeldet
from ..models import Benutzer
from ..services.immich_store import anfrage_store, betrachter
from ..vendor.neximmich import api as immich_api

#: Die Körper des Moduls unter eigenen Namen in der Beschreibung, neben nexmails eigenen.
SCHEMA_NAMEN = {"KeyIn": "ImmichKeyIn", "SearchIn": "ImmichSearchIn", "TakeIn": "ImmichTakeIn", "AdminIn": "ImmichAdminIn"}
PRAEFIX = "/api/immich"
APP_PRAEFIX = "/api/app/1/immich"


def _wer(person: Annotated[Benutzer, Depends(angemeldet)], db: DbSession) -> Any:
    """Wer fragt; danach gibt die Sitzung der Anmeldung ihre Verbindung frei (``commit``, ohne Verfall der Objekte).
    ⚠️ Sonst hielte jede Anfrage sie, während das Modul auf Immich wartet, und Dutzende Vorschaubilder auf einmal
    leerten nexmails Pool (live am 02.12.2026, siehe ``services/immich_store.py``). Dieselbe Sitzung hängt auch an
    ``NUR_ANGEMELDET`` am Router; FastAPI gibt sie in einer Anfrage nur einmal aus."""
    wer = betrachter(person)
    db.commit()
    return wer


def browser_router() -> APIRouter:
    return immich_api.router(viewer=_wer, store=anfrage_store, prefix=PRAEFIX, setup=True, tags=["immich"],
                             schema_names=SCHEMA_NAMEN)


def app_router() -> APIRouter:
    return immich_api.router(viewer=_wer, store=anfrage_store, prefix=APP_PRAEFIX, setup=False, tags=["app"],
                             schema_names=SCHEMA_NAMEN)
