"""Die Anbieter-Suche (``POST /api/konten/vorschlag``) und das eigene Netz.

⚠️ **Die Adressen der Suche entstehen aus einer Eingabe des Benutzers** (20.12.2026): ``autoconfig.<domäne>``,
``<domäne>/.well-known/…`` und Mozillas Verzeichnis. Der Betreiber verwaltet das Netz selbst, bei
ihm sucht nexmail auch im LAN und im VPN; ein gewöhnlicher Benutzer nur, wenn der Betreiber den Schalter fürs eigene Netz
umgelegt hat. Sonst löst er keinen Abruf ins eigene Netz aus, und die Antwort ist dieselbe wie bei einer Domäne ohne
Angaben. Der Name einer Domäne, die innen liegt,
geht nie an Mozilla.

Kein Test geht ins Netz: Der Namensdienst ist ersetzt, die Abrufe laufen über ``anbieter.TRANSPORT``.
"""

from __future__ import annotations

import socket

import httpx
import pytest

from conftest import anmelden, einrichten, zweiten_benutzer_anlegen

from app.services import anbieter, bildvermittler, netzfreigabe

DOKUMENT = b"""<?xml version="1.0"?>
<clientConfig version="1.1">
  <emailProvider id="heim.test">
    <domain>heim.test</domain>
    <displayName>Keller</displayName>
    <incomingServer type="imap">
      <hostname>imap.heim.test</hostname><port>993</port>
      <socketType>SSL</socketType><username>%EMAILADDRESS%</username>
    </incomingServer>
    <outgoingServer type="smtp">
      <hostname>smtp.heim.test</hostname><port>465</port>
      <socketType>SSL</socketType><username>%EMAILADDRESS%</username>
    </outgoingServer>
  </emailProvider>
</clientConfig>
"""

#: Was der ersetzte Namensdienst kennt. Alles andere gibt es nicht.
NAMEN = {
    "heim.test": "10.0.0.5",
    "autoconfig.heim.test": "10.0.0.5",
    "draussen.test": "93.184.215.14",
    "autoconfig.draussen.test": "93.184.215.14",
    "autoconfig.thunderbird.net": "93.184.215.20",
}


@pytest.fixture
def netz(monkeypatch):
    """Namensdienst und Abrufe ersetzt; gibt die Liste der abgerufenen Adressen zurück.

    Innen (``10.0.0.5``) antwortet ein Autoconfig-Dokument; ``autoconfig.draussen.test`` leitet nach innen um;
    Mozilla kennt nichts."""

    def aufloesen(host, *_a, **_k):
        if host not in NAMEN:
            raise socket.gaierror(-2, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (NAMEN[host], 443))]

    monkeypatch.setattr(bildvermittler.socket, "getaddrinfo", aufloesen)
    gesehen: list[str] = []

    def antworten(anfrage: httpx.Request) -> httpx.Response:
        gesehen.append(str(anfrage.url))
        host = anfrage.url.host
        if host == "autoconfig.draussen.test":
            return httpx.Response(302, headers={"location": "https://10.0.0.5/mail/config-v1.1.xml"})
        if host in ("autoconfig.heim.test", "heim.test", "10.0.0.5"):
            return httpx.Response(200, content=DOKUMENT)
        return httpx.Response(404)

    monkeypatch.setattr(anbieter, "TRANSPORT", httpx.MockTransport(antworten))
    return gesehen


def _innen(gesehen: list[str]) -> list[str]:
    """Abrufe an Rechner im eigenen Netz (am Host gemessen, nicht am Pfad: Mozillas Adresse trägt den Namen im Pfad)."""
    return [u for u in gesehen if httpx.URL(u).host in ("autoconfig.heim.test", "heim.test", "10.0.0.5")]


def _suchen(klient, adresse: str) -> dict:
    antwort = klient.post("/api/konten/vorschlag", json={"adresse": adresse})
    assert antwort.status_code == 200, antwort.text
    return antwort.json()


@pytest.fixture
def zwei(klient, zweiter_klient, db):
    """Betreiber in ``klient``, ein gewöhnlicher Benutzer in ``zweiter_klient``."""
    einrichten(klient)
    _, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    return klient, zweiter_klient


