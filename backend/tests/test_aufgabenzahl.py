"""Befund N1 (30.11.2026): Die Zahl am Aufgaben-Knopf zählt, was heute fällig oder überfällig ist, aus allen Quellen.

Vorher zählte der Knopf nur nexmails Aufgaben aus Mails (1), während in nextasks 17 offen waren. Gewünscht: dieselbe
Menge wie die Ansicht „Heute und überfällig", dieselbe Zahl im Browser und in der App. Gesprochen wird mit dem
Nachbau aus ``test_nextasks.py``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from itertools import count
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.models import Aufgabe, Benutzer
from app.services import nextasks, zeit
from test_aufgaben import ohne_netz, welt  # noqa: F401
from test_app_flaeche import PFAD, bearer, bremse_frei, kein_cookie, person, token  # noqa: F401
from test_nextasks import _verbinden, fern, verbunden  # noqa: F401
from test_nextasks_ansicht import _aufgabe

Z = "/api/aufgaben/zahl"
_NUMMER = count()
BERLIN = ZoneInfo("Europe/Berlin")


def _ich(db) -> Benutzer:
    return db.query(Benutzer).one()


def _tag(zone=BERLIN, tage: int = 0) -> date:
    return datetime.now(zone).date() + timedelta(days=tage)


def _tag_der_anwendung(db, tage: int = 0) -> date:
    """„Heute" dort, wo die Anwendung ohne nextasks zählt: in ihrer eigenen Zone.

    ⚠️ Nicht in der Zone des Rechners und nicht in Berlin: In der Stunde nach Mitternacht (im Sommer in zweien) liegt
    der Tag dort schon einen weiter, und „heute fällig" galt dem Test, aber nicht der Anwendung."""
    return _tag(zeit.zone(zeit.zonenname_der_anwendung(db)), tage)


def _aus_mail(db, faellig: date | None, *, art: str = "", erledigt: bool = False, nur_gesendet: bool = False) -> None:
    """Eine Aufgabe aus einer Mail, direkt in der Datenbank. Fristen tragen Mitternacht UTC, wie beim Setzen."""
    db.add(
        Aufgabe(
            benutzer_id=_ich(db).id,
            betreff="Aus einer Mail",
            message_id=f"<zahl{next(_NUMMER)}@example.com>",
            faellig=datetime(faellig.year, faellig.month, faellig.day, tzinfo=UTC) if faellig else None,
            erledigt=datetime.now(UTC) if erledigt else None,
            fern_art=art,
            nur_gesendet=nur_gesendet,
        )
    )
    db.commit()


def _zahl(klient) -> int:
    antwort = klient.get(Z)
    assert antwort.status_code == 200, antwort.text
    assert set(antwort.json()) == {"faellig"}
    return antwort.json()["faellig"]


# --- Ohne nextasks -------------------------------------------------------------- #


def test_ohne_nextasks_zaehlen_offene_aufgaben_aus_mails_bis_heute(klient, welt, db):  # noqa: F811
    assert _zahl(klient) == 0
    _aus_mail(db, _tag_der_anwendung(db, -3))
    _aus_mail(db, _tag_der_anwendung(db))
    _aus_mail(db, _tag_der_anwendung(db, 1))
    _aus_mail(db, None)
    _aus_mail(db, _tag_der_anwendung(db, -1), erledigt=True)
    _aus_mail(db, _tag_der_anwendung(db, -1), nur_gesendet=True)
    _aus_mail(db, _tag_der_anwendung(db, -1), art="todoist")
    assert _zahl(klient) == 3


def test_eigene_liste_aus_zaehlt_nur_aufgaben_in_todo_apps(klient, welt, db):  # noqa: F811
    _aus_mail(db, _tag(tage=-1))
    _aus_mail(db, _tag(tage=-1), art="todoist")
    _ich(db).aufgaben_eigene = False
    db.commit()
    assert _zahl(klient) == 1


def test_ohne_anmeldung_gibt_es_keine_zahl(klient, welt):  # noqa: F811
    klient.cookies.clear()
    assert klient.get(Z).status_code == 401


# --- Mit nextasks --------------------------------------------------------------- #


