"""nexmails KI-Werkzeuge (Modul mcp 1.1.0): der Pflichttest je Werkzeug und was nur nexmail hat.

Die Vertragstests des Moduls (``tests/nexmcp``) pruefen Protokoll, Waende, Rechte, Rueckfragen und OAuth ueber die
echten Wege. Hier steht, was nexmails Werkzeuge versprechen (Bauplan „Entwurf MCP-Modul“, nexmail):

* jedes Werkzeug sieht nur, was das Konto sieht, und nur die Postfaecher am Schluessel; alles andere ist „Not found.“;
* Mailtext nur mit dem Extra „Mailtext lesen“ (ab Werk aus), und die Suche sucht nie im Text;
* Entwuerfe landen im Ordner „Entwürfe“, gesendet wird nie;
* lesen mit ``read``, entwerfen erst ab ``draft``, aendern erst mit ``write``;
* kein Inhalt im Log; verbundene Programme enden beim Sperren (E42), MCP-Schluessel ruhen und gehen danach wieder.

Wege, die den Mailserver brauchen (Entwurf ablegen, Schlagwort setzen, verschieben), laufen hier ueber die Dienste der
Oberflaeche mit einem Ersatz an ihrer Stelle: geprueft wird, was das Werkzeug ihnen gibt.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent / "nexmcp"))

from mcp_contract import call, connect, mcp_key, names, rpc, switch_mcp  # noqa: E402
from nexmcp_adapter import Adapter  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Aufgabe, McpSchluessel, Nachricht, Ordner, Schlagwort  # noqa: E402


@pytest.fixture
def app():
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


def _schluessel(app: Any, stufe: str = "write", **mehr: Any) -> str:
    return mcp_key(app, right=stufe, **mehr)["secret"]


def _text(antwort: dict) -> str:
    return antwort["content"][0]["text"]


def _ordner_von(app: Any, rolle: str) -> int:
    with SessionLocal() as db:
        return db.query(Ordner).filter(Ordner.konto_id == app.postfach[rolle]).first().id


# --- sehen, was das Konto sieht ----------------------------------------------------------------------------------------


def test_lesen_sieht_nur_die_postfaecher_am_schluessel(app):
    geheim = _schluessel(app, "read")
    zusammen = call(app, geheim, "mailbox_summary", {})["structuredContent"]
    assert [p["id"] for p in zusammen["mailboxes"]] == [app.postfach["owner"]]
    assert zusammen["unread"] == 1
    gefunden = call(app, geheim, "search_messages", {})["structuredContent"]["messages"]
    assert [m["id"] for m in gefunden] == [app.mail["owner"]]
    for name, argumente in (
        ("search_messages", {"mailbox_id": app.postfach["other"]}),
        ("search_messages", {"folder_id": _ordner_von(app, "other")}),
        ("complete_task", {"task_id": 999_999}),
        ("move_message", {"message_id": app.mail["other"], "folder_id": _ordner_von(app, "owner")}),
        ("move_message", {"message_id": app.mail["owner"], "folder_id": _ordner_von(app, "other")}),
        ("set_tags", {"message_id": app.mail["other"], "add": [1]}),
    ):
        stufe_hoch = _schluessel(app, "write")
        antwort = call(app, stufe_hoch, name, argumente)
        assert antwort["isError"] and _text(antwort) == "Not found.", (name, antwort)


def test_ein_postfach_nicht_am_schluessel_ist_auch_fuer_das_eigene_konto_unbekannt(app):
    """Ein zweites Postfach des Kontos, nicht am Schluessel: seine Mails findet das Werkzeug nicht."""
    from app.models import Konto

    with SessionLocal() as db:
        zweites = Konto(
            benutzer_id=app.ids["owner"],
            anzeigename="Arbeit",
            adresse="arbeit@example.com",
            imap_server="imap.example.com",
            imap_benutzer="o",
            smtp_server="smtp.example.com",
            smtp_benutzer="o",
        )
        db.add(zweites)
        db.commit()
        zweites_id = zweites.id
    geheim = _schluessel(app, "read")
    antwort = call(app, geheim, "search_messages", {"mailbox_id": zweites_id})
    assert antwort["isError"] and _text(antwort) == "Not found."


def test_mailtext_nur_mit_dem_extra_und_die_suche_sucht_nie_im_text(app, monkeypatch):
    ohne = _schluessel(app, "read")
    assert "read_message" not in names(app, ohne)
    antwort = call(app, ohne, "read_message", {"message_id": app.mail["owner"]})
    assert antwort["isError"] and _text(antwort) == "No tool called 'read_message'."
    # Das Wort steht nur im Text der Mail (``Milch``): die Suche findet es nicht, und ein Feld fuer Text gibt es nicht.
    assert call(app, ohne, "search_messages", {"subject": "Milch"})["structuredContent"]["messages"] == []
    assert call(app, ohne, "search_messages", {"text": "Milch"})["isError"]

    from app.routers import nachrichten

    with SessionLocal() as db:
        db.get(Nachricht, app.mail["owner"]).koerper_geholt = __import__("datetime").datetime.now()
        db.commit()
    monkeypatch.setattr(nachrichten, "_koerper_sicherstellen", lambda db, n: None)
    mit = _schluessel(app, "read", options={"mailtext": True})
    gelesen = call(app, mit, "read_message", {"message_id": app.mail["owner"]})["structuredContent"]
    assert gelesen["text"] == "Milch" and gelesen["attachments"] == 0
    fremd = call(app, mit, "read_message", {"message_id": app.mail["other"]})
    assert fremd["isError"] and _text(fremd) == "Not found."


def test_die_stufen_trennen_lesen_entwerfen_aendern(app):
    lesen = names(app, _schluessel(app, "read"))
    entwerfen = names(app, _schluessel(app, "draft"))
    aendern = names(app, _schluessel(app, "write"))
    assert {"mailbox_summary", "search_messages", "list_tags", "list_tasks"} <= lesen
    assert not lesen & {"draft_reply", "create_draft", "set_tags", "move_message", "complete_task"}
    assert {"draft_reply", "create_draft"} <= entwerfen and not entwerfen & {"set_tags", "move_message", "complete_task"}
    assert {"set_tags", "move_message", "mark_read", "trash_messages", "complete_task"} <= aendern
    assert not lesen & {"mark_read", "trash_messages"} and not entwerfen & {"mark_read", "trash_messages"}
    # Senden gibt es nicht, auf keiner Stufe.
    assert not any("send" in name for name in aendern)


# --- entwerfen: nie senden ---------------------------------------------------------------------------------------------


def test_ein_entwurf_landet_im_postfach_und_geht_nie_hinaus(app, monkeypatch):
    from app.services import entwuerfe, senden

    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append((konto.id, entwurf)) or 7)
    monkeypatch.setattr(senden, "senden", lambda *a, **k: pytest.fail("ein Werkzeug hat gesendet"), raising=False)
    geheim = _schluessel(app, "draft")
    antwort = call(
        app,
        geheim,
        "create_draft",
        {"mailbox_id": app.postfach["owner"], "to": ["kim@example.com"], "subject": "Hallo", "text": "Erste <Zeile>"},
    )["structuredContent"]
    assert antwort == {"stored": True, "mailbox_id": app.postfach["owner"], "draft_uid": 7, "sent": False}
    konto_id, entwurf = abgelegt[0]
    assert konto_id == app.postfach["owner"] and entwurf.von_adresse == "owner@example.com"
    assert entwurf.an == ["kim@example.com"] and "&lt;Zeile&gt;" in entwurf.html
    fremd = call(app, geheim, "create_draft", {"mailbox_id": app.postfach["other"]})
    assert fremd["isError"] and _text(fremd) == "Not found."


@pytest.mark.parametrize("feld, adressen", [
    ("to", ["kein at"]),
    ("to", ["kim@example.com", "nur-ein-name"]),
    ("cc", ["@example.com"]),
    ("to", ["Kim <kein-at>"]),
    ("to", ["kim@example.com, zweite ohne at"]),
])
def test_ein_entwurf_ohne_gueltige_adresse_wird_abgelehnt(app, monkeypatch, feld, adressen):
    """Wie die Oberfläche: Was keine Adresse ist, kommt nicht in einen Entwurf; die Absage nennt die Kennung."""
    from app.services import entwuerfe

    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append(entwurf) or 7)
    geheim = _schluessel(app, "draft")
    antwort = call(app, geheim, "create_draft", {"mailbox_id": app.postfach["owner"], feld: adressen, "subject": "Hallo"})
    assert antwort["isError"] and "empfaenger_ungueltig" in _text(antwort)
    assert abgelegt == []


def test_ein_entwurf_nimmt_adressen_mit_namen(app, monkeypatch):
    from app.services import entwuerfe

    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append(entwurf) or 7)
    geheim = _schluessel(app, "draft")
    an = ["Kim Beispiel <kim@example.com>", "\"Muster, Max\" <max@example.org>"]
    antwort = call(app, geheim, "create_draft", {"mailbox_id": app.postfach["owner"], "to": an, "cc": [""]})
    assert antwort["structuredContent"]["stored"] is True
    assert abgelegt[0].an == an

def test_eine_antwort_als_entwurf_zitiert_und_haengt_an_die_kette(app, monkeypatch):
    from app.routers import verfassen as verfassen_router
    from app.services import entwuerfe

    roh = (
        b"From: Kim <kim@example.com>\r\nTo: owner@example.com\r\nSubject: Frage\r\n"
        b"Message-ID: <frage@example.com>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nGeht morgen?\r\n"
    )
    monkeypatch.setattr(verfassen_router, "_roh", lambda db, konto, nachricht: roh)
    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append(entwurf) or 3)
    geheim = _schluessel(app, "draft")
    antwort = call(app, geheim, "draft_reply", {"message_id": app.mail["owner"], "text": "Ja, gern."})
    assert not antwort["isError"], antwort
    entwurf = abgelegt[0]
    assert entwurf.an == ["kim@example.com"] and entwurf.in_reply_to == "<frage@example.com>"
    # Ohne eigene Sprache am Konto: Englisch (Issue #27, wie die Mails an das Konto).
    assert entwurf.betreff == "Re: Frage" and "wrote:" in entwurf.html and "Ja, gern." in entwurf.html and "Geht morgen?" in entwurf.html



def test_eine_antwort_als_entwurf_schreibt_in_der_sprache_des_kontos(app, monkeypatch):
    """Issue #27: Hier fragt keine Oberfläche; es gilt die Sprache des Kontos wie bei den Mails an es."""
    from app.routers import verfassen as verfassen_router
    from app.services import entwuerfe
    from app.services import konten_store
    from app.vendor import nexkonten

    roh = (
        b"From: Kim <kim@example.com>\r\nTo: owner@example.com\r\nSubject: Frage\r\n"
        b"Message-ID: <frage@example.com>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nGeht morgen?\r\n"
    )
    monkeypatch.setattr(verfassen_router, "_roh", lambda db, konto, nachricht: roh)
    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append(entwurf) or 3)
    with SessionLocal() as db:
        besitzer = db.get(Nachricht, app.mail["owner"]).benutzer_id
        nexkonten.profiles.change_language(konten_store.store_fuer(db), besitzer, "de")
        db.commit()
    geheim = _schluessel(app, "draft")
    antwort = call(app, geheim, "draft_reply", {"message_id": app.mail["owner"], "text": "Ja, gern."})
    assert not antwort["isError"], antwort
    assert abgelegt[0].betreff == "AW: Frage"
    assert "schrieb" in abgelegt[0].html and "wrote:" not in abgelegt[0].html