def test_ohne_schalter_sucht_im_eigenen_netz_nur_der_betreiber(zwei, netz):
    betreiber, benutzer = zwei

    leer = _suchen(benutzer, "anna@heim.test")
    assert _innen(netz) == []
    assert leer["gefunden"] is False

    gefunden = _suchen(betreiber, "anna@heim.test")
    assert gefunden["gefunden"] is True
    assert gefunden["imap"]["server"] == "imap.heim.test"
    assert _innen(netz)[0].startswith("https://autoconfig.heim.test/")

    # Danach wieder der Benutzer: Die Freigabe des Betreibers hängt an keiner Suche nach.
    netz.clear()
    assert _suchen(benutzer, "anna@heim.test")["gefunden"] is False
    assert _innen(netz) == []


def test_mit_dem_schalter_sucht_auch_der_benutzer_im_eigenen_netz(zwei, netz, db):
    """Die Familie mit eigenem Mailserver: Hat der Betreiber das eigene Netz freigegeben (``netzfreigabe.py``), sucht
    nexmail dort auch für die anderen; ohne den Schalter nicht. Der Betreiber sucht in beiden Stellungen."""
    betreiber, benutzer = zwei
    netzfreigabe.erlauben(db, True)
    gefunden = _suchen(benutzer, "anna@heim.test")
    assert gefunden["gefunden"] is True
    assert gefunden["imap"]["server"] == "imap.heim.test"
    assert _innen(netz)[0].startswith("https://autoconfig.heim.test/")

    netz.clear()
    assert _suchen(betreiber, "anna@heim.test")["gefunden"] is True
    assert _innen(netz)

    netzfreigabe.erlauben(db, False)
    netz.clear()
    assert _suchen(benutzer, "anna@heim.test")["gefunden"] is False
    assert _innen(netz) == []


def test_innen_antwortet_wie_eine_domaene_ohne_angaben(zwei, netz):
    _, benutzer = zwei
    assert _suchen(benutzer, "anna@heim.test") == _suchen(benutzer, "anna@gibtesnicht.test")


def test_eine_ip_adresse_als_domaene(zwei, netz):
    """Kein Abruf dorthin für den Benutzer, und die Adresse geht für niemanden an Mozilla."""
    betreiber, benutzer = zwei
    assert _suchen(benutzer, "anna@10.0.0.5")["gefunden"] is False
    assert netz == []

    assert _suchen(betreiber, "anna@10.0.0.5")["gefunden"] is True
    assert netz and all("thunderbird.net" not in u for u in netz)


def test_keine_weiterleitung_nach_innen_fuer_den_benutzer(zwei, netz):
    _, benutzer = zwei
    assert _suchen(benutzer, "anna@draussen.test")["gefunden"] is False
    assert netz[0].startswith("https://autoconfig.draussen.test/")
    assert _innen(netz) == []


@pytest.mark.parametrize("wer", ["betreiber", "benutzer"])
def test_der_name_einer_domaene_innen_geht_nicht_an_mozilla(zwei, netz, monkeypatch, wer):
    """Auch nicht beim Betreiber, wenn innen nichts gefunden wird: Sonst steht der Name eines inneren Rechners in
    Mozillas Protokoll."""
    klient = zwei[0] if wer == "betreiber" else zwei[1]
    echt = anbieter.TRANSPORT

    def innen_leer(anfrage: httpx.Request) -> httpx.Response:
        antwort = echt.handle_request(anfrage)
        return httpx.Response(404) if antwort.status_code == 200 else antwort

    monkeypatch.setattr(anbieter, "TRANSPORT", httpx.MockTransport(innen_leer))
    assert _suchen(klient, "anna@heim.test")["gefunden"] is False
    assert all("thunderbird.net" not in u for u in netz)


def test_eine_domaene_draussen_fragt_weiter_mozilla(zwei, netz):
    """Kontrollfall: Wer nichts im eigenen Netz hat, bekommt die Suche wie bisher, Mozilla zuletzt."""
    _, benutzer = zwei
    _suchen(benutzer, "anna@gibtesnicht.test")
    assert netz == ["https://autoconfig.thunderbird.net/v1.1/gibtesnicht.test"]


@pytest.mark.parametrize(
    "adresse", ["anna@draussen.test:8080", "anna@draussen.test/x", "anna@draussen.test?a=b", "anna@a b.test"]
)
def test_eine_domaene_mit_port_oder_pfad_wird_nicht_gesucht(zwei, netz, adresse):
    """Die Domäne einer Mailadresse wählt keinen Port und keinen Pfad auf einem fremden Rechner."""
    _, benutzer = zwei
    assert _suchen(benutzer, adresse)["gefunden"] is False
    assert netz == []
