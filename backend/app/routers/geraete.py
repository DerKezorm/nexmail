"""Die Wege des Gerätemoduls ``geraete`` 0.1.0 (``vendor/nexgeraete``): iPhone, iPad und Mac koppeln und verwalten.

* ``GET /api/app/1/hello`` (seit 0.1.6): die erste Frage einer App, ohne Schlüssel. Das Modul antwortet, nexmail gibt
  nur Fassung, Anmeldewege und die Fähigkeiten des Servers (``hallo``); eingehängt am ``public_router`` von
  ``routers/app_kopplung``, weil die Fläche sonst überall einen Schlüssel verlangt.

* ``app_router`` (``/api/app/1``): Abholen mit QR-Code oder Code, weiteres Gerät über iCloud, Liste, Umbenennen,
  Trennen, Mitteilungen samt Arten je Gerät. nexmail hängt die Wege einzeln in seine Fläche (``routers/app1.py``,
  ``routers/app_kopplung.public_router``), die Wege der veröffentlichten App mit ihrer alten Antwortform in der
  Beschreibung; was die App ohne ``X-Nex-App`` schickt, beantwortet das Modul in nexmails alter Form (``mail``).
* ``browser_router`` (``/api``): ``/app-pairing``, ``/app-connect``, ``/app-devices``, ``/server/accounts/{id}/devices``
  (Betreiber); nur Browser-Sitzungen.

Uhr, Versand und der Haken nach dem Koppeln gehen über ``services/geraete_store`` (der Vertragsadapter ersetzt sie
dort).
"""

from __future__ import annotations

from fastapi import Request
from fastapi.routing import APIRoute

from ..config import get_settings
from ..deps import angemeldet, nur_betreiber
from ..services import anmeldebremse
from ..services import geraete_store as gs
from ..services import widget_push
from ..vendor.nexgeraete import api
from ..vendor.nexkonten import brake


def _absender(request: Request) -> str:
    """Die Adresse des Anfragenden hinter nexmails Proxys (``NEXMAIL_CLIENT_IP``), sonst leer: dann ein Topf."""
    return anmeldebremse.adresse_von(request)


def _adresse(_request: Request) -> str:
    """⚠️ **Die Einstellung geht vor** (Verwaltung › öffentliche Adresse): wer nexmail im Heimnetz über eine
    IP-Adresse aufruft, will der App trotzdem die Adresse mitgeben, unter der es auch unterwegs erreichbar ist."""
    from ..db import SessionLocal, einstellung_lesen
    from ..services import adresse as adressdienst

    with SessionLocal() as db:
        gespeichert = einstellung_lesen(db, "oeffentliche_adresse")
    return adressdienst.fuer_modul(gespeichert, get_settings().url_base)


#: Was jeder nexmail-Server jeder Person bietet. ``me`` nennt dazu, was an der Person hängt (``umformulieren``,
#: ``kurzfassung``); ``hello`` kennt noch keine Person und nennt nur diese plus ``push``.
#: ``todoapps``: Die Adressen für Todo-Apps gibt es. Ob die Person eine verbunden hat, sagt ``/task-apps``; verbunden
#: wird nur im Browser. ``aufgabenliste``: ``GET /tasks`` samt Abhaken, Entfernen und Abgleich. ``geraete``:
#: ``POST /devices`` holt einem weiteren Gerät des Kontos einen eigenen Schlüssel.
#: Seit der Funktionsrunde für nexmail-ios 1.3.0 (29.11.2026): ``favoriten`` (``GET``/``PUT /favorites``),
#: ``signaturen`` (``GET /signatures``), ``textvorlagen`` (``GET /text-templates``), ``abwesenheit`` (``/away``),
#: ``ordner_anlegen`` (``POST /accounts/{id}/folders``), ``drucken`` (``GET /messages/{id}/print``), ``kalender``
#: (``/calendars``, ``/calendar/events``, ``/nextime/…``), ``kontakte`` (``/contacts``, ``/address-books``,
#: ``/contacts/{id}/photo``), ``termin_aus_mail`` (``/messages/{id}/event-from-mail``). ``nexpaper`` hängt an der
#: Person und steht nur in ``me``.
#: Seit Befund N1 (30.11.2026): ``aufgaben_zahl`` (``GET /tasks/due-count``, offen und heute fällig oder überfällig
#: aus nextasks und den Aufgaben aus Mails, dieselbe Zahl wie am Knopf im Browser).
#: Seit Befund N2 (30.11.2026): ``nextasks_ansicht`` (``/nextasks/state``, ``/nextasks/lists``, ``/nextasks/tasks``,
#: ``PATCH /nextasks/tasks/{id}``), die nextasks-Aufgaben wie auf der Aufgabenseite im Browser.
#: Seit 0.37.0 (Pflegen in der App): ``signaturen_pflegen`` (``POST /signatures``, ``PUT``/``DELETE
#: /signatures/{id}``), ``textvorlagen_pflegen`` (dasselbe unter ``/text-templates``), ``ordner_pflegen`` (``PUT``/
#: ``DELETE /accounts/{k}/folders/{o}``, ``PUT …/role``), ``regel_aus_mail`` (``POST /rules``), ``kontakt_anlegen``
#: (``POST /contacts``), ``schlagworte_pflegen`` (``POST /labels``, ``PATCH``/``DELETE /labels/{id}``),
#: ``profilbild`` (``GET /avatars/{id}``).
GRUNDFAEHIGKEITEN = (
    "abbestellen",
    "abwesenheit",
    "aenderungen",
    "aufgaben_zahl",
    "aufgabenliste",
    "drucken",
    "endgueltig_loeschen",
    "favoriten",
    "geraete",
    # „Aus Immich“ unter ``/api/app/1/immich`` (Modul immich, ``routers/immich.py``): Dialog und Übernehmen, eingerichtet
    # wird im Browser. Ob die Person verbunden ist, sagt ``GET /api/app/1/immich``.
    "immich",
    "kalender",
    "kontakt_anlegen",
    "kontakte",
    "nextasks_ansicht",
    "ordner_anlegen",
    "ordner_pflegen",
    "profilbild",
    "regel_aus_mail",
    "schlagworte_pflegen",
    "signaturen",
    "signaturen_pflegen",
    "termin_aus_mail",
    "textvorlagen",
    "textvorlagen_pflegen",
    "todoapps",
    # ``GET /widget``: alles für die Widgets der App in einer Antwort (``services/widget_push.py``).
    "widget",
    "wiedervorlage",
)


