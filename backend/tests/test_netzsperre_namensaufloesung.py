"""Folgen die Türen mit frei gewählter Adresse einem Namen, der zwischen Prüfung und Verbindung umschlägt?

Gewöhnliche Benutzer tragen Adressen selbst ein: CalDAV, CardDAV, ICS-Abo, Webhook, nextasks und nextime von Hand,
Browser-Mitteilungen. Ohne den Schalter des Betreibers (``netzfreigabe``) darf davon nichts im eigenen Netz ankommen.
Geprüft wird mit ``bildvermittler.adresse_pruefen``, das den Namen auflöst; httpx löste ihn beim Verbinden ein zweites
Mal auf (seit ``adressbindung`` nicht mehr). Dieser Test spielt das nach, ohne ein Paket aus dem Rechner zu lassen:

- Ein kleiner HTTP-Server an ``127.0.0.1`` zählt jede Verbindung, die ihn erreicht, und merkt Methode und Pfad.
- ``socket.getaddrinfo`` ist ersetzt. ``wechsel.example.com`` zeigt beim ersten Aufruf auf ``203.0.113.10``
  (öffentlich, Dokumentationsbereich), bei jedem weiteren auf ``127.0.0.1``.
- ``socket.socket.connect`` ist bewacht: Eine Verbindung auf ``203.0.113.10`` (die geprüfte Adresse) scheitert sofort
  und wird vermerkt. ``10.0.0.5`` und ``203.0.113.20`` werden auf den Server im Test umgelenkt (sie stehen für einen
  Server im LAN und einen im Internet). Jede andere Adresse scheitert sofort; nichts geht hinaus.

Der Bildvermittler gehört bewusst nicht dazu: Sein Kommentar an ``bildvermittler.adresse_pruefen`` nennt die
Entscheidung (ein blindes GET, dessen Antwort niemand sieht), und sein Abruf bleibt, wie er ist.

Zusicherung je Tür: Der Server im eigenen Netz bekommt keine Verbindung. Rot heißt: Die Tür folgt dem Namen ins
eigene Netz. Die Kontrollfälle zeigen, dass der Aufbau trägt (ein Name, der von Anfang an lokal zeigt, wird
abgelehnt; mit Schalter erreicht ein Name im LAN den Server).
"""

from __future__ import annotations

import base64
import errno
import http.server
import ipaddress
import os
import socket
import threading

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from conftest import anmelden, einrichten, zweiten_benutzer_anlegen

from app.services import bildvermittler, netzfreigabe

GEPRUEFT = "203.0.113.10"
DRAUSSEN = "203.0.113.20"
LAN = "10.0.0.5"
LOKAL = "127.0.0.1"
#: Weitere Adressen „draußen“: eine, die nicht annimmt, und eine IPv6-Adresse, wie ein Container ohne IPv6 sie sieht.
ABWEISEND = "203.0.113.40"
OHNE_IPV6 = "2001:db8::1"


# --- Der Server im eigenen Netz ---------------------------------------------- #


class _Zaehler:
    def __init__(self) -> None:
        self.verbindungen = 0
        self.anfragen: list[tuple[str, str]] = []
        self.rechner: list[str] = []
        self.anmeldungen: list[str] = []
        self.port = 0


