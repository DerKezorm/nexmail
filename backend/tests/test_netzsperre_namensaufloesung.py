"""Folgen die Türen mit frei gewählter Adresse einem Namen, der zwischen Prüfung und Verbindung umschlägt?

Gewöhnliche Benutzer tragen Adressen selbst ein: CalDAV, CardDAV, ICS-Abo, Webhook, nextasks und nextime von Hand,
Browser-Mitteilungen. Ohne den Schalter des Betreibers (``netzfreigabe``) darf davon nichts im eigenen Netz ankommen.
Geprüft wird mit ``bildvermittler.adresse_pruefen``, das den Namen auflöst; httpx löst ihn beim Verbinden ein zweites
Mal auf. Dieser Test spielt das nach, ohne ein Paket aus dem Rechner zu lassen:

- Ein kleiner HTTP-Server an ``127.0.0.1`` zählt jede Verbindung, die ihn erreicht, und merkt Methode und Pfad.
- ``socket.getaddrinfo`` ist ersetzt. ``wechsel.example.com`` zeigt beim ersten Aufruf auf ``203.0.113.10``
  (öffentlich, Dokumentationsbereich), bei jedem weiteren auf ``127.0.0.1``.
- ``socket.socket.connect`` ist bewacht: Eine Verbindung auf ``203.0.113.10`` (die geprüfte Adresse) scheitert sofort
  und wird vermerkt. ``10.0.0.5`` und ``203.0.113.20`` werden auf den Server im Test umgelenkt (sie stehen für einen
  Server im LAN und einen im Internet). Jede andere Adresse scheitert sofort; nichts geht hinaus.

Zusicherung je Tür: Der Server im eigenen Netz bekommt keine Verbindung. Rot heißt: Die Tür folgt dem Namen ins
eigene Netz. Die Kontrollfälle zeigen, dass der Aufbau trägt (ein Name, der von Anfang an lokal zeigt, wird
abgelehnt; mit Schalter erreicht ein Name im LAN den Server).
"""

from __future__ import annotations

import base64
import http.server
import ipaddress
import os
import socket
import threading

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from conftest import anmelden, einrichten, zweiten_benutzer_anlegen

from app.services import bildvermittler, netzfreigabe

GEPRUEFT = "203.0.113.10"
DRAUSSEN = "203.0.113.20"
LAN = "10.0.0.5"
LOKAL = "127.0.0.1"


# --- Der Server im eigenen Netz ---------------------------------------------- #


class _Zaehler:
    def __init__(self) -> None:
        self.verbindungen = 0
        self.anfragen: list[tuple[str, str]] = []
        self.port = 0


def _server_bauen(zaehler: _Zaehler):
    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self) -> None:
            zaehler.verbindungen += 1
            super().setup()

        def log_message(self, *args) -> None:  # noqa: D401
            return

        def _antworten(self) -> None:
            zaehler.anfragen.append((self.command, self.path))
            laenge = int(self.headers.get("content-length") or 0)
            if laenge:
                self.rfile.read(laenge)
            if self.path.startswith("/weiter"):
                self.send_response(302)
                self.send_header("location", f"http://{LOKAL}:{zaehler.port}/innen")
                self.send_header("content-length", "0")
                self.end_headers()
                return
            self.send_response(404)
            self.send_header("content-length", "0")
            self.end_headers()

        do_GET = do_POST = do_PUT = do_PROPFIND = do_REPORT = do_OPTIONS = do_HEAD = _antworten

    server = http.server.ThreadingHTTPServer((LOKAL, 0), Handler)
    zaehler.port = server.server_address[1]
    return server


@pytest.fixture
def innen():
    zaehler = _Zaehler()
    server = _server_bauen(zaehler)
    faden = threading.Thread(target=server.serve_forever, daemon=True)
    faden.start()
    yield zaehler
    server.shutdown()
    server.server_close()


# --- Namensdienst und Wache --------------------------------------------------- #


