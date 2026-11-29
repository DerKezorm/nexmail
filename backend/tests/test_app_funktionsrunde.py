"""Funktionsrunde für nexmail-ios 1.3.0 (29.11.2026): Favoriten am Konto, neue Fähigkeiten, Gerätewege.

⚠️ **Die Handler sind die des Browsers und dort getestet.** Hier geht es darum, dass jeder neue Weg unter
``/api/app/1`` mit dem Gerätetoken ankommt und die Form des Browsers liefert, ohne Kopfzeile 401 gibt, und dass
die App nur fragt, was ``faehigkeiten`` nennt. ⚠️ Ein Weg, der fehlt, antwortet auf ``GET`` mit 200 und der
Startseite (Auffangweg); deshalb prüft jeder Test die Form, nicht nur den Statuscode.

Die Favoriten sind neu, auch für den Browser (``/api/favoriten``): nur eigene Ordner, Reihenfolge bleibt.
"""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.routing import APIRoute

from app.config import get_settings
from app.main import app
from app.models import Anhang, Benutzer, Kontakt, Ordner
from app.routers import favoriten as favoritenwege
from app.services import nexpaper, verbinden_store
from app.services import ordner as ordnerdienst
from app.vendor import nexverbinden
from conftest import anmelden, zweiten_benutzer_anlegen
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
from test_kalender import ohne_netz  # noqa: F401 - Fixture
from test_nextime import _verbinden as nextime_verbinden
from test_nextime import fern  # noqa: F401 - Fixture
from test_ordner_anlegen import ServerMitOrdnern

pytestmark = pytest.mark.usefixtures("ki_wie_vorher")

#: Die Wege dieser Runde, je mit Methode und gefüllten Platzhaltern.
NEUE_WEGE = [
    ("GET", "/favorites"),
    ("PUT", "/favorites"),
    ("GET", "/signatures"),
    ("GET", "/text-templates"),
    ("GET", "/away"),
    ("PUT", "/away/x"),
    ("POST", "/accounts/x/folders"),
    ("GET", "/messages/1/print"),
    ("GET", "/messages/1/event-from-mail"),
    ("POST", "/messages/1/event-from-mail"),
    ("POST", "/messages/1/attachments/1/nexpaper"),
    ("GET", "/nexpaper/vaults"),
    ("GET", "/calendars"),
    ("GET", "/calendar/events"),
    ("GET", "/nextime/calendars"),
    ("GET", "/nextime/events"),
    ("GET", "/contacts"),
    ("GET", "/contacts/1/photo"),
    ("GET", "/address-books"),
]

NEUE_FAEHIGKEITEN = {
    "favoriten",
    "signaturen",
    "textvorlagen",
    "abwesenheit",
    "ordner_anlegen",
    "drucken",
    "kalender",
    "kontakte",
    "termin_aus_mail",
}

VON_BIS = {"von": "2026-12-01T00:00:00Z", "bis": "2026-12-31T00:00:00Z"}


@pytest.fixture
def api(kein_cookie, bearer):  # noqa: F811
    def rufen(methode, pfad, **rest):
        return kein_cookie.request(methode, f"{PFAD}{pfad}", headers=bearer, **rest)

    return rufen


@pytest.fixture
def stand(db, person):  # noqa: F811
    konto, eingang, archiv = postfach(db, person)
    return {
        "konto": konto,
        "eingang": eingang,
        "archiv": archiv,
        "eins": mail(db, person, konto, eingang, 1, betreff="Planung im Dezember"),
    }


@pytest.fixture
def fremd(db, person):  # noqa: F811
    """Ein zweites Konto mit eigenem Postfach und einer Mail, im Browser angemeldet über ``zweiter``."""
    zweiter, geheimnis = zweiten_benutzer_anlegen(db)
    konto, eingang, archiv = postfach(db, zweiter, "fremd@example.com")
    return {
        "person": zweiter,
        "geheimnis": geheimnis,
        "konto": konto,
        "eingang": eingang,
        "archiv": archiv,
        "mail": mail(db, zweiter, konto, eingang, 1, betreff="Geheim"),
    }


# --- Die Fläche ------------------------------------------------------------- #


def test_jeder_neue_weg_steht_auf_der_flaeche():
    """⚠️ Fehlt eine Zweitschrift, fiele ein ``GET`` sonst still auf den Auffangweg."""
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


# --- Fähigkeiten und /me ------------------------------------------------------ #


