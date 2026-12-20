"""Wohin ein gewöhnlicher Benutzer nexmail zum Prüfen eines Postfachs schicken darf (``services/postfachnetz``).

Seit 20.12.2026. Vorher ließ jeder Benutzer nexmail über „Postfach prüfen“ beliebige Host:Port-Paare ansprechen, auch
``127.0.0.1`` im Container, und las an Satz und Dauer der Antwort ab, ob dort etwas lauscht. Geprüft wird hier über die
Routen, mit dem Betreiber und einem gewöhnlichen Benutzer; Verbindungen gehen keine hinaus (Doppelgänger zählen).
"""

from __future__ import annotations

import pytest

from app.routers import konten as kontenrouter
from app.services import anmeldebremse, postfachnetz
from app.services import imap as imapdienst
from app.services import konten
from conftest import anmelden, einrichten, zweiten_benutzer_anlegen
from test_konten import _eingabe


class Verbindungen:
    """Steht für IMAP und SMTP; jeder Versuch wird gezählt und scheitert, wie ``art`` es sagt."""

    def __init__(self, kennung: str = "verbindung_abgelehnt", art: str = imapdienst.Fehlerart.NICHT_ERREICHBAR):
        self.kennung, self.art, self.ziele = kennung, art, []

    def imap(self, server, port, *_a, **_k):
        self.ziele.append(("imap", server, port))
        raise imapdienst.Verbindungsfehler(self.art, self.kennung, werte={"server": server, "port": port, "wo": ""})

    def smtp(self, server, port, *_a, **_k):
        self.ziele.append(("smtp", server, port))
        raise imapdienst.Verbindungsfehler(self.art, self.kennung, werte={"server": server, "port": port, "wo": ""})


@pytest.fixture
def leitung(monkeypatch):
    v = Verbindungen()
    monkeypatch.setattr(imapdienst, "verbinden", v.imap)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", v.smtp)
    return v


@pytest.fixture
def gewartet(monkeypatch):
    """Die Wartezeit wird gemerkt, nicht abgesessen."""
    zeiten: list[float] = []
    monkeypatch.setattr(kontenrouter, "_warten", zeiten.append)
    return zeiten


@pytest.fixture
def namen(monkeypatch):
    """Ein kleiner Namensdienst: ``drinnen.example`` im LAN, ``draussen.example`` im Internet."""
    tabelle = {"drinnen.example": ["172.16.1.20"], "draussen.example": ["93.184.216.34"], "gemischt.example":
               ["93.184.216.34", "127.0.0.1"]}
    monkeypatch.setattr(postfachnetz, "_aufloesen", lambda host: tabelle.get(host, []))
    return tabelle


@pytest.fixture
def benutzer(klient, zweiter_klient, db):
    einrichten(klient)
    _, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    anmeldebremse.zuruecksetzen()
    return zweiter_klient


def _mit(server: str, port: int = 993) -> dict:
    eingabe = _eingabe("probe@example.com")
    eingabe.update(imap_server=server, imap_port=port, smtp_server=server, smtp_port=port)
    return eingabe


@pytest.mark.parametrize(
    "server",
    ["127.0.0.1", "localhost.", "::1", "[::1]", "169.254.169.254", "0.0.0.0", "224.0.0.1", "gemischt.example"],
)
@pytest.mark.parametrize("weg", ["/api/konten/pruefen", "/api/konten"])
def test_den_rechner_von_nexmail_spricht_ein_benutzer_nie_an(benutzer, leitung, namen, gewartet, server, weg):
    namen["localhost."] = ["127.0.0.1"]
    antwort = benutzer.post(weg, json=_mit(server))
    assert antwort.status_code == 400, antwort.text
    assert antwort.json()["detail"] == "postfach_adresse_unerlaubt"
    assert leitung.ziele == []


