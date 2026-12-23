"""Die Widgets der App: was sie zeigen und welche Änderung ihnen gesagt wird (``services/widget_push.py``).

Wann und wie oft ein Anstoß geht und was bei einer Absage des Relays geschieht, prüft das Gerätemodul
(``tests/nexgeraete``). Hier geht es um nexmails Teil: ⚠️ **Jeder Weg, auf dem eine ungelesene Mail kommt oder geht,
muss gehört werden**, auch der über ein anderes Mailprogramm. Ein vergessener Weg fällt sonst erst auf, wenn die Zahl
auf dem Home-Bildschirm stehen bleibt.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, update

from app import aenderungswache
from app.config import get_settings
from app.db import SessionLocal, engine
from app.main import app
from app.models import Benutzer, Nachricht, Ordner, Sitzung, utcnow
from app.services import abgleich, geraete_store, handeln
from app.services.widget_push import WIDGETS, ZEILEN, bild
from conftest import zweiten_benutzer_anlegen
from test_abgleich import konto  # noqa: F401 - Fixture
from test_app_flaeche import PFAD, abholen, koppeln, mail, postfach
from test_handeln import welt  # noqa: F401 - Fixture

#: Lang genug für den nächsten Anstoß an dasselbe Konto.
SPAETER = WIDGETS.gap + WIDGETS.quiet


class Relay:
    def __init__(self) -> None:
        self.gesendet: list[str] = []
        self.jetzt = 1000.0

    def senden(self, url: str, rumpf: dict) -> int:
        assert url.endswith("/v1/send")
        if rumpf.get("widget"):
            self.gesendet.append(rumpf["ticket"])
        return 200

    def danach(self) -> list[str]:
        """Die Tickets, die seit dem letzten Mal einen Anstoß bekamen."""
        self.jetzt += SPAETER
        self.gesendet.clear()
        WIDGETS.flush()
        return sorted(self.gesendet)


@pytest.fixture
def relay(monkeypatch):
    r = Relay()
    monkeypatch.setattr(geraete_store, "senden", r.senden)
    monkeypatch.setattr(WIDGETS, "clock", lambda: r.jetzt)
    WIDGETS.forget()
    aenderungswache.vergessen()
    yield r
    WIDGETS.forget()


class Telefon:
    """Ein gekoppeltes Gerät, dessen Widgets ihr Ticket abgegeben haben."""

    def __init__(self, browser, ticket: str) -> None:
        self.klient = TestClient(app, base_url="http://testserver")
        self.kopf = {"Authorization": f"Bearer {abholen(self.klient, koppeln(browser, ticket)).json()['key']}"}
        # Wie die App: Mit dieser Kopfzeile antwortet das Gerätemodul in seiner Form (204 statt der alten Antwort).
        self.kopf["X-Nex-App"] = "nexmail/1.7.0 (ios; 26.0; iPhone)"
        assert self("PUT", "/widgets/push", json={"ticket": ticket}).status_code == 204

    def __call__(self, methode: str, pfad: str, **k):
        return self.klient.request(methode, f"{PFAD}{pfad}", headers=self.kopf, **k)


@pytest.fixture
def telefon(klient, welt, relay):  # noqa: F811
    t = Telefon(klient, "ticket-a")
    # Was die Widgets jetzt zeigen, ist gemerkt; ab hier zählt nur Neues.
    WIDGETS.note([_person().id])
    assert relay.danach() == ["ticket-a"]
    return t


def _person() -> Benutzer:
    with SessionLocal() as db:
        return db.query(Benutzer).filter_by(ist_betreiber=True).one()


def _mail(db, betreff: str) -> Nachricht:
    db.expire_all()
    return db.query(Nachricht).filter(Nachricht.betreff == betreff).one()


def _ordner(konto, rolle: str) -> Ordner:  # noqa: F811
    return next(o for o in konto.ordner if o.rolle == rolle)


# --- Jeder Weg wird gehört --------------------------------------------------- #


def _neue_mail(klient, db, welt):  # noqa: F811
    server, konto, eingang = welt
    server.einwerfen("INBOX", 9, "Neu")
    abgleich.ordner_abgleichen(server, db, konto, eingang)


def _anderswo_gelesen(klient, db, welt):  # noqa: F811
    server, konto, eingang = welt
    server.ordner["INBOX"]["nachrichten"][1]["gelesen"] = True
    abgleich.ordner_abgleichen(server, db, konto, eingang)
    assert _mail(db, "Erste").gelesen


def _anderswo_geloescht(klient, db, welt):  # noqa: F811
    server, konto, eingang = welt
    del server.ordner["INBOX"]["nachrichten"][1]
    abgleich.ordner_abgleichen(server, db, konto, eingang)
    assert db.query(Nachricht).filter_by(betreff="Erste").count() == 0


def _im_browser_gelesen(klient, db, welt):  # noqa: F811
    antwort = klient.post(f"/api/nachrichten/{_mail(db, 'Erste').id}/flags", json={"gelesen": True})
    assert antwort.status_code == 200, antwort.text


def _im_browser_mehrere_gelesen(klient, db, welt):  # noqa: F811
    ids = [_mail(db, "Erste").id, _mail(db, "Zweite").id]
    assert klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": True}).status_code == 200


def _im_browser_verschoben(klient, db, welt):  # noqa: F811
    ziel = _ordner(welt[1], "archiv").id
    antwort = klient.post("/api/nachrichten/verschieben", json={"ids": [_mail(db, "Erste").id], "ordner_id": ziel})
    assert antwort.status_code == 200, antwort.text


def _im_browser_geloescht(klient, db, welt):  # noqa: F811
    antwort = klient.post("/api/nachrichten/loeschen", json={"ids": [_mail(db, "Erste").id]})
    assert antwort.status_code == 200, antwort.text


def _von_einer_regel_verschoben(klient, db, welt):  # noqa: F811
    handeln.verschieben(db, [_mail(db, "Erste")], _ordner(welt[1], "archiv"))


def _am_orm_vorbei(klient, db, welt):  # noqa: F811
    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(gelesen=True))
    db.commit()


@pytest.mark.parametrize(
    "tun",
    [
        _neue_mail,
        _anderswo_gelesen,
        _anderswo_geloescht,
        _im_browser_gelesen,
        _im_browser_mehrere_gelesen,
        _im_browser_verschoben,
        _im_browser_geloescht,
        _von_einer_regel_verschoben,
        _am_orm_vorbei,
    ],
)
def test_jede_aenderung_an_den_ungelesenen_stoesst_an(klient, db, welt, telefon, relay, tun):  # noqa: F811
    tun(klient, db, welt)

    assert relay.danach() == ["ticket-a"]
    assert relay.danach() == [], "einmal gesagt genügt"


@pytest.mark.parametrize("feld, wert", [("anzeigename", "Umbenannt"), ("farbton", "purple")])
def test_name_und_farbe_eines_postfachs_stossen_an(klient, welt, telefon, relay, feld, wert):  # noqa: F811
    konto = welt[1]
    felder = ("anzeigename", "absendername", "adresse", "imap_server", "imap_port", "imap_sicherheit", "imap_benutzer",
              "smtp_server", "smtp_port", "smtp_sicherheit", "smtp_benutzer")
    rumpf = {f: getattr(konto, f) for f in felder} | {feld: wert}

    antwort = klient.put(f"/api/konten/{konto.id}", json=rumpf)

    assert antwort.status_code == 200, antwort.text
    assert relay.danach() == ["ticket-a"]


# --- Was keinen Anstoß wert ist ---------------------------------------------- #


def test_was_die_widgets_nicht_zeigen_kostet_keinen_anstoss(klient, db, welt, telefon, relay):  # noqa: F811
    """⚠️ Apple gibt Widgets ein Tagesbudget: Wer es für das Archiv ausgibt, hat abends keins mehr für neue Post."""
    server, konto, _ = welt
    server.einwerfen("Archive", 1, "Im Archiv")
    abgleich.ordner_abgleichen(server, db, konto, _ordner(konto, "archiv"))
    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(schlagworte='["$label1"]'))
    db.commit()

    assert relay.danach() == []


def test_lesen_allein_ist_keine_aenderung(klient, telefon, relay):
    assert klient.get("/api/nachrichten").status_code == 200
    assert telefon("GET", "/widget").status_code == 200

    assert relay.danach() == []


def test_das_geraet_das_es_tat_hoert_nichts_das_andere_schon(klient, db, welt, telefon, relay):  # noqa: F811
    zweites = Telefon(klient, "ticket-b")
    WIDGETS.note([_person().id])
    relay.danach()

    antwort = telefon("POST", f"/messages/{_mail(db, 'Erste').id}/flags", json={"gelesen": True})
    assert antwort.status_code == 200, antwort.text
    assert relay.danach() == ["ticket-b"]

    antwort = zweites("POST", f"/messages/{_mail(db, 'Zweite').id}/flags", json={"gelesen": True})
    assert antwort.status_code == 200, antwort.text
    assert relay.danach() == ["ticket-a"]

    # ⚠️ Dieselbe Verbindung aus dem Vorrat, jetzt der Browser: Das Gerät von eben darf nicht an ihr hängen.
    antwort = klient.post(
        f"/api/nachrichten/{_mail(db, 'Dritte').id}/flags", json={"gelesen": True}
    )
    assert antwort.status_code == 200, antwort.text
    assert relay.danach() == ["ticket-a", "ticket-b"]


def test_die_post_eines_anderen_geht_niemanden_an(klient, db, welt, telefon, relay):  # noqa: F811
    zweiter = zweiten_benutzer_anlegen(db)[0]
    konto, eingang, _ = postfach(db, zweiter, "mila@example.net")
    mail(db, zweiter, konto, eingang, 1, betreff="Fremd")

    assert relay.danach() == []
    assert "Fremd" not in telefon("GET", "/widget").text


def test_ohne_relay_wird_nichts_versprochen_und_nichts_gemerkt(klient, db, welt, relay, monkeypatch):  # noqa: F811
    """⚠️ ``widget`` bleibt: Die Widgets fragen den Server auch dann selbst, nur nicht auf Zuruf."""
    vorher = klient.get(f"{PFAD}/hello").json()["features"]
    assert {"widget", "widget_push"} <= set(vorher)
    monkeypatch.setattr(get_settings(), "push_relay", "")

    features = klient.get(f"{PFAD}/hello").json()["features"]

    assert "widget" in features and "widget_push" not in features


def test_getrennt_ist_auch_das_ticket_weg(db, telefon):
    assert db.query(Sitzung).filter(Sitzung.widget_ticket != "").count() == 1
    assert telefon("DELETE", "/device").status_code == 204
    db.expire_all()
    assert db.query(Sitzung).filter(Sitzung.widget_ticket != "").count() == 0


# --- Die Beobachtung am Commit ----------------------------------------------- #


@pytest.fixture
def gehoert(monkeypatch):
    raus: list[tuple[set[str], str | None]] = []
    monkeypatch.setattr(aenderungswache, "MELDEN", [lambda wer, geraet: raus.append((wer, geraet))])
    aenderungswache.vergessen()
    return raus


def test_ein_verworfener_vorgang_meldet_nichts_und_der_naechste_alles(klient, db, welt, gehoert):  # noqa: F811
    person = _person().id
    db.execute(update(Nachricht).where(Nachricht.betreff == "Zweite").values(gelesen=True))
    db.commit()
    gehoert.clear()

    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(gelesen=True))
    db.rollback()
    assert gehoert == []

    # SQLite vergibt die verworfenen Nummern noch einmal.
    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(gelesen=True))
    db.commit()
    assert gehoert == [({person}, None)]


def test_ein_commit_der_scheitert_verschluckt_die_naechste_aenderung_nicht(klient, db, welt, gehoert):  # noqa: F811
    db.execute(update(Nachricht).where(Nachricht.betreff == "Zweite").values(gelesen=True))
    db.commit()
    db.close()
    aendern = update(Nachricht).where(Nachricht.betreff == "Erste").values(gelesen=True)
    with engine.connect() as verbindung:
        verbindung.execute(aendern)
        # Der Haken läuft vor dem Commit der Datenbank; scheitert der (Platte voll), rollt SQLAlchemy zurück.
        aenderungswache._vor_dem_commit(verbindung)
        verbindung.rollback()
    gehoert.clear()

    db.execute(aendern)
    db.commit()

    assert len(gehoert) == 1


def test_ein_fehler_beim_melden_kostet_keine_handlung(db, welt, monkeypatch):  # noqa: F811
    def kaputt(*_):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(aenderungswache, "MELDEN", [kaputt])
    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(gelesen=True))
    db.commit()

    assert _mail(db, "Erste").gelesen


def test_nach_einer_eingespielten_sicherung_gilt_alles_als_neu(db, welt, gehoert, monkeypatch):  # noqa: F811
    """Die Zählung fängt dann weiter unten an; ein Vergleich „größer als bisher" fände nie wieder etwas."""
    monkeypatch.setattr(aenderungswache, "_stand", 10**9)
    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(gelesen=True))
    db.commit()

    assert [wer for wer, _ in gehoert] == [{_person().id}]


