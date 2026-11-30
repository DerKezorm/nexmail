"""Befund N2 (30.11.2026): Die App zeigt die nextasks-Aufgaben wie die Aufgabenseite im Browser.

Vorher zeigte der Reiter „Aufgaben" in nexmail-ios nur die Aufgaben aus Mails, die Zahl daran zählte seit N1 aber
nextasks mit („Unten steht 3, oben nur eins"). Die App liest jetzt dieselben Wege wie der Browser, als Zweitschriften
unter ``/api/app/1/nextasks/…`` (Fähigkeit ``nextasks_ansicht``). ⚠️ Pflicht: Die Ansicht „Heute und überfällig" und
die Zahl am Reiter sind dieselbe Menge. Gesprochen wird mit dem Nachbau aus ``test_nextasks.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.models import Aufgabe, Benutzer
from test_aufgaben import ohne_netz, welt  # noqa: F401
from test_app_flaeche import PFAD, bearer, bremse_frei, kein_cookie, person, token  # noqa: F401
from test_nextasks import _verbinden, fern  # noqa: F401
from test_nextasks_ansicht import _aufgabe

BERLIN = ZoneInfo("Europe/Berlin")


def _heute():
    return datetime.now(BERLIN).date()


def _aus_mail(db, tage: int | None, *, art: str = "", erledigt: bool = False, nr: int = 0) -> None:
    tag = _heute() + timedelta(days=tage) if tage is not None else None
    db.add(
        Aufgabe(
            benutzer_id=db.query(Benutzer).one().id,
            betreff=f"Aus Mail {nr}",
            message_id=f"<n2-{nr}@example.com>",
            faellig=datetime(tag.year, tag.month, tag.day, tzinfo=UTC) if tag else None,
            erledigt=datetime.now(UTC) if erledigt else None,
            fern_art=art,
        )
    )
    db.commit()


def _alle_seiten(app, bearer, **params) -> list[dict]:  # noqa: F811
    """Alle Seiten der Ansicht, wie die App sie mit „Mehr laden" holt."""
    aufgaben: list[dict] = []
    cursor = ""
    for _ in range(50):
        antwort = app.get(f"{PFAD}/nextasks/tasks", params={**params, "cursor": cursor}, headers=bearer)
        assert antwort.status_code == 200, antwort.text
        aufgaben += antwort.json()["aufgaben"]
        cursor = antwort.json()["weiter"] or ""
        if not cursor:
            return aufgaben
    raise AssertionError("Der Cursor wurde nie leer.")


def _heute_aus_mails(app, bearer) -> list[dict]:  # noqa: F811
    """Die Aufgaben aus Mails, die die App neben nextasks in „Heute und überfällig" zeigt: offen, mit Tag bis
    heute im Tag des Kontos, und nicht die nach nextasks gegangenen (die stehen dort live)."""
    antwort = app.get(f"{PFAD}/tasks", headers=bearer)
    assert antwort.status_code == 200, antwort.text
    heute = _heute().isoformat()
    return [
        z
        for z in antwort.json()
        if not z["erledigt"] and z["faellig"] and z["faellig"][:10] <= heute and z["fern_art"] != "nextasks"
    ]


# --- Dieselbe Menge ---------------------------------------------------------------- #


def test_heute_und_ueberfaellig_ist_dieselbe_menge_wie_die_zahl_am_reiter(klient, kein_cookie, bearer, fern, db):  # noqa: F811
    assert _verbinden(klient).status_code == 201
    fern.seitengroesse = 2
    heute = _heute()
    erwartet = set()
    for n in range(3):
        erwartet.add(_aufgabe(fern, f"Überfällig {n}", due_date=(heute - timedelta(days=n + 1)).isoformat()))
    oben = _aufgabe(fern, "Heute", due_date=heute.isoformat(), due_time="08:00")
    erwartet.add(oben)
    _aufgabe(fern, "Teil", due_date=heute.isoformat(), parent_id=oben)
    _aufgabe(fern, "Morgen", due_date=(heute + timedelta(days=1)).isoformat())
    _aufgabe(fern, "Ohne Datum")
    fertig = _aufgabe(fern, "Fertig", due_date=heute.isoformat())
    fern.erledigen(fertig)
    _aufgabe(fern, "Abgewählt", fern.haushalt, due_date=heute.isoformat())
    assert klient.patch(f"/api/nextasks/listen/{fern.haushalt}", json={"gewaehlt": False}).status_code == 204
    _aus_mail(db, -2, nr=1)
    _aus_mail(db, 0, art="todoist", nr=2)
    _aus_mail(db, -1, art="nextasks", nr=3)
    _aus_mail(db, 1, nr=4)
    _aus_mail(db, -1, erledigt=True, nr=5)
    _aus_mail(db, None, nr=6)

    nextasks_heute = _alle_seiten(kein_cookie, bearer, sammlung="heute")
    aus_mails = _heute_aus_mails(kein_cookie, bearer)
    zahl = kein_cookie.get(f"{PFAD}/tasks/due-count", headers=bearer).json()["faellig"]

    assert {a["id"] for a in nextasks_heute} == erwartet
    assert len(nextasks_heute) == len(erwartet)
    assert sorted(z["betreff"] for z in aus_mails) == ["Aus Mail 1", "Aus Mail 2"]
    assert zahl == len(nextasks_heute) + len(aus_mails) == 6


