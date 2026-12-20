"""Postfach entfernen: Die Zahlen stehen vor der Rückfrage (20.12.2026).

Bis dahin fragte „Postfach entfernen“ ohne eine einzige Zahl: wie viele Mails und Ordner aus nexmail verschwinden,
was im Postausgang liegt und nicht mehr hinausgeht, welche Regeln und Signaturen ins Leere zeigen.
"""

from __future__ import annotations

from app.models import Ausgang, Benutzer, Ordner, Regel, Signatur
from app.services import abgleich
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture


def _bestand(db, konto, monkeypatch):  # noqa: F811
    db.add(Ordner(konto_id=konto.id, pfad="Drafts", name="Drafts", rolle="entwuerfe"))
    db.commit()
    db.refresh(konto)
    server = FalscherServer()
    server.anlegen("INBOX")
    server.anlegen("Drafts")
    for uid in (1, 2, 3):
        server.einwerfen("INBOX", uid, f"Post {uid}")
    server.einwerfen("Drafts", 1, "Entwurf")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    for o in konto.ordner:
        abgleich.ordner_abgleichen(server, db, konto, o)
    person = db.query(Benutzer).one()
    db.add_all([
        Regel(benutzer_id=person.id, konto_id=konto.id, name="Eine"),
        Regel(benutzer_id=person.id, konto_id="", name="Für alle"),
        Signatur(benutzer_id=person.id, konto_id=konto.id, name="Hier"),
        Ausgang(benutzer_id=person.id, konto_id=konto.id, stand="wartet"),
        Ausgang(benutzer_id=person.id, konto_id=konto.id, stand="gesendet"),
    ])
    db.commit()


def test_der_umfang_nennt_was_mitgeht_und_was_ins_leere_zeigt(klient, db, konto, monkeypatch):  # noqa: F811
    _bestand(db, konto, monkeypatch)

    antwort = klient.get(f"/api/konten/{konto.id}/umfang")

    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {
        "nachrichten": 4, "ordner": 2, "entwuerfe": 1, "ausgang": 1, "regeln": 1, "signaturen": 1,
    }


def test_fremder_umfang_ist_404(klient, zweiter_klient, db, konto, monkeypatch):  # noqa: F811
    from conftest import anmelden, zweiten_benutzer_anlegen

    _bestand(db, konto, monkeypatch)
    _, geheimnis2 = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)

    assert zweiter_klient.get(f"/api/konten/{konto.id}/umfang").status_code == 404