class _Netz:
    """Der ersetzte Namensdienst samt Wache an ``connect``."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.wechsel_aufrufe = 0
        self.auf_gepruefte_adresse = 0
        self.abgewiesen: list[str] = []

    def zuruecksetzen(self) -> None:
        """Der Name schlägt neu um: nächster Aufruf öffentlich, danach lokal."""
        self.wechsel_aufrufe = 0

    def _ziel(self, host: str) -> str:
        try:
            ipaddress.ip_address(host.strip("[]"))
            return host.strip("[]")
        except ValueError:
            pass
        name = host.lower().rstrip(".")
        if name == "wechsel.example.com":
            self.wechsel_aufrufe += 1
            return GEPRUEFT if self.wechsel_aufrufe == 1 else LOKAL
        if name == "lokal.example.com":
            return LOKAL
        if name == "lan.example.com":
            return LAN
        if name == "oeffentlich.example.com":
            return DRAUSSEN
        raise socket.gaierror(socket.EAI_NONAME, "unknown in this test")

    def getaddrinfo(self, host, port, family=0, type=0, proto=0, flags=0):  # noqa: A002
        if isinstance(host, bytes):
            host = host.decode()
        ip = self._ziel(str(host))
        if ":" in ip:
            raise socket.gaierror(socket.EAI_NONAME, "IPv6 is not part of this test")
        nummer = int(port) if port not in (None, "") else 0
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, nummer))]


@pytest.fixture
def netz(innen, monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    n = _Netz(innen.port)
    monkeypatch.setattr(socket, "getaddrinfo", n.getaddrinfo)

    original = socket.socket.connect

    def bewacht(self, adresse):
        ip = adresse[0] if isinstance(adresse, tuple) else str(adresse)
        if ip == GEPRUEFT:
            # Die Tür verbindet auf die geprüfte Adresse: kein Paket hinaus, nur vermerken.
            n.auf_gepruefte_adresse += 1
            raise ConnectionRefusedError("checked address, not dialled in this test")
        if ip in (LAN, DRAUSSEN) and adresse[1] == innen.port:
            return original(self, (LOKAL, innen.port))
        if ip == LOKAL and adresse[1] == innen.port:
            return original(self, adresse)
        n.abgewiesen.append(ip)
        raise ConnectionRefusedError("no network in this test")

    monkeypatch.setattr(socket.socket, "connect", bewacht)

    # ⚠️ Python zählt ``203.0.113.0/24`` (Dokumentationsbereich) zu ``is_private``; nexmail hielte die
    # „öffentliche“ Antwort sonst selbst für das eigene Netz, und jeder Fall endete schon an der Prüfung. Hier steht
    # genau dieser Bereich für das Internet; für jede andere Adresse entscheidet die Prüfung unverändert.
    von_aussen = bildvermittler._ist_erreichbar_von_aussen  # noqa: SLF001
    test_net_3 = ipaddress.ip_network("203.0.113.0/24")

    def draussen(roh: str) -> bool:
        try:
            if ipaddress.ip_address(roh) in test_net_3:
                return True
        except ValueError:
            pass
        return von_aussen(roh)

    monkeypatch.setattr(bildvermittler, "_ist_erreichbar_von_aussen", draussen)
    return n


@pytest.fixture
def benutzer(klient, zweiter_klient, db):
    """Ein gewöhnlicher Benutzer, kein Betreiber; der Schalter bleibt aus."""
    einrichten(klient)
    _, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    assert netzfreigabe.erlaubt(db) is False
    return zweiter_klient


def test_kontrolle_die_oeffentliche_antwort_gilt_als_oeffentlich(netz):
    bildvermittler.adresse_pruefen(f"http://{GEPRUEFT}/")
    with pytest.raises(bildvermittler.Abgelehnt):
        bildvermittler.adresse_pruefen(f"http://{LOKAL}/")


# --- Die Türen ---------------------------------------------------------------- #


def _b64(roh: bytes) -> str:
    return base64.urlsafe_b64encode(roh).rstrip(b"=").decode()


def _push_schluessel() -> tuple[str, str]:
    schluessel = ec.generate_private_key(ec.SECP256R1())
    oeffentlich = schluessel.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return _b64(oeffentlich), _b64(os.urandom(16))


def _caldav(k, netz, name, port, pfad="/dav/"):
    return k.post("/api/kalender/pruefen", json={
        "art": "andere", "adresse": f"http://{name}:{port}{pfad}", "benutzer": "x", "passwort": "y",
    })


def _abo(k, netz, name, port, pfad="/f.ics"):
    return k.post("/api/kalender/abo", json={"url": f"http://{name}:{port}{pfad}"})


def _carddav(k, netz, name, port, pfad="/dav/"):
    return k.post("/api/adressbuecher/pruefen", json={
        "art": "andere", "adresse": f"http://{name}:{port}{pfad}", "benutzer": "x", "passwort": "y",
    })


def _webhook(k, netz, name, port):
    return k.post("/api/aufgabenziele/webhook", json={"url": f"http://{name}:{port}/hook"})


def _nextasks(k, netz, name, port):
    return k.post("/api/aufgabenziele/nextasks", json={"url": f"http://{name}:{port}", "token": "t"})


def _nextime(k, netz, name, port):
    return k.post("/api/nextime/verbindung", json={"adresse": f"http://{name}:{port}", "schluessel": "nt_api_x"})


def _push(k, netz, name, port):
    """Anmelden (erste Prüfung), dann eine Probe (Prüfung vor dem Senden, dann der POST).

    Der Name schlägt zwischen Anmelden und Probe neu um (``zuruecksetzen``): Wer den Namensdienst steuert, kann
    beim Anmelden und bei der Prüfung vor dem Senden öffentlich antworten und erst danach lokal."""
    p256dh, auth = _push_schluessel()
    antwort = k.post("/api/push/anmelden", json={
        "endpunkt": f"https://{name}:{port}/push/abc", "p256dh": p256dh, "auth": auth,
    })
    if antwort.status_code != 200:
        return antwort
    netz.zuruecksetzen()
    return k.post("/api/push/probe")


TUEREN = {
    "caldav": _caldav,
    "ics_abo": _abo,
    "carddav": _carddav,
    "webhook": _webhook,
    "nextasks": _nextasks,
    "nextime": _nextime,
    "push": _push,
}


@pytest.mark.parametrize("tuer", list(TUEREN))
def test_ein_umschlagender_name_erreicht_das_eigene_netz_nicht(tuer, benutzer, innen, netz):
    antwort = TUEREN[tuer](benutzer, netz, "wechsel.example.com", innen.port)
    assert netz.abgewiesen == [], "an address outside the test was dialled"
    assert innen.verbindungen == 0, (
        f"{tuer}: the server on the own network was reached after the name changed "
        f"(answer {antwort.status_code}, requests {innen.anfragen}, "
        f"connects to the checked address {netz.auf_gepruefte_adresse}, lookups {netz.wechsel_aufrufe})"
    )
    # Grün nur, weil die Tür auf die geprüfte Adresse verbindet, nicht weil die Prüfung schon abwies.
    assert netz.auf_gepruefte_adresse >= 1, f"{tuer}: the check did not let the public answer through ({antwort.text})"


@pytest.mark.parametrize("tuer", list(TUEREN))
def test_kontrolle_ein_name_von_anfang_an_lokal_wird_abgelehnt(tuer, benutzer, innen, netz):
    antwort = TUEREN[tuer](benutzer, netz, "lokal.example.com", innen.port)
    assert antwort.status_code >= 400, antwort.text
    assert innen.verbindungen == 0
    assert netz.abgewiesen == []


@pytest.mark.parametrize("tuer", [t for t in TUEREN if t != "push"])
def test_kontrolle_mit_schalter_erreicht_ein_name_im_lan_den_server(tuer, benutzer, innen, netz, db):
    netzfreigabe.erlauben(db, True)
    TUEREN[tuer](benutzer, netz, "lan.example.com", innen.port)
    assert innen.verbindungen >= 1, "the counter did not count: the setup does not carry"
    assert netz.abgewiesen == []


def test_kontrolle_push_an_einen_namen_im_internet_erreicht_den_server(benutzer, innen, netz):
    """Für Mitteilungen gibt es keinen Schalter; ein öffentlicher Name (hier auf den Server umgelenkt) zeigt, dass
    die Probe wirklich verbindet. TLS scheitert am Klartext-Server, die Verbindung kommt an."""
    _push(benutzer, netz, "oeffentlich.example.com", innen.port)
    assert innen.verbindungen >= 1
    assert netz.abgewiesen == []


# --- Weiterleitungen (nur die Türen, die ihnen folgen) ------------------------ #


@pytest.mark.parametrize("tuer", ["caldav", "ics_abo", "carddav"])
def test_eine_weiterleitung_ins_eigene_netz_wird_nicht_verfolgt(tuer, benutzer, innen, netz):
    """Ein Server im Internet (``203.0.113.20``, im Test auf den lokalen Server umgelenkt) antwortet ``302`` auf
    ``http://127.0.0.1:<port>/innen``. Erreicht werden darf nur ``/weiter``."""
    TUEREN[tuer](benutzer, netz, "oeffentlich.example.com", innen.port, pfad="/weiter")
    assert innen.anfragen, "the public server was not asked at all: the redirect case did not run"
    assert all(p.startswith("/weiter") for _, p in innen.anfragen), innen.anfragen
    assert netz.abgewiesen == []


# --- Der Bildvermittler ------------------------------------------------------- #


def test_bildvermittler_ein_umschlagender_name_erreicht_das_eigene_netz_nicht(innen, netz):
    with pytest.raises(bildvermittler.Abgelehnt):
        bildvermittler.holen(f"http://wechsel.example.com:{innen.port}/bild.png")
    assert netz.abgewiesen == []
    assert innen.verbindungen == 0, (
        f"image proxy reached the own network (requests {innen.anfragen}, "
        f"connects to the checked address {netz.auf_gepruefte_adresse})"
    )


def test_bildvermittler_kontrolle_ein_name_von_anfang_an_lokal(innen, netz):
    with pytest.raises(bildvermittler.Abgelehnt):
        bildvermittler.holen(f"http://lokal.example.com:{innen.port}/bild.png")
    assert innen.verbindungen == 0


def test_bildvermittler_kontrolle_ein_name_im_internet_erreicht_den_server(innen, netz):
    with pytest.raises(bildvermittler.Abgelehnt):
        # Der Server antwortet 404: abgelehnt, aber angefragt.
        bildvermittler.holen(f"http://oeffentlich.example.com:{innen.port}/bild.png")
    assert innen.verbindungen >= 1