def test_die_adresse_des_containers_selbst_auch_nicht(benutzer, leitung, namen, monkeypatch):
    monkeypatch.setattr(postfachnetz, "_eigene", lambda: frozenset({"172.20.0.5"}))
    antwort = benutzer.post("/api/konten/pruefen", json=_mit("172.20.0.5", 8000))
    assert antwort.json()["detail"] == "postfach_adresse_unerlaubt"
    assert leitung.ziele == []


@pytest.mark.parametrize(
    ("kennung", "art"),
    [
        ("verbindung_abgelehnt", imapdienst.Fehlerart.NICHT_ERREICHBAR),
        ("keine_antwort", imapdienst.Fehlerart.KEINE_ANTWORT),
        ("verschluesselung", imapdienst.Fehlerart.VERSCHLUESSELUNG),
        ("unerwartet", imapdienst.Fehlerart.UNERWARTET),
    ],
)
@pytest.mark.parametrize("server", ["drinnen.example", "10.0.0.5", "100.101.102.103"])
def test_im_eigenen_netz_sieht_jeder_fehlschlag_gleich_aus(benutzer, leitung, namen, gewartet, kennung, art, server):
    """Port zu, Port schweigt, falsche Verschlüsselung, etwas anderes antwortet: derselbe Satz, dieselbe Dauer."""
    leitung.kennung, leitung.art = kennung, art
    antwort = benutzer.post("/api/konten/pruefen", json=_mit(server), headers={"X-Nex-Sprache": "en"})
    assert antwort.status_code == 200, antwort.text
    daten = antwort.json()
    erwartet = imapdienst.satz("im_eigenen_netz_nicht_erreichbar", "en", server=server, port=993)
    for teil in ("imap", "smtp"):
        assert daten[teil] == {"ok": False, "art": imapdienst.Fehlerart.NICHT_ERREICHBAR, "text": erwartet}
    # Gewartet wird bis zum Ende der Frist, nie darüber hinaus.
    assert len(gewartet) == 1 and 0 < gewartet[0] <= konten.PRUEF_ZEITGRENZE
    assert len(leitung.ziele) == 2


def test_eine_abgewiesene_anmeldung_bleibt_im_eigenen_netz_erkennbar(benutzer, leitung, namen, gewartet):
    """Dann hat ein Mailserver geantwortet, und der Benutzer muss wissen, dass sein Passwort nicht stimmt."""
    leitung.kennung, leitung.art = "anmeldung_abgewiesen", imapdienst.Fehlerart.ANMELDUNG
    daten = benutzer.post("/api/konten/pruefen", json=_mit("drinnen.example")).json()
    assert daten["imap"]["art"] == imapdienst.Fehlerart.ANMELDUNG
    assert gewartet == []


def test_ein_postfach_im_eigenen_netz_laesst_sich_weiter_anlegen(benutzer, namen, monkeypatch, gewartet):
    """Die Familie verbindet ihre Postfächer am Mailserver im Keller: Das geht weiter, ohne Wartezeit."""

    class Klient:
        def logout(self):
            return None

    monkeypatch.setattr(imapdienst, "verbinden", lambda *a, **k: Klient())
    monkeypatch.setattr(imapdienst, "faehigkeiten", lambda klient: ["IMAP4rev1"])
    monkeypatch.setattr(imapdienst, "ordner_lesen", lambda klient: [])
    monkeypatch.setattr(imapdienst, "smtp_pruefen", lambda *a, **k: None)
    monkeypatch.setattr(kontenrouter.abgleich, "neues_postfach", lambda konto_id: None)
    antwort = benutzer.post("/api/konten", json=_mit("drinnen.example"))
    assert antwort.status_code == 201, antwort.text
    assert gewartet == []


def test_im_internet_bleibt_der_satz_wie_er_war(benutzer, leitung, namen, gewartet):
    daten = benutzer.post("/api/konten/pruefen", json=_mit("draussen.example"), headers={"X-Nex-Sprache": "en"}).json()
    assert daten["imap"]["text"] == imapdienst.satz("verbindung_abgelehnt", "en", server="draussen.example", port=993)
    assert gewartet == []