def test_das_zitat_der_antwort_steht_in_der_eingestellten_zone(app, monkeypatch):
    """Wie in der Oberfläche: nicht UTC (``zeit.anzeigezone``)."""
    from app.db import einstellung_schreiben
    from app.routers import verfassen as verfassen_router
    from app.routers.einstellungen import SCHLUESSEL_ZEITZONE
    from app.services import entwuerfe

    roh = (
        b"From: Kim <kim@example.com>\r\nTo: owner@example.com\r\nSubject: Frage\r\n"
        b"Date: Sun, 20 Dec 2026 12:54:00 +0000\r\n"
        b"Message-ID: <frage@example.com>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nGeht morgen?\r\n"
    )
    monkeypatch.setattr(verfassen_router, "_roh", lambda db, konto, nachricht: roh)
    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append(entwurf) or 3)
    with SessionLocal() as db:
        einstellung_schreiben(db, SCHLUESSEL_ZEITZONE, "Europe/Berlin")
        db.commit()
    antwort = call(app, _schluessel(app, "draft"), "draft_reply", {"message_id": app.mail["owner"], "text": "Ja."})
    assert not antwort["isError"], antwort
    assert "On 2026-12-20 13:54, Kim wrote:" in abgelegt[0].html


def test_allen_antworten_laesst_die_eigenen_zweitadressen_weg(app, monkeypatch):
    """Wie „Allen antworten" in der Oberfläche: weder Haupt- noch Zweitadresse."""
    from app.models import Konto
    from app.routers import verfassen as verfassen_router
    from app.services import aliase as aliasdienst
    from app.services import entwuerfe

    with SessionLocal() as db:
        nachricht = db.get(Nachricht, app.mail["owner"])
        konto = db.get(Konto, nachricht.konto_id)
        aliasdienst.schreiben(konto, [aliasdienst.Alias("verein@example.com")])
        db.commit()
    roh = (
        b"From: Kim <kim@example.com>\r\nTo: verein@example.com, tobias@example.org\r\n"
        b"Cc: VEREIN@example.com, sabine@example.org\r\nSubject: Frage\r\n"
        b"Message-ID: <frage@example.com>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nGeht morgen?\r\n"
    )
    monkeypatch.setattr(verfassen_router, "_roh", lambda db, konto, nachricht: roh)
    abgelegt: list[Any] = []
    monkeypatch.setattr(entwuerfe, "ablegen", lambda db, konto, entwurf, ersetzt=None: abgelegt.append(entwurf) or 3)
    antwort = call(
        app, _schluessel(app, "draft"), "draft_reply", {"message_id": app.mail["owner"], "text": "Ja.", "reply_all": True}
    )
    assert not antwort["isError"], antwort
    assert abgelegt[0].an == ["kim@example.com", "tobias@example.org"]
    assert abgelegt[0].kopie == ["sabine@example.org"]


