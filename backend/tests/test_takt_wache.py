"""Issue #30: Ein Takt, der hängt, muss auffallen und darf nicht ewig hängen.

Gemeldet aus dem Betrieb (0.29.1): Nach einer kurzen Störung beim Anbieter
brauchte jedes Postfach eine halbe Stunde, danach kam acht Tage lang keine
Runde mehr, ohne eine Zeile im Protokoll, und der Healthcheck blieb grün.
Die Fälle hier prüfen die drei Riegel: Leitung kappen, Schlossfrist,
Lebenszeichen im Healthcheck.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from app.services import abgleich, takt
from app.services import imap as imapdienst

from test_abgleich import _takt_freigeben
from test_anmeldewache import welt  # noqa: F401 - Fixture

# --- Leitung kappen --------------------------------------------------------- #


class Haengend:
    """Eine Verbindung, deren Server nach der Anmeldung nichts mehr sagt.

    Jeder IMAP-Befehl wartet auf ein Byte, das nie kommt — genau wie ein
    Lesevorgang, den die Frist je Lesevorgang nicht beendet. Erst wenn jemand
    die Leitung kappt, kehrt ``recv`` mit dem Dateiende zurück.
    """

    def __init__(self) -> None:
        self.innen, self.aussen = socket.socketpair()
        self.gewartet = 0

    def socket(self):
        return self.innen

    def _warten(self, *_a, **_k):
        self.gewartet += 1
        if not self.innen.recv(1):
            raise OSError("connection closed by peer")
        raise AssertionError("Der Server hat etwas gesagt, das sollte er nicht.")

    list_folders = list_sub_folders = select_folder = noop = _warten

    def logout(self):
        pass

    def shutdown(self):
        pass


def test_kappen_weckt_einen_wartenden_lesevorgang():
    klient = Haengend()
    fertig = threading.Event()
    fehler: list[BaseException] = []

    def lesen():
        try:
            klient.list_folders()
        except BaseException as f:  # noqa: BLE001
            fehler.append(f)
        fertig.set()

    faden = threading.Thread(target=lesen, daemon=True)
    faden.start()
    assert not fertig.wait(0.3), "Der Lesevorgang kam ohne Kappen zurück; die Attrappe taugt nichts."

    assert imapdienst.leitung_kappen(klient) is True
    assert fertig.wait(5), "Das Kappen hat den wartenden Lesevorgang nicht geweckt."
    assert isinstance(fehler[0], OSError)


def test_kappen_ohne_socket_tut_nichts():
    class Ohne:
        def socket(self):
            raise AttributeError("not connected")

    assert imapdienst.leitung_kappen(Ohne()) is False
    assert imapdienst.leitung_kappen(SimpleNamespace(socket=lambda: "kein Socket")) is False


def test_verbinden_traegt_die_verbindung_vor_der_anmeldung_ein(monkeypatch):
    """Auch eine Anmeldung, die hängt, muss sich kappen lassen."""
    eingetragen_bei_login: list[bool] = []
    merker: list = []

    class Klient:
        def __init__(self, **_k):
            pass

        def login(self, *_a):
            eingetragen_bei_login.append(self in merker)

    monkeypatch.setattr(imapdienst, "IMAPClient", Klient)
    marke = imapdienst.VERBINDUNGEN_MERKEN.set(merker)
    try:
        klient = imapdienst.verbinden("imap.example.com", 993, "ssl", "anna", "geheim")
    finally:
        imapdienst.VERBINDUNGEN_MERKEN.reset(marke)

    assert merker == [klient]
    assert eingetragen_bei_login == [True]


def test_ohne_merker_wird_nichts_eingetragen(monkeypatch):
    class Klient:
        def __init__(self, **_k):
            pass

        def login(self, *_a):
            pass

    monkeypatch.setattr(imapdienst, "IMAPClient", Klient)
    assert imapdienst.VERBINDUNGEN_MERKEN.get() is None
    imapdienst.verbinden("imap.example.com", 993, "ssl", "anna", "geheim")


# --- Die Wache -------------------------------------------------------------- #


@pytest.fixture
def wache(monkeypatch):
    """Zustand der Wache je Test frisch, danach wie vorher."""
    for name, wert in (
        ("_postfach", None),
        ("_offen", []),
        ("_gemeldet_postfach", None),
        ("_gemeldet_still", None),
        ("_lebenszeichen", None),
    ):
        monkeypatch.setattr(takt, name, wert)
    gekappt: list = []
    monkeypatch.setattr(imapdienst, "leitung_kappen", lambda k: gekappt.append(k) or True)
    monkeypatch.setattr(takt, "zustand", lambda: {"abgleich": "aus", "letztes_lebenszeichen_vor": None})
    return gekappt


def test_die_wache_kappt_ein_postfach_das_zu_lange_haengt(wache, monkeypatch, caplog):
    klient = object()
    takt._offen.append(klient)  # noqa: SLF001
    monkeypatch.setattr(
        takt, "_postfach", ("a…@example.com", takt.uhr() - takt.HAENGT_NACH - 1, threading.get_ident())
    )

    with caplog.at_level(logging.WARNING, logger="nexmail.takt"):
        takt.wache_runde()
        takt.wache_runde()

    assert wache == [klient, klient], "Die Wache kappt nicht bei jedem Blick, solange es hängt."
    meldungen = [r.getMessage() for r in caplog.records if r.name == "nexmail.takt" and r.levelno >= logging.WARNING]
    assert len(meldungen) == 1, f"Einmal melden, nicht jede Minute: {meldungen}"
    assert "a…@example.com" in meldungen[0]
    # Der Stapel des Fadens steht darin — die Stelle, an der es hängt.
    assert "test_die_wache_kappt_ein_postfach_das_zu_lange_haengt" in meldungen[0]


def test_die_wache_laesst_ein_postfach_in_ruhe_das_arbeitet(wache, monkeypatch, caplog):
    takt._offen.append(object())  # noqa: SLF001
    monkeypatch.setattr(
        takt, "_postfach", ("a…@example.com", takt.uhr() - takt.HAENGT_NACH + 30, threading.get_ident())
    )
    with caplog.at_level(logging.WARNING, logger="nexmail.takt"):
        takt.wache_runde()
    assert wache == []
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_die_wache_meldet_einen_stillen_takt_einmal(wache, monkeypatch, caplog):
    monkeypatch.setattr(takt, "_lebenszeichen", 12.0)
    monkeypatch.setattr(takt, "zustand", lambda: {"abgleich": "steht", "letztes_lebenszeichen_vor": 9999})
    with caplog.at_level(logging.ERROR, logger="nexmail.takt"):
        takt.wache_runde()
        takt.wache_runde()
    fehler = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(fehler) == 1
    assert "9999" in fehler[0]


# --- Zustand und Healthcheck ------------------------------------------------ #


def _takt_an(monkeypatch, sekunden: int = 120, lebt: bool = True) -> None:
    monkeypatch.setattr(takt, "get_settings", lambda: SimpleNamespace(takt_sekunden=sekunden))
    monkeypatch.setattr(takt, "laeuft", lambda: lebt)


def test_zustand_ohne_takt_ist_aus(monkeypatch):
    _takt_an(monkeypatch, sekunden=0, lebt=False)
    assert takt.zustand()["abgleich"] == "aus"


def test_zustand_mit_frischem_lebenszeichen_ist_ok(monkeypatch):
    _takt_an(monkeypatch)
    monkeypatch.setattr(takt, "_lebenszeichen", takt.uhr() - 30)
    stand = takt.zustand()
    assert stand["abgleich"] == "ok"
    assert 29 <= stand["letztes_lebenszeichen_vor"] <= 31


def test_zustand_ohne_lebenszeichen_seit_langem_steht(monkeypatch):
    _takt_an(monkeypatch)
    monkeypatch.setattr(takt, "_lebenszeichen", takt.uhr() - takt.STILL_NACH - 121)
    assert takt.zustand()["abgleich"] == "steht"


def test_zustand_kurz_vor_der_grenze_ist_noch_ok(monkeypatch):
    """Ein Postfach, das die Wache gerade kappt, macht den Healthcheck nicht schon rot."""
    _takt_an(monkeypatch)
    monkeypatch.setattr(takt, "_lebenszeichen", takt.uhr() - takt.HAENGT_NACH - takt.TAKT_SCHLOSS_FRIST - 60)
    assert takt.zustand()["abgleich"] == "ok"


def test_zustand_mit_gestorbenem_faden_steht(monkeypatch):
    _takt_an(monkeypatch, lebt=False)
    monkeypatch.setattr(takt, "_lebenszeichen", takt.uhr())
    assert takt.zustand()["abgleich"] == "steht"


def test_healthcheck_ohne_takt_bleibt_gruen(klient):
    antwort = klient.get("/api/health")
    assert antwort.status_code == 200
    assert antwort.json()["sync"] == "off"


def test_healthcheck_meldet_einen_stehenden_takt_mit_503(klient, monkeypatch):
    monkeypatch.setattr(takt, "zustand", lambda: {"abgleich": "steht", "letztes_lebenszeichen_vor": 4000})
    antwort = klient.get("/api/health")
    assert antwort.status_code == 503
    daten = antwort.json()
    assert daten["sync"] == "stalled"
    assert daten["status"] == "sync_stalled"
    assert daten["sync_last_seen_seconds"] == 4000
    assert daten["version"]


def test_healthcheck_mit_laufendem_takt_ist_gruen(klient, monkeypatch):
    monkeypatch.setattr(takt, "zustand", lambda: {"abgleich": "ok", "letztes_lebenszeichen_vor": 5})
    antwort = klient.get("/api/health")
    assert antwort.status_code == 200
    assert antwort.json()["sync"] == "ok"


# --- Der Takt selbst -------------------------------------------------------- #


def test_der_takt_wartet_nicht_ewig_auf_ein_belegtes_postfach(db, welt, monkeypatch, caplog):  # noqa: F811
    """Hält eine andere Stelle das Schloss, lässt der Takt das Postfach aus."""
    monkeypatch.setattr(takt, "TAKT_SCHLOSS_FRIST", 0.2)
    _takt_freigeben(takt)
    schloss = abgleich.HALTER.schloss(welt.a.id)
    gehalten = threading.Event()
    loslassen = threading.Event()

    def halten():
        with schloss:
            gehalten.set()
            loslassen.wait(10)

    faden = threading.Thread(target=halten, daemon=True)
    faden.start()
    assert gehalten.wait(5)
    try:
        beginn = time.monotonic()
        with caplog.at_level(logging.INFO, logger="nexmail.takt"):
            stand = takt.einmal()
        dauer = time.monotonic() - beginn
    finally:
        loslassen.set()
        faden.join(5)

    assert dauer < 5, f"Der Takt hat {dauer:.1f} s auf das Schloss gewartet."
    assert stand["gescheitert"] == 1
    assert stand["postfaecher"] == 3, "Die anderen Postfächer kamen nicht dran."
    assert any("stayed busy" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], (
        "Ein belegtes Postfach ist kein Programmfehler."
    )
    assert abgleich.SCHLOSS_FRIST.get() is None, "Die Frist des Takts blieb im Faden stehen."
    assert imapdienst.VERBINDUNGEN_MERKEN.get() is None


def test_die_wache_holt_einen_haengenden_takt_zurueck(db, welt, monkeypatch, caplog):  # noqa: F811
    """Der ganze Weg: Der Server schweigt, die Wache kappt, die Runde läuft durch."""
    offen: list[Haengend] = []

    def verbinden(*_a, **_k):
        klient = Haengend()
        offen.append(klient)
        merker = imapdienst.VERBINDUNGEN_MERKEN.get()
        if merker is not None:
            merker.append(klient)
        return klient

    monkeypatch.setattr(imapdienst, "verbinden", verbinden)
    monkeypatch.setattr(takt, "HAENGT_NACH", 0.1)
    _takt_freigeben(takt)

    ergebnis: list[dict] = []
    runde = threading.Thread(target=lambda: ergebnis.append(takt.einmal()), daemon=True)
    with caplog.at_level(logging.INFO, logger="nexmail.takt"):
        runde.start()
        frist = time.monotonic() + 20
        while runde.is_alive() and time.monotonic() < frist:
            takt.wache_runde()
            runde.join(0.05)

    assert not runde.is_alive(), "Die Runde hängt trotz Wache."
    assert ergebnis[0]["postfaecher"] == 3
    assert all(k.gewartet for k in offen), "Nicht jede Verbindung hat überhaupt gewartet; die Probe taugt nichts."
    warnungen = [r.getMessage() for r in caplog.records if r.name == "nexmail.takt" and r.levelno == logging.WARNING]
    assert len(warnungen) == 3, f"Je hängendem Postfach eine Meldung erwartet: {warnungen}"
    assert takt._postfach is None and takt._offen == []  # noqa: SLF001
