"""Der Verbindungstest nennt immer einen Grund, und das binnen ``PRUEF_ZEITGRENZE``.

⚠️ **Der Anlass: die Störung bei All-Inkl am 01.12.2026.** „Verbindung
testen" drehte lange und endete in „Das hat nicht geklappt.": Ein
``OSError`` aus ``shutdown`` (nach einem ``Connection reset`` bei der
Anmeldung) oder aus ``capabilities`` flog ungedeutet hinaus, die Adresse
antwortete mit 500, und die Oberfläche kannte nur noch den Rückfallsatz.
"""

from __future__ import annotations

import time

import pytest

from app import anfragesprache
from app.services import imap as imapdienst
from app.services import konten


@pytest.fixture(autouse=True)
def _deutsch():
    """Die Sätze hier sind die deutschen; ohne Anfrage spricht der Server sonst Englisch (Issue #27)."""
    marke = anfragesprache._SPRACHE.set("de")  # noqa: SLF001
    yield
    anfragesprache._SPRACHE.reset(marke)  # noqa: SLF001


def _daten() -> konten.Zugangsdaten:
    return konten.Zugangsdaten(
        anzeigename="Privat",
        adresse="anna@example.com",
        imap_server="imap.example.com",
        imap_port=993,
        imap_sicherheit="ssl",
        imap_benutzer="anna",
        imap_passwort="geheim",
        smtp_server="smtp.example.com",
        smtp_port=465,
        smtp_sicherheit="ssl",
        smtp_benutzer="anna",
        smtp_passwort="geheim",
    )


class Abgerissen:
    """Ein IMAPClient, dessen Leitung bei der Anmeldung reißt; auch das Auflegen scheitert."""

    def __init__(self, host, port=None, ssl=True, timeout=None):  # noqa: ARG002
        self.normalise_times = True

    def login(self, *_a):
        raise ConnectionResetError(104, "Connection reset by peer")

    def shutdown(self):
        raise OSError(107, "Transport endpoint is not connected")


def test_ein_scheiterndes_auflegen_ersetzt_die_meldung_nicht(monkeypatch):
    monkeypatch.setattr(imapdienst, "IMAPClient", Abgerissen)
    with pytest.raises(imapdienst.Verbindungsfehler) as f:
        imapdienst.verbinden("imap.example.com", 993, "ssl", "anna", "geheim")
    assert "nimmt auf Port 993 keine Verbindung an" in f.value.text


class Bricht:
    """Angemeldet, dann reißt die Leitung bei der ersten Frage."""

    def capabilities(self):
        raise ConnectionResetError(104, "Connection reset by peer")

    def logout(self):
        raise OSError("closed")


def test_ein_abriss_nach_der_anmeldung_wird_ein_satz(monkeypatch):
    monkeypatch.setattr(imapdienst, "verbinden", lambda *a, **k: Bricht())
    monkeypatch.setattr(imapdienst, "smtp_pruefen", lambda *a, **k: None)
    befund = konten.pruefen(_daten())
    assert not befund.imap.ok
    assert befund.imap.text == "„imap.example.com“ nimmt auf Port 993 keine Verbindung an."
    assert befund.smtp.ok


def test_beide_teile_nennen_ihren_grund(monkeypatch):
    def imap_weg(*_a, **_k):
        raise imapdienst.Verbindungsfehler(
            imapdienst.Fehlerart.KEINE_ANTWORT, "„imap.example.com“ nimmt auf Port 993 keine Verbindung an."
        )

    def smtp_weg(*_a, **_k):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(imapdienst, "verbinden", imap_weg)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", smtp_weg)
    befund = konten.pruefen(_daten())
    assert "Port 993" in befund.imap.text
    assert befund.smtp.text == "„smtp.example.com“ nimmt auf Port 465 keine Verbindung an."