# --- aendern -----------------------------------------------------------------------------------------------------------


def test_schlagworte_gehen_ueber_den_dienst_der_oberflaeche(app, monkeypatch):
    from app.services import schlagworte

    with SessionLocal() as db:
        eigenes = Schlagwort(benutzer_id=app.ids["owner"], name="Wichtig", atom="$label1")
        fremdes = Schlagwort(benutzer_id=app.ids["other"], name="Fremd", atom="$label2")
        db.add_all([eigenes, fremdes])
        db.commit()
        eigen_id, fremd_id = eigenes.id, fremdes.id
    gesetzt: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        schlagworte, "zuweisen", lambda db, person, mails, atom, setzen: gesetzt.append((atom, setzen)) or len(mails)
    )
    geheim = _schluessel(app, "write")
    assert [t["id"] for t in call(app, geheim, "list_tags", {})["structuredContent"]["tags"]] == [eigen_id]
    antwort = call(app, geheim, "set_tags", {"message_id": app.mail["owner"], "add": [eigen_id], "remove": [eigen_id]})
    assert not antwort["isError"], antwort
    assert gesetzt == [("$label1", True), ("$label1", False)]
    fremd = call(app, geheim, "set_tags", {"message_id": app.mail["owner"], "add": [fremd_id]})
    assert fremd["isError"] and _text(fremd) == "Not found."


