"""Fehlt ``secret.key`` neben vorhandenen Daten, legt nexmail keinen neuen an (20.12.2026).

Bis dahin schrieb der Start erst einen neuen Schluessel („A new encryption key was generated") und brach danach ab,
weil der neue den gespeicherten Datenschluessel nicht oeffnet. Die neue Datei blieb liegen: Jeder weitere Start
brach genauso ab, und wer die Datei aus der Sicherung zuruecklegen wollte, fand an ihrer Stelle eine fremde vor.
"""

from __future__ import annotations

import logging

import pytest

from app import crypto
from app.config import get_settings
from app.db import SessionLocal, _dek_laden
from app.models import Geheimnis


@pytest.fixture
def aus_der_datei(monkeypatch):
    """Ohne ``NEXMAIL_SECRET_KEY``: der Schluessel kommt aus ``secret.key`` im Datenordner der Tests."""
    einstellungen = get_settings()
    monkeypatch.setattr(einstellungen, "secret_key", "")
    pfad = einstellungen.key_path
    pfad.unlink(missing_ok=True)
    yield pfad
    pfad.unlink(missing_ok=True)


def _ohne_datenschluessel() -> None:
    with SessionLocal() as db:
        db.query(Geheimnis).filter(Geheimnis.schluessel == "dek").delete()
        db.commit()


def test_ein_frischer_datenordner_bekommt_seinen_schluessel(aus_der_datei):
    _ohne_datenschluessel()

    with SessionLocal() as db:
        _dek_laden(db)
        assert db.get(Geheimnis, "dek") is not None

    assert aus_der_datei.read_text(encoding="utf-8").strip()
    assert crypto.entschluesseln(crypto.verschluesseln("x", "probe"), "probe") == "x"


def test_vorhandene_daten_ohne_schluesseldatei_schreiben_keinen_neuen(aus_der_datei, caplog):
    _ohne_datenschluessel()
    with SessionLocal() as db:
        _dek_laden(db)  # der erste Start: Schluessel und Datenschluessel entstehen
    alter = aus_der_datei.read_text(encoding="utf-8")
    aus_der_datei.unlink()

    # Nur, was der zweite Start schreibt (der erste meldet seinen neuen Schluessel zu Recht).
    caplog.clear()
    caplog.set_level(logging.INFO)
    with SessionLocal() as db, pytest.raises(crypto.SchluesselFehler) as fehler:
        _dek_laden(db)

    assert not aus_der_datei.exists()
    assert "new encryption key" not in caplog.text
    satz = str(fehler.value)
    assert str(aus_der_datei) in satz and "backup" in satz and "NEXMAIL_SECRET_KEY" in satz

    # Liegt die Datei wieder da, laeuft alles wie vorher.
    aus_der_datei.write_text(alter, encoding="utf-8")
    with SessionLocal() as db:
        _dek_laden(db)


def test_eine_leere_schluesseldatei_neben_vorhandenen_daten_bleibt_leer(aus_der_datei):
    _ohne_datenschluessel()
    with SessionLocal() as db:
        _dek_laden(db)
    aus_der_datei.write_text("", encoding="utf-8")

    with SessionLocal() as db, pytest.raises(crypto.SchluesselFehler):
        _dek_laden(db)

    assert aus_der_datei.read_text(encoding="utf-8") == ""


def test_der_ganze_start_bricht_ab_ohne_eine_neue_datei(aus_der_datei):
    """Der echte Weg: ``init_db`` beim Start, nicht nur der Datenschluessel."""
    from app.db import init_db

    _ohne_datenschluessel()
    init_db()
    aus_der_datei.unlink()

    with pytest.raises(crypto.SchluesselFehler):
        init_db()
    assert not aus_der_datei.exists()