# --- Was in der Antwort steht ------------------------------------------------ #


def test_die_antwort_traegt_alles_was_die_widgets_zeichnen(db, welt, telefon):  # noqa: F811
    konto = welt[1]
    jetzt = utcnow()
    db.execute(update(Nachricht).where(Nachricht.betreff == "Erste").values(datum=jetzt - timedelta(hours=1)))
    db.execute(update(Nachricht).where(Nachricht.betreff == "Zweite").values(datum=jetzt - timedelta(hours=2),
                                                                           gelesen=True, markiert=True))
    db.execute(update(Nachricht).where(Nachricht.betreff == "Dritte").values(datum=jetzt - timedelta(days=9)))
    db.commit()

    da = telefon("GET", "/widget").json()

    assert da["ungelesen"] == 2
    [postfach_] = da["postfaecher"]
    assert postfach_["id"] == konto.id and postfach_["ungelesen"] == 2
    assert postfach_["posteingang"] == _ordner(konto, "posteingang").id
    assert [m["betreff"] for m in da["neueste"]] == ["Erste", "Dritte"]
    assert da["markiert_anzahl"] == 1 and [m["betreff"] for m in da["markierte"]] == ["Zweite"]
    assert [e["gelesen"] for e in da["eingaenge"]] == [False, True], "die von vor neun Tagen gehört nicht hierher"


def test_eine_volle_kiste_bleibt_eine_kleine_antwort(db, welt):  # noqa: F811
    person, (_, konto, eingang) = _person(), welt
    for uid in range(20, 140):
        n = mail(db, person, konto, eingang, uid, betreff=f"Mail {uid}")
        n.anreisser = "x" * 500
    db.commit()

    da = bild(db, person.id)

    assert da.ungelesen == 123
    assert len(da.neueste) == ZEILEN and len(da.eingaenge) == 80
    assert len(da.model_dump_json()) < 20_000


def test_ohne_postfach_ist_die_antwort_leer(db, welt):  # noqa: F811
    db.execute(delete(Nachricht))
    db.delete(welt[1])
    db.commit()

    da = bild(db, _person().id)

    assert (da.ungelesen, da.postfaecher, da.neueste, da.markierte, da.eingaenge) == (0, [], [], [], [])
