"""Kaputte Mails lassen sich öffnen (20.12.2026).

Anlass: Eine Mail mit einem Umlaut in der ``Date:``-Zeile ließ sich nicht
öffnen. ``email`` gibt unter compat32 für eine Kopfzeile mit 8-Bit-Bytes ein
``Header``-Objekt statt einer Zeichenkette zurück, und ``_datum`` warf darauf
einen ``AttributeError``: 500 im Lesebereich und in der iPhone-App, jedes Mal.
Dasselbe galt für ``Message-ID``, ``References``, ``Content-Disposition`` und
``Content-ID`` (ein roher UTF-8-Dateiname reichte).

Dazu ein multipart, das sich nicht zerlegen lässt (ohne ``boundary``, mit
einer Grenze, die nie kommt, Klartext unter ``multipart/alternative``): Sein
Text stand bis dahin als „Anhang-1.mixed" in der Leiste.

⚠️ **Die Regel: Eine kaputte Mail zeigt, was lesbar ist, nie einen Fehler.**
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models import Nachricht
from app.services import abgleich, abwesenheit, mime
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture
from test_app_flaeche import PFAD, abholen, koppeln


def _mail(*kopf: bytes, rumpf: bytes = b"Hallo Anna,\r\nder Text steht da.\r\n") -> bytes:
    grund = {
        b"From": b"From: Ole <ole@example.com>",
        b"To": b"To: anna@example.org",
        b"Subject": b"Subject: Pruefmail",
        b"Date": b"Date: Tue, 01 Dec 2026 10:00:00 +0100",
        b"Message-ID": b"Message-ID: <a1@example.com>",
        b"Content-Type": b"Content-Type: text/plain; charset=utf-8",
    }
    for zeile in kopf:
        grund[zeile.split(b":", 1)[0]] = zeile
    return b"\r\n".join(grund.values()) + b"\r\n\r\n" + rumpf


# --- Kopfzeilen mit 8-Bit-Bytes ------------------------------------------ #


def test_ein_umlaut_im_datum_gibt_ein_ersatzdatum():
    vorher = datetime.now(timezone.utc) - timedelta(seconds=5)
    z = mime.zerlegen(_mail("Date: irgendwann nächste Woche".encode()))
    assert z.datum >= vorher
    assert "der Text steht da" in z.text


def test_ein_gueltiges_datum_mit_umlaut_dahinter_bricht_nichts():
    z = mime.zerlegen(_mail("Date: Tue, 01 Dec 2026 10:00:00 +0100 ä".encode()))
    assert "der Text steht da" in z.text


@pytest.mark.parametrize(
    "zeile, feld, erwartet",
    [
        ("Message-ID: <ä@example.com>", "message_id", "<ä@example.com>"),
        ("In-Reply-To: <ö@example.com>", "in_reply_to", "<ö@example.com>"),
        ("References: <a@example.com> <ü@example.com>", "references", ["<a@example.com>", "<ü@example.com>"]),
        ("Subject: Größe und Maß", "betreff", "Größe und Maß"),
    ],
)
def test_rohes_utf8_in_kopfzeilen_wird_gelesen(zeile, feld, erwartet):
    z = mime.zerlegen(_mail(zeile.encode()))
    assert getattr(z, feld) == erwartet


def test_rohes_utf8_im_absender_und_empfaenger():
    z = mime.zerlegen(
        _mail("From: Jürgen Ölmann <j@example.com>".encode(), "To: Bärbel <b@example.com>".encode())
    )
    assert z.von.name == "Jürgen Ölmann"
    assert z.an[0].name == "Bärbel"


def test_latin1_im_kopf_wird_kein_absturz():
    z = mime.zerlegen(_mail(b"Subject: Gr\xfc\xdfe"))
    assert z.betreff == "Grüße"


def _mit_anlage(teilkopf: bytes) -> bytes:
    return (
        b"From: a@example.com\r\nSubject: x\r\n"
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain\r\n\r\nText\r\n"
        b"--b\r\n" + teilkopf + b"\r\nContent-Transfer-Encoding: base64\r\n\r\nQUJD\r\n--b--\r\n"
    )


def test_ein_roher_utf8_dateiname_wird_gelesen():
    z = mime.zerlegen(
        _mit_anlage(
            'Content-Type: application/pdf; name="Übersicht.pdf"\r\n'
            'Content-Disposition: attachment; filename="Übersicht.pdf"'.encode()
        )
    )
    assert [(a.dateiname, a.mime) for a in z.anhaenge] == [("Übersicht.pdf", "application/pdf")]
    assert z.text == "Text"


def test_eine_content_id_mit_umlaut_wird_gelesen():
    z = mime.zerlegen(_mit_anlage("Content-Type: image/png\r\nContent-ID: <bild-ä@x>".encode()))
    assert z.anhaenge[0].cid == "bild-ä@x"


def test_die_abwesenheit_liest_einen_kopf_mit_8bit():
    """Derselbe Fehler im Abgleich: ``.strip()`` auf dem ``Return-Path``."""

    class Konto:
        adresse = "anna@example.org"
        smtp_benutzer = imap_benutzer = ""

    class Zeile:
        von_adresse = "ole@example.com"

    kopf = "Return-Path: <ö@example.com>\r\nTo: anna@example.org\r\n".encode()
    assert abwesenheit.antwort_faellig(Konto(), Zeile(), kopf, set()) is None


# --- multipart, das sich nicht zerlegen lässt ---------------------------- #


def test_multipart_ohne_boundary_zeigt_den_text():
    rumpf = (
        b"--=_pr_23a7\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Bei mir klappt es Donnerstag.\r\n--=_pr_23a7--\r\n"
    )
    z = mime.zerlegen(_mail(b"Content-Type: multipart/mixed", rumpf=rumpf))
    assert z.text.strip() == "Bei mir klappt es Donnerstag."
    assert z.anhaenge == []


def test_eine_grenze_die_nie_kommt_zeigt_die_praeambel():
    z = mime.zerlegen(
        _mail(
            b'Content-Type: multipart/mixed; boundary="nie-da"',
            rumpf=b"Dies ist eine Praeambel ohne einen einzigen Teil.\r\n",
        )
    )
    assert "Praeambel ohne einen einzigen Teil" in z.text
    assert z.anhaenge == []


def test_klartext_unter_multipart_alternative_ist_text():
    z = mime.zerlegen(_mail(b'Content-Type: multipart/alternative; boundary="xyz"'))
    assert "der Text steht da" in z.text
    assert z.anhaenge == []


def test_was_sich_gar_nicht_zerlegen_laesst_zeigt_den_rohen_text(monkeypatch, caplog):
    def platzen(_roh):
        raise RuntimeError("unbekannter Fehler im Zerleger")

    monkeypatch.setattr(mime, "_zerlegen", platzen)
    z = mime.zerlegen(_mail())
    assert "der Text steht da" in z.text
    assert "could not be parsed" in caplog.text


# --- Der Weg: Öffnen im Lesebereich und in der App ----------------------- #


def _eingeworfen(db, konto, monkeypatch, roh: bytes) -> int:
    server = FalscherServer()
    server.anlegen("INBOX")
    server.einwerfen("INBOX", 1, "Pruefmail", roh=roh)
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *_a, **_k: server)
    abgleich.konto_abgleichen(db, konto)
    zeile = db.query(Nachricht).one()
    assert zeile.koerper_geholt is None
    return zeile.id


def test_der_lesebereich_oeffnet_eine_mail_mit_umlaut_im_datum(klient, db, konto, monkeypatch):
    kennung = _eingeworfen(db, konto, monkeypatch, _mail("Date: irgendwann nächste Woche".encode()))

    antwort = klient.get(f"/api/nachrichten/{kennung}")

    assert antwort.status_code == 200, antwort.text
    assert "der Text steht da" in antwort.json()["text"]


def test_die_app_oeffnet_eine_mail_mit_umlaut_im_datum(klient, db, konto, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    kennung = _eingeworfen(db, konto, monkeypatch, _mail("Date: irgendwann nächste Woche".encode()))
    with TestClient(app, base_url="http://testserver") as c:
        schluessel = abholen(c, koppeln(klient)).json()["key"]
        antwort = c.get(f"{PFAD}/messages/{kennung}", headers={"Authorization": f"Bearer {schluessel}"})

    assert antwort.status_code == 200, antwort.text
    assert "der Text steht da" in antwort.json()["text"]


# --- Was vor der Behebung schon geholt war (20.12.2026) ------------------- #


def test_ein_alt_abgelegter_rumpf_wird_beim_naechsten_oeffnen_neu_zerlegt(klient, db, konto, monkeypatch):
    """⚠️ Der gespeicherte Stand von vorher („Anhang-1.mixed“, leerer Text) blieb
    sonst stehen, bis die Mail neu geholt wurde, also nie. Eine Mail mit einem
    gewöhnlichen Anhang bleibt, wie sie ist."""
    from app.models import Anhang, utcnow

    rumpf = (
        b"--=_pr_23a7\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Bei mir klappt es Donnerstag.\r\n--=_pr_23a7--\r\n"
    )
    kennung = _eingeworfen(db, konto, monkeypatch, _mail(b"Content-Type: multipart/mixed", rumpf=rumpf))
    alt = db.get(Nachricht, kennung)
    alt.koerper_geholt, alt.koerper_text = utcnow(), ""
    alt.anhaenge.append(Anhang(teil_id="1", dateiname="Anhang-1.mixed", mime="multipart/mixed", groesse=80))
    andere = Nachricht(
        benutzer_id=alt.benutzer_id, konto_id=alt.konto_id, ordner_id=alt.ordner_id, uid=99,
        betreff="Rechnung", koerper_geholt=utcnow(), koerper_text="bleibt",
    )
    andere.anhaenge.append(Anhang(teil_id="2", dateiname="rechnung.pdf", mime="application/pdf", groesse=5))
    db.add(andere)
    db.commit()

    assert abgleich.unzerlegte_neu_holen(db) == 1
    antwort = klient.get(f"/api/nachrichten/{kennung}")

    assert antwort.status_code == 200, antwort.text
    assert "Bei mir klappt es Donnerstag." in antwort.json()["text"]
    assert antwort.json()["anhaenge"] == []
    db.expire_all()
    andere = db.get(Nachricht, andere.id)
    assert andere.koerper_text == "bleibt" and andere.koerper_geholt is not None
    assert [a.dateiname for a in andere.anhaenge] == ["rechnung.pdf"]
    assert abgleich.unzerlegte_neu_holen(db) == 0


def test_der_start_verwirft_alt_abgelegte_rumpfe_einmal(db, konto):
    from fastapi.testclient import TestClient

    from app.db import einstellung_lesen
    from app.main import app
    from app.models import Anhang, Einstellung, Ordner, utcnow

    ordner = db.query(Ordner).filter(Ordner.konto_id == konto.id).first()
    alt = Nachricht(
        benutzer_id=konto.benutzer_id, konto_id=konto.id, ordner_id=ordner.id, uid=7,
        betreff="Pruefmail", koerper_geholt=utcnow(), koerper_text="",
    )
    alt.anhaenge.append(Anhang(teil_id="1", dateiname="Anhang-1.alternative", mime="multipart/alternative"))
    db.add(alt)
    marke = db.get(Einstellung, "unzerlegte_neu_geholt")
    if marke is not None:
        db.delete(marke)
    db.commit()

    with TestClient(app):
        pass

    db.expire_all()
    assert db.get(Nachricht, alt.id).koerper_geholt is None
    assert db.query(Anhang).count() == 0
    assert einstellung_lesen(db, "unzerlegte_neu_geholt") == "1"