def _server_bauen(zaehler: _Zaehler):
    class Handler(http.server.BaseHTTPRequestHandler):
        # Verbindungen bleiben offen, damit sich zeigt, welche httpx wiederverwendet.
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            zaehler.verbindungen += 1
            super().setup()

        def log_message(self, *args) -> None:  # noqa: D401
            return

        def _antworten(self) -> None:
            zaehler.anfragen.append((self.command, self.path))
            zaehler.rechner.append(self.headers.get("host", ""))
            anmeldung = self.headers.get("authorization", "")
            zaehler.anmeldungen.append(anmeldung.split(" ", 1)[0])
            laenge = int(self.headers.get("content-length") or 0)
            if laenge:
                self.rfile.read(laenge)
            if self.path.startswith("/digest"):
                # Ein Server, der nur Digest nimmt (wie All-Inkl): erst 401 mit Aufforderung, dann 207.
                if not anmeldung.startswith("Digest "):
                    self.send_response(401)
                    self.send_header("www-authenticate", 'Digest realm="probe", nonce="n1", qop="auth"')
                    self.send_header("content-length", "0")
                    self.end_headers()
                    return
                rumpf = b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"/>'
                self.send_response(207)
                self.send_header("content-type", "application/xml")
                self.send_header("content-length", str(len(rumpf)))
                self.end_headers()
                self.wfile.write(rumpf)
                return
            if self.path.startswith("/weiter-wechsel"):
                self.send_response(302)
                self.send_header("location", f"http://wechsel.example.com:{zaehler.port}/innen")
                self.send_header("content-length", "0")
                self.end_headers()
                return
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
        #: Wie viele Aufrufe ``wechsel.example.com`` öffentlich beantwortet, bevor er auf ``127.0.0.1`` zeigt.
        self.oeffentlich_bis = 1
        #: Die Antwort für ``wechsel.example.com`` nach dem Umschlagen (ab Werk ``127.0.0.1``).
        self.danach = [LOKAL]
        self.auf_gepruefte_adresse = 0
        self.abgewiesen: list[str] = []
        #: Ports der Server im Test; nur dorthin wird umgelenkt.
        self.ports = {port}
        #: Jeder Verbindungsversuch, in der Reihenfolge.
        self.versuche: list[str] = []

    def zuruecksetzen(self) -> None:
        """Der Name schlägt neu um: nächster Aufruf öffentlich, danach lokal."""
        self.wechsel_aufrufe = 0

    def _ziele(self, host: str) -> list[str]:
        try:
            ipaddress.ip_address(host.strip("[]"))
            return [host.strip("[]")]
        except ValueError:
            pass
        name = host.lower().rstrip(".")
        if name == "wechsel.example.com":
            self.wechsel_aufrufe += 1
            return [GEPRUEFT] if self.wechsel_aufrufe <= self.oeffentlich_bis else list(self.danach)
        if name == "lokal.example.com":
            return [LOKAL]
        if name == "lan.example.com":
            return [LAN]
        if name in ("oeffentlich.example.com", "zweit.example.com", "tls.example.com", "falsch.example.com"):
            return [DRAUSSEN]
        if name == "drei.example.com":
            return [OHNE_IPV6, ABWEISEND, DRAUSSEN]
        raise socket.gaierror(socket.EAI_NONAME, "unknown in this test")

    def getaddrinfo(self, host, port, family=0, type=0, proto=0, flags=0):  # noqa: A002
        if isinstance(host, bytes):
            host = host.decode()
        nummer = int(port) if port not in (None, "") else 0
        raus = []
        for ip in self._ziele(str(host)):
            if ":" in ip:
                raus.append((socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, nummer, 0, 0)))
            else:
                raus.append((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, nummer)))
        return raus