def test_me_und_hello_nennen_die_neuen_faehigkeiten(kein_cookie, bearer, person):  # noqa: F811
    me = kein_cookie.get(f"{PFAD}/me", headers=bearer).json()
    assert NEUE_FAEHIGKEITEN <= set(me["faehigkeiten"])
    hallo = kein_cookie.get(f"{PFAD}/hello").json()
    assert NEUE_FAEHIGKEITEN <= set(hallo["features"]), hallo
    assert "nexpaper" not in hallo["features"], "hello kennt keine Person."


def _nexpaper_verbindung(db, person, zustand: str) -> None:  # noqa: F811
    jetzt = datetime.now(UTC)
    store = verbinden_store.store_fuer(db)
    store.save(
        nexverbinden.Connection(
            id="vb-papier",
            account_id=person.id,
            partner="nexpaper",
            partner_base="https://papier.example.com",
            partner_account="kim",
            uses=("documents.add",),
            grants=(),
            areas_granted=None,
            areas_used=None,
            held="versiegelt",
            issued_access_hash="zugriff-hash",
            issued_refresh_hash="erneuern-hash",
            issued_access_expires=jetzt + timedelta(hours=1),
            created_at=jetzt,
            state=zustand,
        )
    )
    db.commit()


def test_nexpaper_steht_nur_mit_verbindung_da(klient, kein_cookie, bearer, db, person):  # noqa: F811
    assert "nexpaper" not in kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["faehigkeiten"]

    _nexpaper_verbindung(db, person, "connected")
    karten = klient.get("/api/connect/partners").json()
    assert {"partner": "nexpaper", "state": "connected"}.items() <= next(
        k for k in karten if k["partner"] == "nexpaper"
    ).items(), "Dieselbe Frage wie die Karte im Browser."
    assert "nexpaper" in kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["faehigkeiten"]


@pytest.mark.parametrize("zustand", ["unreachable", "refused", "resting", "off"])
def test_nexpaper_fehlt_ohne_tragende_verbindung(kein_cookie, bearer, db, person, zustand):  # noqa: F811
    _nexpaper_verbindung(db, person, zustand)
    assert "nexpaper" not in kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["faehigkeiten"]


def test_nexpaper_einer_anderen_person_zaehlt_nicht(kein_cookie, bearer, db, fremd):  # noqa: F811
    _nexpaper_verbindung(db, fremd["person"], "connected")
    assert "nexpaper" not in kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["faehigkeiten"]


def test_me_nennt_die_reihenfolge_der_gruppen(klient, kein_cookie, bearer, person):  # noqa: F811
    assert kein_cookie.get(f"{PFAD}/me", headers=bearer).json()["gruppen_reihenfolge"] == []
    klient.put("/api/auth/ich/gruppen", json={"reihenfolge": ["arbeit", "privat"]})
    me = kein_cookie.get(f"{PFAD}/me", headers=bearer).json()
    assert me["gruppen_reihenfolge"] == ["arbeit", "privat"]
    assert me["gruppen_reihenfolge"] == klient.get("/api/auth/ich").json()["gruppen_reihenfolge"]


# --- Favoriten: Browser --------------------------------------------------------- #


def test_ohne_favoriten_ist_die_liste_leer(klient, person):  # noqa: F811
    assert klient.get("/api/favoriten").json() == {"ordner": []}


def test_fremde_unbekannte_und_doppelte_fallen_weg_die_reihenfolge_bleibt(klient, stand, fremd):
    wunsch = [
        str(stand["archiv"].id),
        str(fremd["eingang"].id),
        "999999",
        "kaputt",
        "",
        str(stand["eingang"].id),
        str(stand["archiv"].id),
    ]
    antwort = klient.put("/api/favoriten", json={"ordner": wunsch})
    assert antwort.status_code == 200, antwort.text
    erwartet = [str(stand["archiv"].id), str(stand["eingang"].id)]
    assert antwort.json() == {"ordner": erwartet}
    assert klient.get("/api/favoriten").json() == {"ordner": erwartet}


def test_eine_zweite_person_sieht_nur_ihre(klient, zweiter_klient, stand, fremd):
    klient.put("/api/favoriten", json={"ordner": [str(stand["eingang"].id)]})
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])

    assert zweiter_klient.get("/api/favoriten").json() == {"ordner": []}
    # Fremde Ordner nimmt auch die zweite Person nicht an, ihre eigenen schon.
    antwort = zweiter_klient.put(
        "/api/favoriten", json={"ordner": [str(stand["eingang"].id), str(fremd["archiv"].id)]}
    )
    assert antwort.json() == {"ordner": [str(fremd["archiv"].id)]}
    assert klient.get("/api/favoriten").json() == {"ordner": [str(stand["eingang"].id)]}


