"""Pflegen in der App (0.37.0, entschieden am 01.12.2026).

Signaturen (auch mit Bildern), Textvorlagen, Ordner umbenennen, löschen und „Verwenden als", eine Regel aus einer
Mail, ein Absender als Kontakt, Schlagworte und das Profilbild unter ``/api/app/1``.

⚠️ **Die Handler sind die des Browsers.** Geprüft wird hier, dass jeder Weg mit dem Gerätetoken ankommt, ohne
Kopfzeile 401 gibt, ein Cookie nicht zählt, nur das eigene Konto trifft und dass ``faehigkeiten`` sein Wort nennt.
Neu für beide Seiten: Postfach und Zielordner an Regel und Signatur gehören der Person (vorher stand eine fremde
Kennung still gespeichert da).
"""

from __future__ import annotations

import base64
import re

import pytest
from fastapi.routing import APIRoute

from app.main import app
from app.models import Ordner, Regel, Schlagwort, Signatur, Textvorlage
from app.services import ordner as ordnerdienst
from conftest import anmelden
from test_app_flaeche import (  # noqa: F401 - Fixtures
    PFAD,
    bearer,
    bremse_frei,
    kein_cookie,
    mail,
    person,
    postfach,
    token,
)
from test_app_funktionsrunde import api, fremd, stand  # noqa: F401 - Fixtures
from test_ordner_anlegen import ServerMitOrdnern, _mit_loeschen, _mit_umbenennen
from test_profil import _bild

pytestmark = pytest.mark.usefixtures("ki_wie_vorher")

#: Die Wege dieser Runde, je mit Methode und gefüllten Platzhaltern.
NEUE_WEGE = [
    ("POST", "/signatures"),
    ("PUT", "/signatures/1"),
    ("DELETE", "/signatures/1"),
    ("POST", "/text-templates"),
    ("PUT", "/text-templates/1"),
    ("DELETE", "/text-templates/1"),
    ("PUT", "/accounts/x/folders/1"),
    ("DELETE", "/accounts/x/folders/1"),
    ("PUT", "/accounts/x/folders/1/role"),
    ("POST", "/rules"),
    ("POST", "/contacts"),
    ("POST", "/labels"),
    ("PATCH", "/labels/1"),
    ("DELETE", "/labels/1"),
    ("GET", "/avatars/x"),
]

NEUE_FAEHIGKEITEN = {
    "signaturen_pflegen",
    "textvorlagen_pflegen",
    "ordner_pflegen",
    "regel_aus_mail",
    "kontakt_anlegen",
    "schlagworte_pflegen",
    "profilbild",
}

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
LOGO = f'<p><img src="data:image/png;base64,{base64.b64encode(PNG).decode()}" alt="Logo"></p>'


# --- Die Fläche ------------------------------------------------------------- #


def test_jeder_neue_weg_steht_auf_der_flaeche():
    da = {
        (m, re.sub(r"\{[^}]+\}", "x", r.path))
        for r in app.routes
        if isinstance(r, APIRoute)
        for m in r.methods
    }
    for methode, pfad in NEUE_WEGE:
        gesucht = re.sub(r"/\d+", "/x", pfad)
        assert (methode, f"{PFAD}{gesucht}") in da, f"{methode} {pfad}"


@pytest.mark.parametrize("methode, pfad", NEUE_WEGE)
def test_ohne_kopfzeile_401(kein_cookie, person, methode, pfad):  # noqa: F811
    antwort = kein_cookie.request(methode, f"{PFAD}{pfad}", json={})
    assert antwort.status_code == 401, antwort.text


@pytest.mark.parametrize("methode, pfad", NEUE_WEGE)
def test_ein_cookie_zaehlt_unter_der_flaeche_nicht(klient, person, methode, pfad):  # noqa: F811
    assert klient.get("/api/auth/ich").status_code == 200
    antwort = klient.request(methode, f"{PFAD}{pfad}", json={})
    assert antwort.status_code == 401, antwort.text


def test_me_und_hello_nennen_die_neuen_faehigkeiten(kein_cookie, bearer, person):  # noqa: F811
    me = kein_cookie.get(f"{PFAD}/me", headers=bearer).json()
    assert NEUE_FAEHIGKEITEN <= set(me["faehigkeiten"])
    hallo = kein_cookie.get(f"{PFAD}/hello").json()
    assert NEUE_FAEHIGKEITEN <= set(hallo["features"]), hallo


# --- Signaturen ------------------------------------------------------------- #