@pytest.fixture
def netz(innen, monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    n = _Netz(innen.port)
    monkeypatch.setattr(socket, "getaddrinfo", n.getaddrinfo)

    original = socket.socket.connect

    def bewacht(self, adresse):
        ip = adresse[0] if isinstance(adresse, tuple) else str(adresse)
        n.versuche.append(ip)
        if ip == OHNE_IPV6:
            raise OSError(errno.ENETUNREACH, "no IPv6 in this test")
        if ip == ABWEISEND:
            raise ConnectionRefusedError("refuses in this test")
        if ip == GEPRUEFT:
            # Die Tür verbindet auf die geprüfte Adresse: kein Paket hinaus, nur vermerken.
            n.auf_gepruefte_adresse += 1
            raise ConnectionRefusedError("checked address, not dialled in this test")
        if ip in (LAN, DRAUSSEN) and adresse[1] in n.ports:
            return original(self, (LOKAL, adresse[1]))
        if ip == LOKAL and adresse[1] in n.ports:
            return original(self, adresse)
        n.abgewiesen.append(ip)
        raise ConnectionRefusedError("no network in this test")

    monkeypatch.setattr(socket.socket, "connect", bewacht)

    # ⚠️ Python zählt ``203.0.113.0/24`` (Dokumentationsbereich) zu ``is_private``; nexmail hielte die
    # „öffentliche“ Antwort sonst selbst für das eigene Netz, und jeder Fall endete schon an der Prüfung. Hier steht
    # genau dieser Bereich für das Internet; für jede andere Adresse entscheidet die Prüfung unverändert.
    von_aussen = bildvermittler._ist_erreichbar_von_aussen  # noqa: SLF001
    test_net_3 = ipaddress.ip_network("203.0.113.0/24")
    ipv6_doku = ipaddress.ip_network("2001:db8::/32")

    def draussen(roh: str) -> bool:
        try:
            ip = ipaddress.ip_address(roh)
            if ip in (test_net_3 if ip.version == 4 else ipv6_doku):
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
    # Grün nur, wenn die öffentliche Antwort an der Prüfung vorbeikam: Entweder verband die Tür auf sie, oder der Name
    # wurde danach noch einmal aufgelöst (beim Verbinden, und dort abgelehnt).
    assert netz.auf_gepruefte_adresse >= 1 or netz.wechsel_aufrufe >= 2, (
        f"{tuer}: the check did not let the public answer through ({antwort.text})"
    )


@pytest.mark.parametrize("tuer", list(TUEREN))
def test_ein_name_der_erst_nach_der_pruefung_beim_verbinden_umschlaegt(tuer, benutzer, innen, netz):
    """Öffentlich für die Prüfung der Tür und für die Prüfung beim Verbinden, erst danach lokal: Verbunden wird auf
    die zweite, geprüfte Antwort (im Test nicht angewählt), nie nach einer dritten Auflösung."""
    netz.oeffentlich_bis = 2
    TUEREN[tuer](benutzer, netz, "wechsel.example.com", innen.port)
    assert innen.verbindungen == 0, f"{tuer}: reached the own network ({innen.anfragen})"
    assert netz.auf_gepruefte_adresse >= 1, f"{tuer}: the checked address was not the one dialled"
    assert netz.abgewiesen == []


@pytest.mark.parametrize("tuer", [t for t in TUEREN if t != "push"])
def test_ein_umschlagender_name_endet_wie_ein_abgelehnter(tuer, benutzer, innen, netz, db):
    """Lehnt erst das Verbinden ab, sagt die Tür dasselbe wie für einen Namen, der von Anfang an lokal zeigt."""
    umschlagend = TUEREN[tuer](benutzer, netz, "wechsel.example.com", innen.port)
    assert netz.wechsel_aufrufe >= 2, "the case did not get past the check"
    lokal = TUEREN[tuer](benutzer, netz, "lokal.example.com", innen.port)
    assert (umschlagend.status_code, umschlagend.json()) == (lokal.status_code, lokal.json())
    assert innen.verbindungen == 0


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


# --- Die gebundene Verbindung selbst (``adressbindung``) ---------------------- #


def _abgelehnt(kennung: str):
    raise bildvermittler.Abgelehnt(kennung)


def _gebunden(**optionen):
    from app.services import adressbindung

    return adressbindung.klient(eigenes_netz=False, absage=_abgelehnt, timeout=5.0, **optionen)


def test_zwei_namen_auf_derselben_adresse_teilen_keine_verbindung(innen, netz):
    """Der Vorrat von httpcore führt Verbindungen je (Schema, Name, Port). Derselbe Name zweimal: eine Verbindung
    (der Vorrat arbeitet also); ein zweiter Name auf derselben Adresse: eine eigene, mit seinem ``Host``."""
    with _gebunden() as k:
        k.get(f"http://oeffentlich.example.com:{innen.port}/a")
        k.get(f"http://oeffentlich.example.com:{innen.port}/b")
        assert innen.verbindungen == 1
        k.get(f"http://zweit.example.com:{innen.port}/c")
    assert innen.verbindungen == 2
    assert innen.rechner == [
        f"oeffentlich.example.com:{innen.port}",
        f"oeffentlich.example.com:{innen.port}",
        f"zweit.example.com:{innen.port}",
    ]


def test_die_adressen_werden_der_reihe_nach_versucht(innen, netz):
    """``drei.example.com``: zuerst IPv6 (hier ohne Weg dorthin), dann eine Adresse, die nicht annimmt, dann eine,
    die annimmt. Nur geprüfte Adressen, in der Reihenfolge des Namensdienstes."""
    with _gebunden() as k:
        antwort = k.get(f"http://drei.example.com:{innen.port}/x")
    assert antwort.status_code == 404
    assert netz.versuche == [OHNE_IPV6, ABWEISEND, DRAUSSEN]
    assert innen.verbindungen == 1


def test_nur_eine_aufloesung_je_verbindung(innen, netz):
    """Prüfung und Verbindung lösen nie getrennt auf: Ein umschlagender Name wird beim Verbinden genau einmal gefragt
    und mit dieser Antwort verbunden (hier die öffentliche, die im Test nicht angewählt wird)."""
    with _gebunden() as k:
        with pytest.raises(httpx.ConnectError):
            k.get(f"http://wechsel.example.com:{innen.port}/x")
    assert netz.wechsel_aufrufe == 1
    assert netz.auf_gepruefte_adresse == 1
    assert innen.verbindungen == 0


# --- TLS gegen den Namen ------------------------------------------------------ #


def _zertifikat(ordner, dns: str):
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID

    schluessel = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dns)])
    jetzt = dt.datetime.now(dt.timezone.utc)
    zert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(schluessel.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(jetzt - dt.timedelta(minutes=5))
        .not_valid_after(jetzt + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(schluessel.public_key()), critical=False)
        .sign(schluessel, hashes.SHA256())
    )
    zert_datei = ordner / "zert.pem"
    schluessel_datei = ordner / "schluessel.pem"
    zert_datei.write_bytes(zert.public_bytes(serialization.Encoding.PEM))
    schluessel_datei.write_bytes(
        schluessel.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return zert_datei, schluessel_datei


@pytest.fixture
def tls_server(tmp_path, netz):
    """Ein TLS-Server an ``127.0.0.1`` mit einem Zertifikat nur für ``tls.example.com``; er merkt SNI und Host."""
    import ssl

    zert, schluessel = _zertifikat(tmp_path, "tls.example.com")
    kontext = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    kontext.load_cert_chain(zert, schluessel)
    gesehen: dict[str, list[str]] = {"sni": [], "host": []}
    kontext.sni_callback = lambda _sock, name, _ctx: gesehen["sni"].append(name or "")
    lauscher = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lauscher.bind((LOKAL, 0))
    lauscher.listen(8)
    port = lauscher.getsockname()[1]
    netz.ports.add(port)
    halt = threading.Event()

    def bedienen() -> None:
        lauscher.settimeout(0.2)
        while not halt.is_set():
            try:
                roh, _ = lauscher.accept()
            except OSError:
                continue
            try:
                with kontext.wrap_socket(roh, server_side=True) as tls:
                    daten = b""
                    while b"\r\n\r\n" not in daten:
                        stueck = tls.recv(4096)
                        if not stueck:
                            break
                        daten += stueck
                    for zeile in daten.decode("latin-1").split("\r\n"):
                        if zeile.lower().startswith("host:"):
                            gesehen["host"].append(zeile.split(":", 1)[1].strip())
                    tls.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\nok")
            except (OSError, ssl.SSLError):
                roh.close()

    faden = threading.Thread(target=bedienen, daemon=True)
    faden.start()
    yield port, zert, gesehen
    halt.set()
    faden.join(timeout=2)
    lauscher.close()


def test_tls_nennt_den_namen_und_prueft_das_zertifikat_gegen_ihn(tls_server):
    import ssl

    port, zert, gesehen = tls_server
    vertrauen = ssl.create_default_context(cafile=str(zert))
    with _gebunden(verify=vertrauen) as k:
        antwort = k.get(f"https://tls.example.com:{port}/")
    assert antwort.status_code == 200
    assert gesehen["sni"] == ["tls.example.com"]
    assert gesehen["host"] == [f"tls.example.com:{port}"]

    # Derselbe Server, dieselbe Adresse, ein anderer Name: Das Zertifikat passt nicht, und nichts wird gesendet.
    with _gebunden(verify=vertrauen) as k:
        with pytest.raises(httpx.ConnectError):
            k.get(f"https://falsch.example.com:{port}/")
    assert gesehen["sni"] == ["tls.example.com", "falsch.example.com"]
    assert gesehen["host"] == [f"tls.example.com:{port}"]


# --- Weiterleitung auf einen umschlagenden Namen ------------------------------ #


@pytest.mark.parametrize("tuer", ["caldav", "ics_abo", "carddav"])
def test_eine_weiterleitung_auf_einen_umschlagenden_namen_bleibt_draussen(tuer, benutzer, innen, netz):
    """``302`` von einem Server draußen auf ``http://wechsel.example.com:<port>/innen``: Der Haken je Sprung prüft
    den Namen (öffentlich), das Verbinden fragt ihn erneut (jetzt lokal) und lehnt ab."""
    antwort = TUEREN[tuer](benutzer, netz, "oeffentlich.example.com", innen.port, pfad="/weiter-wechsel")
    assert innen.anfragen and innen.anfragen[0][1] == "/weiter-wechsel", innen.anfragen
    assert netz.wechsel_aufrufe >= 2, "the redirect did not get past the check"
    assert all(p != "/innen" for _, p in innen.anfragen), innen.anfragen
    assert antwort.status_code >= 400
    assert netz.abgewiesen == []


# --- Digest über eine gebundene Sitzung ----------------------------------------- #


def test_digest_geht_ueber_die_gebundene_sitzung(innen, netz, db):
    """Ein Server, der nur Digest nimmt: Basic zuerst, dann Digest in derselben Sitzung, und die Antwort kommt an."""
    from app.services import caldav

    netzfreigabe.erlauben(db, True)
    url = f"http://lan.example.com:{innen.port}/digest/"
    with caldav.sitzung(caldav.Zugang(url=url, benutzer="x", passwort="y")) as k:
        antwort = caldav._anfragen(k, "PROPFIND", url, headers={"depth": "0"})  # noqa: SLF001
    assert antwort.status_code == 207
    assert innen.anmeldungen == ["Basic", "Digest"]
    assert netz.abgewiesen == []


# --- Der Abgleich im Hintergrund ------------------------------------------------ #


@pytest.mark.parametrize("art", ["kalender", "abo", "adressbuch"])
def test_der_abgleich_im_hintergrund_folgt_dem_namen_nicht(art, innen, netz, db):
    """Gespeicherte Verbindungen (ohne Netz angelegt), dann der Abgleich, wie der Takt ihn ruft."""
    from app.models import Adressbuch, Kalender
    from app.services import adressbuchabgleich, kalenderabgleich

    person, _ = zweiten_benutzer_anlegen(db)
    basis = f"http://wechsel.example.com:{innen.port}"
    if art == "kalender":
        kalenderabgleich.verbinden(
            db, person, herkunft="probe", benutzer_name="x", passwort="y", auswahl=[(f"{basis}/dav/k/", "K")]
        )
        kalenderabgleich.alle_abgleichen(db, person)
        fehler = db.query(Kalender).one().letzter_fehler
    elif art == "abo":
        kalenderabgleich.abonnieren(db, person, url=f"{basis}/f.ics", name="A")
        kalenderabgleich.alle_abgleichen(db, person)
        fehler = db.query(Kalender).one().letzter_fehler
    else:
        adressbuchabgleich.verbinden(
            db, person, herkunft="probe", benutzer_name="x", passwort="y", auswahl=[(f"{basis}/dav/b/", "B")]
        )
        adressbuchabgleich.alle_abgleichen(db, person)
        fehler = db.query(Adressbuch).filter(Adressbuch.url == f"{basis}/dav/b/").one().letzter_fehler
    assert netz.wechsel_aufrufe >= 2, "the sync did not get past the check"
    assert innen.verbindungen == 0, innen.anfragen
    assert fehler == "caldav_adresse_im_eigenen_netz"
    assert netz.abgewiesen == []


def test_ein_proxy_aus_der_umgebung_bleibt_wie_vorher(monkeypatch):
    """Die Türen nehmen ``HTTP_PROXY``/``HTTPS_PROXY`` wie zuvor (``trust_env`` an); gebunden wird nur der eigene
    Transport, über den Proxy löst der Proxy auf."""
    monkeypatch.setenv("HTTP_PROXY", "http://10.0.0.9:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.9:3128")
    with httpx.Client() as gewoehnlich, _gebunden() as gebunden:
        assert {str(m.pattern) for m in gebunden._mounts} == {str(m.pattern) for m in gewoehnlich._mounts}  # noqa: SLF001
        assert all(t is not None for t in gebunden._mounts.values())  # noqa: SLF001
        assert gebunden._mounts  # noqa: SLF001


# --- Die Regel beim Verbinden (``adressbindung.adressen_pruefen``) ------------- #
#
# Seit der Bindung entscheidet die Prüfung beim Verbinden, nicht mehr die der Tür davor. Die Fälle oben schlagen nur
# auf ``127.0.0.1`` um; hier steht die Regel selbst: alle Adressen einer Antwort, das LAN nur mit Schalter, Push nie
# ins eigene Netz, eine IP wörtlich wie ein Name.

TUEREN_MIT_SCHALTER = [t for t in TUEREN if t != "push"]


@pytest.mark.parametrize("reihenfolge", ["draussen_zuerst", "lan_zuerst"])
@pytest.mark.parametrize("tuer", TUEREN_MIT_SCHALTER)
def test_eine_gemischte_antwort_beim_verbinden_wird_ganz_abgelehnt(tuer, reihenfolge, benutzer, innen, netz):
    """Für die Prüfung der Tür öffentlich, beim Verbinden zwei Adressen, eine davon im LAN (Schalter aus): Keine der
    beiden wird angewählt, auch die draußen nicht."""
    netz.danach = [DRAUSSEN, LAN] if reihenfolge == "draussen_zuerst" else [LAN, DRAUSSEN]
    antwort = TUEREN[tuer](benutzer, netz, "wechsel.example.com", innen.port)
    assert netz.wechsel_aufrufe >= 2, "the case did not get past the check"
    assert netz.versuche == [], f"{tuer}: dialled {netz.versuche} although one answer was on the own network"
    assert innen.verbindungen == 0, innen.anfragen
    assert antwort.status_code >= 400, antwort.text
    assert netz.abgewiesen == []


@pytest.mark.parametrize("tuer", TUEREN_MIT_SCHALTER)
def test_ein_name_der_ins_lan_umschlaegt_bleibt_ohne_schalter_draussen(tuer, benutzer, innen, netz):
    """Umschlagen auf ``10.0.0.5`` statt auf ``127.0.0.1``: Ohne Schalter ist das LAN auch beim Verbinden zu."""
    netz.danach = [LAN]
    TUEREN[tuer](benutzer, netz, "wechsel.example.com", innen.port)
    assert netz.wechsel_aufrufe >= 2, "the case did not get past the check"
    assert innen.verbindungen == 0, f"{tuer}: the server on the own network was reached ({innen.anfragen})"
    assert netz.abgewiesen == []


@pytest.mark.parametrize("tuer", TUEREN_MIT_SCHALTER)
def test_kontrolle_mit_schalter_kommt_ein_name_der_ins_lan_umschlaegt_an(tuer, benutzer, innen, netz, db):
    """Derselbe Fall mit Schalter: Die Verbindung ins LAN kommt an. Ohne diesen Fall prüfte der vorige nur eine
    Ablehnung, gleich aus welchem Grund."""
    netzfreigabe.erlauben(db, True)
    netz.danach = [LAN]
    TUEREN[tuer](benutzer, netz, "wechsel.example.com", innen.port)
    assert netz.wechsel_aufrufe >= 2, "the case did not get past the check"
    assert innen.verbindungen >= 1, f"{tuer}: the switch did not open the own network at connect time"
    assert netz.abgewiesen == []


def test_push_folgt_einem_namen_ins_lan_auch_mit_schalter_nicht(benutzer, innen, netz, db):
    """Mitteilungen gehen nie ins eigene Netz, auch wenn der Betreiber es für die anderen Türen freigibt."""
    netzfreigabe.erlauben(db, True)
    netz.danach = [LAN]
    _push(benutzer, netz, "wechsel.example.com", innen.port)
    assert netz.wechsel_aufrufe >= 2, "the case did not get past the check"
    assert innen.verbindungen == 0, f"push reached the own network ({innen.anfragen})"
    assert netz.abgewiesen == []


def test_eine_ip_woertlich_wird_beim_verbinden_geprueft(netz):
    from app.services import adressbindung

    with pytest.raises(bildvermittler.Abgelehnt) as abgelehnt:
        adressbindung.adressen_pruefen(LAN, 80, False)
    assert abgelehnt.value.kennung == "bild_adresse_im_eigenen_netz"
    with pytest.raises(bildvermittler.Abgelehnt):
        adressbindung.adressen_pruefen(LOKAL, 80, True)
    assert adressbindung.adressen_pruefen(LAN, 80, True) == [LAN]
    assert adressbindung.adressen_pruefen(DRAUSSEN, 80, False) == [DRAUSSEN]


def test_eine_ip_woertlich_im_lan_wird_am_netzteil_nicht_angewaehlt(innen, netz):
    """Am gebundenen Klienten ohne Haken der Tür: innen abgelehnt vor dem Anwählen, draußen angenommen."""
    with _gebunden() as k:
        with pytest.raises(bildvermittler.Abgelehnt):
            k.get(f"http://{LAN}:{innen.port}/x")
        assert netz.versuche == []
        assert innen.verbindungen == 0
        assert k.get(f"http://{DRAUSSEN}:{innen.port}/x").status_code == 404
    assert innen.verbindungen == 1
    assert netz.abgewiesen == []


# --- Ein Namensteil über 63 Zeichen ------------------------------------------------- #

UEBERLANG = "a" * 64 + ".example.com"


@pytest.fixture
def wie_der_echte_namensdienst(netz, monkeypatch):
    """Der echte ``getaddrinfo`` kodiert den Namen nach IDNA, bevor er fragt: Ein Teil über 63 Zeichen scheitert dort
    mit ``UnicodeError`` (kein ``OSError``), ohne dass eine Anfrage hinausgeht. Der Stellvertreter tut dasselbe."""

    def kodierend(host, *args, **kwargs):
        if isinstance(host, str):
            host.encode("idna")
        return netz.getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", kodierend)
    return netz


@pytest.mark.parametrize("tuer", ["ics_abo", "webhook"])
def test_ein_ueberlanger_namensteil_endet_wie_ein_unbekannter_name(tuer, benutzer, innen, wie_der_echte_namensdienst):
    netz = wie_der_echte_namensdienst
    ueberlang = TUEREN[tuer](benutzer, netz, UEBERLANG, innen.port)
    unbekannt = TUEREN[tuer](benutzer, netz, "unbekannt.example.com", innen.port)
    assert ueberlang.status_code != 500, ueberlang.text
    assert (ueberlang.status_code, ueberlang.json()) == (unbekannt.status_code, unbekannt.json())
    assert innen.verbindungen == 0
    assert netz.versuche == []


def test_ein_bild_unter_einem_ueberlangen_namensteil_ist_nicht_erreichbar(klient, wie_der_echte_namensdienst):
    for name in (UEBERLANG, "unbekannt.example.com"):
        marke = bildvermittler.marke_ausstellen(f"http://{name}/p.gif")
        antwort = klient.get(f"/api/bilder/{marke}")
        assert (antwort.status_code, antwort.json()["detail"]) == (404, "bild_nicht_erreichbar"), name
    assert wie_der_echte_namensdienst.versuche == []
