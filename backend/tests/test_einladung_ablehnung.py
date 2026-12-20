"""Eine Einladung an eine Adresse, die der Mailserver ablehnt.

⚠️ **Die Oberfläche meldete Erfolg** (20.12.2026): Lehnte der Server einen Eingeladenen mit 550 ab, blieb die Mail mit
Warnung im Postausgang, und ``einladen`` antwortete 200 mit der Zahl der Empfänger, als wäre nichts. Jetzt nennt die
Antwort, was das Schreibfenster nennt: ``stand``, ``fehler``, ``fehler_art``, ``fehler_werte``.

Der Mailserver ist der Doppelgänger aus ``test_senden_ablehnung.py`` (echtes ``smtplib``, echter Socket).
"""

from __future__ import annotations

import json

from app.models import Ausgang
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture
from test_senden_ablehnung import UNBEKANNT, ablage, mx  # noqa: F401 - Fixtures
from test_termineinladung import _termin, welt  # noqa: F401 - Fixture


def _leute(*adressen: str) -> str:
    return json.dumps([{"name": "", "adresse": a, "antwort": "NEEDS-ACTION"} for a in adressen])


def test_eine_abgelehnte_einladung_meldet_den_grund(klient, db, welt, mx, ablage):
    person, kalender, _ = welt
    mx.ablehnen["niemand@example.com"] = UNBEKANNT
    termin = _termin(db, person, kalender, teilnehmer=_leute("niemand@example.com"))

    antwort = klient.post(f"/api/kalender/termine/{termin.id}/einladen")

    assert antwort.status_code == 200, antwort.text
    ergebnis = antwort.json()
    assert ergebnis["empfaenger"] == 1
    assert ergebnis["stand"] == "gescheitert"
    assert ergebnis["fehler_art"] == "empfaenger_abgelehnt"
    assert "niemand@example.com (550 5.1.1" in ergebnis["fehler_werte"]["empfaenger"]
    assert "niemand@example.com" in ergebnis["fehler"]
    assert db.query(Ausgang).one().stand == "gescheitert"


def test_teilweise_abgelehnt_heisst_gesendet_mit_grund(klient, db, welt, mx, ablage):
    person, kalender, _ = welt
    mx.ablehnen["niemand@example.com"] = UNBEKANNT
    termin = _termin(db, person, kalender, teilnehmer=_leute("niemand@example.com", "carla@example.net"))

    ergebnis = klient.post(f"/api/kalender/termine/{termin.id}/einladen").json()

    assert ergebnis["stand"] == "gesendet"
    assert ergebnis["fehler_art"] == "teilweise_zugestellt"
    assert "niemand@example.com" in ergebnis["fehler_werte"]["empfaenger"]
    assert [an for an, _ in mx.zugestellt] == [["carla@example.net"]]


def test_eine_zugestellte_einladung_meldet_keinen_fehler(klient, db, welt, mx, ablage):
    person, kalender, _ = welt
    termin = _termin(db, person, kalender, teilnehmer=_leute("carla@example.net"))

    ergebnis = klient.post(f"/api/kalender/termine/{termin.id}/einladen").json()

    assert ergebnis == {"empfaenger": 1, "stand": "gesendet", "fehler": "", "fehler_art": "", "fehler_werte": {}}
