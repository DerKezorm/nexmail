"""Wann ein Postfach als „Anmeldung abgewiesen" gilt (``anmeldewache``).

⚠️ **Der Anlass: die Störung bei All-Inkl am 01.12.2026.** Der Server wies
für ein paar Minuten bei allen Postfächern zugleich die Anmeldung ab, mit
richtigen Passwörtern. nexmail setzte bei der ersten Absage an jedem den roten
Banner „Benutzername oder Passwort abgewiesen".

Die Fälle hier laufen über den echten ``konto_abgleichen`` und den echten
Takt; nur ``imap.verbinden`` ist ein Doppelgänger, der je Benutzer antwortet,
wie der Test es will.
"""

from __future__ import annotations

import pytest

from app.models import Benutzer, Konto
from app.services import abgleich, anmeldewache, imap as imapdienst, konten, takt
from conftest import einrichten
from test_abgleich import FalscherServer, _takt_freigeben

SERVER = "mail.example.com"


def _postfach(db, person, name: str, server: str = SERVER) -> Konto:
    k = konten.anlegen(
        db,
        person,
        konten.Zugangsdaten(
            anzeigename=name,
            adresse=f"{name}@example.com",
            imap_server=server,
            imap_port=993,
            imap_sicherheit="ssl",
            imap_benutzer=name,
            imap_passwort="geheim",
            smtp_server=server,
            smtp_port=465,
            smtp_sicherheit="ssl",
            smtp_benutzer=name,
            smtp_passwort="geheim",
        ),
    )
    db.commit()
    db.refresh(k)
    return k


@pytest.fixture
def welt(klient, db, monkeypatch):
    """Drei Postfächer, zwei auf demselben Server, eine Uhr und ein Server zum Steuern."""
    einrichten(klient)
    person = db.query(Benutzer).one()

    class Welt:
        uhr = 10_000.0
        #: Benutzer -> "ok" | "abgewiesen" | "abgelehnt"
        antwort: dict[str, str] = {}
        versuche: dict[str, int] = {}

        def weiter(self, sekunden: float = 120) -> None:
            self.uhr += sekunden

    w = Welt()
    w.antwort = {}
    w.versuche = {}

    def verbinden(server, port, sicherheit, benutzer, pw, wo="", token=""):  # noqa: ARG001
        w.versuche[benutzer] = w.versuche.get(benutzer, 0) + 1
        was = w.antwort.get(benutzer, "ok")
        if was == "abgewiesen":
            raise imapdienst.Verbindungsfehler(
                imapdienst.Fehlerart.ANMELDUNG, "Benutzername oder Passwort wurde abgewiesen.", "AUTHENTICATIONFAILED"
            )
        if was == "abgelehnt":
            raise imapdienst.Verbindungsfehler(
                imapdienst.Fehlerart.NICHT_ERREICHBAR, "nimmt keine Verbindung an", "ConnectionRefusedError"
            )
        attrappe = FalscherServer()
        attrappe.liste_leer = True
        return attrappe

    monkeypatch.setattr(imapdienst, "verbinden", verbinden)
    monkeypatch.setattr(anmeldewache, "uhr", lambda: w.uhr)
    w.a = _postfach(db, person, "anna")
    w.b = _postfach(db, person, "bert")
    w.c = _postfach(db, person, "carl", server="imap.anderswo.example")
    return w


def _runde(db, konto: Konto) -> None:
    try:
        abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    except imapdienst.Verbindungsfehler:
        pass
    db.refresh(konto)


# --- Ein Postfach allein --------------------------------------------------- #


def test_eine_einzelne_absage_setzt_keine_marke(db, welt):
    welt.antwort["anna"] = "abgewiesen"
    _runde(db, welt.a)
    assert welt.a.stoerung == ""


def test_drei_absagen_in_folge_setzen_die_marke(db, welt):
    welt.antwort["carl"] = "abgewiesen"
    for runde in range(anmeldewache.SCHWELLE):
        assert welt.c.stoerung == "", f"Schon nach {runde} Absage(n) markiert."
        _runde(db, welt.c)
        welt.weiter()
    assert welt.c.stoerung == "anmeldung"