def test_ein_haengender_teil_endet_mit_der_frist(monkeypatch):
    """Ein Server, der Pakete verschluckt: Der Test wartet nicht länger als die Frist."""
    monkeypatch.setattr(konten, "PRUEF_ZEITGRENZE", 0.5)

    def haengt(*_a, **_k):
        time.sleep(3)
        # Nach dem Test, im Faden: still enden, ohne Protokollzeile.
        raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.KEINE_ANTWORT, "zu spät")

    monkeypatch.setattr(imapdienst, "verbinden", haengt)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", haengt)
    beginn = time.monotonic()
    befund = konten.pruefen(_daten())
    dauer = time.monotonic() - beginn
    assert dauer < 1.5, f"Der Test wartete {dauer:.1f} s."
    assert befund.imap.text.startswith("„imap.example.com“ antwortet auf Port 993 nicht.")
    assert befund.smtp.text.startswith("„smtp.example.com“ antwortet auf Port 465 nicht.")


def test_die_adresse_antwortet_auch_bei_einem_abriss(klient, monkeypatch):
    from conftest import einrichten
    from test_konten import _eingabe

    einrichten(klient)
    monkeypatch.setattr(imapdienst, "verbinden", lambda *a, **k: Bricht())

    def smtp_weg(*_a, **_k):
        raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(imapdienst, "smtp_pruefen", smtp_weg)
    antwort = klient.post("/api/konten/pruefen", json=_eingabe(), headers={"X-Nex-Sprache": "de"})
    assert antwort.status_code == 200, antwort.text
    daten = antwort.json()
    assert "keine Verbindung an" in str(daten["imap"])
    assert "keine Verbindung an" in str(daten["smtp"])


@pytest.mark.parametrize(
    "koepfe,erwartet",
    [
        ({"X-Nex-Sprache": "en"}, "does not accept connections"),
        ({"X-Nex-Sprache": "de"}, "keine Verbindung an"),
        # Die Oberfläche geht vor dem Browser: Konto auf Englisch, Browser auf Deutsch.
        ({"X-Nex-Sprache": "en", "Accept-Language": "de-DE,de;q=0.9"}, "does not accept connections"),
        # Ohne Oberfläche (iPhone-App) gilt Accept-Language.
        ({"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"}, "keine Verbindung an"),
        ({"Accept-Language": "fr-FR,en;q=0.5"}, "does not accept connections"),
        ({}, "does not accept connections"),
    ],
)
def test_der_verbindungstest_spricht_die_sprache_der_oberflaeche(klient, monkeypatch, koepfe, erwartet):
    """Issue #27: Mit englischer Oberfläche kamen die Fehler des Verbindungstests auf Deutsch.

    ⚠️ Beide Teile laufen in eigenen Fäden; die Sprache muss dort ankommen."""
    from conftest import einrichten
    from test_konten import _eingabe

    einrichten(klient)

    def weg(*_a, **_k):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(imapdienst, "verbinden", weg)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", weg)
    antwort = klient.post("/api/konten/pruefen", json=_eingabe(), headers=koepfe)
    assert antwort.status_code == 200, antwort.text
    daten = antwort.json()
    assert erwartet in daten["imap"]["text"], daten
    assert erwartet in daten["smtp"]["text"], daten


@pytest.mark.parametrize("sprache,erwartet", [("en", "does not answer on port 993"), ("de", "antwortet auf Port 993 nicht")])
def test_die_frist_spricht_die_sprache_der_oberflaeche(klient, monkeypatch, sprache, erwartet):
    """Wie Issue #27, nur für den Teil, der die Frist reißt: Der Satz kam bis zum 20.12.2026 fest auf Deutsch."""
    from conftest import einrichten
    from test_konten import _eingabe

    einrichten(klient)
    monkeypatch.setattr(konten, "PRUEF_ZEITGRENZE", 0.5)

    def haengt(*_a, **_k):
        time.sleep(3)
        raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.KEINE_ANTWORT, "zu spät")

    monkeypatch.setattr(imapdienst, "verbinden", haengt)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", lambda *a, **k: None)
    antwort = klient.post("/api/konten/pruefen", json=_eingabe(), headers={"X-Nex-Sprache": sprache})
    assert antwort.status_code == 200, antwort.text
    assert erwartet in antwort.json()["imap"]["text"], antwort.json()


