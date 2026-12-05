"""Passkeys in nexmail (Kontenmodul Teil 2): hinzufuegen mit dem Passwort, anmelden ohne Passwort und ohne Code,
entfernen, der Schalter des Betreibers, und nur mit einer https-Adresse."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal, einstellung_schreiben
from app.main import app
from app.services import anmeldebremse
from app.vendor.nexkonten import passkeys
from conftest import einrichten, zwei_faktor_an

sys.path.insert(0, str(Path(__file__).resolve().parent / "nexkonten"))
from webauthn_device import Device  # noqa: E402

PASSWORT = "sehr-geheim-123"
ADRESSE = "https://mail.example"


@pytest.fixture(autouse=True)
def frisch():
    anmeldebremse.zuruecksetzen()
    passkeys.forget()
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", ADRESSE)
    yield
    passkeys.forget()


def _hinzufuegen(klient: TestClient, geraet: Device, passwort: str = PASSWORT):
    start = klient.post("/api/auth/passkeys/start", json={"passwort": passwort})
    if start.status_code != 200:
        return start
    return klient.post("/api/auth/passkeys", json={"credential": geraet.create(start.json()), "name": "Laptop"})


def _anmelden(klient: TestClient, geraet: Device):
    start = klient.post("/api/auth/passkey/start")
    assert start.status_code == 200, start.text
    return klient.post("/api/auth/passkey", json={"credential": geraet.get(start.json())})


def test_mit_passkey_anmelden_ohne_passwort_und_ohne_code(klient):
    einrichten(klient)
    zwei_faktor_an(klient)
    geraet = Device(ADRESSE, "mail.example")
    neu = _hinzufuegen(klient, geraet)
    assert neu.status_code == 201, neu.text
    liste = klient.get("/api/auth/passkeys").json()
    assert liste["erlaubt"] is True and [p["name"] for p in liste["passkeys"]] == ["Laptop"]

    browser = TestClient(app)
    assert browser.get("/api/auth/passkey").json()["an"] is True
    antwort = _anmelden(browser, geraet)
    assert antwort.status_code == 200 and antwort.json()["schritt"] == "fertig", antwort.text
    assert browser.get("/api/auth/ich").json()["benutzername"] == "betreiber"


def test_hinzufuegen_nur_mit_dem_passwort(klient):
    einrichten(klient)
    antwort = _hinzufuegen(klient, Device(ADRESSE, "mail.example"), passwort="falsch-falsch")
    assert antwort.status_code == 401, antwort.text
    assert klient.get("/api/auth/passkeys").json()["passkeys"] == []


def test_entfernen_und_ein_fremder_passkey_meldet_nicht_an(klient):
    einrichten(klient)
    geraet = Device(ADRESSE, "mail.example")
    assert _hinzufuegen(klient, geraet).status_code == 201
    uid = klient.get("/api/auth/passkeys").json()["passkeys"][0]["uid"]
    weg = klient.post(f"/api/auth/passkeys/{uid}/entfernen", json={"passwort": PASSWORT})
    assert weg.status_code == 204, weg.text
    assert _anmelden(TestClient(app), geraet).status_code == 401
    assert _anmelden(TestClient(app), Device(ADRESSE, "mail.example")).status_code == 401


def test_der_betreiber_schaltet_passkeys_ab(klient):
    einrichten(klient)
    geraet = Device(ADRESSE, "mail.example")
    assert _hinzufuegen(klient, geraet).status_code == 201
    aus = klient.put("/api/oidc/admin/anmeldung", json={"passkeys_erlaubt": False})
    assert aus.status_code == 200 and aus.json()["passkeys_erlaubt"] is False
    browser = TestClient(app)
    assert browser.get("/api/auth/passkey").json()["an"] is False
    assert browser.post("/api/auth/passkey/start").status_code == 409


def test_ohne_https_adresse_keine_passkeys(klient):
    einrichten(klient)
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", "http://mail.example")
    assert TestClient(app).get("/api/auth/passkey").json()["an"] is False
    liste = klient.get("/api/auth/passkeys").json()
    assert liste["erlaubt"] is False and liste["grund"] == "passkeys_off"
    # E39, wie nexnotes: der Kasten steht trotzdem, weil der Betreiber Passkeys erlaubt; nur das Anlegen scheitert.
    assert liste["eingeschaltet"] is True
    # konten 1.1.0 (E49): ohne https-Adresse bietet der Kasten keinen Knopf, er sagt, was fehlt.
    assert liste["passkeys_can_add"] is False
    with SessionLocal() as db:
        einstellung_schreiben(db, "passkeys_erlaubt", "0")
    assert klient.get("/api/auth/passkeys").json()["eingeschaltet"] is False


def test_auf_localhost_gehoert_der_passkey_zur_seite_selbst(klient):
    """Browser erlauben WebAuthn auf localhost ohne https; die Seite laeuft dort oft unter einem anderen Port als die
    eingetragene Adresse. Der Passkey gehoert dann zu ``localhost``, nirgends sonst."""
    einrichten(klient)
    lokal = TestClient(app, base_url="http://localhost:8399", headers={"origin": "http://localhost:5173"})
    assert lokal.post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": PASSWORT}).status_code == 200
    geraet = Device("http://localhost:5173", "localhost")
    assert lokal.get("/api/auth/passkeys").json()["erlaubt"] is True
    assert lokal.get("/api/auth/passkeys").json()["passkeys_can_add"] is True
    assert _hinzufuegen(lokal, geraet).status_code == 201
    browser = TestClient(app, base_url="http://localhost:8399", headers={"origin": "http://localhost:5173"})
    assert browser.get("/api/auth/passkey").json()["an"] is True
    assert _anmelden(browser, geraet).status_code == 200
    # Derselbe Passkey taugt unter der echten Adresse nicht.
    assert _anmelden(TestClient(app), geraet).status_code == 401


def test_ein_passkey_ist_der_zweite_schritt_wenn_der_betreiber_ihn_verlangt(klient):
    """Entscheidung 25.11.2026: Ein Passkey zaehlt als zweiter Faktor. Mit „fuer alle verlangen“ folgt er dem
    Passwort; eine Authenticator-App muss nicht dazu. Ohne den Schalter genuegt das Passwort wie bisher."""
    einrichten(klient)
    geraet = Device(ADRESSE, "mail.example")
    assert _hinzufuegen(klient, geraet).status_code == 201
    daten = {"benutzername": "betreiber", "passwort": PASSWORT}
    assert TestClient(app).post("/api/auth/anmelden", json=daten).json()["schritt"] == "fertig"

    assert klient.put("/api/oidc/admin/anmeldung", json={"zwei_faktor_fuer_alle": True}).status_code == 200
    browser = TestClient(app)
    erst = browser.post("/api/auth/anmelden", json=daten)
    assert erst.json()["schritt"] == "passkey", erst.text
    assert browser.get("/api/auth/ich").status_code == 401
    assert _anmelden(browser, geraet).status_code == 200
    assert browser.get("/api/auth/ich").json()["benutzername"] == "betreiber"


def test_passkey_hinzufuegen_zaehlt_eine_gesetzte_adresse_allein(klient):
    """konten c0b07ab: Ist eine öffentliche Adresse gesetzt, entscheidet nur sie (und nur mit https); ohne Adresse geht
    es nur auf localhost. Eine http-Adresse wird auch auf localhost nicht zum Knopf."""
    einrichten(klient)
    lokal = TestClient(app, base_url="http://localhost:8399", headers={"origin": "http://localhost:5173"})
    assert lokal.post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": PASSWORT}).status_code == 200
    # Ohne Adresse auf localhost: der Knopf. Die Adresse der Anfrage ist nie Ersatz für die öffentliche (nur origin und
    # request_url).
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", "")
    assert lokal.get("/api/auth/passkeys").json()["passkeys_can_add"] is True
    # Ohne Adresse unter einem anderen Namen als localhost: kein Knopf, auch nicht mit der Adresse der Anfrage.
    assert klient.get("/api/auth/passkeys").json()["passkeys_can_add"] is False
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", "http://mail.example.com")
    assert lokal.get("/api/auth/passkeys").json()["passkeys_can_add"] is False
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", "https://mail.example.com")
    assert lokal.get("/api/auth/passkeys").json()["passkeys_can_add"] is True
    assert klient.get("/api/auth/passkeys").json()["passkeys_can_add"] is True


# --- konten 1.4.0: der Abschnitt „Sicherheit“ in allen Apps gleich (Besitzer der Apps, 05.12.2026) ---------------


def _ohne_passwort() -> None:
    """Das Konto meldet sich nur noch beim Anbieter an (kein Passwort); die Sitzung ist frisch angelegt."""
    from app.models import Benutzer

    with SessionLocal() as db:
        person = db.query(Benutzer).filter(Benutzer.benutzername == "betreiber").one()
        person.passwort_hash = ""
        db.commit()


def _sitzung_angelegt(vor_stunden: float) -> None:
    """Wann die Anmeldung beim Anbieter war: Nur eine frische (``common.fresh_sign_in``) bestaetigt ohne Passwort."""
    from datetime import timedelta

    from app.models import Sitzung, utcnow

    with SessionLocal() as db:
        for s in db.query(Sitzung).all():
            s.angelegt = utcnow() - timedelta(hours=vor_stunden)
        db.commit()


def test_ein_konto_ohne_passwort_richtet_keine_authenticator_app_ein(klient):
    """Punkt 1: Den zweiten Faktor prueft der Anbieter; Beginn und Bestaetigen lehnen ab (409 ``oidc_account``)."""
    einrichten(klient)
    assert klient.post("/api/auth/zwei-faktor/starten").status_code == 200
    _ohne_passwort()
    for antwort in (
        klient.post("/api/auth/zwei-faktor/starten"),
        klient.post("/api/auth/zwei-faktor/bestaetigen", json={"code": "123456"}),
        klient.post("/api/auth/zwei-faktor/bestaetigen", json={"code": "123456", "passwort": ""}),
    ):
        assert (antwort.status_code, antwort.json()["detail"]) == (409, "oidc_account"), antwort.text
    assert klient.get("/api/auth/ich").json()["zwei_faktor_aktiv"] is False


def test_eine_app_von_frueher_schaltet_ein_konto_ohne_passwort_frisch_angemeldet_aus(klient):
    """Punkt 1: Eine App von frueher geht mit einer frischen Anmeldung beim Anbieter weg, ohne sie nicht."""
    einrichten(klient)
    zwei_faktor_an(klient)
    _ohne_passwort()
    _sitzung_angelegt(2)
    alt = klient.post("/api/auth/zwei-faktor/aus", json={"passwort": ""})
    assert (alt.status_code, alt.json()["detail"]) == (403, "fresh_sign_in_needed"), alt.text
    assert klient.get("/api/auth/ich").json()["zwei_faktor_aktiv"] is True

    _sitzung_angelegt(0)
    assert klient.post("/api/auth/zwei-faktor/aus", json={"passwort": ""}).status_code == 204
    assert klient.get("/api/auth/ich").json()["zwei_faktor_aktiv"] is False


def test_neue_codes_mit_einem_passkey_allein(klient):
    """Punkt 2: neue Codes mit jedem zweiten Faktor (``factor.new_codes``), ohne einen ``factor_missing``."""
    einrichten(klient)
    ohne = klient.post("/api/auth/zwei-faktor/codes", json={"passwort": PASSWORT})
    assert (ohne.status_code, ohne.json()["detail"]) == (409, "factor_missing"), ohne.text

    alte = _hinzufuegen(klient, Device(ADRESSE, "mail.example")).json()["recovery_codes"]
    assert klient.post("/api/auth/zwei-faktor/codes", json={"passwort": "falsch-falsch-1"}).status_code == 401
    neue = klient.post("/api/auth/zwei-faktor/codes", json={"passwort": PASSWORT})
    assert neue.status_code == 200, neue.text
    assert len(neue.json()["codes"]) == 10 and not set(neue.json()["codes"]) & set(alte)

    # Ein Konto ohne Passwort bestaetigt mit der frischen Anmeldung beim Anbieter.
    _ohne_passwort()
    assert klient.post("/api/auth/zwei-faktor/codes", json={"passwort": ""}).status_code == 200


def test_der_erste_passkey_bringt_codes_und_ich_zaehlt_die_passkeys(klient):
    """Punkt 3 und 5: Der erste zweite Faktor bringt Codes, ein Passkey auch; ein weiterer nicht. ``ich`` nennt die
    Zahl der Passkeys."""
    einrichten(klient)
    assert klient.get("/api/auth/ich").json()["passkeys"] == 0
    erster = _hinzufuegen(klient, Device(ADRESSE, "mail.example"))
    assert erster.status_code == 201, erster.text
    assert len(erster.json()["recovery_codes"]) == 10
    ich = klient.get("/api/auth/ich").json()
    assert (ich["passkeys"], ich["offene_codes"]) == (1, 10)

    zweiter = _hinzufuegen(klient, Device(ADRESSE, "mail.example"))
    assert zweiter.status_code == 201 and zweiter.json()["recovery_codes"] is None
    ich = klient.get("/api/auth/ich").json()
    assert (ich["passkeys"], ich["offene_codes"]) == (2, 10)

    # Mit dem letzten Passkey verfallen die Codes (im Modul, ``passkeys.remove``).
    for p in klient.get("/api/auth/passkeys").json()["passkeys"]:
        assert klient.post(f"/api/auth/passkeys/{p['uid']}/entfernen", json={"passwort": PASSWORT}).status_code == 204
    ich = klient.get("/api/auth/ich").json()
    assert (ich["passkeys"], ich["offene_codes"]) == (0, 0)


def test_ein_passkey_neben_der_app_bringt_keine_neuen_codes(klient):
    einrichten(klient)
    zwei_faktor_an(klient)
    neu = _hinzufuegen(klient, Device(ADRESSE, "mail.example"))
    assert neu.status_code == 201 and neu.json()["recovery_codes"] is None


def test_mit_passkey_als_zweitem_schritt_nimmt_der_code_schritt_einen_wiederherstellungscode(klient):
    """Punkt 4: ``code`` ist nur ``False``, wenn kein Code mehr uebrig ist; sonst nimmt ``/code`` einen."""
    from app.models import Wiederherstellungscode

    einrichten(klient)
    codes = _hinzufuegen(klient, Device(ADRESSE, "mail.example")).json()["recovery_codes"]
    assert klient.put("/api/oidc/admin/anmeldung", json={"zwei_faktor_fuer_alle": True}).status_code == 200
    daten = {"benutzername": "betreiber", "passwort": PASSWORT}

    browser = TestClient(app)
    erst = browser.post("/api/auth/anmelden", json=daten)
    assert (erst.json()["schritt"], erst.json()["code"]) == ("passkey", True), erst.text
    assert browser.post("/api/auth/code", json={"code": "123456"}).status_code == 401
    assert browser.get("/api/auth/ich").status_code == 401
    weiter = browser.post("/api/auth/code", json={"code": codes[0]})
    assert weiter.status_code == 200 and weiter.json()["schritt"] == "fertig", weiter.text
    assert browser.get("/api/auth/ich").json()["offene_codes"] == 9

    # Ohne uebrige Codes bleibt nur der Passkey (kein Codefeld).
    with SessionLocal() as db:
        db.query(Wiederherstellungscode).delete()
        db.commit()
    anderer = TestClient(app)
    erst = anderer.post("/api/auth/anmelden", json=daten)
    assert (erst.json()["schritt"], erst.json()["code"]) == ("passkey", False), erst.text
    assert anderer.post("/api/auth/code", json={"code": codes[1]}).status_code == 401
    assert anderer.get("/api/auth/ich").status_code == 401


def test_beim_einrichten_waehlt_ein_konto_mit_passwort_einen_passkey_statt_der_app(klient, db):
    """konten 1.4.0: Auf der Anmeldeseite (``schritt: einrichten``) darf auch ein Konto mit Passwort einen Passkey
    hinzufuegen, bestaetigt mit dem Passwort; danach ist die Sitzung voll und die Codes kommen mit."""
    from app.services import benutzer as benutzerdienst

    einrichten(klient)
    benutzerdienst.anlegen(db, "zweiter", "auch-geheim-456")
    db.commit()
    assert klient.put("/api/oidc/admin/anmeldung", json={"zwei_faktor_fuer_alle": True}).status_code == 200
    browser = TestClient(app)
    erst = browser.post("/api/auth/anmelden", json={"benutzername": "zweiter", "passwort": "auch-geheim-456"})
    assert erst.json()["schritt"] == "einrichten", erst.text
    einrichtung = browser.get("/api/auth/einrichtung").json()
    assert einrichtung["hat_kennwort"] is True and einrichtung["geheimnis"] and einrichtung["benutzername"] == "zweiter"
    assert browser.get("/api/auth/ich").status_code == 401
    assert browser.get("/api/auth/passkeys").status_code == 200

    geraet = Device(ADRESSE, "mail.example")
    assert _hinzufuegen(browser, geraet, passwort="falsch-falsch").status_code == 401
    assert browser.get("/api/auth/ich").status_code == 401
    neu = _hinzufuegen(browser, geraet, passwort="auch-geheim-456")
    assert neu.status_code == 201 and len(neu.json()["recovery_codes"]) == 10, neu.text
    ich = browser.get("/api/auth/ich").json()
    assert (ich["benutzername"], ich["zweiter_faktor"], ich["zwei_faktor_aktiv"]) == ("zweiter", "passkey", False)


def test_im_code_schritt_legt_niemand_einen_passkey_dazu(klient):
    """Wer nur das Passwort kennt, kommt mit der halben Sitzung des Code-Schritts nicht an die Passkeys: Hinzufuegen
    geht nur, solange das Konto noch gar keinen zweiten Faktor hat."""
    einrichten(klient)
    zwei_faktor_an(klient)
    browser = TestClient(app)
    erst = browser.post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": PASSWORT})
    assert erst.json()["schritt"] == "code", erst.text
    assert browser.get("/api/auth/passkeys").status_code == 401
    assert browser.post("/api/auth/passkeys/start", json={"passwort": PASSWORT}).status_code == 401
    assert browser.post("/api/auth/passkeys", json={"credential": {}, "name": "x"}).status_code == 401