def test_der_betreiber_prueft_wie_bisher(klient, leitung, namen, gewartet):
    """Er verwaltet das Netz; ein Mailserver auf demselben Rechner (``network_mode: host``) bleibt ihm möglich."""
    einrichten(klient)
    for server in ("127.0.0.1", "drinnen.example"):
        daten = klient.post("/api/konten/pruefen", json=_mit(server), headers={"X-Nex-Sprache": "en"}).json()
        assert daten["imap"]["text"] == imapdienst.satz("verbindung_abgelehnt", "en", server=server, port=993)
    assert gewartet == []
    assert len(leitung.ziele) == 4


def test_die_bremse_haelt_das_abtasten_auf(benutzer, leitung, namen, gewartet):
    """Jeder misslungene Versuch zählt; nach den freien Versuchen wartet die Bremse (429), und es geht keine Verbindung
    mehr hinaus."""
    for _ in range(anmeldebremse.FREI_VERSUCHE + 1):
        assert benutzer.post("/api/konten/pruefen", json=_mit("draussen.example")).status_code == 200
    vorher = len(leitung.ziele)
    antwort = benutzer.post("/api/konten/pruefen", json=_mit("draussen.example"))
    assert antwort.status_code == 429
    assert antwort.json()["detail"] == "zu_viele_versuche"
    assert len(leitung.ziele) == vorher


def test_aendern_auf_einen_verbotenen_server_geht_nicht_der_alte_bleibt(benutzer, namen, db):
    """Ein Postfach, das schon auf ``127.0.0.1`` zeigt (von vor dem 20.12.2026), lässt sich weiter bearbeiten; nur eine
    neue verbotene Adresse wird abgewiesen."""
    from app.models import Benutzer
    from app.services.konten import Zugangsdaten

    person = db.query(Benutzer).filter_by(benutzername="zweiter").one()
    alt = konten.anlegen(db, person, Zugangsdaten(**{**_mit("127.0.0.1"), "anzeigename": "Alt"}))

    gleich = {**_mit("127.0.0.1"), "anzeigename": "Umbenannt", "imap_passwort": "", "smtp_passwort": ""}
    assert benutzer.put(f"/api/konten/{alt.id}", json=gleich).status_code == 200

    anders = {**_mit("169.254.169.254"), "imap_passwort": "", "smtp_passwort": ""}
    antwort = benutzer.put(f"/api/konten/{alt.id}", json=anders)
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "postfach_adresse_unerlaubt"
    db.expire_all()
    assert db.get(type(alt), alt.id).imap_server == "127.0.0.1"


# --- Nach dem Ändern: der Abgleich verbindet (20.12.2026) ------------------------------------------------------------ #


@pytest.fixture
def abgleich_gewartet(monkeypatch):
    from app.routers import nachrichten as nachrichtenrouter

    zeiten: list[float] = []
    monkeypatch.setattr(nachrichtenrouter, "_warten", zeiten.append)
    return zeiten


def _umgezogen(db, client, benutzername: str, server: str) -> str:
    """Ein Postfach im Internet, das sein Besitzer auf ``server`` umstellt (beim Ändern läuft kein Verbindungstest)."""
    from app.models import Benutzer
    from app.services.konten import Zugangsdaten

    person = db.query(Benutzer).filter_by(benutzername=benutzername).one()
    konto = konten.anlegen(db, person, Zugangsdaten(**{**_mit("draussen.example"), "anzeigename": "Umzug"}))
    neu = {**_mit(server, 22), "anzeigename": "Umzug", "imap_passwort": "", "smtp_passwort": ""}
    assert client.put(f"/api/konten/{konto.id}", json=neu).status_code == 200
    return konto.id


def _fehler_im_konto(client, konto_id: str) -> tuple[str, str]:
    eintrag = next(k for k in client.get("/api/konten").json() if k["id"] == konto_id)
    return eintrag["letzter_fehler_art"], eintrag["letzter_fehler"]