def test_verschieben_geht_ueber_den_dienst_der_oberflaeche(app, monkeypatch):
    from app.services import handeln

    with SessionLocal() as db:
        archiv = Ordner(konto_id=app.postfach["owner"], pfad="Archive", name="Archiv", rolle="archiv")
        db.add(archiv)
        db.commit()
        archiv_id = archiv.id
    bewegt: list[tuple[list[int], int]] = []
    monkeypatch.setattr(handeln, "verschieben", lambda db, mails, ziel, text="": bewegt.append(([m.id for m in mails], ziel.id)))
    geheim = _schluessel(app, "write")
    antwort = call(app, geheim, "move_message", {"message_id": app.mail["owner"], "folder_id": archiv_id})
    assert antwort["structuredContent"]["folder"] == "Archiv"
    assert bewegt == [([app.mail["owner"]], archiv_id)]


def test_eine_aufgabe_abhaken_und_wieder_oeffnen(app):
    geheim = _schluessel(app, "write")
    erledigt = call(app, geheim, "complete_task", {"task_id": app.aufgabe})["structuredContent"]
    assert erledigt["done"] is True
    offen = call(app, geheim, "complete_task", {"task_id": app.aufgabe, "done": False})["structuredContent"]
    assert offen["done"] is False
    with SessionLocal() as db:
        assert db.get(Aufgabe, app.aufgabe).erledigt is None
    listed = call(app, geheim, "list_tasks", {"open_only": True})["structuredContent"]["tasks"]
    assert all(t["mailbox_id"] == app.postfach["owner"] for t in listed)