def test_signatur_anlegen_aendern_loeschen_mit_bild(klient, api, db, stand):
    neu = api(
        "POST",
        "/signatures",
        json={"name": "Mit Logo", "html": f"{LOGO}<p>Viele Grüße</p>", "konto_id": stand["konto"].id, "standard": True},
    )
    assert neu.status_code == 201, neu.text
    zeile = neu.json()
    assert set(zeile) == {"id", "name", "konto_id", "html", "standard"}
    assert "data:image/png;base64," in zeile["html"], "Das Bild bleibt, wie im Browser."
    assert klient.get("/api/signaturen").json() == [zeile]

    geaendert = api("PUT", f"/signatures/{zeile['id']}", json={"name": "Nur Logo", "html": LOGO})
    assert geaendert.status_code == 200, geaendert.text
    assert geaendert.json()["name"] == "Nur Logo"
    assert "data:image/png;base64," in geaendert.json()["html"]

    assert api("DELETE", f"/signatures/{zeile['id']}").status_code == 204
    assert db.get(Signatur, zeile["id"]) is None


def test_signatur_fremd_und_mit_fremdem_postfach(klient, api, db, stand, fremd, zweiter_klient):
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])
    fremde = zweiter_klient.post("/api/signaturen", json={"name": "Fremd", "html": "<p>x</p>"}).json()
    assert api("PUT", f"/signatures/{fremde['id']}", json={"name": "Meins"}).status_code == 404
    assert api("DELETE", f"/signatures/{fremde['id']}").status_code == 404
    assert db.get(Signatur, fremde["id"]).name == "Fremd"

    ab = api("POST", "/signatures", json={"name": "Quer", "konto_id": fremd["konto"].id})
    assert (ab.status_code, ab.json()["detail"]) == (404, "postfach_unbekannt")
    # Derselbe Riegel im Browser, auch beim Ändern.
    eigene = klient.post("/api/signaturen", json={"name": "Eigen", "konto_id": stand["konto"].id}).json()
    quer = klient.put(f"/api/signaturen/{eigene['id']}", json={"name": "Eigen", "konto_id": fremd["konto"].id})
    assert quer.status_code == 404
    assert db.get(Signatur, eigene["id"]).konto_id == stand["konto"].id


# --- Textvorlagen ----------------------------------------------------------- #


def test_textvorlagen_anlegen_aendern_loeschen(klient, api, db, person, fremd, zweiter_klient):  # noqa: F811
    neu = api("POST", "/text-templates", json={"name": "Danke", "inhalt_html": "<p>Danke!</p>"})
    assert neu.status_code == 201, neu.text
    assert set(neu.json()) == {"id", "name", "inhalt_html", "reihenfolge"}
    vid = neu.json()["id"]

    doppelt = api("POST", "/text-templates", json={"name": "Danke"})
    assert (doppelt.status_code, doppelt.json()["detail"]) == (409, "textvorlage_name_vergeben")

    geaendert = api("PUT", f"/text-templates/{vid}", json={"name": "Merci", "inhalt_html": "<p>Merci</p>"})
    assert geaendert.json()["name"] == "Merci"
    assert klient.get("/api/textvorlagen").json()[0]["name"] == "Merci"

    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])
    fremde = zweiter_klient.post("/api/textvorlagen", json={"name": "Fremd"}).json()
    assert api("PUT", f"/text-templates/{fremde['id']}", json={"name": "Meins"}).status_code == 404
    assert api("DELETE", f"/text-templates/{fremde['id']}").status_code == 404
    assert db.get(Textvorlage, fremde["id"]) is not None

    assert api("DELETE", f"/text-templates/{vid}").status_code == 204
    assert db.get(Textvorlage, vid) is None


# --- Ordner ----------------------------------------------------------------- #


@pytest.fixture
def ordnerserver(monkeypatch):
    server = _mit_loeschen(_mit_umbenennen(ServerMitOrdnern()))
    server.pfade.append("Archiv")
    server.abonniert.append("Archiv")
    monkeypatch.setattr(ordnerdienst.imapdienst, "verbinden", lambda *a, **k: server)
    return server


