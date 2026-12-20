"""Jede Tür zum Postfach verbirgt im eigenen Netz, woran es scheitert (``postfachnetz.verbergen``).

Seit 20.12.2026. Der Verbindungstest und der manuelle Abgleich sagten es schon (``test_postfachnetz.py``); die anderen
Handlungen am Postfach gaben den genauen Grund weiter: Ordner anlegen, markieren, eine Mail öffnen, der Postausgang. Je
Tür hier zwei Ursachen (Port zu, ein Zertifikat, dem niemand traut), die ein gewöhnlicher Benutzer nicht unterscheiden
kann, während der Betreiber und jeder mit einem Ziel im Internet den genauen Satz liest. Verbindungen gehen keine
hinaus: IMAP ersetzt ``leitung`` (``imap.verbinden``), SMTP ein Ersatz für ``senden._smtp_senden``.
"""

from __future__ import annotations

import smtplib
import ssl
from datetime import datetime, timezone

import pytest

from app import main as hauptmodul
from app.models import Benutzer, Nachricht, Ordner
from app.routers import konten as kontenrouter
from app.routers import nachrichten as nachrichtenrouter
from app.services import imap as imapdienst
from app.services import konten, postfachnetz, senden
from app.services.konten import Zugangsdaten
from test_postfachnetz import _mit, benutzer, leitung, namen  # noqa: F401 - Fixtures
from test_verfassen import _entwurf

#: Zwei Ursachen, die im eigenen Netz gleich aussehen müssen.
URSACHEN = [
    ("verbindung_abgelehnt", imapdienst.Fehlerart.NICHT_ERREICHBAR),
    ("zertifikat_ungueltig", imapdienst.Fehlerart.VERSCHLUESSELUNG),
]


@pytest.fixture
def gewartet(monkeypatch):
    """Jede Wartestelle einer Route; gemerkt, nicht abgesessen."""
    zeiten: list[tuple[str, float]] = []

    async def im_haupt(sekunden):
        zeiten.append(("main", sekunden))

    monkeypatch.setattr(kontenrouter, "_warten", lambda s: zeiten.append(("konten", s)))
    monkeypatch.setattr(nachrichtenrouter, "_warten", lambda s: zeiten.append(("nachrichten", s)))
    monkeypatch.setattr(hauptmodul, "_verborgen_warten", im_haupt)
    monkeypatch.setattr(senden, "_warten", lambda s: zeiten.append(("senden", s)))
    return zeiten


def _postfach(db, benutzername: str, server: str) -> str:
    """Ein Postfach auf ``server`` mit Posteingang und einer Mail darin; angelegt ohne Verbindungstest."""
    person = db.query(Benutzer).filter_by(benutzername=benutzername).one()
    konto = konten.anlegen(db, person, Zugangsdaten(**{**_mit(server, 993), "anzeigename": "Probe"}))
    eingang = Ordner(konto_id=konto.id, pfad="INBOX", name="Posteingang", rolle="posteingang")
    db.add(eingang)
    db.commit()
    db.add(Nachricht(
        benutzer_id=person.id, konto_id=konto.id, ordner_id=eingang.id, uid=7, betreff="Probe",
        von_name="Wer", von_adresse="wer@example.org", anreisser="", datum=datetime.now(timezone.utc),
    ))
    db.commit()
    return konto.id


def _mail_id(db, konto_id: str) -> int:
    return db.query(Nachricht).filter_by(konto_id=konto_id).one().id


#: Die Türen über Routen: (Name, Weg, Anfrage). ``mail`` steht für die Kennung der Mail.
TUEREN = {
    "ordner_anlegen": lambda c, k, m: c.post(f"/api/konten/{k}/ordner", json={"name": "Neu"}, headers=EN),
    "markieren_sammel": lambda c, k, m: c.post("/api/nachrichten/flags", json={"ids": [m], "gelesen": True}, headers=EN),
    "markieren_einzeln": lambda c, k, m: c.post(f"/api/nachrichten/{m}/flags", json={"gelesen": True}, headers=EN),
}
EN = {"X-Nex-Sprache": "en"}