def faehigkeiten_des_servers() -> list[str]:
    """Die Fähigkeiten ohne Person: die Grundliste, dazu ``push`` und ``widget_push``, wenn ein Relay eingestellt ist."""
    from ..services import push as pushdienst

    raus = list(GRUNDFAEHIGKEITEN)
    if pushdienst.relay_adresse():
        raus.append("push")
    raus += widget_push.WIDGETS.features()
    return raus


def hallo() -> api.NexgeraeteHello:
    """Was nexmail bei ``GET /api/app/1/hello`` neben ``app`` und ``pairing`` des Moduls sagt.

    ⚠️ **Anmeldewege wie auf der Anmeldeseite:** ``password``, solange Konten sich mit Passwort anmelden dürfen (ohne
    aktiven Anbieter immer), ``oidc``, sobald ein Anbieter an ist. Nur Wörter, nie Namen oder Adressen der Anbieter.
    """
    from .. import __version__
    from ..db import SessionLocal
    from .oidc import aktiver_anbieter, passwort_anmeldung_an

    with SessionLocal() as db:
        wege = []
        if passwort_anmeldung_an(db):
            wege.append("password")
        if aktiver_anbieter(db):
            wege.append("oidc")
    return api.NexgeraeteHello(version=__version__, sign_in=wege, features=faehigkeiten_des_servers())


app_router = api.app_router(
    config=gs.KONFIGURATION,
    store=gs.store_der_anfrage,
    brake=brake.BRAKE,
    on_paired=lambda inhaber, geraet: gs.nach_kopplung(inhaber, geraet),
    send=lambda url, rumpf: gs.senden(url, rumpf),
    sender=_absender,
    clock=lambda: gs.jetzt(),
    hello=hallo,
    widgets=widget_push.WIDGETS,
)

browser_router = api.browser_router(
    config=gs.KONFIGURATION,
    store=gs.store_der_anfrage,
    account=angemeldet,
    operator=nur_betreiber,
    account_id=lambda person: person.id,
    address=_adresse,
    send=lambda url, rumpf: gs.senden(url, rumpf),
    clock=lambda: gs.jetzt(),
)


def modulweg(pfad: str, methode: str) -> APIRoute:
    """Ein Weg des ``app_router`` (``pfad`` ohne ``/api/app/1``), um ihn in nexmails Fläche einzuhängen."""
    for route in app_router.routes:
        if isinstance(route, APIRoute) and route.path == f"/api/app/1{pfad}" and methode in route.methods:
            return route
    raise LookupError(f"{methode} {pfad} is no route of nexgeraete")


__all__ = ["GRUNDFAEHIGKEITEN", "app_router", "browser_router", "faehigkeiten_des_servers", "hallo", "modulweg"]