def test_ohne_faelliges_ist_die_ansicht_leer_und_die_zahl_null(klient, kein_cookie, bearer, fern, db):  # noqa: F811
    assert _verbinden(klient).status_code == 201
    _aufgabe(fern, "Morgen", due_date=(_heute() + timedelta(days=1)).isoformat())
    _aus_mail(db, 3, nr=7)
    assert _alle_seiten(kein_cookie, bearer, sammlung="heute") == []
    assert _heute_aus_mails(kein_cookie, bearer) == []
    assert kein_cookie.get(f"{PFAD}/tasks/due-count", headers=bearer).json() == {"faellig": 0}


# --- Die Wege in der App ------------------------------------------------------------- #


def test_ohne_verbindung_sagt_state_das_mit_200(kein_cookie, bearer, fern):  # noqa: F811
    antwort = kein_cookie.get(f"{PFAD}/nextasks/state", headers=bearer)
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["verbunden"] is False


def test_die_app_liest_lage_listen_und_aufgaben_wie_der_browser(klient, kein_cookie, bearer, fern):  # noqa: F811
    assert _verbinden(klient).status_code == 201
    _aufgabe(fern, "Milch", due_date=_heute().isoformat())
    _aufgabe(fern, "Rasen", fern.haushalt)

    lage = kein_cookie.get(f"{PFAD}/nextasks/state", headers=bearer)
    assert lage.status_code == 200 and lage.json()["verbunden"] is True
    assert lage.json() == klient.get("/api/nextasks/lage").json()

    listen = kein_cookie.get(f"{PFAD}/nextasks/lists", headers=bearer)
    assert listen.status_code == 200
    assert listen.json() == klient.get("/api/nextasks/listen").json()
    namen = [l["name"] for b in listen.json()["bereiche"] for l in b["listen"]]
    assert "Einkauf" in namen and "Haushalt" in namen

    offen = _alle_seiten(kein_cookie, bearer, sammlung="offen")
    assert sorted(a["titel"] for a in offen) == ["Milch", "Rasen"]
    in_liste = _alle_seiten(kein_cookie, bearer, liste=fern.haushalt)
    assert [a["titel"] for a in in_liste] == ["Rasen"]
    assert all(a["link"] is not None for a in offen)


def test_die_app_hakt_ab_und_setzt_ein_datum_in_nextasks(klient, kein_cookie, bearer, fern):  # noqa: F811
    assert _verbinden(klient).status_code == 201
    kennung = _aufgabe(fern, "Brot")
    morgen = (_heute() + timedelta(days=1)).isoformat()

    datum = kein_cookie.patch(f"{PFAD}/nextasks/tasks/{kennung}", json={"faellig_tag": morgen}, headers=bearer)
    assert datum.status_code == 200, datum.text
    assert datum.json()["faellig_tag"] == morgen
    assert datum.json()["titel"] == "Brot"

    haken = kein_cookie.patch(f"{PFAD}/nextasks/tasks/{kennung}", json={"erledigt": True}, headers=bearer)
    assert haken.status_code == 200 and haken.json()["erledigt"] is True
    assert [a["titel"] for a in _alle_seiten(kein_cookie, bearer, sammlung="erledigt")] == ["Brot"]

    leer = kein_cookie.patch(f"{PFAD}/nextasks/tasks/{kennung}", json={"faellig_tag": None}, headers=bearer)
    assert leer.status_code == 200 and leer.json()["faellig_tag"] is None


def test_ein_abgelehnter_token_ist_409_nie_401(klient, kein_cookie, bearer, fern):  # noqa: F811
    assert _verbinden(klient).status_code == 201
    fern.stoerung = (401, "token_invalid")
    for antwort in (
        kein_cookie.get(f"{PFAD}/nextasks/tasks", headers=bearer),
        kein_cookie.get(f"{PFAD}/nextasks/lists", headers=bearer),
    ):
        assert antwort.status_code == 409, antwort.text
    assert kein_cookie.get(f"{PFAD}/nextasks/state", headers=bearer).status_code == 200


def test_ohne_geraeteschluessel_kein_weg(kein_cookie, fern):  # noqa: F811
    for methode, pfad in (
        ("GET", "/nextasks/state"),
        ("GET", "/nextasks/lists"),
        ("GET", "/nextasks/tasks"),
        ("PATCH", "/nextasks/tasks/x"),
    ):
        assert kein_cookie.request(methode, f"{PFAD}{pfad}", json={}).status_code == 401


def test_die_faehigkeit_steht_in_me_und_hello(kein_cookie, bearer):  # noqa: F811
    assert "nextasks_ansicht" in kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["faehigkeiten"]
    assert "nextasks_ansicht" in kein_cookie.get(f"{PFAD}/hello").json()["features"]


@pytest.mark.parametrize(
    "methode, pfad",
    [
        ("GET", f"{PFAD}/nextasks/state"),
        ("GET", f"{PFAD}/nextasks/lists"),
        ("GET", f"{PFAD}/nextasks/tasks"),
        ("PATCH", f"{PFAD}/nextasks/tasks/{{aufgabe_id}}"),
    ],
)
def test_die_wege_sind_eigene_routen(methode, pfad):
    """Unbekanntes ``GET`` unter ``/api/`` gibt 200 mit der Startseite; die Wege müssen als Route da sein."""
    from fastapi.routing import APIRoute

    from app.main import app

    assert any(isinstance(r, APIRoute) and r.path == pfad and methode in r.methods for r in app.routes)
