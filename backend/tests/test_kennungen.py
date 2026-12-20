"""Eine Kennung wird nie zweimal vergeben.

⚠️ **Ohne ``AUTOINCREMENT`` gibt SQLite die höchste Kennung nach dem Löschen
wieder aus** (20.12.2026). Im Alltag: Auf dem Telefon wird die jüngste Mail
gelöscht, der Abgleich nimmt ihre Zeile weg, die nächste neue Mail bekommt
dieselbe Kennung. Ein Reiter mit veralteter Liste, die iPhone-App mit ihrem
gespeicherten Stand, ein Dashboard über ``/api/v1`` oder ein Programm über MCP
öffnet, markiert oder hakt dann über die alte Kennung etwas ganz anderes ab.

Geprüft wird hier der Weg über die Routen, je Fläche einmal, und dazu ein
Wächter über die Tabellen, die SQLite wirklich anlegt.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app as anwendung
from app.models import Benutzer, Nachricht
from app.services import abgleich
from test_app_flaeche import PFAD, abholen, koppeln
from test_handeln import welt  # noqa: F401 - Fixture
from test_abgleich import konto  # noqa: F401 - Fixture

sys.path.insert(0, str(Path(__file__).parent / "nexmcp"))

from mcp_contract import call, mcp_key, switch_mcp  # noqa: E402
from nexmcp_adapter import Adapter  # noqa: E402


def _neue_mail_nach_der_geloeschten(db, welt):  # noqa: F811
    """Die jüngste Mail verschwindet beim Server, eine neue kommt: (alte Kennung, neue Zeile)."""
    server, konto, posteingang = welt  # noqa: F811
    juengste = db.query(Nachricht).order_by(Nachricht.id.desc()).first()
    alte_kennung, alte_uid = juengste.id, juengste.uid
    del server.ordner["INBOX"]["nachrichten"][alte_uid]
    abgleich.ordner_abgleichen(server, db, konto, posteingang)
    assert db.get(Nachricht, alte_kennung) is None, "Der Abgleich hat die Zeile nicht entfernt."

    server.einwerfen("INBOX", alte_uid + 1, "Neu und fremd")
    server.ordner["INBOX"]["nachrichten"][alte_uid + 1]["message_id"] = "<neu@x.test>"
    abgleich.ordner_abgleichen(server, db, konto, posteingang)
    db.expire_all()
    neu = db.query(Nachricht).filter(Nachricht.betreff == "Neu und fremd").one()
    return alte_kennung, neu


def test_eine_neue_mail_bekommt_nie_die_kennung_einer_geloeschten(db, welt):  # noqa: F811
    alte_kennung, neu = _neue_mail_nach_der_geloeschten(db, welt)
    assert neu.id > alte_kennung


def test_die_oberflaeche_oeffnet_und_markiert_ueber_die_alte_kennung_nichts(klient, db, welt):  # noqa: F811
    server = welt[0]
    alte_kennung, neu = _neue_mail_nach_der_geloeschten(db, welt)
    server.protokoll.clear()

    assert klient.get(f"/api/nachrichten/{alte_kennung}").status_code == 404
    antwort = klient.post(f"/api/nachrichten/{alte_kennung}/flags", json={"gelesen": True})

    assert antwort.status_code == 404
    assert not [z for z in server.protokoll if z.startswith("STORE")]
    db.expire_all()
    assert db.get(Nachricht, neu.id).gelesen is False


def test_die_iphone_app_oeffnet_und_markiert_ueber_die_alte_kennung_nichts(klient, db, welt):  # noqa: F811
    server = welt[0]
    with TestClient(anwendung, base_url="http://testserver") as geraet:
        schluessel = abholen(geraet, koppeln(klient)).json()["key"]
        alte_kennung, neu = _neue_mail_nach_der_geloeschten(db, welt)
        server.protokoll.clear()
        kopf = {"Authorization": f"Bearer {schluessel}"}

        assert geraet.get(f"{PFAD}/messages/{alte_kennung}", headers=kopf).status_code == 404
        antwort = geraet.post(f"{PFAD}/messages/{alte_kennung}/flags", headers=kopf, json={"gelesen": True})

    assert antwort.status_code == 404
    assert not [z for z in server.protokoll if z.startswith("STORE")]
    db.expire_all()
    assert db.get(Nachricht, neu.id).gelesen is False


def test_ein_dashboard_hakt_ueber_die_alte_kennung_keine_fremde_aufgabe_ab(klient, db, welt):  # noqa: F811
    """``/api/v1`` kennt Aufgaben: gelöscht und neu angelegt, darf die alte Kennung nichts treffen."""
    _, konto, _ = welt  # noqa: F811
    person = db.query(Benutzer).one()
    person.aufgaben_eigene = True
    db.commit()
    mails = db.query(Nachricht).order_by(Nachricht.id).all()
    erste = klient.post("/api/aufgaben", json={"nachricht_id": mails[0].id})
    assert erste.status_code == 201, erste.text
    alte_kennung = erste.json()["id"]
    assert klient.delete(f"/api/aufgaben/{alte_kennung}").status_code == 204
    zweite = klient.post("/api/aufgaben", json={"nachricht_id": mails[1].id})
    assert zweite.status_code == 201, zweite.text

    assert klient.put("/api/apischluessel/erlaubt", json={"erlaubt": True}).status_code == 200
    gemacht = klient.post(
        "/api/apischluessel",
        json={"name": "Wand", "stufe": "anzahl", "konten": [konto.id], "aufgaben": True},
    )
    assert gemacht.status_code == 201, gemacht.text
    kopf = {"Authorization": f"Bearer {gemacht.json()['schluessel']}"}

    with TestClient(anwendung, base_url="http://testserver") as dashboard:
        antwort = dashboard.post(f"/api/v1/tasks/{alte_kennung}/complete", headers=kopf)

    assert zweite.json()["id"] != alte_kennung
    assert antwort.status_code == 404, antwort.text
    offen = klient.get("/api/aufgaben").json()
    assert [a["erledigt"] for a in offen] == [None]


@pytest.fixture
def mcp():
    adapter = Adapter()
    from app.vendor.nexmcp import brake

    brake.BRAKE.forget()
    adapter.start()
    switch_mcp(adapter, True)
    try:
        yield adapter
    finally:
        adapter.stop()
        brake.BRAKE.forget()


def test_ein_programm_ueber_mcp_markiert_ueber_die_alte_kennung_nichts(mcp, db):
    """Wie der Abgleich: Zeile weg per ``DELETE``, dann eine neue Zeile."""
    from app.models import Ordner

    eigen = mcp.ids["owner"]
    ordner = db.query(Ordner).filter(Ordner.konto_id == mcp.postfach["owner"]).one()

    def mail(uid: int, betreff: str) -> Nachricht:
        zeile = Nachricht(
            benutzer_id=eigen,
            konto_id=ordner.konto_id,
            ordner_id=ordner.id,
            uid=uid,
            betreff=betreff,
            von_adresse="absender@example.com",
            datum=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc),
        )
        db.add(zeile)
        db.commit()
        return zeile

    alt = mail(7, "Gelöscht auf dem Telefon")
    alte_kennung = alt.id
    db.expunge(alt)
    db.execute(Nachricht.__table__.delete().where(Nachricht.id == alte_kennung))
    db.commit()
    neu = mail(8, "Neu und fremd")

    geheim = mcp_key(mcp, right="write")["secret"]
    antwort = call(mcp, geheim, "mark_read", {"message_ids": [alte_kennung]})

    db.expire_all()
    assert neu.id > alte_kennung
    assert db.get(Nachricht, neu.id).gelesen is False, antwort