def test_zweites_abhaken_behaelt_die_zeit_des_ersten(app):
    """Wer eine erledigte Aufgabe noch einmal abhakt, ändert nichts: Die Zeit bleibt die des ersten Hakens."""
    geheim = _schluessel(app, "write")
    erst = call(app, geheim, "complete_task", {"task_id": app.aufgabe})["structuredContent"]
    with SessionLocal() as db:
        zeile = db.get(Aufgabe, app.aufgabe)
        zeile.erledigt = zeile.erledigt.replace(year=2020)
        db.commit()
        alt = db.get(Aufgabe, app.aufgabe).erledigt
    noch = call(app, geheim, "complete_task", {"task_id": app.aufgabe})["structuredContent"]
    assert erst["done"] is True and noch["done"] is True
    with SessionLocal() as db:
        assert db.get(Aufgabe, app.aufgabe).erledigt == alt
    assert noch["completed_at"].startswith("2020-")

# --- Log, Sperre, Schalter ---------------------------------------------------------------------------------------------


def test_kein_inhalt_im_log(app, caplog):
    geheim = _schluessel(app, "write")
    with caplog.at_level(logging.DEBUG):
        call(app, geheim, "search_messages", {"subject": "Einkaufsliste"})
        call(app, geheim, "complete_task", {"task_id": app.aufgabe})
    text = caplog.text
    assert "Einkaufsliste" not in text and "Milch" not in text and geheim not in text


def test_sperren_trennt_programme_und_laesst_schluessel_ruhen(app):
    geheim = _schluessel(app, "read")
    _, tokens = connect(app)
    assert rpc(app, tokens["access_token"], "ping").status_code == 200
    betreiber = app.client("operator")
    passwort = {"passwort": "betreib-geheim-789"}
    assert betreiber.post(f"/api/benutzer/{app.ids['owner']}/sperren", json=passwort).status_code == 200
    assert rpc(app, geheim, "ping").status_code == 401
    assert rpc(app, tokens["access_token"], "ping").status_code == 401
    with SessionLocal() as db:
        assert db.query(McpSchluessel).filter(McpSchluessel.programm_id.is_not(None)).count() == 0
    assert betreiber.post(f"/api/benutzer/{app.ids['owner']}/entsperren", json=passwort).status_code == 200
    assert rpc(app, geheim, "ping").status_code == 200
    assert rpc(app, tokens["access_token"], "ping").status_code == 401


def test_mcp_ist_ab_werk_aus_und_bleibt_es_nach_dem_update(app):
    """MCP-Entscheidung 5: nexmail hatte kein MCP; eine Installation von vorher startet wie eine neue mit „aus“."""
    from app.db import einstellung_lesen

    switch_mcp(app, False)
    with SessionLocal() as db:
        assert einstellung_lesen(db, "mcp_zugang") == "0"
    neu = Adapter()
    with SessionLocal() as db:
        from app.models import Einstellung

        db.query(Einstellung).filter(Einstellung.schluessel == "mcp_zugang").delete()
        db.commit()
    assert neu.keys_config().kind("mcp") is not None
    assert app.client("operator").get("/api/connections/interfaces").json()["mcp"] is False


def test_die_seite_kennt_jedes_werkzeug_des_servers():
    """``frontend/src/lib/mcpWorte.ts`` nennt jedes Werkzeug mit einem Wort (DE/EN prueft vitest); ein neues Werkzeug
    ohne Wort stuende sonst englisch in „Rechte je Werkzeug“."""
    import re

    from app.services.mcp_werkzeuge import MCP

    quelle = (Path(__file__).parents[2] / "frontend" / "src" / "lib" / "mcpWorte.ts").read_text(encoding="utf-8")
    liste = re.search(r"WERKZEUGE = \[(.*?)\] as const", quelle, re.S)
    assert liste is not None
    genannt = set(re.findall(r"'([a-z_]+)'", liste.group(1)))
    assert genannt == {tool.name for tool in MCP.tools} | {"request_status"}


