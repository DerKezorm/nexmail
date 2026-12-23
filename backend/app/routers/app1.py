"""Die Fläche der eigenen iPhone-App: ``/api/app/1``.

⚠️ **Ein Versprechen, aber nur an die eigene App.** Die App im App Store und die
selbst betriebenen Server werden nie gleichzeitig aktualisiert. Deshalb spricht
sie nicht mit dem Innenteil unter ``/api/…``, und ``/api/v1`` liest nur Kopfdaten.
Solange ``app/1`` in der Adresse steht, bricht hier nichts; muss etwas brechen,
entsteht ``/api/app/2`` daneben. Die Wächter stehen in
``tests/test_app_zusage.py`` und ``tests/app1_abdruck.json``, der Vertrag in
``nexmail-ios/docs/vertrag-block1.md``.

⚠️ **Die Handler sind dieselben wie im Browser**, ein zweites Mal registriert
(``_zweitschrift``). Rechte, Besitzprüfung, Riegel und Fehler gelten dadurch
genau wie dort. Antwortform und Statuscode werden aus der Originalroute
übernommen, nicht abgeschrieben. Die Feldnamen sind deshalb die der Oberfläche.

⚠️ **Wer fragt, entscheidet ``deps._sitzung`` am Pfad:** Hier zählt nur die
Kopfzeile, außerhalb nur das Cookie. Die Handler merken davon nichts.

⚠️ **Hier hängt nichts ewig.** Die ``AppFristMiddleware`` setzt Fristen für das
Schloss eines Postfachs und den ersten Abruf einer Mail; danach kommt 503 samt
``Retry-After`` (``abgleich.WartenFehler``), und die App versucht es wieder.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import __version__
from ..deps import AktiveSitzung, AngemeldeterBenutzer, DbSession
from ..meldung import MeldungHttp
from ..models import Nachricht
from ..services import abgleich, aenderungen, aliase as aliasdienst
from ..services import geraete_store, kidienst, verbinden_store, widget_push
from ..services import konten as kontendienst
from ..vendor import nexverbinden
from ..vendor.nexgeraete import Caller, DeviceRefused, api, forms
from ..vendor.nexgeraete import push as geraetepush
from . import geraete as geraetewege
from . import auth as authwege
from . import (
    absenderbild,
    abwesenheit,
    adressbuecher,
    app_kopplung,
    aufgaben,
    aufgabenziele,
    favoriten,
    kalender,
    ki,
    kontakte,
    konten,
    nachrichten,
    regeln,
    schlagworte,
    suche,
    termine,
    verfassen,
)
from . import nexpaper as nexpaperwege
from . import nextasksansicht as nextaskswege
from . import nextime as nextimewege
from .auth import _reihenfolge_lesen

router = APIRouter(prefix="/api/app/1", tags=["app"])


def _zweitschrift(
    pfad: str, quelle: APIRouter, endpoint: Any, methode: str, summary: str
) -> None:
    """Denselben Handler noch einmal eintragen, mit Form und Wachen des Originals."""
    for route in quelle.routes:
        if isinstance(route, APIRoute) and route.endpoint is endpoint and methode in route.methods:
            router.add_api_route(
                pfad,
                endpoint,
                methods=[methode],
                response_model=route.response_model,
                status_code=route.status_code,
                responses=route.responses,
                dependencies=list(route.dependencies),
                summary=summary,
                description=f"Same as `{methode} {route.path}` in the web interface.",
            )
            return
    raise LookupError(f"{endpoint.__name__} ({methode}) is not registered on {quelle.prefix}")


# --- Wer bin ich ----------------------------------------------------------- #


class AppKonto(BaseModel):
    id: str
    name: str
    benutzername: str
    betreiber: bool


class AppAlias(BaseModel):
    adresse: str
    name: str = ""


class AppPostfach(BaseModel):
    id: str
    anzeigename: str
    adresse: str
    farbe: int
    #: Seit 24.11.2026: gewählte Farbe wie in nextasks (Name oder ``#rrggbb``),
    #: leer = ``farbe``; Symbol aus nextasks' Liste, leer = Punkt. Neu dazu,
    #: ``farbe`` bleibt.
    farbton: str = ""
    symbol: str = ""
    #: ``anmeldung``, wenn der Mailserver die Zugangsdaten ablehnt.
    stoerung: str = ""
    tags: list[str] = []
    aliase: list[AppAlias] = []


class AppGeraet(BaseModel):
    id: str
    name: str


class AppSelbstauskunft(BaseModel):
    version: str
    konto: AppKonto
    postfaecher: list[AppPostfach]
    geraet: AppGeraet
    #: Was dieser Server dieser Person gerade anbietet. Fehlt ein Wort, zeigt
    #: die App den Knopf nicht. Ein älterer Server kennt es nicht und nennt es
    #: nicht; das bricht nichts.
    faehigkeiten: list[str]
    #: geraete 0.1.0 (``api.me_fields``), neu dazu: das Konto (Name, Benutzername, Mail, Bild, Betreiber), dieses
    #: Gerät in der Form der Liste und ob Mitteilungen hinausgehen können. Die Felder von vorher bleiben.
    account: dict[str, Any] | None = None
    device: dict[str, Any] | None = None
    offers: dict[str, Any] | None = None
    #: Seit der Funktionsrunde (nexmail-ios 1.3.0): die eigene Reihenfolge der Gruppen-Reiter, wie
    #: ``GET /api/auth/ich`` sie nennt (Schlagworte); leer heißt: wie die Postfächer stehen.
    gruppen_reihenfolge: list[str] = []


def _nexpaper_verbunden(db: DbSession, person) -> bool:
    """Dieselbe Frage wie die Karte in ``GET /api/connect/partners``: steht ``nexpaper`` dort auf ``connected``?"""
    karten = nexverbinden.views(
        verbinden_store.CONFIG, verbinden_store.store_fuer(db), person.id, datetime.now(UTC)
    )
    return any(k.get("partner") == "nexpaper" and k.get("state") == "connected" for k in karten)


def _faehigkeiten(db: DbSession, person) -> list[str]:
    """Die Fähigkeiten des Servers (``geraete.faehigkeiten_des_servers``, auch in ``hello``), dazu was an der Person
    hängt: ``umformulieren``, ``kurzfassung`` und ``nexpaper`` (Anhang als Dokument, ``/nexpaper/vaults``), wenn die
    Person nexpaper per Klick verbunden hat."""
    raus = geraetewege.faehigkeiten_des_servers()
    if kidienst.erlaubt_fuer(db, person) and person.ki_aktiv:
        raus.append("umformulieren")
    if kidienst.fremde_post_fuer(db, person):
        raus.append("kurzfassung")
    if _nexpaper_verbunden(db, person):
        raus.append("nexpaper")
    return raus


@router.get("/me", response_model=AppSelbstauskunft, summary="Who am I, and what can this server do")
def selbstauskunft(
    person: AngemeldeterBenutzer, sitzung: AktiveSitzung, db: DbSession, request: Request
) -> AppSelbstauskunft:
    """Der erste Aufruf der App. Ein nexmail ohne diese Fläche antwortet 404."""
    neu = api.me_fields(geraete_store.KONFIGURATION, geraete_store.aufrufer(request))
    return AppSelbstauskunft(
        version=__version__,
        konto=AppKonto(
            id=person.id,
            name=person.anzeigename or person.benutzername,
            benutzername=person.benutzername,
            betreiber=person.ist_betreiber,
        ),
        postfaecher=[
            AppPostfach(
                id=k.id,
                anzeigename=k.anzeigename,
                adresse=k.adresse,
                farbe=k.farbe,
                farbton=k.farbton or "",
                symbol=k.symbol or "",
                stoerung=k.stoerung or "",
                tags=kontendienst.tags_lesen(k),
                aliase=[AppAlias(adresse=a.adresse, name=a.name) for a in aliasdienst.lesen(k)],
            )
            for k in kontendienst.meine(db, person)
        ],
        geraet=AppGeraet(id=sitzung.id, name=sitzung.geraet),
        faehigkeiten=_faehigkeiten(db, person),
        gruppen_reihenfolge=_reihenfolge_lesen(person.gruppen_reihenfolge),
        **neu,
    )


# --- Geräte (Modul geraete 0.1.0) ---------------------------------------------- #
#
# ⚠️ **Die Handler sind die des Moduls** (``routers/geraete.app_router``), hier eingetragen, damit ``nur_geraet`` an
# ihnen hängt und die Wege der veröffentlichten App ihre Antwortform und ihre Namen (``operationId``) in der
# Beschreibung behalten. Ohne ``X-Nex-App``
# antwortet das Modul in nexmails alter Form (``{key, account}``, ``detail`` als Text, ``werte``), mit ihr in der
# neuen. ``POST /devices`` steht vor ``GET /devices``: die Zusage nennt beim Pfad zuerst die Antwort einer Kopplung.


class GeraetEintrag(BaseModel):
    """Ein Gerät, wie das Modul es zeigt (``devices.entry``): nie Schlüssel oder Hash."""

    id: str
    name: str
    kind: str
    model: str | None = None
    system: str | None = None
    app_version: str | None = None
    via: str | None = None
    created_at: str | None = None
    last_seen_at: str | None = None
    push: bool
    this: bool


class Mitteilungsart(BaseModel):
    id: str
    title: str
    hint: str | None = None
    on: bool
    operator_only: bool


class Mitteilungsarten(BaseModel):
    kinds: list[Mitteilungsart]


def _modul(pfad: str, methode: str, **rest: Any) -> None:
    """Ohne eigene Antwortform keine: die Handler des Moduls sind mit ``-> Any`` beschrieben."""
    rest.setdefault("response_model", None)
    router.add_api_route(pfad, geraetewege.modulweg(pfad, methode).endpoint, methods=[methode], **rest)


_modul(
    "/devices",
    "POST",
    response_model=app_kopplung.AbgeholterSchluessel,
    operation_id="weiteres_geraet_api_app_1_devices_post",
    summary="A key of its own for another device of this account",
    description="Another device of the same account (iCloud) gets a key of its own; at most five an hour, counted "
    "in the database.",
    responses={429: {"description": "`app_zu_viele_geraete`: too many in an hour, see `Retry-After`"}},
)
_modul("/devices", "GET", response_model=list[GeraetEintrag], summary="The account's devices, this one marked")
# ⚠️ Ohne Eintrag in der Beschreibung: eine Antwort ohne Körper (204) hätte dort keine Form, die die Zusage festhält.
_modul(
    "/devices/{device_id}",
    "DELETE",
    status_code=status.HTTP_204_NO_CONTENT,
    include_in_schema=False,
    summary="Disconnect one of the account's devices",
)
_modul("/device", "PATCH", response_model=GeraetEintrag, summary="Rename this device")
_modul(
    "/device",
    "DELETE",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="selbst_trennen_api_app_1_device_delete",
    summary="Disconnect this device",
)
_modul("/push/kinds", "GET", response_model=Mitteilungsarten, summary="The kinds of notification of this device")
_modul(
    "/push/kinds",
    "PUT",
    response_model=Mitteilungsarten,
    summary="Switch kinds of notification on or off on this device",
)

# geraete 0.2.0 (G68): das Ticket der Widgets dieses Geräts. ⚠️ Ohne Eintrag in der Beschreibung wie oben: 204.
_modul("/widgets/push", "PUT", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
_modul("/widgets/push", "DELETE", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)


@router.get("/widget", response_model=widget_push.WidgetBild, summary="What the app's widgets show")
def widget(person: AngemeldeterBenutzer, db: DbSession) -> widget_push.WidgetBild:
    """Unread per mailbox, the newest unread mails, the flagged ones and when mail came, in one answer: iOS gives a
    widget only seconds. The tasks stay with ``/tasks/due-count``, which may have to ask nextasks first."""
    return widget_push.bild(db, person.id)


# --- Lesen ----------------------------------------------------------------- #

_zweitschrift("/accounts", konten.router, konten.liste, "GET", "The mailboxes")
_zweitschrift(
    "/accounts/{konto_id}/folders", konten.router, konten.ordner, "GET", "Folder tree with counts"
)
_zweitschrift("/messages", nachrichten.router, nachrichten.liste, "GET", "The message list")
_zweitschrift(
    "/messages/thread/{schluessel:path}",
    nachrichten.router,
    nachrichten.strang,
    "GET",
    "All messages of a conversation",
)
_zweitschrift("/events", nachrichten.router, nachrichten.ereignisse, "GET", "Wait for a change")
_zweitschrift("/labels", schlagworte.router, schlagworte.liste, "GET", "The tags")
_zweitschrift("/search", suche.router, suche.suchen, "POST", "Search through the server")
_zweitschrift(
    "/sender-image", absenderbild.router, absenderbild.bild, "GET", "A sender's picture"
)

# --- Handeln, die festen Wege vor ``/messages/{nachricht_id}`` --------------- #

_zweitschrift(
    "/messages/move", nachrichten.router, nachrichten.verschieben, "POST", "Move messages"
)
_zweitschrift(
    "/messages/delete", nachrichten.router, nachrichten.loeschen, "POST", "Move to the trash"
)
_zweitschrift(
    "/messages/archive", nachrichten.router, nachrichten.archivieren, "POST", "Archive messages"
)
_zweitschrift("/messages/junk", nachrichten.router, nachrichten.junk, "POST", "Move to junk")
_zweitschrift(
    "/messages/delete-forever",
    nachrichten.router,
    nachrichten.endgueltig,
    "POST",
    "Delete messages for good, only from trash or junk",
)
_zweitschrift("/messages/undo", nachrichten.router, nachrichten.zurueck, "POST", "Undo a move")
_zweitschrift(
    "/messages/labels/{atom}",
    nachrichten.router,
    nachrichten.schlagwort_geben,
    "POST",
    "Add a tag to messages",
)
_zweitschrift(
    "/messages/labels/{atom}",
    nachrichten.router,
    nachrichten.schlagwort_nehmen,
    "DELETE",
    "Remove a tag from messages",
)
_zweitschrift(
    "/snoozes", nachrichten.router, nachrichten.wiedervorlage_liste, "GET", "Snoozed messages"
)
_zweitschrift(
    "/snoozes", nachrichten.router, nachrichten.wiedervorlage_anlegen, "POST", "Snooze a message"
)
_zweitschrift(
    "/snoozes/{eintrag_id}",
    nachrichten.router,
    nachrichten.wiedervorlage_entfernen,
    "DELETE",
    "Wake a message early",
)
_zweitschrift(
    "/folders/{ordner_id}/read",
    nachrichten.router,
    nachrichten.ordner_gelesen,
    "POST",
    "Mark a folder as read",
)
_zweitschrift(
    "/folders/{ordner_id}/empty",
    nachrichten.router,
    nachrichten.leeren,
    "POST",
    "Empty the trash or junk for good",
)
_zweitschrift("/tasks", aufgaben.router, aufgaben.anlegen, "POST", "Make a task from a message")
# Die Liste wie im Browser, samt dem, was eine Todo-App dazu weiß. ⚠️ Der Haken
# einer App-Aufgabe geht erst dorthin; ein abgelehnter Token ist 409, nie 401.
_zweitschrift("/tasks", aufgaben.router, aufgaben.liste, "GET", "The task list")
# ⚠️ **Vor ``/tasks/{aufgabe_id}``**, wie ``/reihenfolge`` im Browser.
# Die Zahl am Reiter „Aufgaben", dieselbe wie am Knopf im Browser (Fähigkeit ``aufgaben_zahl``).
_zweitschrift(
    "/tasks/due-count",
    aufgaben.router,
    aufgaben.zahl,
    "GET",
    "How many open tasks are due today or overdue",
)
_zweitschrift(
    "/tasks/sync",
    aufgaben.router,
    aufgaben.abgleichen,
    "POST",
    "Ask the connected to-do apps what changed",
)
_zweitschrift(
    "/tasks/{aufgabe_id}", aufgaben.router, aufgaben.aendern, "PATCH", "Tick a task or set its date"
)
_zweitschrift(
    "/tasks/{aufgabe_id}",
    aufgaben.router,
    aufgaben.entfernen,
    "DELETE",
    "Remove a task from nexmail (it stays in the to-do app)",
)
# ⚠️ **Todo-Apps: nur anlegen und wählen, nie verbinden.** Den Token trägt man
# im Browser ein (Einrichten bleibt dort); die App fragt, ob es Verbindungen
# gibt, holt die Listen und legt an. Gibt es keine, bleibt ``/tasks`` der Weg.
_zweitschrift(
    "/tasks/with-target",
    aufgaben.router,
    aufgaben.mit_ziel,
    "POST",
    "Make a task from a message in nexmail or a connected to-do app",
)
_zweitschrift(
    "/task-apps", aufgabenziele.router, aufgabenziele.stand, "GET", "Connected to-do apps"
)
_zweitschrift(
    "/task-lists",
    aufgabenziele.router,
    aufgabenziele.listen,
    "GET",
    "The lists of every connected to-do app",
)

# --- Eine Mail ------------------------------------------------------------- #

_zweitschrift(
    "/messages/{nachricht_id}", nachrichten.router, nachrichten.eine, "GET", "One message"
)
_zweitschrift(
    "/messages/{nachricht_id}/attachments/{anhang_id}",
    nachrichten.router,
    nachrichten.anhang,
    "GET",
    "An attachment",
)
_zweitschrift(
    "/messages/{nachricht_id}/images",
    nachrichten.router,
    nachrichten.bilder_anzeigen,
    "POST",
    "Load the blocked images",
)
_zweitschrift(
    "/messages/{nachricht_id}/flags", nachrichten.router, nachrichten.flags_setzen, "POST", "Set flags"
)
_zweitschrift(
    "/messages/{nachricht_id}/unsubscribe",
    nachrichten.router,
    nachrichten.abbestellen,
    "POST",
    "Unsubscribe with one click",
)
_zweitschrift(
    "/messages/{nachricht_id}/summary",
    nachrichten.router,
    nachrichten.zusammenfassung,
    "POST",
    "Summarise a received message",
)
_zweitschrift(
    "/messages/{nachricht_id}/invitation",
    termine.router,
    termine.einladung,
    "GET",
    "The invitation in a message",
)
_zweitschrift(
    "/messages/{nachricht_id}/invitation/answer",
    termine.router,
    termine.antworten,
    "POST",
    "Answer an invitation",
)

# --- Schreiben ------------------------------------------------------------- #

_zweitschrift(
    "/compose/template/{nachricht_id}",
    verfassen.router,
    verfassen.vorlage,
    "GET",
    "Template for a reply or a forward",
)
_zweitschrift(
    "/compose/signature/{konto_id}",
    verfassen.router,
    verfassen.signatur_fuer,
    "GET",
    "The signature of a mailbox",
)
_zweitschrift("/compose/send", verfassen.router, verfassen.senden_, "POST", "Send, now or later")
_zweitschrift("/drafts", verfassen.router, verfassen.entwurf_ablegen, "POST", "Save a draft")
_zweitschrift(
    "/drafts/{uid}", verfassen.router, verfassen.entwurf_wegwerfen, "DELETE", "Discard a draft"
)
_zweitschrift("/outbox", verfassen.router, verfassen.ausgang, "GET", "The outbox")
_zweitschrift(
    "/outbox/{ausgang_id}/cancel",
    verfassen.router,
    verfassen.ausgang_abbrechen,
    "POST",
    "Cancel a message in the outbox",
)
_zweitschrift(
    "/contacts/suggest", kontakte.router, kontakte.vorschlag, "GET", "Recipient suggestions"
)
_zweitschrift("/ai/text", ki.router, ki.text, "POST", "Rephrase, correct or translate a draft")


# --- Funktionsrunde (nexmail-ios 1.3.0, 29.11.2026) ------------------------- #
#
# ⚠️ **Jede Adresse hier hat ihre Fähigkeit** (``geraete.GRUNDFAEHIGKEITEN``, ``nexpaper`` je Person in ``me``): Ein
# Server von vorher kennt die Wege nicht, und ein unbekanntes ``GET`` unter ``/api/`` antwortet dort mit 200 und der
# Startseite (Auffangweg). Die App fragt also nur, was ``faehigkeiten`` nennt.

_zweitschrift("/favorites", favoriten.router, favoriten.lesen, "GET", "The favourite folders, in their order")
_zweitschrift(
    "/favorites", favoriten.router, favoriten.schreiben, "PUT", "Replace the favourite folders (own folders only)"
)
_zweitschrift("/signatures", regeln.router, regeln.signaturen, "GET", "The signatures of all mailboxes")
_zweitschrift("/text-templates", regeln.router, regeln.textvorlagen, "GET", "The text templates")
_zweitschrift("/away", abwesenheit.router, abwesenheit.alle, "GET", "Out of office, per mailbox")
_zweitschrift(
    "/away/{konto_id}", abwesenheit.router, abwesenheit.stellen, "PUT", "Set the out of office of a mailbox"
)
_zweitschrift(
    "/accounts/{konto_id}/folders", konten.router, konten.ordner_anlegen, "POST", "Create a folder on the server"
)
_zweitschrift(
    "/messages/{nachricht_id}/print",
    nachrichten.router,
    nachrichten.druck,
    "GET",
    "The message as a page to print (HTML)",
)
_zweitschrift(
    "/messages/{nachricht_id}/event-from-mail",
    termine.router,
    termine.aus_mail,
    "GET",
    "Events made from this message, and the calendar chosen before",
)
_zweitschrift(
    "/messages/{nachricht_id}/event-from-mail",
    termine.router,
    termine.termin_aus_mail,
    "POST",
    "Make an event from this message, in nextime or an own calendar",
)
_zweitschrift(
    "/messages/{nachricht_id}/attachments/{anhang_id}/nexpaper",
    nachrichten.router,
    nachrichten.anhang_an_nexpaper,
    "POST",
    "Send an attachment to nexpaper as a document",
)
_zweitschrift("/nexpaper/vaults", nexpaperwege.router, nexpaperwege.tresore, "GET", "The nexpaper vaults to file into")
_zweitschrift("/calendars", kalender.router, kalender.liste, "GET", "The own and connected calendars")
_zweitschrift("/calendar/events", kalender.router, kalender.fenster, "GET", "The events of a time span")
_zweitschrift("/nextime/calendars", nextimewege.router, nextimewege.kalender, "GET", "The chosen nextime calendars")
_zweitschrift("/nextime/events", nextimewege.router, nextimewege.fenster, "GET", "The nextime events of a time span")
# Befund N2 (30.11.2026): die Aufgaben aus nextasks wie auf der Aufgabenseite im Browser (Fähigkeit
# ``nextasks_ansicht``). ⚠️ ``state`` antwortet immer mit 200, auch ohne Verbindung; jede Absage von nextasks
# ist 409, nie 401. Die Ansicht ``heute`` ist dieselbe Menge, die ``/tasks/due-count`` aus nextasks zählt.
_zweitschrift("/nextasks/state", nextaskswege.router, nextaskswege.lage, "GET", "Whether nextasks is connected")
_zweitschrift(
    "/nextasks/lists", nextaskswege.router, nextaskswege.listen, "GET", "The chosen nextasks lists in their spaces"
)
_zweitschrift(
    "/nextasks/tasks", nextaskswege.router, nextaskswege.aufgaben, "GET", "The nextasks tasks of a view or a list"
)
_zweitschrift(
    "/nextasks/tasks/{aufgabe_id}",
    nextaskswege.router,
    nextaskswege.aendern,
    "PATCH",
    "Tick a nextasks task or set its date",
)
_zweitschrift("/contacts", kontakte.router, kontakte.liste, "GET", "The contacts")
_zweitschrift("/contacts/{kontakt_id}/photo", kontakte.router, kontakte.foto, "GET", "The photo of a contact")
_zweitschrift("/address-books", adressbuecher.router, adressbuecher.liste, "GET", "The address books")


# --- Pflegen (0.37.0, entschieden am 01.12.2026) ------------------------------------------------- #
#
# Bis 0.36 blieb Einrichten im Browser („Bewusst nicht in Block 1"). Jetzt pflegt die App, was zum Schreiben und
# Ordnen der eigenen Post gehört: Signaturen samt Bildern, Textvorlagen, Ordner (umbenennen, löschen, „Verwenden
# als"), eine Regel aus einer Mail, ein Absender als Kontakt, Schlagworte, dazu das eigene Profilbild zum Anzeigen.
# ⚠️ **Wieder nur Zweitschriften** der Handler, die der Browser benutzt: Besitzprüfung, Fehler und Statuscodes sind
# dieselben. ⚠️ **Je Gruppe ein Wort in ``faehigkeiten``** (``geraete.GRUNDFAEHIGKEITEN``); ein älterer Server
# kennt die Wege nicht, und ein unbekanntes ``PUT``/``DELETE`` gäbe dort 405 oder die Startseite.

_zweitschrift("/signatures", regeln.router, regeln.signatur_anlegen, "POST", "Create a signature (pictures allowed)")
_zweitschrift(
    "/signatures/{signatur_id}", regeln.router, regeln.signatur_aendern, "PUT", "Change a signature"
)
_zweitschrift(
    "/signatures/{signatur_id}", regeln.router, regeln.signatur_entfernen, "DELETE", "Delete a signature"
)
_zweitschrift("/text-templates", regeln.router, regeln.textvorlage_anlegen, "POST", "Create a text template")
_zweitschrift(
    "/text-templates/{vorlage_id}", regeln.router, regeln.textvorlage_aendern, "PUT", "Change a text template"
)
_zweitschrift(
    "/text-templates/{vorlage_id}",
    regeln.router,
    regeln.textvorlage_entfernen,
    "DELETE",
    "Delete a text template",
)
# ⚠️ ``/role`` steht vor nichts, das es schlucken könnte: ``{ordner_id}`` ist eine Zahl und endet am Schrägstrich.
_zweitschrift(
    "/accounts/{konto_id}/folders/{ordner_id}",
    konten.router,
    konten.ordner_umbenennen,
    "PUT",
    "Rename a folder on the server (subfolders come along)",
)
_zweitschrift(
    "/accounts/{konto_id}/folders/{ordner_id}",
    konten.router,
    konten.ordner_entfernen,
    "DELETE",
    "Delete a folder on the server, with everything in it",
)
_zweitschrift(
    "/accounts/{konto_id}/folders/{ordner_id}/role",
    konten.router,
    konten.ordner_rolle,
    "PUT",
    "Tell the server what a folder is used as (trash, archive, …)",
)
# ⚠️ **Nur anlegen.** Die App macht eine Regel aus einer Mail, wie der Rechtsklick im Browser; Regeln ändern,
# ordnen und löschen bleibt dort.
_zweitschrift("/rules", regeln.router, regeln.regel_anlegen, "POST", "Create a rule, as from a message")
_zweitschrift("/contacts", kontakte.router, kontakte.anlegen, "POST", "Create a contact, e.g. from a sender")
_zweitschrift("/labels", schlagworte.router, schlagworte.anlegen, "POST", "Create a tag")
_zweitschrift("/labels/{schlagwort_id}", schlagworte.router, schlagworte.aendern, "PATCH", "Rename or recolour a tag")
_zweitschrift(
    "/labels/{schlagwort_id}",
    schlagworte.router,
    schlagworte.loeschen,
    "DELETE",
    "Delete a tag, first from the mail servers",
)
# Das Profilbild für den Fuß der Seitenleiste (NexRahmen ``.sidebarFoot(picture: .load)``), wie nextime
# ``avatars/{id}?v=<stempel>``; der Stempel steht in ``/me`` unter ``account.avatar`` (leer ohne Bild).
_zweitschrift(
    "/avatars/{benutzer_id}", authwege.router, authwege.profilbild, "GET", "A profile picture, for those who may see it"
)


# --- Nur für die App ------------------------------------------------------- #


class Abgleichwunsch(BaseModel):
    #: Leer heißt: alle Postfächer.
    konto_id: str = ""


class Abgleichstand(BaseModel):
    #: So viele Abgleiche wurden angestoßen.
    gestartet: int
    #: So viele liefen schon.
    laufen_schon: int


@router.post(
    "/sync",
    response_model=Abgleichstand,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Look for new mail",
)
def abgleichen(
    person: AngemeldeterBenutzer, db: DbSession, wunsch: Abgleichwunsch | None = None
) -> Abgleichstand:
    """Anstoßen, nicht abwarten: Jedes Postfach im Hintergrund.

    ⚠️ **Anders als im Browser.** Dort läuft der Abgleich in der Anfrage und über
    alle Ordner; ein erster Abgleich dauert Stunden, und ein Telefon wartet
    nicht so lange. Das Ergebnis steht danach unter ``/changes``.

    Seit Issue #35 der Posteingang und die Ordner, an denen sich laut
    ``STATUS`` etwas getan hat, begrenzt wie im Takt. Bis 0.39.0 nur der
    Posteingang: Was der Mailserver in Unterordner sortierte, kam so nie an.
    """
    ziel = wunsch.konto_id if wunsch else ""
    konten_ = [k for k in kontendienst.meine(db, person) if k.aktiv and (not ziel or k.id == ziel)]
    if ziel and not konten_:
        raise MeldungHttp(status.HTTP_404_NOT_FOUND, "postfach_unbekannt")
    gestartet = sum(
        abgleich.im_hintergrund(k.id, nur_posteingang=False, nur_geaenderte=True, begrenzt=True)
        for k in konten_
    )
    return Abgleichstand(gestartet=gestartet, laufen_schon=len(konten_) - gestartet)


class Aenderungszeile(BaseModel):
    seq: int
    art: Literal["nachricht", "ordner", "postfach"]
    #: Die Kennung der Mail, des Ordners oder des Postfachs.
    kennung: str
    konto_id: str = ""
    #: Das Ding gibt es nicht mehr: aus dem Speicher nehmen.
    weg: bool = False
    #: Die Listenzeile, wenn ``art`` ``nachricht`` ist und ``weg`` falsch. Bei
    #: ``ordner`` und ``postfach`` holt die App den Baum neu.
    nachricht: nachrichten.Zeile | None = None


class Aenderungsseite(BaseModel):
    eintraege: list[Aenderungszeile]
    #: Damit als nächstes fragen.
    weiter: int
    mehr: bool
    #: Die neueste Nummer überhaupt.
    stand: int


@router.get(
    "/changes",
    response_model=Aenderungsseite,
    summary="What changed after a number",
    responses={410: {"description": "`app_von_vorn`: read the lists again, then start from `stand`"}},
)
def aenderungen_lesen(
    person: AngemeldeterBenutzer,
    db: DbSession,
    since: int = Query(default=0, ge=0, le=2**62),
    limit: int = Query(default=200, ge=1, le=500),
) -> Aenderungsseite:
    """Neues, Geändertes und Entferntes, älteste Änderung zuerst.

    Der Ablauf: ``since=0`` gibt die aktuelle Nummer und nichts sonst. Mit ihr
    liest die App die Listen, danach fragt sie mit ``weiter``, bis ``mehr``
    falsch ist. Kommt 410 ``app_von_vorn``, passt ihr Speicher nicht mehr.

    ⚠️ **Eine Mail steht hier mit ihrem heutigen Stand**, nicht mit dem zur
    Nummer. Ist sie inzwischen fort, fehlt die Zeile, und weiter hinten steht
    ihr ``weg``. Doppelte Arbeit, aber nie ein falscher Stand.
    """
    try:
        seite = aenderungen.seite(db, person.id, since, limit)
    except aenderungen.AenderungFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_410_GONE) from fehler

    ids = [int(z.kennung) for z in seite.eintraege if z.art == "nachricht" and not z.weg]
    gefunden = {
        n.id: n
        for n in db.scalars(
            select(Nachricht).where(Nachricht.id.in_(ids), Nachricht.benutzer_id == person.id)
        )
    }
    vertraut = nachrichten._vertraut(db, gefunden.values())
    zeilen: list[Aenderungszeile] = []
    for z in seite.eintraege:
        mail = None
        if z.art == "nachricht" and not z.weg:
            n = gefunden.get(int(z.kennung))
            if n is None:
                continue
            mail = nachrichten._zeile(n, vertraut)
        zeilen.append(
            Aenderungszeile(
                seq=z.seq,
                art=z.art,
                kennung=z.kennung,
                konto_id=z.konto_id,
                weg=z.weg,
                nachricht=mail,
            )
        )
    return Aenderungsseite(eintraege=zeilen, weiter=seite.weiter, mehr=seite.mehr, stand=seite.stand)


class Pushziel(BaseModel):
    #: Das Ticket vom Relay.
    ticket: str = Field(min_length=1, max_length=1024)
    #: Der öffentliche X25519-Schlüssel des Geräts, base64 von 32 Byte. Bewusst
    #: ohne Längengrenze hier: Ein falscher Schlüssel soll ``kein_gueltiger_schluessel``
    #: geben, kein 422. ``key`` ist der Name der neuen Apps (geraete 0.1.0).
    schluessel: str | None = None
    key: str | None = None
    #: Die Arten, die das Gerät versteht (G16); ohne: die veröffentlichten (``mail``, ``event``).
    understands: list[str] | None = Field(default=None, max_length=100)


class Pushstand(BaseModel):
    status: str = "ok"


Aufrufer = Annotated[Caller, Depends(geraete_store.aufrufer)]
GeraeteDaten = Annotated[geraete_store.GeraeteStore, Depends(geraete_store.store_der_anfrage)]


@router.put("/push", response_model=Pushstand, summary="Where notifications for this device go")
def push_merken(ziel: Pushziel, request: Request, gefunden: Aufrufer, daten: GeraeteDaten) -> Any:
    """Ticket und Geräteschlüssel merken (``push.register``). Die App ruft das bei jedem Start. Ein Ticket gehört
    genau einem Gerät des Kontos. Alte Form: 200 ``{"status": "ok"}``; mit ``X-Nex-App`` 204."""
    form = forms.form_of(geraete_store.KONFIGURATION, request.headers)
    try:
        geraetepush.register(
            daten,
            geraete_store.KONFIGURATION,
            gefunden,
            ziel.ticket,
            ziel.key or ziel.schluessel or "",
            ziel.understands,
        )
    except DeviceRefused as abgewiesen:
        daten.rollback()
        return geraete_store.antwort(forms.refusal(form, abgewiesen))
    return geraete_store.antwort(forms.done(form))


@router.delete("/push", response_model=Pushstand, summary="Stop notifications for this device")
def push_vergessen(request: Request, gefunden: Aufrufer, daten: GeraeteDaten) -> Any:
    """Ticket und Geräteschlüssel vergessen; das Gerät bleibt gekoppelt."""
    geraetepush.unregister(daten, geraete_store.KONFIGURATION, gefunden)
    return geraete_store.antwort(forms.done(forms.form_of(geraete_store.KONFIGURATION, request.headers)))


#: ⚠️ **Die Liste ist das Versprechen.** ``test_app_zusage.py`` hält sie gegen
#: die Routentabelle. Eine Adresse kommt nur durch einen Eintrag hier dazu, und
#: eine, die wegfällt, braucht ``/api/app/2``.
ZUGESAGT = (
    "/api/app/1/accounts",
    "/api/app/1/accounts/{konto_id}/folders",
    "/api/app/1/accounts/{konto_id}/folders/{ordner_id}",
    "/api/app/1/accounts/{konto_id}/folders/{ordner_id}/role",
    "/api/app/1/address-books",
    "/api/app/1/ai/text",
    "/api/app/1/avatars/{benutzer_id}",
    "/api/app/1/away",
    "/api/app/1/away/{konto_id}",
    "/api/app/1/calendar/events",
    "/api/app/1/calendars",
    "/api/app/1/changes",
    "/api/app/1/compose/send",
    "/api/app/1/compose/signature/{konto_id}",
    "/api/app/1/compose/template/{nachricht_id}",
    "/api/app/1/contacts",
    "/api/app/1/contacts/suggest",
    "/api/app/1/contacts/{kontakt_id}/photo",
    "/api/app/1/device",
    "/api/app/1/devices",
    "/api/app/1/devices/{device_id}",
    "/api/app/1/drafts",
    "/api/app/1/drafts/{uid}",
    "/api/app/1/events",
    "/api/app/1/favorites",
    "/api/app/1/folders/{ordner_id}/empty",
    "/api/app/1/folders/{ordner_id}/read",
    "/api/app/1/hello",
    "/api/app/1/labels",
    "/api/app/1/labels/{schlagwort_id}",
    "/api/app/1/me",
    "/api/app/1/messages",
    "/api/app/1/messages/archive",
    "/api/app/1/messages/delete",
    "/api/app/1/messages/delete-forever",
    "/api/app/1/messages/junk",
    "/api/app/1/messages/labels/{atom}",
    "/api/app/1/messages/move",
    "/api/app/1/messages/thread/{schluessel:path}",
    "/api/app/1/messages/undo",
    "/api/app/1/messages/{nachricht_id}",
    "/api/app/1/messages/{nachricht_id}/attachments/{anhang_id}",
    "/api/app/1/messages/{nachricht_id}/attachments/{anhang_id}/nexpaper",
    "/api/app/1/messages/{nachricht_id}/event-from-mail",
    "/api/app/1/messages/{nachricht_id}/flags",
    "/api/app/1/messages/{nachricht_id}/images",
    "/api/app/1/messages/{nachricht_id}/invitation",
    "/api/app/1/messages/{nachricht_id}/invitation/answer",
    "/api/app/1/messages/{nachricht_id}/print",
    "/api/app/1/messages/{nachricht_id}/summary",
    "/api/app/1/messages/{nachricht_id}/unsubscribe",
    "/api/app/1/nexpaper/vaults",
    "/api/app/1/nextasks/lists",
    "/api/app/1/nextasks/state",
    "/api/app/1/nextasks/tasks",
    "/api/app/1/nextasks/tasks/{aufgabe_id}",
    "/api/app/1/nextime/calendars",
    "/api/app/1/nextime/events",
    "/api/app/1/outbox",
    "/api/app/1/outbox/{ausgang_id}/cancel",
    "/api/app/1/pairing/code",
    "/api/app/1/pairing/{pairing_id}/key",
    "/api/app/1/push",
    "/api/app/1/push/kinds",
    "/api/app/1/rules",
    "/api/app/1/search",
    "/api/app/1/sender-image",
    "/api/app/1/signatures",
    "/api/app/1/signatures/{signatur_id}",
    "/api/app/1/snoozes",
    "/api/app/1/snoozes/{eintrag_id}",
    "/api/app/1/sync",
    "/api/app/1/task-apps",
    "/api/app/1/task-lists",
    "/api/app/1/tasks",
    "/api/app/1/tasks/due-count",
    "/api/app/1/tasks/sync",
    "/api/app/1/tasks/with-target",
    "/api/app/1/tasks/{aufgabe_id}",
    "/api/app/1/text-templates",
    "/api/app/1/text-templates/{vorlage_id}",
    "/api/app/1/widget",
    "/api/app/1/widgets/push",
)
