"""Die Frist gilt auch beim Aufbau einer SSL-Verbindung.

⚠️ **Anlass: der Takt hing vom 08.12. bis 14.12.2026.** All-Inkl nahm die
TCP-Verbindung an und schwieg. IMAPClient 3.1.0 reicht die Frist bei SSL erst
nach dem Gruß an den Socket weiter; TLS-Handschlag und Gruß warteten ewig, und
die Takt-Wache konnte nichts kappen, weil die Verbindung noch nicht gemerkt war.
"""

from __future__ import annotations

import socket
import threading
import time

import pytest

from app.services import imap as imapdienst


@pytest.fixture
def schweigender_server():
    """Nimmt Verbindungen an und sagt nie etwas, auch keinen TLS-Gruß."""
    lauscher = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lauscher.bind(("127.0.0.1", 0))
    lauscher.listen(5)
    offen: list[socket.socket] = []
    halt = threading.Event()

    def annehmen():
        lauscher.settimeout(0.2)
        while not halt.is_set():
            try:
                verbindung, _ = lauscher.accept()
            except OSError:
                continue
            offen.append(verbindung)

    faden = threading.Thread(target=annehmen, daemon=True)
    faden.start()
    yield lauscher.getsockname()[1]
    halt.set()
    faden.join(2)
    for verbindung in offen:
        verbindung.close()
    lauscher.close()


def test_ein_schweigender_server_haelt_den_ssl_aufbau_nicht_fest(monkeypatch, schweigender_server):
    monkeypatch.setattr(imapdienst, "ZEITGRENZE", 0.5)
    ergebnis: dict = {}

    def versuchen():
        start = time.monotonic()
        try:
            imapdienst.verbinden("127.0.0.1", schweigender_server, "ssl", "anna", "geheim")
        except imapdienst.Verbindungsfehler as fehler:
            ergebnis["fehler"] = fehler
        except Exception as fehler:  # noqa: BLE001
            ergebnis["anderer"] = fehler
        ergebnis["dauer"] = time.monotonic() - start

    faden = threading.Thread(target=versuchen, daemon=True)
    faden.start()
    faden.join(10)

    assert not faden.is_alive(), "verbinden wartet ohne Frist auf den Gruß des Servers"
    assert "anderer" not in ergebnis, ergebnis.get("anderer")
    assert ergebnis["fehler"].kennung == "keine_antwort"
    assert ergebnis["dauer"] < 5


def test_der_eigene_klient_ist_der_aus_imapclient():
    """Tests ersetzen ``imap.IMAPClient``; die Unterklasse muss sich wie das Original verhalten."""
    from imapclient import IMAPClient as Original

    assert issubclass(imapdienst.IMAPClient, Original)