def test_eine_wartende_rueckfrage_kommt_als_mitteilung_in_den_browser(app, monkeypatch):
    """MCP 14: nexmail hat keine Glocke, aber Mitteilungen im Browser; „Ein Programm wartet auf dein Ja“ geht dorthin,
    mit der Seite der Rückfrage als Ziel, nie mit Argumenten aus Mails, nie an die iPhone-App."""
    from app.models import PushAnmeldung
    from app.services import push

    with SessionLocal() as db:
        db.add(PushAnmeldung(benutzer_id=app.ids["owner"], endpunkt="https://push.example.com/a", p256dh="x", auth="y"))
        db.commit()
    gesendet: list[Any] = []
    monkeypatch.setattr(push, "zustellen", lambda db, anmeldung, meldung: gesendet.append(meldung))
    monkeypatch.setattr(push, "_an_die_app", lambda *a, **k: pytest.fail("an die iPhone-App"))
    made = mcp_key(app, right="write")
    name, args = app.change_call()
    app.client("owner").put(f"{app.prefix}/keys/{made['key']['id']}/rights", json={"rights": {name: "ask"}})
    wartet = call(app, made["secret"], name, args)["structuredContent"]
    assert wartet["status"] == "waiting"
    assert len(gesendet) == 1
    meldung = gesendet[0]
    assert meldung.ziel == f"/mcp/requests/{wartet['request']}" and "Probe" in meldung.text
    assert "Einkaufsliste" not in meldung.text


def test_die_zeile_der_rueckfrage_spricht_die_sprache_des_kontos_und_nennt_namen(app):
    """mcp 1.1.1 (M-12): „Was es tun will“ nennt die Aufgabe beim Namen, in der Sprache des Kontos; ein Ding eines
    anderen Kontos bleibt eine Nummer."""
    from app.models import Benutzer, McpAnfrage

    with SessionLocal() as db:
        db.get(Benutzer, app.ids["owner"]).sprache = "de"
        db.commit()
    made = mcp_key(app, right="write")
    name, args = app.change_call()
    assert name == "complete_task"
    app.client("owner").put(f"{app.prefix}/keys/{made['key']['id']}/rights", json={"rights": {name: "ask"}})
    assert call(app, made["secret"], name, args)["structuredContent"]["status"] == "waiting"
    with SessionLocal() as db:
        zeile = db.query(McpAnfrage).order_by(McpAnfrage.id.desc()).first().zusammenfassung
    assert zeile == "Aufgabe „Einkaufsliste von owner“ abhaken"

    with SessionLocal() as db:
        fremd = Aufgabe(benutzer_id=app.ids["other"], betreff="Geheimes von other")
        db.add(fremd)
        db.commit()
        fremd_id = fremd.id
    assert call(app, made["secret"], name, {"task_id": fremd_id})["structuredContent"]["status"] == "waiting"
    with SessionLocal() as db:
        zeile = db.query(McpAnfrage).order_by(McpAnfrage.id.desc()).first().zusammenfassung
    assert zeile == f"Aufgabe „#{fremd_id}“ abhaken"


