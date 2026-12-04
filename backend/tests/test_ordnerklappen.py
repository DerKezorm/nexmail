"""Der Klapp-Zustand der Ordnerspalte am Konto (Issue #32, Runde 2, 04.12.2026).

Gemeldet: Nach Schließen des Browsers und neuer Anmeldung war der Baum wieder zugeklappt. Der Stand lag nur im
``localStorage`` des Browsers; jetzt steht er am Konto (``/api/ordnerklappen``).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import Benutzer, Ordner
from app.routers import ordnerklappen as klappwege
from conftest import anmelden, zweiten_benutzer_anlegen
from test_app_flaeche import kein_cookie, person, postfach  # noqa: F401 - Fixtures

WEG = "/api/ordnerklappen"


@pytest.fixture
def stand(db, person):  # noqa: F811
    konto, eingang, archiv = postfach(db, person)
    return {"konto": konto, "eingang": eingang, "archiv": archiv}


@pytest.fixture
def fremd(db, person):  # noqa: F811
    zweiter, geheimnis = zweiten_benutzer_anlegen(db)
    konto, eingang, archiv = postfach(db, zweiter, "fremd@example.com")
    return {"person": zweiter, "geheimnis": geheimnis, "konto": konto, "eingang": eingang, "archiv": archiv}


def test_ohne_anmeldung_401(kein_cookie, person):  # noqa: F811
    assert kein_cookie.get(WEG).status_code == 401
    assert kein_cookie.put(WEG, json={"offen": [], "zu": []}).status_code == 401


def test_noch_nie_gespeichert_ist_nicht_alles_zu(klient, stand):
    """Die Oberfläche muss unterscheiden können: hinaufschicken oder übernehmen."""
    assert klient.get(WEG).json() == {"offen": [], "zu": [], "gespeichert": False}


def test_gespeichert_und_wieder_gelesen(klient, stand):
    wunsch = {"offen": [str(stand["archiv"].id)], "zu": [stand["konto"].id]}
    antwort = klient.put(WEG, json=wunsch)
    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {**wunsch, "gespeichert": True}
    assert klient.get(WEG).json() == {**wunsch, "gespeichert": True}


def test_alles_zu_ist_ein_gespeicherter_stand(klient, stand):
    klient.put(WEG, json={"offen": [str(stand["archiv"].id)], "zu": []})
    klient.put(WEG, json={"offen": [], "zu": []})
    assert klient.get(WEG).json() == {"offen": [], "zu": [], "gespeichert": True}


def test_fremdes_unbekanntes_kaputtes_und_doppeltes_faellt_weg(klient, stand, fremd):
    antwort = klient.put(
        WEG,
        json={
            "offen": [
                str(stand["archiv"].id),
                str(fremd["archiv"].id),
                "999999",
                "abc",
                str(stand["archiv"].id),
                str(stand["eingang"].id),
            ],
            "zu": [fremd["konto"].id, "gibt-es-nicht", stand["konto"].id, stand["konto"].id],
        },
    )
    erwartet = {
        "offen": [str(stand["archiv"].id), str(stand["eingang"].id)],
        "zu": [stand["konto"].id],
        "gespeichert": True,
    }
    assert antwort.json() == erwartet
    assert klient.get(WEG).json() == erwartet


def test_eine_zweite_person_hat_ihren_eigenen_stand(klient, zweiter_klient, stand, fremd):
    """Und eine zweite Sitzung derselben Person liest, was die erste schrieb (so sieht die neue Anmeldung aus)."""
    klient.put(WEG, json={"offen": [str(stand["archiv"].id)], "zu": [stand["konto"].id]})
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", fremd["geheimnis"])

    assert zweiter_klient.get(WEG).json() == {"offen": [], "zu": [], "gespeichert": False}
    zweiter_klient.put(WEG, json={"offen": [str(fremd["archiv"].id)], "zu": []})
    assert klient.get(WEG).json()["offen"] == [str(stand["archiv"].id)]


def test_ein_geloeschter_ordner_verschwindet_beim_lesen(klient, db, stand):
    klient.put(WEG, json={"offen": [str(stand["archiv"].id), str(stand["eingang"].id)], "zu": []})
    db.delete(stand["archiv"])
    db.commit()
    assert klient.get(WEG).json()["offen"] == [str(stand["eingang"].id)]


def test_viele_ordner_passen(klient, db, stand):
    """80 Ordner in vier Postfächern sind der gemeldete Fall; die Grenze liegt weit darüber."""
    viele = [Ordner(konto_id=stand["konto"].id, pfad=f"Kunden/{i}", name=str(i), uidvalidity=1) for i in range(300)]
    db.add_all(viele)
    db.commit()
    antwort = klient.put(WEG, json={"offen": [str(o.id) for o in viele], "zu": []})
    assert len(antwort.json()["offen"]) == 300
    assert klappwege.HOECHSTENS_ORDNER >= 1000


def test_kaputtes_in_der_spalte_heisst_noch_nie_gespeichert(klient, db, stand):
    zeile = db.query(Benutzer).filter_by(benutzername="betreiber").one()
    for roh in ("{kaputt", "[1, 2]", '"text"'):
        zeile.ordnerklappen = roh
        db.commit()
        assert klient.get(WEG).json() == {"offen": [], "zu": [], "gespeichert": False}
    zeile.ordnerklappen = '{"offen": [1, "x"], "zu": "nein"}'
    db.commit()
    assert klient.get(WEG).json() == {"offen": [], "zu": [], "gespeichert": True}


def test_eine_neue_sitzung_derselben_person_sieht_denselben_stand(klient, zweiter_klient, db, stand):
    """Der gemeldete Fall: Browser zu, wieder auf, neu angemeldet."""
    zweiter, geheimnis = zweiten_benutzer_anlegen(db, "dritte", "noch-geheimer-789")
    konto, _, archiv = postfach(db, zweiter, "dritte@example.com")
    anmelden(zweiter_klient, "dritte", "noch-geheimer-789", geheimnis)
    zweiter_klient.put(WEG, json={"offen": [str(archiv.id)], "zu": [konto.id]})

    # Derselbe Code gilt kein zweites Mal; der Test meldet sich in derselben halben Minute noch einmal an.
    db.refresh(zweiter)
    zweiter.totp_letzter_schritt = 0
    db.commit()
    with TestClient(app) as neuer_browser:
        anmelden(neuer_browser, "dritte", "noch-geheimer-789", geheimnis)
        assert neuer_browser.get(WEG).json() == {"offen": [str(archiv.id)], "zu": [konto.id], "gespeichert": True}
