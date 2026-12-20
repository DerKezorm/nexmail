"""Die angezeigte Herkunft eines Kalenders oder Adressbuchs traegt nie Zugangsdaten (20.12.2026).

Bis dahin stand bei einer Adresse wie ``https://name:wert@rechner/…`` der Teil ``name:wert@rechner`` als
``herkunft`` da: in ``GET /api/kalender`` (und damit in ``/api/app/1/calendars``), in den Einstellungen und im
Trennen-Fenster. Die Adresse selbst bleibt, wie sie eingegeben wurde; sonst ginge das Abo nicht mehr.
"""

from __future__ import annotations

import pytest

from app.models import Adressbuch, Benutzer, Kalender
from app.services import adresse, kalenderabgleich
from conftest import einrichten
from test_adressbuecher_api import welt as buchwelt  # noqa: F401

GEHEIM = "s3cr3t-Wert"


@pytest.mark.parametrize(
    ("eingabe", "rechner"),
    [
        (f"https://anna:{GEHEIM}@dav.example.org:8443/cal/x.ics", "dav.example.org:8443"),
        (f"http://anna:{GEHEIM}@dav.example.org/x", "dav.example.org"),
        ("https://dav.example.org/anna@example.org/basic.ics", "dav.example.org"),
        ("webcal://kal.example.net/feiertage.ics?jahr=2027", "kal.example.net"),
        (f"https://anna:{GEHEIM}@[fd00::1]:5232/", "[fd00::1]:5232"),
        ("dav.example.org", "dav.example.org"),
        (f"anna:{GEHEIM}@dav.example.org", "dav.example.org"),
        # Ein Passwort mit ``/`` zerreisst die Adresse: lieber leer als halb.
        (f"https://anna:{GEHEIM}/x@dav.example.org/", ""),
    ],
)
def test_der_rechner_einer_adresse_traegt_keine_zugangsdaten(eingabe, rechner):
    assert adresse.rechner(eingabe) == rechner
    assert GEHEIM not in adresse.ohne_zugang(eingabe)


def test_ohne_zugang_laesst_eine_adresse_ohne_zugangsdaten_wie_sie_ist():
    for gut in ("https://dav.example.org/anna@example.org/basic.ics", "https://kal.example.net/a.ics?x=1"):
        assert adresse.ohne_zugang(gut) == gut
    assert adresse.ohne_zugang(f"https://anna:{GEHEIM}@dav.example.org/x.ics") == "https://dav.example.org/x.ics"


def test_ein_abo_mit_zugangsdaten_zeigt_nur_den_rechner(klient, db, monkeypatch):
    einrichten(klient)
    monkeypatch.setattr(kalenderabgleich, "abgleichen", lambda db, kalender: None)
    url = f"https://anna:{GEHEIM}@dav.example.org:8443/cal/feiertage.ics"

    antwort = klient.post("/api/kalender/abo", json={"url": url, "name": ""})

    assert antwort.status_code == 201, antwort.text
    zeilen = [k for k in klient.get("/api/kalender").json() if k["art"] == "ics"]
    assert [k["herkunft"] for k in zeilen] == ["dav.example.org:8443"]
    assert GEHEIM not in str(klient.get("/api/kalender").json())
    # Die Adresse selbst bleibt, das Abo braucht sie.
    assert db.query(Kalender).filter(Kalender.art == "ics").one().url == url


def test_ein_adressbuch_von_einer_adresse_mit_zugangsdaten_zeigt_nur_den_rechner(klient, buchwelt):  # noqa: F811
    antwort = klient.post(
        "/api/adressbuecher/verbinden",
        json={
            "art": "carddav",
            "adresse": f"https://vera:{GEHEIM}@dav.example.org/",
            "benutzer": "vera",
            "passwort": "geheim",
            "auswahl": [{"url": "https://dav.example.org/addressbooks/vera/privat/", "name": ""}],
        },
    )

    assert antwort.status_code == 200, antwort.text
    buecher = [b for b in klient.get("/api/adressbuecher").json() if not b["ist_lokal"]]
    assert [b["herkunft"] for b in buecher] == ["dav.example.org"]
    assert GEHEIM not in str(buecher)
