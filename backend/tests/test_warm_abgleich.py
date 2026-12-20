"""Der Abgleich über eine geliehene Verbindung (20.12.2026).

⚠️ **Worum es geht.** Die übrige Reihe läuft ohne warme Verbindungen
(``conftest.py``), die Tests der warmen Verbindung ohne Abgleich. Hier treffen
sich beide: Eine geparkte Leitung trägt den Ordner der Handlung davor und
beweist keine Anmeldung. ``Sitzungssicht`` antwortet auf ``STATUS`` des
gewählten Ordners aus der Sicht der Sitzung, wie Dovecot (``imap-status.c``):
den Stand vom letzten Befehl, der den Ordner abglich, nicht den wahren.
"""

from __future__ import annotations

import imaplib

import pytest

from app.models import Nachricht
from app.services import abgleich, anmeldewache, ordner as ordnerdienst, wiedervorlage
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


def test_das_nachholen_ab_einem_gewaehlten_ordner_fragt_nicht_dessen_alten_stand(db, konto, welt):
    """Ab ``weiter_bei`` fehlt der Posteingang davor, der sonst den gewählten Ordner abwählte."""
    _mensch_oeffnet(db, konto, "Archiv")
    welt.einwerfen("Archiv", 2, "Neu im Archiv")
    welt.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, ab="Archiv")
    assert "STATUS(gewaehlt)" not in welt.befehle
    assert _da(db, "Neu im Archiv") == 1


# --- Geliehen ist nicht angemeldet ------------------------------------------ #


def _server_ruht(konto) -> str:
    server = anmeldewache._servername(konto, anmeldewache.IMAP)  # noqa: SLF001
    anmeldewache._pausen[server] = (1, anmeldewache.uhr() + 900)  # noqa: SLF001
    return server


def test_eine_pause_des_servers_verlangt_eine_frische_anmeldung(db, konto, welt):
    """Über die geparkte Leitung gelänge der Abgleich, bewiese aber nichts: Die Pause stiege weiter."""
    _mensch_oeffnet(db, konto)
    server = _server_ruht(konto)
    welt.einwerfen("INBOX", 2, "Zwei")
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert welt.aufbauten == 4  # neu angemeldet statt geliehen
    assert server not in anmeldewache._pausen  # noqa: SLF001
    assert _da(db, "Zwei") == 1


def test_die_probe_der_pause_ueber_den_takt_raeumt_sie_weg(db, konto, welt):
    """Der Weg des Takts: Die Probe verbraucht die Pause und stellt die nächste, der Abgleich räumt sie."""
    _mensch_oeffnet(db, konto)
    server = anmeldewache._servername(konto, anmeldewache.IMAP)  # noqa: SLF001
    anmeldewache._pausen[server] = (0, anmeldewache.uhr() - 1)  # noqa: SLF001
    assert anmeldewache.von_selbst_faellig(konto)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert server not in anmeldewache._pausen  # noqa: SLF001


def test_eine_marke_verlangt_eine_frische_anmeldung(db, konto, welt):
    """„Anmeldung abgewiesen“ bliebe sonst stehen, solange jemand klickt."""
    _mensch_oeffnet(db, konto)
    konto.stoerung = "anmeldung"
    db.commit()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert welt.aufbauten == 4
    db.refresh(konto)
    assert konto.stoerung == ""


def test_eine_laufende_reihe_von_absagen_verlangt_eine_frische_anmeldung(db, konto, welt):
    _mensch_oeffnet(db, konto)
    anmeldewache._reihen[(konto.id, anmeldewache.IMAP)] = anmeldewache._Reihe(anzahl=1)  # noqa: SLF001
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert welt.aufbauten == 4
    assert (konto.id, anmeldewache.IMAP) not in anmeldewache._reihen  # noqa: SLF001


def test_ohne_offene_frage_bleibt_die_geparkte_leitung(db, konto, welt):
    """Bodenschwelle: Wartet die Wache auf nichts, wird geliehen wie bisher."""
    _mensch_oeffnet(db, konto)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert welt.aufbauten == 3


def test_ein_gelungener_neuaufbau_zaehlt_als_anmeldung(db, konto, welt, monkeypatch):
    """Die geparkte Leitung war tot, der Neuaufbau unterwegs gelang: Das ist eine echte Anmeldung."""
    _mensch_oeffnet(db, konto)
    _einmal_tot(welt, monkeypatch)
    gemeldet = []
    echt_melden = anmeldewache.melden
    monkeypatch.setattr(
        anmeldewache, "melden", lambda db_, k, art, *a, **kw: gemeldet.append(art) or echt_melden(db_, k, art, *a, **kw)
    )
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert welt.aufbauten == 4
    assert gemeldet == [""]


def test_eine_frische_anmeldung_hebt_sie_auf(db, konto, welt):
    """Bodenschwelle: Eine echte Anmeldung beweist, dass der Server wieder annimmt."""
    server = _server_ruht(konto)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert server not in anmeldewache._pausen  # noqa: SLF001


def _tot_und_kein_aufbau(welt, monkeypatch, art=imapdienst.Fehlerart.ANMELDUNG):
    def tot(*_a, **_k):
        raise imaplib.IMAP4.abort("socket error: EOF")

    for name in ("list_folders", "noop", "select_folder", "unsubscribe_folder", "create_folder"):
        monkeypatch.setattr(welt, name, tot, raising=False)

    def kein_aufbau(*_a, **_k):
        raise imapdienst.Verbindungsfehler(art, "anmeldung", "NO rejected")

    monkeypatch.setattr(abgleich.imapdienst, "verbinden", kein_aufbau)
    # Länger als eine Sekunde geparkt: vor einem Befehl, der nicht wiederholbar ist, die Probe.
    jetzt = abgleich.HALTER.uhr
    monkeypatch.setattr(abgleich.HALTER, "uhr", lambda: jetzt() + 10)