def test_ordner_umbenennen_rolle_loeschen(api, db, stand, ordnerserver):
    konto = stand["konto"].id
    neu = api("POST", f"/accounts/{konto}/folders", json={"name": "Alt"}).json()

    umbenannt = api("PUT", f"/accounts/{konto}/folders/{neu['id']}", json={"name": "Rechnungen"})
    assert umbenannt.status_code == 200, umbenannt.text
    assert (umbenannt.json()["pfad"], umbenannt.json()["name"]) == ("Rechnungen", "Rechnungen")
    assert ordnerserver.umbenannt == [("Alt", "Rechnungen")]
    # ⚠️ Nach dem Umbenennen liest der Server die Ordnerliste neu: die Kennung kann wechseln, die Antwort trägt die neue.
    neu = umbenannt.json()

    baum = api("PUT", f"/accounts/{konto}/folders/{neu['id']}/role", json={"rolle": "archiv"})
    assert baum.status_code == 200, baum.text
    rollen = {o["id"]: (o["rolle"], o["rolle_von_hand"]) for o in baum.json()}
    assert rollen[neu["id"]] == ("archiv", "archiv"), "Die Antwort ist der ganze Baum."
    assert rollen[stand["archiv"].id][0] != "archiv", "Der erkannte Ordner tritt zurück."

    falsch = api("PUT", f"/accounts/{konto}/folders/{stand['eingang'].id}/role", json={"rolle": "papierkorb"})
    assert falsch.status_code == 400

    geschuetzt = api("DELETE", f"/accounts/{konto}/folders/{neu['id']}")
    assert (geschuetzt.status_code, geschuetzt.json()["detail"]) == (400, "ordner_geschuetzt_entfernen")
    zurueck = api("PUT", f"/accounts/{konto}/folders/{neu['id']}/role", json={"rolle": ""}).json()
    assert {o["id"]: o["rolle"] for o in zurueck}[stand["archiv"].id] == "archiv", "Wieder selbst erkannt."

    weg = api("DELETE", f"/accounts/{konto}/folders/{neu['id']}")
    assert weg.status_code == 200, weg.text
    assert weg.json() == {"nachrichten": 0}
    assert ordnerserver.entfernt == ["Rechnungen"]
    assert db.get(Ordner, neu["id"]) is None


def test_fremde_ordner_gibt_es_nicht(api, db, stand, fremd, ordnerserver):
    k, o = fremd["konto"].id, fremd["archiv"].id
    assert api("PUT", f"/accounts/{k}/folders/{o}", json={"name": "Meins"}).status_code == 404
    assert api("PUT", f"/accounts/{k}/folders/{o}/role", json={"rolle": "papierkorb"}).status_code == 404
    assert api("DELETE", f"/accounts/{k}/folders/{o}").status_code == 404
    # Eigenes Postfach, Ordner eines anderen: ebenso 404.
    quer = stand["konto"].id
    assert api("PUT", f"/accounts/{quer}/folders/{o}", json={"name": "Meins"}).status_code == 404
    assert api("DELETE", f"/accounts/{quer}/folders/{o}").status_code == 404
    assert ordnerserver.umbenannt == [] and ordnerserver.entfernt == []
    assert db.get(Ordner, o).name == "Archiv"


# --- Regel aus einer Mail --------------------------------------------------- #


def _regel(konto_id: str, ziel: int | str, absender: str = "news@example.com") -> dict:
    return {
        "konto_id": konto_id,
        "bedingungen": [{"feld": "von", "vergleich": "enthaelt", "wert": absender}],
        "aktionen": [{"art": "verschieben", "wert": str(ziel)}],
        "stopp": True,
    }


def test_regel_aus_einer_mail(klient, api, db, stand):
    antwort = api("POST", "/rules", json=_regel(stand["konto"].id, stand["archiv"].id))
    assert antwort.status_code == 201, antwort.text
    zeile = antwort.json()
    assert {"id", "name", "aktiv", "konto_id", "bedingungen", "aktionen", "stopp"} <= set(zeile)
    assert zeile["name"] == "von: news@example.com"
    assert klient.get("/api/regeln").json() == [zeile]

    leer = api("POST", "/rules", json={**_regel(stand["konto"].id, ""), "aktionen": [{"art": "verschieben"}]})
    assert (leer.status_code, leer.json()["detail"]) == (400, "verschieben_ohne_ziel")


def test_regel_nur_mit_eigenem_postfach_und_ziel(klient, api, db, stand, fremd):
    eigen, fremdes = stand["konto"].id, fremd["konto"].id

    quer = api("POST", "/rules", json=_regel(fremdes, fremd["archiv"].id))
    assert (quer.status_code, quer.json()["detail"]) == (404, "postfach_unbekannt")

    fremdes_ziel = api("POST", "/rules", json=_regel(eigen, fremd["archiv"].id))
    assert (fremdes_ziel.status_code, fremdes_ziel.json()["detail"]) == (400, "regel_ziel_unbekannt")

    ohne_postfach = api("POST", "/rules", json=_regel("", fremd["archiv"].id))
    assert ohne_postfach.json()["detail"] == "regel_ziel_unbekannt"

    unbekannt = api("POST", "/rules", json=_regel(eigen, 999999))
    assert unbekannt.json()["detail"] == "regel_ziel_unbekannt"

    # Ein eigener Ordner eines anderen eigenen Postfachs passt nicht zur Regel dieses Postfachs.
    _zweites, _eingang2, archiv2 = postfach(db, stand["konto"].benutzer, "zwei@example.com")
    db.commit()
    anderes = api("POST", "/rules", json=_regel(eigen, archiv2.id))
    assert anderes.json()["detail"] == "regel_ziel_unbekannt"
    assert api("POST", "/rules", json=_regel("", archiv2.id)).status_code == 201, "Ohne Postfach: jedes eigene."

    # Derselbe Riegel beim Ändern im Browser.
    regel = db.query(Regel).one()
    geaendert = klient.put(f"/api/regeln/{regel.id}", json=_regel(eigen, fremd["archiv"].id))
    assert geaendert.json()["detail"] == "regel_ziel_unbekannt"
    assert db.query(Regel).count() == 1