def _einheitssatz(server: str, port: int) -> str:
    return imapdienst.satz("im_eigenen_netz_nicht_erreichbar", "en", server=server, port=port)


@pytest.mark.parametrize("tuer", sorted(TUEREN))
@pytest.mark.parametrize(("kennung", "art"), URSACHEN)
def test_im_eigenen_netz_liest_ein_benutzer_an_jeder_tuer_denselben_satz(
    benutzer, leitung, namen, db, gewartet, tuer, kennung, art
):
    """Port zu oder fremdes Zertifikat: derselbe Satz, und die Antwort kommt erst nach der vollen Frist."""
    konto_id = _postfach(db, "zweiter", "drinnen.example")
    leitung.kennung, leitung.art = kennung, art

    antwort = TUEREN[tuer](benutzer, konto_id, _mail_id(db, konto_id))

    assert antwort.status_code == 502, antwort.text
    assert antwort.json()["detail"] == _einheitssatz("drinnen.example", 993)
    assert leitung.ziele and leitung.ziele[0][1] == "drinnen.example"
    assert len(gewartet) == 1 and 0 < gewartet[0][1] <= konten.PRUEF_ZEITGRENZE


@pytest.mark.parametrize("tuer", sorted(TUEREN))
@pytest.mark.parametrize(("kennung", "art"), URSACHEN)
def test_der_betreiber_liest_an_jeder_tuer_den_genauen_satz(klient, benutzer, leitung, namen, db, gewartet, tuer,
                                                            kennung, art):
    konto_id = _postfach(db, "betreiber", "drinnen.example")
    leitung.kennung, leitung.art = kennung, art

    antwort = TUEREN[tuer](klient, konto_id, _mail_id(db, konto_id))

    assert antwort.status_code == 502, antwort.text
    erwartet = imapdienst.satz(kennung, "en", server="drinnen.example", port=993, wo="")
    assert antwort.json()["detail"] == erwartet != _einheitssatz("drinnen.example", 993)
    assert gewartet == []


@pytest.mark.parametrize("tuer", sorted(TUEREN))
def test_im_internet_bleibt_der_genaue_satz(benutzer, leitung, namen, db, gewartet, tuer):
    konto_id = _postfach(db, "zweiter", "draussen.example")
    leitung.kennung, leitung.art = URSACHEN[1]

    antwort = TUEREN[tuer](benutzer, konto_id, _mail_id(db, konto_id))

    assert antwort.json()["detail"] == imapdienst.satz("zertifikat_ungueltig", "en", server="draussen.example")
    assert gewartet == []


@pytest.mark.parametrize("tuer", sorted(TUEREN))
def test_eine_abgewiesene_anmeldung_bleibt_an_jeder_tuer_erkennbar(benutzer, leitung, namen, db, gewartet, tuer):
    konto_id = _postfach(db, "zweiter", "drinnen.example")
    leitung.kennung, leitung.art = "anmeldung_abgewiesen", imapdienst.Fehlerart.ANMELDUNG

    antwort = TUEREN[tuer](benutzer, konto_id, _mail_id(db, konto_id))

    assert antwort.json()["detail"] == imapdienst.satz("anmeldung_abgewiesen", "en")
    assert gewartet == []


def test_der_takt_legt_denselben_fehler_ab_ohne_zu_warten(benutzer, leitung, namen, db, gewartet):
    """Der Hintergrund baut über dieselbe Stelle auf: Was er weitergibt, ist schon der Einheitsfehler, und niemand
    wartet auf ihn, also wartet er auch nicht."""
    from app.services import abgleich

    konto_id = _postfach(db, "zweiter", "drinnen.example")
    leitung.kennung, leitung.art = URSACHEN[1]

    with pytest.raises(imapdienst.Verbindungsfehler) as gefangen:
        abgleich.konto_abgleichen(db, db.get(konten.Konto, konto_id))

    assert (gefangen.value.art, gefangen.value.kennung) == (imapdienst.Fehlerart.NICHT_ERREICHBAR,
                                                           postfachnetz.EINHEITSSATZ)
    assert "zertifikat_ungueltig" not in gefangen.value.text and gewartet == []