def test_hoechstens_zweihundert(klient, db, stand):
    konto = stand["konto"]
    viele = [Ordner(konto_id=konto.id, pfad=f"Ablage/{i}", name=str(i), uidvalidity=1) for i in range(205)]
    db.add_all(viele)
    db.commit()
    antwort = klient.put("/api/favoriten", json={"ordner": [str(o.id) for o in viele]})
    assert antwort.json()["ordner"] == [str(o.id) for o in viele[: favoritenwege.HOECHSTENS]]


def test_ein_geloeschter_ordner_verschwindet_aus_der_antwort(klient, db, stand):
    klient.put("/api/favoriten", json={"ordner": [str(stand["archiv"].id), str(stand["eingang"].id)]})
    db.delete(stand["archiv"])
    db.commit()
    assert klient.get("/api/favoriten").json() == {"ordner": [str(stand["eingang"].id)]}


def test_kaputtes_in_der_spalte_heisst_keine_favoriten(klient, db, stand):
    zeile = db.query(Benutzer).filter_by(benutzername="betreiber").one()
    for roh in ("{kaputt", '{"a": 1}', "[1, 2]"):
        zeile.favoriten = roh
        db.commit()
        assert klient.get("/api/favoriten").json() == {"ordner": []}


# --- Favoriten: Gerät ------------------------------------------------------------ #


def test_das_geraet_liest_und_schreibt_dieselbe_liste(klient, api, stand, fremd):
    antwort = api("PUT", "/favorites", json={"ordner": [str(stand["eingang"].id), str(fremd["eingang"].id)]})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {"ordner": [str(stand["eingang"].id)]}
    assert klient.get("/api/favoriten").json() == {"ordner": [str(stand["eingang"].id)]}

    klient.put("/api/favoriten", json={"ordner": [str(stand["archiv"].id)]})
    assert api("GET", "/favorites").json() == {"ordner": [str(stand["archiv"].id)]}


# --- Signaturen, Textvorlagen, Abwesenheit ----------------------------------------- #


def test_signaturen(klient, api, stand):
    klient.post(
        "/api/signaturen",
        json={"name": "Gruss", "html": "<p>Viele Gruesse</p>", "konto_id": stand["konto"].id, "standard": True},
    )
    (zeile,) = api("GET", "/signatures").json()
    assert set(zeile) == {"id", "name", "konto_id", "html", "standard"}
    assert (zeile["name"], zeile["konto_id"], zeile["standard"]) == ("Gruss", stand["konto"].id, True)


def test_textvorlagen(klient, api, person):  # noqa: F811
    klient.post("/api/textvorlagen", json={"name": "Danke", "inhalt_html": "<p>Danke!</p>"})
    (zeile,) = api("GET", "/text-templates").json()
    assert set(zeile) == {"id", "name", "inhalt_html", "reihenfolge"}
    assert zeile["name"] == "Danke"


def test_abwesenheit_lesen_und_stellen(klient, api, stand, fremd):
    (zeile,) = api("GET", "/away").json()
    assert zeile["konto_id"] == stand["konto"].id and zeile["aktiv"] is False

    antwort = api(
        "PUT",
        f"/away/{stand['konto'].id}",
        json={"aktiv": True, "von": "2026-12-20", "bis": "2026-12-31", "betreff": "Urlaub", "text": "Bin weg."},
    )
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["aktiv"] is True and antwort.json()["bis"] == "2026-12-31"
    assert klient.get("/api/abwesenheit").json()[0]["text"] == "Bin weg."

    assert api("PUT", f"/away/{stand['konto'].id}", json={"aktiv": True, "text": ""}).json()["detail"] == (
        "abwesenheit_ohne_text"
    )
    assert api("PUT", f"/away/{fremd['konto'].id}", json={"aktiv": False}).status_code == 404


# --- Ordner anlegen --------------------------------------------------------------- #


def test_ordner_anlegen(api, stand, fremd, monkeypatch):
    server = ServerMitOrdnern()
    monkeypatch.setattr(ordnerdienst.imapdienst, "verbinden", lambda *a, **k: server)

    antwort = api("POST", f"/accounts/{stand['konto'].id}/folders", json={"name": "Rechnungen"})
    assert antwort.status_code == 201, antwort.text
    assert (antwort.json()["pfad"], antwort.json()["name"]) == ("Rechnungen", "Rechnungen")
    assert antwort.json()["id"] > 0
    assert server.angelegt == ["Rechnungen"]

    unter = api(
        "POST",
        f"/accounts/{stand['konto'].id}/folders",
        json={"name": "2026", "eltern_id": antwort.json()["id"]},
    )
    assert unter.json()["pfad"] == "Rechnungen/2026"

    assert api("POST", f"/accounts/{fremd['konto'].id}/folders", json={"name": "X"}).status_code == 404
    assert server.angelegt == ["Rechnungen", "Rechnungen/2026"]