def test_ein_haengender_posteingang_haelt_den_postausgang_nicht_auf(monkeypatch):
    """Beide Teile laufen nebeneinander: Der Postausgang wird gemeldet, wie er ist."""
    monkeypatch.setattr(konten, "PRUEF_ZEITGRENZE", 0.5)

    def haengt(*_a, **_k):
        time.sleep(3)
        raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.KEINE_ANTWORT, "zu spät")

    monkeypatch.setattr(imapdienst, "verbinden", haengt)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", lambda *a, **k: None)
    befund = konten.pruefen(_daten())
    assert not befund.imap.ok
    assert befund.smtp.ok, befund.smtp.text


# --- Bearbeiten: das gespeicherte Passwort ---------------------------------- #


@pytest.fixture
def bestehend(klient, monkeypatch):
    """Ein angelegtes Postfach; danach sieht der Test, mit welchem Passwort geprüft wird."""
    from app.services import anbieter
    from conftest import einrichten
    from test_konten import _eingabe, _guter_befund

    monkeypatch.setattr(anbieter, "_holen", lambda url: None)
    echt = konten.pruefen
    monkeypatch.setattr(konten, "pruefen", lambda daten, wo="", token="": _guter_befund())
    einrichten(klient)
    eingabe = _eingabe()
    konto_id = klient.post("/api/konten", json=eingabe).json()["id"]
    monkeypatch.setattr(konten, "pruefen", echt)

    gesehen: dict[str, str] = {}

    def imap(server, port, sicherheit, benutzer, passwort, wo="", token=""):  # noqa: ARG001
        gesehen["imap"] = passwort
        if passwort != eingabe["imap_passwort"]:
            raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.ANMELDUNG, "Benutzername oder Passwort wurde abgewiesen.")
        return Bricht()

    def smtp(server, port, sicherheit, benutzer, passwort, wo="", token=""):  # noqa: ARG001
        gesehen["smtp"] = passwort
        if passwort != eingabe["smtp_passwort"]:
            raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.ANMELDUNG, "Benutzername oder Passwort wurde abgewiesen.")

    monkeypatch.setattr(imapdienst, "verbinden", imap)
    monkeypatch.setattr(imapdienst, "smtp_pruefen", smtp)
    leer = dict(eingabe, imap_passwort="", smtp_passwort="")
    return konto_id, leer, gesehen


def test_bearbeiten_prueft_mit_dem_gespeicherten_passwort(klient, bestehend):
    konto_id, leer, gesehen = bestehend
    antwort = klient.post("/api/konten/pruefen", json=dict(leer, konto_id=konto_id))
    assert antwort.status_code == 200, antwort.text
    assert gesehen["imap"] and gesehen["smtp"], "Geprüft wurde mit leerem Passwort."
    assert antwort.json()["smtp"]["ok"] is True


def test_ohne_kennung_bleibt_es_beim_leeren_passwort(klient, bestehend):
    _konto_id, leer, gesehen = bestehend
    klient.post("/api/konten/pruefen", json=leer)
    assert gesehen == {"imap": "", "smtp": ""}


def test_ein_neuer_server_bekommt_das_gespeicherte_passwort_nicht(klient, bestehend):
    """Sonst ließe es sich mit einer übernommenen Sitzung an einen fremden Server schicken."""
    konto_id, leer, gesehen = bestehend
    antwort = klient.post(
        "/api/konten/pruefen",
        json=dict(leer, konto_id=konto_id, imap_server="imap.fremd.example"),
        headers={"X-Nex-Sprache": "de"},
    )
    assert gesehen["imap"] == ""
    assert gesehen["smtp"], "Der unveränderte Postausgang bekam sein Passwort nicht."
    assert "Passwort neu eingeben" in antwort.json()["imap"]["text"]


def test_ein_fremdes_postfach_gibt_sein_passwort_nicht_her(klient, zweiter_klient, bestehend):
    from app.db import SessionLocal
    from conftest import anmelden, zweiten_benutzer_anlegen

    konto_id, leer, gesehen = bestehend
    with SessionLocal() as db:
        _person, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    antwort = zweiter_klient.post("/api/konten/pruefen", json=dict(leer, konto_id=konto_id))
    assert antwort.status_code == 404, antwort.text
    assert not gesehen.get("imap")