def test_absagen_in_derselben_minute_zaehlen_einmal(db, welt):
    """Takt, App und ein Klick in derselben Minute sind eine Runde, nicht drei."""
    welt.antwort["carl"] = "abgewiesen"
    for _ in range(5):
        _runde(db, welt.c)
        welt.weiter(5)
    assert welt.c.stoerung == ""


def test_eine_gelungene_anmeldung_faengt_die_zaehlung_von_vorn_an(db, welt):
    welt.antwort["carl"] = "abgewiesen"
    _runde(db, welt.c)
    welt.weiter()
    _runde(db, welt.c)
    welt.weiter()
    welt.antwort["carl"] = "ok"
    _runde(db, welt.c)
    welt.weiter()
    welt.antwort["carl"] = "abgewiesen"
    _runde(db, welt.c)
    welt.weiter()
    _runde(db, welt.c)
    assert welt.c.stoerung == "", "Die Absagen vor dem Erfolg wurden mitgezählt."


def test_eine_abgelaufene_zustimmung_zaehlt_sofort(db, welt, monkeypatch):
    """Dort hat der Anbieter ``invalid_grant`` gesagt; kein Neuversuch ändert das."""

    def ohne_zustimmung(*_a, **_k):
        raise imapdienst.Verbindungsfehler(
            imapdienst.Fehlerart.ANMELDUNG, "Die Zustimmung gilt nicht mehr.", "invalid_grant", endgueltig=True
        )

    monkeypatch.setattr(imapdienst, "verbinden", ohne_zustimmung)
    _runde(db, welt.c)
    assert welt.c.stoerung == "anmeldung"


# --- Mehrere Postfächer auf demselben Server ------------------------------- #


def test_die_stoerung_vom_01_12_2026_markiert_kein_postfach(db, welt):
    """Erst lehnt der Server Verbindungen ab, dann weist er bei allen die Anmeldung ab."""
    for _ in range(2):
        welt.antwort.update(anna="abgelehnt", bert="abgelehnt")
        _runde(db, welt.a)
        _runde(db, welt.b)
        welt.weiter()
    for _ in range(4):
        welt.antwort.update(anna="abgewiesen", bert="abgewiesen")
        _runde(db, welt.a)
        _runde(db, welt.b)
        welt.weiter()
    assert (welt.a.stoerung, welt.b.stoerung) == ("", "")


def test_ein_abgelehntes_nachbarpostfach_entschuldigt_die_absage(db, welt):
    welt.antwort.update(anna="abgelehnt", bert="abgewiesen")
    for _ in range(4):
        _runde(db, welt.a)
        _runde(db, welt.b)
        welt.weiter()
    assert welt.b.stoerung == ""


def test_ein_gesundes_nachbarpostfach_entschuldigt_nichts(db, welt):
    """Kommt Anna herein und Bert nicht, liegt es an Berts Passwort."""
    welt.antwort.update(anna="ok", bert="abgewiesen")
    for _ in range(anmeldewache.SCHWELLE):
        _runde(db, welt.a)
        _runde(db, welt.b)
        welt.weiter()
    assert welt.b.stoerung == "anmeldung"


def test_ein_wieder_gesundes_nachbarpostfach_entschuldigt_nichts_mehr(db, welt):
    """Anna scheiterte kurz und kam danach wieder herein: Ihr Fehlschlag zählt nicht mehr."""
    welt.antwort["anna"] = "abgelehnt"
    _runde(db, welt.a)
    welt.antwort["anna"] = "ok"
    _runde(db, welt.a)
    welt.antwort["bert"] = "abgewiesen"
    for _ in range(anmeldewache.SCHWELLE):
        _runde(db, welt.b)
        welt.weiter()
    assert welt.b.stoerung == "anmeldung"


