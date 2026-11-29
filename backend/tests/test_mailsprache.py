"""Die Sprache der Konto-Mails (konten 1.2.0, post 1.2.0).

Ausloeser (gemeldet 29.11.2026): Ein Betreiber bekam „New sign-in at nexmail“ auf Englisch, obwohl das Profil „Sprache: Deutsch“
zeigte. Das Konto hatte keine eigene Sprache („Wie der Browser“), die Seite sprach Deutsch, weil der Browser es tat,
und die Mail kannte nur Konto und Betreiber. Seit konten 1.2.0 haelt jede Anmeldung die Sprache des Browsers am Konto
fest (``browser_sprache``), und jede Mail nimmt die Kette des Moduls: eigene, Browser, Betreiber, dessen Browser,
Englisch.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal, einstellung_schreiben
from app.main import app
from app.models import Benutzer
from app.services import anmeldebremse, geraete_store, kontenpost, post_store, systempost
from app.services import benutzer as benutzerdienst
from conftest import aktueller_code, einrichten, zwei_faktor_an

PASSWORT = "sehr-geheim-123"
DEUTSCH = "de-DE,de;q=0.9,en;q=0.8"
FRANZOESISCH = "fr-CH,fr;q=0.9"


@pytest.fixture(autouse=True)
def freie_bremse():
    anmeldebremse.zuruecksetzen()
    yield
    anmeldebremse.zuruecksetzen()


@pytest.fixture
def post(monkeypatch):
    versandt: list[tuple[str, str, str, str]] = []
    monkeypatch.setattr(
        systempost, "senden", lambda db, an, betreff, text, html="": versandt.append((an, betreff, text, html))
    )
    monkeypatch.setattr(
        systempost, "lesen", lambda db: systempost.Postausgang(server="s.example", absender="a@example.com")
    )
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", "https://mail.example")
    return versandt


def _browser(sprache: str = "") -> TestClient:
    return TestClient(app, headers={"Accept-Language": sprache} if sprache else {})


def _zeile(db, name: str = "betreiber") -> Benutzer:
    db.expire_all()
    return db.query(Benutzer).filter(Benutzer.benutzername == name).one()


def _setzen(db, name: str = "betreiber", **werte) -> None:
    person = _zeile(db, name)
    for spalte, wert in werte.items():
        setattr(person, spalte, wert)
    db.commit()


def test_neue_anmeldung_aus_einem_deutschen_browser_kommt_auf_deutsch(klient, db, post):
    """Der Fall vom 29.11.2026: „Wie der Browser“, Browser Deutsch, Betreiber ohne Sprache."""
    einrichten(klient)
    _setzen(db, kontaktadresse="betreiber@example.com", kontaktadresse_zaehlt=True)
    assert _zeile(db).sprache == ""

    antwort = _browser(DEUTSCH).post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": PASSWORT})
    assert antwort.status_code == 200, antwort.text

    person = _zeile(db)
    assert (person.sprache, person.browser_sprache) == ("", "de")
    assert [an for an, *_ in post] == ["betreiber@example.com"]
    assert post[0][1].startswith("Neue Anmeldung bei nexmail"), post[0][1]


def test_die_eigene_sprache_geht_dem_browser_vor(klient, db, post):
    einrichten(klient)
    _setzen(db, kontaktadresse="betreiber@example.com", kontaktadresse_zaehlt=True, sprache="fr")

    _browser(DEUTSCH).post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": PASSWORT})

    person = _zeile(db)
    assert (person.sprache, person.browser_sprache) == ("fr", "de")
    assert post[0][1].startswith("Nouvelle connexion"), post[0][1]


def test_mit_zweitem_faktor_zaehlt_die_volle_anmeldung(klient, db):
    """Passwort, dann Code: die Sprache steht am Konto, sobald die Anmeldung ganz ist."""
    einrichten(klient)
    geheimnis, _ = zwei_faktor_an(klient)
    browser = _browser(FRANZOESISCH)
    erster = browser.post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": PASSWORT})
    assert erster.json()["schritt"] == "code"
    _setzen(db, totp_letzter_schritt=0)
    zweiter = browser.post("/api/auth/code", json={"code": aktueller_code(geheimnis)})
    assert zweiter.status_code == 200, zweiter.text
    assert _zeile(db).browser_sprache == "fr"


def test_einrichtung_haelt_die_sprache_des_browsers_fest(db):
    from conftest import EINRICHTUNGSCODE

    antwort = _browser(FRANZOESISCH).post(
        "/api/setup/konto",
        json={
            "benutzername": "betreiber",
            "passwort": PASSWORT,
            "anzeigename": "Betrieb",
            "einrichtungscode": EINRICHTUNGSCODE,
        },
    )
    assert antwort.status_code == 201, antwort.text
    person = _zeile(db)
    assert (person.sprache, person.browser_sprache) == ("", "fr")


def _einladen(browser: TestClient, adresse: str = "neu@example.com") -> None:
    antwort = browser.post(
        "/api/benutzer/einladungen", json={"adresse": adresse, "anzeigename": "Neu", "tage": 7, "senden": True}
    )
    assert antwort.status_code == 201, antwort.text


def test_die_einladung_spricht_die_eigene_sprache_der_einladenden_person_vor_ihrer_seite(klient, db, post):
    einrichten(klient)
    _setzen(db, sprache="de")
    klient.headers["Accept-Language"] = "en-GB,en;q=0.9"
    _einladen(klient)
    assert post[-1][0] == "neu@example.com"
    assert "lädt dich zu nexmail ein" in post[-1][1], post[-1][1]


def test_ohne_eigene_sprache_spricht_die_einladung_wie_die_seite(klient, db, post):
    einrichten(klient)
    _setzen(db, browser_sprache="de")
    klient.headers["Accept-Language"] = FRANZOESISCH
    _einladen(klient)
    assert "vous invite à nexmail" in post[-1][1], post[-1][1]


def test_ohne_eigene_sprache_und_seite_zaehlt_der_browser_der_einladenden_person(klient, db, post):
    einrichten(klient)
    _setzen(db, browser_sprache="fr")
    _einladen(klient)
    assert "vous invite à nexmail" in post[-1][1], post[-1][1]


def test_ein_zweiter_betreiber_laedt_in_seiner_sprache_ein_nicht_in_der_des_ersten(klient, db, post):
    einrichten(klient)
    _setzen(db, sprache="de")
    zweite = benutzerdienst.anlegen(db, "zweite", "auch-geheim-456")
    zweite.ist_betreiber = True
    zweite.sprache = "fr"
    db.commit()
    browser = _browser()
    antwort = browser.post("/api/auth/anmelden", json={"benutzername": "zweite", "passwort": "auch-geheim-456"})
    assert antwort.json()["schritt"] == "fertig", antwort.text
    _einladen(browser)
    assert "vous invite à nexmail" in post[-1][1], post[-1][1]


def test_eine_angenommene_einladung_waehlt_keine_sprache_und_folgt_dem_browser(klient, db):
    from app.services import einladung as einladungsdienst

    einrichten(klient)
    _setzen(db, sprache="en")
    _, schluessel = einladungsdienst.aussprechen(db, adresse="", anzeigename="Neu")
    antwort = _browser(DEUTSCH).post(
        f"/api/einladung/{schluessel}",
        json={"passwort": "neu-und-geheim-789", "anzeigename": "Neu", "benutzername": "neu", "kontaktadresse": ""},
    )
    assert antwort.status_code == 201, antwort.text
    neu = _zeile(db, "neu")
    assert (neu.sprache, neu.browser_sprache) == ("", "de")
    assert kontenpost.mail_sprache(db, neu.id) == "de"


def test_die_bestaetigungsmail_einer_angenommenen_einladung_spricht_schon_den_browser(klient, db, post):
    """Die Mail „Bestätige deine Adresse“ geht hinaus, bevor die Sitzung beginnt: die Sprache des Browsers muss
    schon mit der Annahme am Konto stehen (``accept_invite(browser=…)``), nicht erst mit der Anmeldung danach."""
    from app.services import einladung as einladungsdienst

    einrichten(klient)
    _setzen(db, sprache="en")
    _, schluessel = einladungsdienst.aussprechen(db, adresse="", anzeigename="Neu")
    antwort = _browser(DEUTSCH).post(
        f"/api/einladung/{schluessel}",
        json={
            "passwort": "neu-und-geheim-789",
            "anzeigename": "Neu",
            "benutzername": "neu",
            "kontaktadresse": "neu@example.com",
        },
    )
    assert antwort.status_code == 201, antwort.text
    assert [an for an, *_ in post] == ["neu@example.com"]
    assert post[0][1].startswith("Bestätige deine Adresse"), post[0][1]


def test_die_kette_ohne_eigene_sprache_und_browser_ist_die_des_betreibers(klient, db):
    einrichten(klient)
    _setzen(db, sprache="", browser_sprache="fr")
    zweiter = benutzerdienst.anlegen(db, "zweiter", "auch-geheim-456")
    db.commit()
    assert kontenpost.mail_sprache(db, zweiter.id) == "fr"
    _setzen(db, "zweiter", browser_sprache="de")
    assert kontenpost.mail_sprache(db, zweiter.id) == "de"
    assert kontenpost.mail_sprache(db, None) == "fr"


def test_der_empfaenger_der_outbox_folgt_derselben_kette(klient, db):
    einrichten(klient)
    _setzen(
        db, sprache="", browser_sprache="de", kontaktadresse="betreiber@example.com", kontaktadresse_zaehlt=True
    )
    person = _zeile(db)
    assert post_store.PostStore(db).recipient(person.id).language == "de"
    _setzen(db, sprache="fr")
    assert post_store.PostStore(db).recipient(person.id).language == "fr"


def test_geraete_hoeren_dieselbe_kette(klient, db):
    """Mitteilungen an iPhone und Mac (``Holder.language``): wie die Mails, nicht nur Konto und Betreiber."""
    einrichten(klient)
    _setzen(db, sprache="", browser_sprache="fr")
    person = _zeile(db)
    assert geraete_store.store_fuer(db).holder(person.id).language == "fr"