# --- Drucken ----------------------------------------------------------------------- #


def test_drucken_gibt_eine_html_seite(api, stand, fremd):
    antwort = api("GET", f"/messages/{stand['eins'].id}/print", params={"sprache": "en"})
    assert antwort.status_code == 200
    assert antwort.headers["content-type"].startswith("text/html")
    assert "Planung im Dezember" in antwort.text
    assert "Das ist der Text der Mail." in antwort.text
    assert "<script" not in antwort.text.lower()
    assert api("GET", f"/messages/{fremd['mail'].id}/print").status_code == 404


# --- Termin aus Mail, Kalender ------------------------------------------------------ #


def test_termin_aus_mail_und_kalender(klient, api, stand, fremd, ohne_netz):  # noqa: F811
    kalender_id = klient.post("/api/kalender", json={"name": "Eigen"}).json()["id"]

    kalender = api("GET", "/calendars").json()
    assert [k["name"] for k in kalender] == ["Eigen"]
    assert {"id", "name", "farbe", "art", "nur_lesen"} <= set(kalender[0])

    nid = stand["eins"].id
    vorher = api("GET", f"/messages/{nid}/event-from-mail").json()
    assert vorher == {"vorwahl": "", "termine": []}

    antwort = api(
        "POST",
        f"/messages/{nid}/event-from-mail",
        json={"kalender_id": kalender_id, "titel": "", "beginn": "2026-12-08T08:00:00Z", "anfrage": "a1"},
    )
    assert antwort.status_code == 201, antwort.text
    (termin,) = antwort.json()["termine"]
    assert termin["titel"] == "Planung im Dezember", "Ohne Titel gilt der Betreff."
    assert set(termin) == {"id", "kalender", "titel", "beginn", "ganztaegig", "link"}
    assert api("GET", f"/messages/{nid}/event-from-mail").json()["termine"] == [termin]

    termine = api("GET", "/calendar/events", params=VON_BIS).json()
    assert [t["titel"] for t in termine] == ["Planung im Dezember"]
    assert {"id", "kalender_id", "titel", "beginn", "ende", "ganztaegig"} <= set(termine[0])
    assert api("GET", "/calendar/events").status_code == 422, "Ohne Zeitraum wie im Browser."

    assert api("GET", f"/messages/{fremd['mail'].id}/event-from-mail").status_code == 404
    assert api(
        "POST",
        f"/messages/{fremd['mail'].id}/event-from-mail",
        json={"kalender_id": kalender_id, "titel": "X", "beginn": "2026-12-08T08:00:00Z"},
    ).status_code == 404


def test_nextime_ohne_verbindung(klient, api, person, ohne_netz, fern):  # noqa: F811
    """Wie im Browser: 404 ``nextime_nicht_verbunden`` (nie 401, sonst meldete die App sich ab)."""
    for pfad, web, rest in (
        ("/nextime/calendars", "/api/nextime/kalender", {}),
        ("/nextime/events", "/api/nextime/termine", {"params": VON_BIS}),
    ):
        antwort = api("GET", pfad, **rest)
        im_browser = klient.get(web, **rest)
        assert (antwort.status_code, antwort.json()) == (im_browser.status_code, im_browser.json())
        assert antwort.status_code == 404, antwort.text
        assert antwort.json()["detail"] == "nextime_nicht_verbunden"
    assert fern.anfragen == []


def test_nextime_mit_verbindung(klient, api, person, ohne_netz, fern):  # noqa: F811
    assert nextime_verbinden(klient).status_code == 200
    im_browser = klient.get("/api/nextime/kalender").json()
    kalender = api("GET", "/nextime/calendars").json()
    assert kalender == im_browser and len(kalender) > 0
    assert all(k["id"].startswith("nt:") for k in kalender)

    termine = api("GET", "/nextime/events", params=VON_BIS)
    assert termine.status_code == 200, termine.text
    assert termine.json() == klient.get("/api/nextime/termine", params=VON_BIS).json()


# --- nexpaper -------------------------------------------------------------------------- #