@pytest.mark.parametrize(
    ("kennung", "art"),
    [
        ("verbindung_abgelehnt", imapdienst.Fehlerart.NICHT_ERREICHBAR),
        ("keine_antwort", imapdienst.Fehlerart.KEINE_ANTWORT),
        ("verschluesselung", imapdienst.Fehlerart.VERSCHLUESSELUNG),
        ("unerwartet", imapdienst.Fehlerart.UNERWARTET),
    ],
)
def test_nach_dem_aendern_verraet_der_abgleich_keinen_offenen_port(
    benutzer, leitung, namen, db, abgleich_gewartet, kennung, art
):
    """Ein Benutzer stellt sein Postfach auf ein Gerät im eigenen Netz um und stößt den Abgleich an. In
    ``GET /api/konten`` steht danach derselbe Satz wie beim Verbindungstest, gleich ob der Port zu ist, schweigt oder
    etwas anderes spricht, und die Antwort kommt erst nach der vollen Frist."""
    konto_id = _umgezogen(db, benutzer, "zweiter", "drinnen.example")
    leitung.kennung, leitung.art = kennung, art

    antwort = benutzer.post(f"/api/nachrichten/abgleichen?konto_id={konto_id}", headers={"X-Nex-Sprache": "en"})

    assert antwort.status_code == 200, antwort.text
    assert leitung.ziele == [("imap", "drinnen.example", 22)]
    erwartet = imapdienst.satz("im_eigenen_netz_nicht_erreichbar", "en", server="drinnen.example", port=22)
    assert _fehler_im_konto(benutzer, konto_id) == (imapdienst.Fehlerart.NICHT_ERREICHBAR, erwartet)
    assert len(abgleich_gewartet) == 1 and 0 < abgleich_gewartet[0] <= konten.PRUEF_ZEITGRENZE


def test_nach_dem_aendern_bleibt_eine_abgewiesene_anmeldung_erkennbar(benutzer, leitung, namen, db, abgleich_gewartet):
    konto_id = _umgezogen(db, benutzer, "zweiter", "drinnen.example")
    leitung.kennung, leitung.art = "anmeldung_abgewiesen", imapdienst.Fehlerart.ANMELDUNG

    benutzer.post(f"/api/nachrichten/abgleichen?konto_id={konto_id}")

    assert _fehler_im_konto(benutzer, konto_id)[0] == imapdienst.Fehlerart.ANMELDUNG
    assert abgleich_gewartet == []


def test_nach_dem_aendern_bleibt_der_satz_im_internet_und_beim_betreiber_genau(
    klient, benutzer, leitung, namen, db, abgleich_gewartet
):
    """Im Internet gilt der genaue Satz für jeden; im eigenen Netz bekommt der Betreiber ihn auch, er verwaltet es."""
    eigenes = _umgezogen(db, benutzer, "zweiter", "draussen.example")
    benutzer.post(f"/api/nachrichten/abgleichen?konto_id={eigenes}", headers={"X-Nex-Sprache": "en"})
    assert _fehler_im_konto(benutzer, eigenes) == (
        imapdienst.Fehlerart.NICHT_ERREICHBAR,
        imapdienst.satz("verbindung_abgelehnt", "en", server="draussen.example", port=22),
    )

    leitung.kennung, leitung.art = "keine_antwort", imapdienst.Fehlerart.KEINE_ANTWORT
    betreiber = _umgezogen(db, klient, "betreiber", "drinnen.example")
    klient.post(f"/api/nachrichten/abgleichen?konto_id={betreiber}", headers={"X-Nex-Sprache": "en"})
    assert _fehler_im_konto(klient, betreiber) == (
        imapdienst.Fehlerart.KEINE_ANTWORT,
        imapdienst.satz("keine_antwort", "en", server="drinnen.example", port=22),
    )
    assert abgleich_gewartet == []