# --- Der Postausgang ------------------------------------------------------------------------------------------------ #


@pytest.fixture
def smtp(monkeypatch):
    """Statt eines Mailservers: ``ausnahme`` fliegt beim Senden."""

    class Leitung:
        ausnahme: Exception = ConnectionRefusedError(111, "Connection refused")

        def senden(self, *_a, **_k):
            raise self.ausnahme

    leitung_ = Leitung()
    monkeypatch.setattr(senden, "_smtp_senden", leitung_.senden)
    return leitung_


SMTP_URSACHEN = {
    "port_zu": lambda: ConnectionRefusedError(111, "Connection refused"),
    "zertifikat": lambda: ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate"),
}


def _senden(db, benutzername: str, server: str, mit_frist: bool = True):
    person = db.query(Benutzer).filter_by(benutzername=benutzername).one()
    adresse = f"probe-{server.split('.')[0]}@example.com"
    zugang = {**_mit(server, 587), "anzeigename": "Probe", "adresse": adresse}
    konto = konten.anlegen(db, person, Zugangsdaten(**zugang))
    zeile = senden.einreihen(db, konto, _entwurf(von_adresse=konto.adresse))
    with pytest.raises(senden.SendeFehler) as gefangen:
        senden.versenden(db, zeile, nachfrist=mit_frist)
    db.refresh(zeile)
    text, art, _ = senden.fehler_lesen(zeile.letzter_fehler)
    return str(gefangen.value), text, art, zeile.letzter_fehler


@pytest.mark.parametrize("ursache", sorted(SMTP_URSACHEN))
def test_der_postausgang_verraet_im_eigenen_netz_nichts(benutzer, namen, db, smtp, gewartet, ursache):
    smtp.ausnahme = SMTP_URSACHEN[ursache]()

    meldung, text, art, roh = _senden(db, "zweiter", "drinnen.example")

    assert art == postfachnetz.EINHEITSSATZ
    assert meldung == text
    assert "refused" not in roh and "certificate" not in roh and "zertifikat" not in roh
    assert len(gewartet) == 1 and gewartet[0][0] == "senden"


@pytest.mark.parametrize("ursache", sorted(SMTP_URSACHEN))
def test_der_betreiber_liest_im_postausgang_den_grund(klient, benutzer, namen, db, smtp, gewartet, ursache):
    smtp.ausnahme = SMTP_URSACHEN[ursache]()

    _, _, art, roh = _senden(db, "betreiber", "drinnen.example")

    assert art != postfachnetz.EINHEITSSATZ
    assert ("zertifikat_ungueltig" == art) if ursache == "zertifikat" else ("refused" in roh)
    assert gewartet == []


def test_der_postausgang_im_internet_und_die_abgewiesene_anmeldung_bleiben_genau(benutzer, namen, db, smtp, gewartet):
    smtp.ausnahme = SMTP_URSACHEN["zertifikat"]()
    assert _senden(db, "zweiter", "draussen.example")[2] == "zertifikat_ungueltig"

    smtp.ausnahme = smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")
    assert _senden(db, "zweiter", "drinnen.example")[2] == "anmeldung_abgewiesen"
    assert gewartet == []


def test_der_versandplan_wartet_nicht(benutzer, namen, db, smtp, gewartet):
    """Im Hintergrund wartet niemand auf die Antwort: gleicher Satz, keine Frist."""
    _, _, art, _ = _senden(db, "zweiter", "drinnen.example", mit_frist=False)

    assert art == postfachnetz.EINHEITSSATZ and gewartet == []
