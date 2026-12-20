"""Der Abgleich über eine geliehene Verbindung (20.12.2026).

⚠️ **Worum es geht.** Die übrige Reihe läuft ohne warme Verbindungen
(``conftest.py``), die Tests der warmen Verbindung ohne Abgleich. Hier treffen
sich beide: Eine geparkte Leitung trägt den Ordner der Handlung davor und
beweist keine Anmeldung. ``Sitzungssicht`` antwortet auf ``STATUS`` des
gewählten Ordners aus der Sicht der Sitzung, wie Dovecot (``imap-status.c``):
den Stand vom letzten Befehl, der den Ordner abglich, nicht den wahren.
"""

from __future__ import annotations

import pytest

from app.models import Nachricht
from app.services import abgleich
from app.services import imap as imapdienst
from test_abgleich import konto  # noqa: F401 - Fixture
from test_ordner_im_takt import ModseqServer


class Sitzungssicht(ModseqServer):
    def __init__(self, unselect: bool = True):
        super().__init__()
        self.unselect = unselect
        self.gewaehlt: str | None = None
        self.sicht: dict | None = None

    def _wirklich(self, pfad, felder):
        stand = ModseqServer.folder_status(self, pfad, felder)
        self.befehle.pop()
        return stand

    def has_capability(self, name):
        return (name == "UNSELECT" and self.unselect) or super().has_capability(name)

    def select_folder(self, pfad, readonly=False):
        antwort = super().select_folder(pfad, readonly)
        self.gewaehlt = pfad
        self.sicht = self._wirklich(pfad, abgleich.STAND_FELDER)
        return antwort

    def unselect_folder(self):
        self.befehle.append("UNSELECT")
        self.gewaehlt = None

    def list_folders(self):
        self.befehle.append("LIST")
        return super().list_folders()

    def folder_status(self, pfad, felder):
        if pfad == self.gewaehlt:
            self.befehle.append("STATUS(gewaehlt)")
            return {k: v for k, v in self.sicht.items() if k in felder}
        self.befehle.append("STATUS")
        return self._wirklich(pfad, felder)


@pytest.fixture
def warm(monkeypatch):
    monkeypatch.setattr(imapdienst, "warm_sekunden", lambda: 60)
    yield
    abgleich.HALTER.alle_kappen()


def _welt(db, konto, monkeypatch, server):
    monkeypatch.setattr(abgleich, "_STAND_VOR_ABGLEICH", {})
    server.anlegen("INBOX")
    server.anlegen("Archiv")
    server.anlegen("Projekte")
    server.einwerfen("INBOX", 1, "Eins", gelesen=True)
    server.einwerfen("Archiv", 1, "Alt", gelesen=True)
    server.aufbauten = 0

    def verbinden(*_a, **_k):
        server.aufbauten += 1
        server.gewaehlt = None  # eine neue Sitzung hat nichts gewählt
        return server

    monkeypatch.setattr(abgleich.imapdienst, "verbinden", verbinden)
    abgleich.konto_abgleichen(db, konto)  # alle Ordner, der Stand ist gemerkt
    for o in konto.ordner:
        o.abonniert = True
    db.commit()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    server.befehle.clear()
    return server


@pytest.fixture
def welt(db, konto, monkeypatch, warm):  # noqa: ARG001
    return _welt(db, konto, monkeypatch, Sitzungssicht())


def _mensch_oeffnet(db, konto, pfad="INBOX"):
    marke = imapdienst.WARM_HALTEN.set(True)
    try:
        with abgleich.HALTER.schloss(konto.id):
            klient = imapdienst.fuer_konto(db, konto)
            try:
                klient.select_folder(pfad, readonly=True)
            finally:
                klient.logout()
    finally:
        imapdienst.WARM_HALTEN.reset(marke)
    assert konto.id in abgleich.HALTER.geparkt()


def _da(db, betreff) -> int:
    return db.query(Nachricht).filter_by(betreff=betreff).count()


# --- STATUS auf dem gewählten Ordner ---------------------------------------- #


def test_neue_post_im_gewaehlten_posteingang_wird_im_takt_geholt(db, konto, welt):
    _mensch_oeffnet(db, konto)
    welt.einwerfen("INBOX", 2, "Zwei")
    welt.aendern()
    welt.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert welt.aufbauten == 3  # zwei Takte, der Mensch; danach die geparkte
    assert "STATUS(gewaehlt)" not in welt.befehle
    assert welt.befehle.index("UNSELECT") < welt.befehle.index("STATUS")
    assert _da(db, "Zwei") == 1


def test_ohne_unselect_wird_nicht_uebersprungen(db, konto, monkeypatch, warm):  # noqa: ARG001
    welt = _welt(db, konto, monkeypatch, Sitzungssicht(unselect=False))
    _mensch_oeffnet(db, konto)
    welt.einwerfen("INBOX", 2, "Zwei")
    welt.aendern()
    welt.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert "STATUS(gewaehlt)" not in welt.befehle
    assert "UNSELECT" not in welt.befehle
    assert _da(db, "Zwei") == 1


def test_auf_frischer_leitung_bleibt_es_beim_ueberspringen(db, konto, welt):
    """Bodenschwelle: Ohne geparkte Leitung spart der Takt weiter den Posteingang."""
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert "SELECT" not in welt.befehle
    assert "UNSELECT" not in welt.befehle


def test_der_blick_ueber_alle_ordner_sieht_neue_post_im_gewaehlten(db, konto, welt):
    """„Aktualisieren“ und der Abruf der App: STATUS für die übrigen Ordner."""
    _mensch_oeffnet(db, konto, "Archiv")
    welt.einwerfen("Archiv", 2, "Neu im Archiv")
    welt.aendern()
    welt.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)
    assert "STATUS(gewaehlt)" not in welt.befehle
    assert _da(db, "Neu im Archiv") == 1


def test_der_blick_ohne_unselect_gleicht_den_gewaehlten_ab(db, konto, monkeypatch, warm):  # noqa: ARG001
    welt = _welt(db, konto, monkeypatch, Sitzungssicht(unselect=False))
    _mensch_oeffnet(db, konto, "Archiv")
    welt.einwerfen("Archiv", 2, "Neu im Archiv")
    welt.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)
    assert "STATUS(gewaehlt)" not in welt.befehle
    assert _da(db, "Neu im Archiv") == 1