def _anhang(db, nachricht) -> Anhang:
    blobs = get_settings().blob_dir
    blobs.mkdir(parents=True, exist_ok=True)
    (blobs / ("ab" * 32)).write_bytes(b"%PDF-1.4 rechnung")
    a = Anhang(
        nachricht_id=nachricht.id,
        teil_id="2",
        dateiname="rechnung.pdf",
        mime="application/pdf",
        groesse=17,
        blob_hash="ab" * 32,
    )
    db.add(a)
    db.commit()
    return a


def test_nexpaper_ohne_verbindung(api, db, stand):
    antwort = api("GET", "/nexpaper/vaults")
    assert antwort.status_code == 409 and antwort.json()["detail"] == "nexpaper_nicht_verbunden"
    a = _anhang(db, stand["eins"])
    antwort = api("POST", f"/messages/{stand['eins'].id}/attachments/{a.id}/nexpaper")
    assert antwort.status_code == 409 and antwort.json()["detail"] == "nexpaper_nicht_verbunden"


def test_nexpaper_tresore_und_anhang(api, db, stand, fremd, monkeypatch):
    gesendet = []
    monkeypatch.setattr(nexpaper, "tresore", lambda _konto: [{"id": 3, "name": "Haushalt"}, {"id": 7, "name": "Büro"}])
    monkeypatch.setattr(
        nexpaper,
        "senden",
        lambda konto, name, inhalt, tresor=None: gesendet.append((name, inhalt, tresor)) or {"status": "created"},
    )

    assert api("GET", "/nexpaper/vaults").json() == {
        "tresore": [{"id": 3, "name": "Haushalt"}, {"id": 7, "name": "Büro"}],
        "zuletzt": None,
    }
    a = _anhang(db, stand["eins"])
    antwort = api("POST", f"/messages/{stand['eins'].id}/attachments/{a.id}/nexpaper", json={"tresor": 7})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {"status": "created"}
    assert gesendet == [("rechnung.pdf", b"%PDF-1.4 rechnung", 7)]
    assert api("GET", "/nexpaper/vaults").json()["zuletzt"] == 7, "Wie im Browser gemerkt."

    fremder = _anhang(db, fremd["mail"])
    assert api("POST", f"/messages/{fremd['mail'].id}/attachments/{fremder.id}/nexpaper").status_code == 404
    assert api("POST", f"/messages/{stand['eins'].id}/attachments/{fremder.id}/nexpaper").status_code == 404
    assert len(gesendet) == 1


# --- Kontakte, Adressbücher ----------------------------------------------------------------- #

#: Der Anfang eines JPEG, wie Apple ihn in die Karte legt.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"


def test_kontakte_adressbuecher_und_foto(klient, api, db, person):  # noqa: F811
    mit = klient.post("/api/kontakte", json={"vorname": "Vera", "adresse": "vera@example.org"}).json()
    ohne = klient.post("/api/kontakte", json={"vorname": "Jonas", "adresse": "jonas@example.org"}).json()
    zeile = db.get(Kontakt, mit["id"])
    foto = base64.b64encode(JPEG).decode()
    zeile.roh = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Vera\r\nEMAIL:vera@example.org\r\n"
        f"PHOTO;ENCODING=b;TYPE=JPEG:{foto}\r\nEND:VCARD\r\n"
    )
    db.commit()

    kontakte = api("GET", "/contacts").json()
    assert kontakte == klient.get("/api/kontakte").json()
    assert {k["adresse"] for k in kontakte} == {"vera@example.org", "jonas@example.org"}
    assert {"id", "name", "adresse", "adressbuch_id", "hat_foto"} <= set(kontakte[0])
    assert [k["adresse"] for k in api("GET", "/contacts", params={"suche": "jonas"}).json()] == ["jonas@example.org"]

    bild = api("GET", f"/contacts/{mit['id']}/photo")
    assert bild.status_code == 200
    assert bild.headers["content-type"] == "image/jpeg"
    assert bild.content == JPEG
    assert api("GET", f"/contacts/{ohne['id']}/photo").status_code == 404

    buecher = api("GET", "/address-books").json()
    assert buecher == klient.get("/api/adressbuecher").json()
    assert all({"id", "name", "kontakte", "sichtbar"} <= set(b) for b in buecher)


def test_fremde_kontakte_gibt_es_nicht(api, db, fremd, zweiter_klient):
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])
    fremder = zweiter_klient.post("/api/kontakte", json={"vorname": "Kim", "adresse": "kim@example.org"}).json()
    assert api("GET", "/contacts").json() == []
    assert api("GET", f"/contacts/{fremder['id']}/photo").status_code == 404