def test_ein_anderer_server_entschuldigt_nichts(db, welt):
    welt.antwort.update(anna="abgelehnt", carl="abgewiesen")
    for _ in range(anmeldewache.SCHWELLE):
        _runde(db, welt.a)
        _runde(db, welt.c)
        welt.weiter()
    assert welt.c.stoerung == "anmeldung"


def test_ein_alter_fehlschlag_des_nachbarn_entschuldigt_nichts(db, welt):
    welt.antwort["anna"] = "abgelehnt"
    _runde(db, welt.a)
    welt.weiter(anmeldewache.STOERUNG_FENSTER + 60)
    welt.antwort["bert"] = "abgewiesen"
    for _ in range(anmeldewache.SCHWELLE):
        _runde(db, welt.b)
        welt.weiter()
    assert welt.b.stoerung == "anmeldung"


def test_die_ausrede_gilt_nicht_ewig(db, welt):
    """Zwei falsche Passwörter auf demselben Server sähen füreinander aus wie eine Störung."""
    welt.antwort.update(anna="abgewiesen", bert="abgewiesen")
    runden = int(anmeldewache.STOERUNG_HOECHSTENS // 120) + 2
    for _ in range(runden):
        _runde(db, welt.a)
        _runde(db, welt.b)
        welt.weiter()
    assert (welt.a.stoerung, welt.b.stoerung) == ("anmeldung", "anmeldung")


# --- Erholung --------------------------------------------------------------- #


def _markieren(db, konto: Konto) -> None:
    konto.stoerung = "anmeldung"
    db.commit()


def test_der_takt_versucht_ein_markiertes_postfach_nach_dem_start_sofort(db, welt):
    """So erholen sich Postfächer, die vor dem Update markiert wurden."""
    _markieren(db, welt.c)
    _takt_freigeben(takt)
    takt.einmal()
    db.refresh(welt.c)
    assert welt.versuche.get("carl") == 1
    assert welt.c.stoerung == "", "Die gelungene Anmeldung hat die Marke nicht weggeräumt."


def test_der_takt_versucht_ein_markiertes_postfach_nur_stuendlich(db, welt):
    _markieren(db, welt.c)
    welt.antwort["carl"] = "abgewiesen"
    _takt_freigeben(takt)
    takt.einmal()
    for _ in range(10):
        welt.weiter()
        takt.einmal()
    assert welt.versuche.get("carl") == 1, "Ein falsches Passwort wird im Minutentakt versucht."

    welt.weiter(anmeldewache.NEUVERSUCH_MARKIERT[0])
    welt.antwort["carl"] = "ok"
    takt.einmal()
    db.refresh(welt.c)
    assert welt.versuche["carl"] == 2
    assert welt.c.stoerung == ""


def test_die_abstaende_fuer_ein_markiertes_postfach_wachsen_bis_taeglich(db, welt):
    _markieren(db, welt.c)
    welt.antwort["carl"] = "abgewiesen"
    _takt_freigeben(takt)
    takt.einmal()  # nach dem Start sofort
    zeiten = []
    beginn = welt.uhr
    for _ in range(3 * 24 * 30):  # drei Tage im Zwei-Minuten-Takt
        welt.weiter()
        vorher = welt.versuche["carl"]
        takt.einmal()
        if welt.versuche["carl"] > vorher:
            zeiten.append(welt.uhr - beginn)
            beginn = welt.uhr
    stunden = [round(z / 3600) for z in zeiten]
    assert stunden[:6] == [1, 3, 6, 12, 24, 24], stunden


def test_ein_gestoerter_server_pausiert_fuer_alle_seine_postfaecher(db, welt):
    """Zwei Postfächer scheitern: Der Server bekommt 5, 15, 30, 60 Minuten Ruhe,
    und nach jeder Pause fragt genau eines."""
    welt.antwort.update(anna="abgelehnt", bert="abgelehnt")
    _takt_freigeben(takt)
    takt.einmal()
    assert (welt.versuche["anna"], welt.versuche["bert"]) == (1, 1)

    versuche = []
    beginn = welt.uhr
    for _ in range(int(3 * 3600 / 60)):  # drei Stunden im Minutentakt
        welt.weiter(60)
        vorher = welt.versuche["anna"] + welt.versuche["bert"]
        takt.einmal()
        neu = welt.versuche["anna"] + welt.versuche["bert"] - vorher
        if neu:
            assert neu == 1, "Nach der Pause fragten mehrere Postfächer zugleich."
            versuche.append(round((welt.uhr - beginn) / 60))
            beginn = welt.uhr
    assert versuche[:5] == [5, 15, 30, 60, 60], versuche
    # Ein Postfach auf einem anderen Server läuft weiter wie immer.
    assert welt.versuche["carl"] == 1 + int(3 * 3600 / 60)


def test_eine_gelungene_probe_beendet_die_pause(db, welt):
    welt.antwort.update(anna="abgelehnt", bert="abgelehnt")
    _takt_freigeben(takt)
    takt.einmal()
    welt.weiter(anmeldewache.SERVER_PAUSEN[0] + 1)
    welt.antwort.update(anna="ok", bert="ok")
    takt.einmal()  # eine Probe, sie gelingt
    welt.weiter()
    vorher = welt.versuche["anna"] + welt.versuche["bert"]
    takt.einmal()
    assert welt.versuche["anna"] + welt.versuche["bert"] == vorher + 2, "Die Pause blieb nach der Probe."


def test_ein_einzelnes_postfach_macht_keine_pause(db, welt):
    """Fällt nur ein Postfach aus, ist es kein Beleg gegen den Server."""
    welt.antwort["carl"] = "abgelehnt"
    _takt_freigeben(takt)
    for _ in range(4):
        takt.einmal()
        welt.weiter()
    assert welt.versuche["carl"] == 4


def test_unmarkierte_postfaecher_versucht_der_takt_jedes_mal(db, welt):
    welt.antwort["anna"] = "abgelehnt"
    _takt_freigeben(takt)
    for _ in range(3):
        takt.einmal()
        welt.weiter()
    assert welt.versuche.get("anna") == 3


def test_ein_netzausfall_raeumt_die_marke_nicht_weg(db, welt):
    _markieren(db, welt.c)
    welt.antwort["carl"] = "abgelehnt"
    _runde(db, welt.c)
    assert welt.c.stoerung == "anmeldung"


def test_neue_zugangsdaten_vergessen_die_laufende_reihe(db, welt):
    welt.antwort["carl"] = "abgewiesen"
    for _ in range(anmeldewache.SCHWELLE - 1):
        _runde(db, welt.c)
        welt.weiter()
    anmeldewache.vergessen(welt.c.id)
    _runde(db, welt.c)
    assert welt.c.stoerung == ""


# --- Postausgang -------------------------------------------------------------- #


def _smtp_absage(db, konto: Konto, art=imapdienst.Fehlerart.ANMELDUNG) -> None:
    anmeldewache.fehler_melden(
        db, konto, imapdienst.Verbindungsfehler(art, "abgewiesen"), anmeldewache.SMTP
    )
    db.refresh(konto)


def test_eine_absage_am_postausgang_setzt_keine_marke(db, welt):
    _smtp_absage(db, welt.c)
    assert welt.c.stoerung == ""


def test_drei_absagen_am_postausgang_setzen_die_marke(db, welt):
    for _ in range(anmeldewache.SCHWELLE):
        _smtp_absage(db, welt.c)
        welt.weiter()
    assert welt.c.stoerung == "anmeldung"


def test_ein_gelungener_versand_raeumt_die_marke_des_posteingangs_nicht_weg(db, welt):
    _markieren(db, welt.c)
    anmeldewache.melden(db, welt.c, "", anmeldewache.SMTP)
    db.refresh(welt.c)
    assert welt.c.stoerung == "anmeldung"


def test_der_postausgang_sieht_die_stoerung_des_servers(db, welt):
    welt.antwort["anna"] = "abgelehnt"
    for _ in range(anmeldewache.SCHWELLE + 1):
        _runde(db, welt.a)
        _smtp_absage(db, welt.b)
        welt.weiter()
    assert welt.b.stoerung == ""