def _einmal_tot(welt, monkeypatch, befehl="list_folders"):
    echt = getattr(welt, befehl)

    def tot(*a, **k):
        monkeypatch.setattr(welt, befehl, echt)
        raise imaplib.IMAP4.abort("socket error: EOF")

    monkeypatch.setattr(welt, befehl, tot)


def test_scheitert_das_melden_wird_die_leitung_trotzdem_abgegeben(db, konto, welt, monkeypatch):
    _mensch_oeffnet(db, konto)
    _einmal_tot(welt, monkeypatch)

    lage = {"gemeldet": False, "danach_gekappt": 0}

    def kaputt(*_a, **_k):
        lage["gemeldet"] = True
        raise RuntimeError("Sitzung gesperrt")

    echt_wegwerfen = imapdienst.wegwerfen

    def wegwerfen(klient):
        lage["danach_gekappt"] += lage["gemeldet"]
        echt_wegwerfen(klient)

    monkeypatch.setattr(anmeldewache, "melden", kaputt)
    monkeypatch.setattr(imapdienst, "wegwerfen", wegwerfen)
    with pytest.raises(RuntimeError):
        abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert lage["danach_gekappt"] == 1
    assert konto.id not in abgleich.HALTER.geparkt()


def test_ein_abriss_beim_vorab_status_heilt_wie_jeder_abriss(db, konto, welt, monkeypatch):
    """Kein roher ``abort`` aus der Runde: Der Abgleich des Ordners merkt es selbst."""
    welt.einwerfen("INBOX", 2, "Zwei")
    welt.aendern()
    _einmal_tot(welt, monkeypatch, "folder_status")
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _da(db, "Zwei") == 1


def test_ein_gescheiterter_neuaufbau_zaehlt_als_gescheiterte_anmeldung(db, konto, welt, monkeypatch, caplog):
    _mensch_oeffnet(db, konto)
    server = anmeldewache._servername(konto, anmeldewache.IMAP)  # noqa: SLF001
    _tot_und_kein_aufbau(welt, monkeypatch)
    with pytest.raises(imapdienst.Verbindungsfehler):
        abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert konto.id in anmeldewache._server.get(server, {})  # noqa: SLF001
    assert anmeldewache._reihen[(konto.id, anmeldewache.IMAP)].anzahl == 1  # noqa: SLF001
    assert not any("could not be synced" in r.getMessage() for r in caplog.records)


def test_ein_toter_neuaufbau_ab_einem_ordner_endet_nicht_wie_fertig(db, konto, welt, monkeypatch):
    """Die Vorab-Blicke schlucken den Fehler; die Runde darf trotzdem nicht als geprüft enden."""
    from app.services import takt
    from test_abgleich import _takt_freigeben

    _takt_freigeben(takt)
    monkeypatch.setattr(takt, "_ordnerblick_faellig", {})
    _mensch_oeffnet(db, konto, "Archiv")
    welt.einwerfen("Archiv", 2, "Neu im Archiv")
    konto.letzter_fehler = "vorher"
    db.commit()
    geprueft = konto.zuletzt_geprueft
    _tot_und_kein_aufbau(welt, monkeypatch)
    monkeypatch.setattr(takt, "_unfertig", {konto.id: takt.Nachholen(weiter_bei="Archiv")})
    monkeypatch.setattr(anmeldewache, "von_selbst_faellig", lambda _k: True)
    stand = takt.einmal(nachholen=True)
    assert stand["gescheitert"] == 1
    db.refresh(konto)
    assert konto.zuletzt_geprueft == geprueft
    assert konto.letzter_fehler != ""
    assert _da(db, "Neu im Archiv") == 0


def test_die_huelle_ohne_leitung_wirft_weiter_den_verbindungsfehler(db, konto, welt, monkeypatch):
    _mensch_oeffnet(db, konto)
    _tot_und_kein_aufbau(welt, monkeypatch)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            with pytest.raises(imapdienst.Verbindungsfehler):
                klient.unsubscribe_folder("Alt")
            with pytest.raises(imapdienst.Verbindungsfehler):
                klient.delete_folder("Alt")
            with pytest.raises(imapdienst.Verbindungsfehler):
                klient.has_capability("UNSELECT")
        finally:
            klient.logout()


def test_ordner_entfernen_meldet_die_verbindung_nicht_den_befehl(db, konto, welt, monkeypatch):
    _mensch_oeffnet(db, konto)
    projekte = next(o for o in konto.ordner if o.pfad == "Projekte")
    _tot_und_kein_aufbau(welt, monkeypatch)
    with pytest.raises(imapdienst.Verbindungsfehler):
        ordnerdienst.entfernen(db, konto, projekte)


def test_die_wiedervorlage_meldet_die_verbindung_statt_500(db, konto, welt, monkeypatch):
    _mensch_oeffnet(db, konto)
    _tot_und_kein_aufbau(welt, monkeypatch)
    with pytest.raises(imapdienst.Verbindungsfehler):
        wiedervorlage._ordner_sicherstellen(db, konto)  # noqa: SLF001
