"""Der Versandplan schickt Geplantes zu seiner Zeit, nicht bis zu einer Minute danach (``takt._versandschleife``).

Seit 20.12.2026. Vorher sah der Faden nur alle 60 Sekunden nach: „Senden rückholen“ mit 30 Sekunden ging nach 37 bis
76 Sekunden hinaus. Hier läuft der echte Faden mit kurzen echten Zeiten; das Nachsehen bleibt auf 60 Sekunden, damit
nur das Schlafen bis zum Fälligen und das Wecken die Mail rechtzeitig hinausbringen können. SMTP und IMAP sind
Doppelgänger aus ``test_verfassen``.
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest

from app.models import Ausgang, Benutzer, utcnow
from app.services import konten, senden, takt
from conftest import zweiten_benutzer_anlegen
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture
from test_verfassen import _entwurf, postausgang  # noqa: F401 - Fixture


@pytest.fixture
def plan():
    """Der echte Faden des Versandplans; danach muss er auf ``anhalten`` sofort enden."""
    assert takt.VERSANDPLAN_NACHSEHEN_SEKUNDEN == 60
    takt._versand_halt.clear()
    takt._versand_wecken.clear()
    faden = threading.Thread(target=takt._versandschleife, name="test-versandplan", daemon=True)
    faden.start()
    time.sleep(0.05)  # Er liegt im ersten Warten.
    yield faden
    beginn = time.monotonic()
    takt._versand_halt.set()
    takt._versand_wecken.set()
    faden.join(2)
    assert not faden.is_alive() and time.monotonic() - beginn < 1


def _in(sekunden: float):
    return utcnow() + timedelta(seconds=sekunden)


def _warten_bis(bedingung, frist: float) -> float | None:
    """Sekunden, bis ``bedingung`` gilt, oder None nach ``frist``."""
    beginn = time.monotonic()
    while time.monotonic() - beginn < frist:
        if bedingung():
            return time.monotonic() - beginn
        time.sleep(0.02)
    return None


def test_eine_mail_mit_rueckholfrist_geht_zu_ihrer_zeit_hinaus(db, postausgang, plan):
    konto_, smtp, _ = postausgang

    senden.einreihen(db, konto_, _entwurf(betreff="Gleich"), senden_ab=_in(0.3))
    time.sleep(0.15)
    assert smtp.gesendet == []  # Nicht vor der Zeit.
    dauer = _warten_bis(lambda: len(smtp.gesendet) == 1, 1.2)

    assert dauer is not None and dauer < 1.0


def test_was_spaeter_dran_ist_geht_nicht_vorher(db, postausgang, plan):
    konto_, smtp, _ = postausgang

    zeile = senden.einreihen(db, konto_, _entwurf(), senden_ab=_in(3600))
    time.sleep(0.6)

    assert smtp.gesendet == []
    db.refresh(zeile)
    assert zeile.stand == "wartet"


def test_ein_spaeter_eingereihter_frueherer_eintrag_weckt_und_geht_zuerst(db, postausgang, plan):
    """Der Faden schläft auf den Eintrag in 30 Sekunden; der neue in 0,3 Sekunden muss ihn wecken."""
    konto_, smtp, _ = postausgang

    senden.einreihen(db, konto_, _entwurf(betreff="Spaeter"), senden_ab=_in(30))
    time.sleep(0.2)
    senden.einreihen(db, konto_, _entwurf(betreff="Frueher"), senden_ab=_in(0.3))

    assert _warten_bis(lambda: len(smtp.gesendet) == 1, 1.2) is not None
    assert b"Frueher" in smtp.gesendet[0][2]
    time.sleep(0.2)
    assert len(smtp.gesendet) == 1


def test_ein_eintrag_der_nicht_hinausgeht_dreht_keine_enge_schleife(db, postausgang, monkeypatch, plan):
    """Fällig, aber er scheitert und bleibt fällig: Der Faden versucht es in der Mindestpause, nicht in einer
    Schleife."""
    konto_, _, _ = postausgang
    versuche: list[float] = []

    def scheitert(_db, _zeile, nachfrist=True):  # noqa: ARG001
        versuche.append(time.monotonic())
        raise senden.SendeFehler("smtp_aus")

    monkeypatch.setattr(senden, "versenden", scheitert)
    monkeypatch.setattr(takt, "VERSANDPLAN_MINDESTPAUSE_SEKUNDEN", 0.2)
    senden.einreihen(db, konto_, _entwurf(), senden_ab=_in(-1))
    time.sleep(1.0)

    assert 2 <= len(versuche) <= 7, len(versuche)


def test_das_frueheste_ueber_alle_benutzer_zaehlt(db, postausgang, plan):
    konto_, smtp, _ = postausgang
    person, _ = zweiten_benutzer_anlegen(db)
    fremd = konten.anlegen(db, db.get(Benutzer, person.id), konten.Zugangsdaten(
        anzeigename="Zweiter", adresse="zweiter@example.org", imap_server="imap.example", imap_port=993,
        imap_sicherheit="ssl", imap_benutzer="zweiter", imap_passwort="x", smtp_server="smtp.example",
        smtp_port=587, smtp_sicherheit="starttls", smtp_benutzer="zweiter", smtp_passwort="x",
    ))

    senden.einreihen(db, konto_, _entwurf(), senden_ab=_in(3600))
    senden.einreihen(db, fremd, _entwurf(von_adresse="zweiter@example.org"), senden_ab=_in(0.3))

    assert _warten_bis(lambda: len(smtp.gesendet) == 1, 1.2) is not None
    assert smtp.gesendet[0][0] == "zweiter@example.org"
    assert db.query(Ausgang).filter_by(benutzer_id=person.id).one().stand == "gesendet"