def test_fremde_falsche_schluessel_halten_einen_richtigen_nicht_auf(app, monkeypatch):
    """mcp 1.1.2 (M-18, Frage 4): ohne ``NEXMAIL_CLIENT_IP`` rät nexmail den Absender nicht (hinter einem Proxy sähen
    alle gleich aus); falsche Schlüssel zählen dann je vorgelegtem Schlüssel. Ein Fremder mit vielen falschen
    Schlüsseln lässt einen richtigen nicht warten; derselbe falsche Schlüssel wird gebremst."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "client_ip", "")
    richtig = _schluessel(app, "read")
    for nummer in range(25):
        assert rpc(app, f"nxk_falsch{nummer:02d}" + "x" * 30, "tools/list").status_code == 401
    assert rpc(app, richtig, "tools/list").status_code == 200
    immer = "nxk_immerderselbe" + "y" * 30
    antworten = [rpc(app, immer, "tools/list").status_code for _ in range(25)]
    assert antworten[0] == 401 and antworten[-1] == 429


# --- Caspers Mail-Box (30.11.2026): gelesen markieren und in den Papierkorb -------------------------------------------


class _Klient:
    """Ersatz fuer den IMAP-Klienten: zeichnet auf, was am Mailserver geschaehe."""

    def __init__(self, protokoll: list, scheitern: bool = False) -> None:
        self.protokoll, self.scheitern = protokoll, scheitern

    def select_folder(self, pfad: str, readonly: bool = True) -> None:
        self.protokoll.append(("waehlen", pfad, readonly))

    def add_flags(self, uids: list[int], flags: list[bytes]) -> None:
        if self.scheitern:
            raise RuntimeError("Server sagt nein")
        self.protokoll.append(("setzen", sorted(uids), flags))

    def remove_flags(self, uids: list[int], flags: list[bytes]) -> None:
        self.protokoll.append(("nehmen", sorted(uids), flags))

    def logout(self) -> None:
        self.protokoll.append(("abmelden",))


def _zweite_mail(app: Any, gelesen: bool = False) -> int:
    with SessionLocal() as db:
        erste = db.get(Nachricht, app.mail["owner"])
        neu = Nachricht(
            benutzer_id=erste.benutzer_id, konto_id=erste.konto_id, ordner_id=erste.ordner_id, uid=erste.uid + 100,
            betreff="Zweite", gelesen=gelesen,
        )
        db.add(neu)
        db.commit()
        return neu.id


def test_gelesen_markieren_erst_am_server_ein_befehl_je_ordner(app, monkeypatch):
    from app.services import imap as imapdienst

    protokoll: list = []
    monkeypatch.setattr(imapdienst, "fuer_konto", lambda db, konto: _Klient(protokoll))
    zweite = _zweite_mail(app)
    with SessionLocal() as db:
        db.get(Nachricht, app.mail["owner"]).gelesen = False
        db.commit()
        uids = sorted([db.get(Nachricht, app.mail["owner"]).uid, db.get(Nachricht, zweite).uid])
    geheim = _schluessel(app, "write")
    antwort = call(app, geheim, "mark_read", {"message_ids": [app.mail["owner"], zweite, zweite]})["structuredContent"]
    assert antwort == {"message_ids": [app.mail["owner"], zweite], "read": True, "changed": 2}
    assert [e[0] for e in protokoll] == ["waehlen", "setzen", "abmelden"] and protokoll[0][2] is False
    assert protokoll[1][1:] == (uids, [rb"\Seen"])
    with SessionLocal() as db:
        assert db.get(Nachricht, zweite).gelesen is True
        assert db.get(Nachricht, zweite).ordner.ungelesen == 0
    # schon gelesen: nichts am Server
    protokoll.clear()
    assert call(app, geheim, "mark_read", {"message_ids": [zweite]})["structuredContent"]["changed"] == 0
    assert protokoll == []
    # und zurueck auf ungelesen
    assert call(app, geheim, "mark_read", {"message_ids": [zweite], "read": False})["structuredContent"]["changed"] == 1
    assert protokoll[1][0] == "nehmen"


def test_gelesen_markieren_aendert_lokal_nichts_wenn_der_server_nein_sagt(app, monkeypatch):
    from app.services import imap as imapdienst

    monkeypatch.setattr(imapdienst, "fuer_konto", lambda db, konto: _Klient([], scheitern=True))
    zweite = _zweite_mail(app)
    antwort = call(app, _schluessel(app, "write"), "mark_read", {"message_ids": [zweite]})
    assert antwort.get("isError") is True
    with SessionLocal() as db:
        assert db.get(Nachricht, zweite).gelesen is False


def test_gelesen_markieren_in_einem_neu_nummerierten_ordner_setzt_nichts(app, monkeypatch):
    """Der Server hat neu nummeriert, nexmail noch nicht abgeglichen: Die UIDs meinten fremde Mails (20.12.2026)."""
    from app.services import imap as imapdienst

    class Neu(_Klient):
        def select_folder(self, pfad: str, readonly: bool = True) -> dict:
            super().select_folder(pfad, readonly)
            return {b"UIDVALIDITY": 200}

    protokoll: list = []
    monkeypatch.setattr(imapdienst, "fuer_konto", lambda db, konto: Neu(protokoll))
    zweite = _zweite_mail(app)
    with SessionLocal() as db:
        db.get(Nachricht, zweite).ordner.uidvalidity = 100
        db.commit()

    antwort = call(app, _schluessel(app, "write"), "mark_read", {"message_ids": [zweite]})

    assert antwort.get("isError") is True
    assert "ordner_veraltet" in json.dumps(antwort)
    assert not [e for e in protokoll if e[0] == "setzen"]
    with SessionLocal() as db:
        assert db.get(Nachricht, zweite).gelesen is False


def test_gelesen_markieren_uebergeht_eine_mail_die_beim_warten_verschwand(app, monkeypatch):
    """Der Abgleich vor uns hat sie entfernt; die andere wird trotzdem gelesen, am Server nur sie."""
    from sqlalchemy import delete

    from app.services import abgleich
    from app.services import imap as imapdienst

    protokoll: list = []
    monkeypatch.setattr(imapdienst, "fuer_konto", lambda db, konto: _Klient(protokoll))
    zweite = _zweite_mail(app)
    with SessionLocal() as db:
        db.get(Nachricht, app.mail["owner"]).gelesen = False
        db.commit()
        uid = db.get(Nachricht, app.mail["owner"]).uid
    echt = abgleich.HALTER.schloss

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            with SessionLocal() as andere:
                andere.execute(delete(Nachricht).where(Nachricht.id == zweite))
                andere.commit()
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)

    antwort = call(app, _schluessel(app, "write"), "mark_read", {"message_ids": [app.mail["owner"], zweite]})

    assert not antwort.get("isError"), antwort
    assert antwort["structuredContent"]["changed"] == 1
    assert [e[1] for e in protokoll if e[0] == "setzen"] == [[uid]]
    with SessionLocal() as db:
        assert db.get(Nachricht, app.mail["owner"]).gelesen is True


def test_papierkorb_geht_ueber_den_dienst_der_oberflaeche_und_auf_wunsch_erst_gelesen(app, monkeypatch):
    from app.services import handeln
    from app.services import imap as imapdienst

    protokoll: list = []
    monkeypatch.setattr(imapdienst, "fuer_konto", lambda db, konto: _Klient(protokoll))
    gerufen: list = []

    def in_rolle(db, mails, rolle, text=""):
        gerufen.append(([m.id for m in mails], rolle, [m.gelesen for m in mails]))
        return handeln.Rueckweg(konto_id="", quelle_pfad="", ziel_pfad="")

    monkeypatch.setattr(handeln, "in_rolle", in_rolle)
    zweite = _zweite_mail(app)
    geheim = _schluessel(app, "write")
    antwort = call(app, geheim, "trash_messages", {"message_ids": [zweite]})["structuredContent"]
    assert antwort == {"message_ids": [zweite], "moved": 1, "not_moved": 0}
    assert gerufen == [([zweite], "papierkorb", [False])] and protokoll == []
    call(app, geheim, "trash_messages", {"message_ids": [zweite], "mark_read": True})
    assert gerufen[-1] == ([zweite], "papierkorb", [True])
    assert [e[0] for e in protokoll] == ["waehlen", "setzen", "abmelden"]


def test_fremde_mails_markiert_und_loescht_niemand(app, monkeypatch):
    from app.services import handeln
    from app.services import imap as imapdienst

    monkeypatch.setattr(imapdienst, "fuer_konto", lambda db, konto: pytest.fail("an den Mailserver"))
    monkeypatch.setattr(handeln, "in_rolle", lambda *a, **k: pytest.fail("verschoben"))
    geheim = _schluessel(app, "write")
    for werkzeug in ("mark_read", "trash_messages"):
        antwort = call(app, geheim, werkzeug, {"message_ids": [app.mail["owner"], app.mail["other"]]})
        assert antwort.get("isError") is True and "Not found" in _text(antwort)


def test_die_zeile_der_rueckfrage_nennt_die_mails(app):
    from app.models import Benutzer, McpAnfrage

    with SessionLocal() as db:
        db.get(Benutzer, app.ids["owner"]).sprache = "de"
        db.commit()
    zweite = _zweite_mail(app)
    made = mcp_key(app, right="write")
    rechte = {"mark_read": "ask", "trash_messages": "ask"}
    app.client("owner").put(f"{app.prefix}/keys/{made['key']['id']}/rights", json={"rights": rechte})
    zeilen = []
    for werkzeug, args in (("mark_read", {"message_ids": [zweite]}), ("trash_messages", {"message_ids": [zweite, app.mail["owner"]]})):
        assert call(app, made["secret"], werkzeug, args)["structuredContent"]["status"] == "waiting"
        with SessionLocal() as db:
            zeilen.append(db.query(McpAnfrage).order_by(McpAnfrage.id.desc()).first().zusammenfassung)
    assert zeilen == ["„Zweite“ als gelesen markieren", "2 Mails in den Papierkorb legen"]
