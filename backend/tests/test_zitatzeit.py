"""Die Uhrzeit im Zitat- und Weiterleitungskopf steht in der Zone des Benutzers.

⚠️ **Bis 20.12.2026 stand dort UTC** (``mime._datum`` liefert UTC): Auf eine
Mail, die um 13:54 kam, antwortete nexmail mit „Am 20.12.2026 um 12:54
schrieb". Die Zone ist die, in der auch die Oberfläche die Zeit zeigt
(Einstellung ``zeitzone``); die Tests laufen auch unter ``TZ=UTC``.
"""

from __future__ import annotations

from email.message import EmailMessage

import pytest
from sqlalchemy import select

from app.db import einstellung_schreiben
from app.models import Nachricht
from app.routers.einstellungen import SCHLUESSEL_ZEITZONE
from app.services import abgleich
from test_abgleich import konto  # noqa: F401 - Fixture
from test_verfassen import postausgang  # noqa: F401 - Fixture


def _mail(datum: str, an: str) -> bytes:
    m = EmailMessage()
    m["From"] = "Anja Kessler <anja@example.org>"
    m["To"] = an
    m["Subject"] = "Termin"
    m["Message-ID"] = "<zeit-1@x.test>"
    m["Date"] = datum
    m.set_content("Passt das?")
    return m.as_bytes()


def _vorlage(klient, db, postausgang, datum: str, zone: str, art: str, sprache="de") -> str:  # noqa: F811
    konto, _, server = postausgang
    einstellung_schreiben(db, SCHLUESSEL_ZEITZONE, zone)
    db.commit()
    server.einwerfen("INBOX", 1, "Termin", roh=_mail(datum, konto.adresse))
    posteingang = next(o for o in konto.ordner if o.pfad == "INBOX")
    abgleich.ordner_abgleichen(server, db, konto, posteingang)
    nachricht = db.execute(select(Nachricht).where(Nachricht.ordner_id == posteingang.id)).scalars().one()
    antwort = klient.get(
        f"/api/verfassen/vorlage/{nachricht.id}?art={art}", headers={"X-Nex-Sprache": sprache}
    )
    assert antwort.status_code == 200, antwort.text
    return antwort.json()["html"]


@pytest.mark.parametrize(
    ("datum", "zone", "zitat", "weiter"),
    [
        # Winterzeit: UTC+1
        ("Sun, 20 Dec 2026 12:54:00 +0000", "Europe/Berlin", "Am 20.12.2026 um 13:54 schrieb", "20.12.2026 13:54"),
        # Sommerzeit: UTC+2, gleich, in welcher Zone der Absender schrieb
        ("Mon, 31 Aug 2026 03:14:00 -0400", "Europe/Berlin", "Am 31.08.2026 um 09:14 schrieb", "31.08.2026 09:14"),
        # Eine andere Zone, über den Tageswechsel
        ("Sun, 20 Dec 2026 02:30:00 +0100", "America/New_York", "Am 19.12.2026 um 20:30 schrieb", "19.12.2026 20:30"),
    ],
)
def test_zitat_und_weiterleitung_in_der_eingestellten_zone(
    klient, db, postausgang, datum, zone, zitat, weiter  # noqa: F811
):
    for art in ("antwort", "allen"):
        assert zitat in _vorlage(klient, db, postausgang, datum, zone, art)
    html = _vorlage(klient, db, postausgang, datum, zone, "weiter")
    assert f"<b>Datum:</b> {weiter}" in html


def test_englisch_in_der_eingestellten_zone(klient, db, postausgang):  # noqa: F811
    html = _vorlage(klient, db, postausgang, "Sun, 20 Dec 2026 12:54:00 +0000", "Europe/Berlin", "antwort", "en")
    assert "On 2026-12-20 13:54, Anja Kessler wrote:" in html


def test_ohne_einstellung_die_zone_des_rechners(klient, db, postausgang, monkeypatch):  # noqa: F811
    """Ohne Einstellung zeigt die Oberfläche die Zone des Browsers; der Server
    kennt sie nicht und nimmt die des Rechners (``TZ``), nicht stur UTC."""
    import time

    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        html = _vorlage(klient, db, postausgang, "Sun, 20 Dec 2026 12:54:00 +0000", "", "antwort")
    finally:
        monkeypatch.undo()
        time.tzset()
    assert "Am 20.12.2026 um 21:54 schrieb" in html


# --- „Allen antworten" ohne die eigenen Zweitadressen ---------------------- #
#
# ⚠️ Hier, weil der Weg derselbe ist: Mail beim Doppelgänger, ``/vorlage``.
# Bis 20.12.2026 fielen nur die Hauptadressen heraus (``eigene``); wer eine
# Mail an seinen Alias allen beantwortete, schrieb sich selbst.


def _rundmail(eigene: str) -> bytes:
    m = EmailMessage()
    m["From"] = "Anja Kessler <anja@example.org>"
    m["To"] = "Verein <Verein@Example.com>, tobias@example.org"
    m["Cc"] = f"{eigene}, sabine@example.org, verein@example.com"
    m["Subject"] = "Sitzung"
    m["Message-ID"] = "<rund-1@x.test>"
    m["Date"] = "Sun, 20 Dec 2026 12:54:00 +0000"
    m.set_content("Wer kommt?")
    return m.as_bytes()


def test_allen_antworten_laesst_die_eigenen_zweitadressen_weg(klient, db, postausgang):  # noqa: F811
    from app.services import aliase as aliasdienst
    from app.services.aliase import Alias

    konto, _, server = postausgang
    aliasdienst.schreiben(konto, [Alias("verein@example.com", "Vorstand")])
    db.commit()
    server.einwerfen("INBOX", 1, "Sitzung", roh=_rundmail(konto.adresse))
    posteingang = next(o for o in konto.ordner if o.pfad == "INBOX")
    abgleich.ordner_abgleichen(server, db, konto, posteingang)
    nachricht = db.execute(select(Nachricht).where(Nachricht.ordner_id == posteingang.id)).scalars().one()

    vorlage = klient.get(f"/api/verfassen/vorlage/{nachricht.id}?art=allen").json()

    assert vorlage["an"] == ["anja@example.org", "tobias@example.org"]
    assert vorlage["kopie"] == ["sabine@example.org"]
    # Die Hauptadresse stand auch unter den Empfängern; dann bleibt es bei ihr.
    assert vorlage["von_adresse"] == ""