# --- Absender als Kontakt --------------------------------------------------- #


def test_absender_als_kontakt(klient, api, stand, fremd, zweiter_klient):
    neu = api("POST", "/contacts", json={"name": "Vera Beispiel", "adresse": "vera@example.org"})
    assert neu.status_code == 201, neu.text
    zeile = neu.json()
    assert (zeile["vorname"], zeile["nachname"], zeile["adresse"]) == ("Vera", "Beispiel", "vera@example.org")
    assert klient.get("/api/kontakte").json() == [zeile]

    doppelt = api("POST", "/contacts", json={"adresse": "VERA@example.org"})
    assert (doppelt.status_code, doppelt.json()["detail"]) == (400, "adresse_schon_da")

    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])
    buch = zweiter_klient.get("/api/adressbuecher").json()[0]["id"]
    quer = api("POST", "/contacts", json={"adresse": "kim@example.org", "adressbuch_id": buch})
    assert quer.status_code == 404
    assert zweiter_klient.get("/api/kontakte").json() == []


# --- Schlagworte ------------------------------------------------------------ #


def test_schlagworte_anlegen_aendern_loeschen(klient, api, db, person, fremd, zweiter_klient):  # noqa: F811
    neu = api("POST", "/labels", json={"name": "Wichtig"})
    assert neu.status_code == 201, neu.text
    zeile = neu.json()
    assert set(zeile) == {"id", "name", "atom", "farbe", "anzahl"}

    assert api("POST", "/labels", json={"name": "wichtig"}).status_code == 409

    geaendert = api("PATCH", f"/labels/{zeile['id']}", json={"name": "Sehr wichtig", "farbe": 3})
    assert geaendert.status_code == 200, geaendert.text
    assert (geaendert.json()["name"], geaendert.json()["farbe"], geaendert.json()["atom"]) == (
        "Sehr wichtig",
        3,
        zeile["atom"],
    ), "Das Atom bleibt."
    assert klient.get("/api/schlagworte").json() == [geaendert.json()]

    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])
    fremdes = zweiter_klient.post("/api/schlagworte", json={"name": "Fremd"}).json()
    assert api("PATCH", f"/labels/{fremdes['id']}", json={"name": "Meins"}).status_code == 404
    assert api("DELETE", f"/labels/{fremdes['id']}").status_code == 404
    assert db.get(Schlagwort, fremdes["id"]).name == "Fremd"

    weg = api("DELETE", f"/labels/{zeile['id']}")
    assert (weg.status_code, weg.json()) == (200, {"entfernt": 0})
    assert db.get(Schlagwort, zeile["id"]) is None


# --- Profilbild ------------------------------------------------------------- #


def test_profilbild_fuer_geraete(klient, kein_cookie, bearer, person):  # noqa: F811
    me = kein_cookie.get(f"{PFAD}/me", headers=bearer).json()
    assert me["account"]["avatar"] == ""
    assert kein_cookie.get(f"{PFAD}/avatars/{person.id}", headers=bearer).status_code == 404

    assert klient.put("/api/auth/ich/profilbild", content=_bild()).status_code == 200
    stempel = kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["account"]["avatar"]
    assert stempel, "Der Stempel steht in /me unter account.avatar."

    bild = kein_cookie.get(f"{PFAD}/avatars/{person.id}", params={"v": stempel}, headers=bearer)
    assert bild.status_code == 200
    assert bild.headers["content-type"] == "image/webp"
    assert bild.content == klient.get(f"/api/auth/profilbild/{person.id}").content
    assert "immutable" in bild.headers["cache-control"]

    assert kein_cookie.get(f"{PFAD}/avatars/gibt-es-nicht", headers=bearer).status_code == 404

    assert klient.delete("/api/auth/ich/profilbild").status_code == 200
    assert kein_cookie.get(f"{PFAD}/avatars/{person.id}", headers=bearer).status_code == 404