def test_mit_nextasks_zaehlt_die_menge_der_ansicht_heute_und_ueberfaellig(klient, verbunden, fern, db):
    heute = _tag()
    _aufgabe(fern, "Überfällig", due_date=(heute - timedelta(days=4)).isoformat())
    heutige = _aufgabe(fern, "Heute", due_date=heute.isoformat(), due_time="09:00")
    _aufgabe(fern, "Teil", due_date=heute.isoformat(), parent_id=heutige)
    _aufgabe(fern, "Morgen", due_date=(heute + timedelta(days=1)).isoformat())
    _aufgabe(fern, "Ohne Datum")
    fertig = _aufgabe(fern, "Fertig", due_date=heute.isoformat())
    fern.erledigen(fertig)
    _aufgabe(fern, "Abgewählt", fern.haushalt, due_date=heute.isoformat())
    assert klient.patch(f"/api/nextasks/listen/{fern.haushalt}", json={"gewaehlt": False}).status_code == 204
    # Aus Mails: eine eigene zählt, die nach nextasks gegangene steht dort schon live.
    _aus_mail(db, heute - timedelta(days=1))
    _aus_mail(db, heute - timedelta(days=1), art="nextasks")

    assert _zahl(klient) == 3
    # Genau dieselben nextasks-Aufgaben wie die Ansicht.
    ansicht = klient.get("/api/nextasks/aufgaben?sammlung=heute").json()["aufgaben"]
    assert sorted(a["titel"] for a in ansicht) == ["Heute", "Überfällig"]


def test_alle_seiten_von_nextasks_zaehlen(klient, verbunden, fern):
    fern.seitengroesse = 2
    for n in range(5):
        _aufgabe(fern, f"Fällig {n}", due_date=_tag(tage=-1).isoformat())
    assert _zahl(klient) == 5


def test_klemmt_nextasks_zaehlen_die_aufgaben_aus_mails_mit_ihrem_letzten_stand(klient, verbunden, db, monkeypatch):
    _aus_mail(db, _tag(tage=-1))
    _aus_mail(db, _tag(tage=-1), art="nextasks")

    def weg(anfrage):
        raise httpx.ConnectError("nein")

    monkeypatch.setattr(nextasks, "TRANSPORT", httpx.MockTransport(weg))
    assert _zahl(klient) == 2


def test_heute_gilt_im_tag_des_nextasks_kontos_auch_fuer_mails(klient, verbunden, fern, db):
    """⚠️ Kiritimati (UTC+14) ist Pago Pago (UTC−11) immer mindestens einen Tag voraus."""
    vorn = ZoneInfo("Pacific/Kiritimati")
    _aus_mail(db, _tag(vorn))
    _aufgabe(fern, "Dort heute", due_date=_tag(vorn).isoformat())
    fern.ich["time_zone"] = "Pacific/Kiritimati"
    assert _zahl(klient) == 2
    fern.ich["time_zone"] = "Pacific/Pago_Pago"
    assert _zahl(klient) == 0


# --- In der App ----------------------------------------------------------------- #


def test_die_app_bekommt_dieselbe_zahl(klient, kein_cookie, bearer, fern, db):  # noqa: F811
    assert _verbinden(klient).status_code == 201
    _aufgabe(fern, "Überfällig", due_date=_tag(tage=-2).isoformat())
    _aus_mail(db, _tag())

    antwort = kein_cookie.get(f"{PFAD}/tasks/due-count", headers=bearer)
    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {"faellig": 2} == klient.get(Z).json()
    assert kein_cookie.get(f"{PFAD}/tasks/due-count").status_code == 401
    assert "aufgaben_zahl" in kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["faehigkeiten"]
    assert "aufgaben_zahl" in kein_cookie.get(f"{PFAD}/hello").json()["features"]


@pytest.mark.parametrize("pfad", [Z, f"{PFAD}/tasks/due-count"])
def test_der_weg_steht_vor_den_platzhaltern(pfad):
    """Unbekanntes ``GET`` unter ``/api/`` gibt 200 mit der Startseite; der Weg muss als eigene Route da sein."""
    from fastapi.routing import APIRoute

    from app.main import app

    assert any(isinstance(r, APIRoute) and r.path == pfad and "GET" in r.methods for r in app.routes)
