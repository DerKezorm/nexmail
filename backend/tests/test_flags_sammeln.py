"""Gelesen und markiert für eine ganze Auswahl: ``POST /api/nachrichten/flags``.

⚠️ **Gezählt wird, was beim Server ankommt** (20.12.2026). Bis dahin schickte
die Oberfläche je Mail ein eigenes ``/flags``, und jedes meldete sich neu beim
Postfach an: 50 Mails markieren dauerte 3 bis 22 s, 50 löschen unter 1 s.
Diese Tests zählen Anmeldungen und ``STORE``-Befehle am Doppelgänger, mit zwei
Postfächern, zwei Ordnern und zwei Benutzern.
"""

from __future__ import annotations

import pytest

from app.models import Benutzer, Nachricht, Ordner
from app.services import abgleich, handeln, konten
from app.services import imap as imapdienst
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture


class Server(FalscherServer):
    """Der Doppelgänger, der Flags wirklich setzt und jeden Befehl mitschreibt."""

    def __init__(self):
        super().__init__()
        self.protokoll: list[str] = []
        self.anmeldungen = 0

    def add_flags(self, uids, flags):
        self.protokoll.append(f"STORE + {self._aktuell} {sorted(uids)}")
        for uid in uids:
            eintrag = self.ordner[self._aktuell]["nachrichten"][uid]
            if rb"\Seen" in flags:
                eintrag["gelesen"] = True
            if rb"\Flagged" in flags:
                eintrag["markiert"] = True

    def remove_flags(self, uids, flags):
        self.protokoll.append(f"STORE - {self._aktuell} {sorted(uids)}")
        for uid in uids:
            eintrag = self.ordner[self._aktuell]["nachrichten"][uid]
            if rb"\Seen" in flags:
                eintrag["gelesen"] = False
            if rb"\Flagged" in flags:
                eintrag["markiert"] = False

    def stores(self) -> list[str]:
        return [z for z in self.protokoll if z.startswith("STORE")]


@pytest.fixture
def zwei(db, konto, monkeypatch):  # noqa: F811
    """Zwei Postfächer: A mit Posteingang und Archiv, B mit Posteingang; je zwei Mails."""
    person = db.query(Benutzer).one()
    zweites = konten.anlegen(
        db,
        person,
        konten.Zugangsdaten("Zweit", "zweit@example.net", "imap-b.example", 993, "ssl", "u", "p",
                            "smtp-b.example", 587, "starttls", "u", "p"),
    )
    db.add(Ordner(konto_id=konto.id, pfad="Archive", name="Archive", rolle="archiv"))
    db.add(Ordner(konto_id=zweites.id, pfad="INBOX", name="INBOX", rolle="posteingang"))
    db.commit()
    db.refresh(konto)
    db.refresh(zweites)

    server_a, server_b = Server(), Server()
    for pfad in ("INBOX", "Archive"):
        server_a.anlegen(pfad)
        server_a.einwerfen(pfad, 1, f"A {pfad} 1")
        server_a.einwerfen(pfad, 2, f"A {pfad} 2")
    server_b.anlegen("INBOX")
    server_b.einwerfen("INBOX", 1, "B INBOX 1")
    server_b.einwerfen("INBOX", 2, "B INBOX 2")
    server = {"imap.example": server_a, "imap-b.example": server_b}
    kaputt: set[str] = set()

    def verbinden(host, *a, **k):
        if host in kaputt:
            raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.NICHT_ERREICHBAR, "nicht_erreichbar")
        server[host].anmeldungen += 1
        return server[host]

    monkeypatch.setattr(imapdienst, "verbinden", verbinden)
    for k, s in ((konto, server_a), (zweites, server_b)):
        for o in k.ordner:
            abgleich.ordner_abgleichen(s, db, k, o)
    for s in server.values():
        s.anmeldungen = 0
        s.protokoll.clear()
    return server_a, server_b, konto, zweites, kaputt


def _ids(db, *betreffs: str) -> list[int]:
    return [db.query(Nachricht).filter(Nachricht.betreff == b).one().id for b in betreffs]


ALLE = ("A INBOX 1", "A INBOX 2", "A Archive 1", "A Archive 2", "B INBOX 1", "B INBOX 2")


def test_eine_anmeldung_je_postfach_und_ein_befehl_je_ordner(klient, db, zwei):
    server_a, server_b, *_ = zwei
    ids = _ids(db, *ALLE)

    antwort = klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": True})

    assert antwort.status_code == 200, antwort.text
    stand = antwort.json()
    assert sorted(stand["gesetzt"]) == sorted(ids)
    assert stand["nicht_gesetzt"] == []
    assert (server_a.anmeldungen, server_b.anmeldungen) == (1, 1)
    assert server_a.stores() == ["STORE + INBOX [1, 2]", "STORE + Archive [1, 2]"]
    assert server_b.stores() == ["STORE + INBOX [1, 2]"]
    assert all(e["gelesen"] for s in (server_a, server_b) for o in s.ordner.values()
               for e in o["nachrichten"].values())
    db.expire_all()
    assert db.query(Nachricht).filter(Nachricht.gelesen.is_(False)).count() == 0
    # Eine Zahl, eine Quelle: Der Server zählt, und die Antwort sagt es.
    ordner = db.query(Ordner).all()
    assert all(o.ungelesen == 0 for o in ordner)
    assert {int(k): v for k, v in stand["ungelesen"].items()} == {o.id: 0 for o in ordner}


def test_markieren_und_wieder_ungelesen(klient, db, zwei):
    server_a, server_b, *_ = zwei
    ids = _ids(db, "A INBOX 1", "B INBOX 2")

    assert klient.post("/api/nachrichten/flags", json={"ids": ids, "markiert": True}).status_code == 200
    assert server_a.ordner["INBOX"]["nachrichten"][1]["markiert"]
    assert server_b.ordner["INBOX"]["nachrichten"][2]["markiert"]
    assert not server_a.ordner["INBOX"]["nachrichten"][2]["markiert"]

    klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": True})
    antwort = klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": False})
    assert antwort.status_code == 200
    db.expire_all()
    a, b = (db.get(Nachricht, k) for k in ids)
    assert (a.markiert, a.gelesen, b.markiert, b.gelesen) == (True, False, True, False)
    assert db.get(Ordner, a.ordner_id).ungelesen == 2
    assert not server_a.ordner["INBOX"]["nachrichten"][1]["gelesen"]


def test_was_schon_so_steht_braucht_keine_anmeldung(klient, db, zwei, monkeypatch):
    """Und kein Schloss: Beim Erstabgleich hält der Abgleich es mitunter stundenlang."""
    server_a, server_b, *_ = zwei
    ids = _ids(db, "A INBOX 1", "B INBOX 1")
    echt = abgleich.HALTER.schloss
    genommen: list[str] = []
    monkeypatch.setattr(abgleich.HALTER, "schloss", lambda k: genommen.append(k) or echt(k))

    antwort = klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": False})

    assert antwort.status_code == 200
    assert sorted(antwort.json()["gesetzt"]) == sorted(ids)
    assert (server_a.anmeldungen, server_b.anmeldungen) == (0, 0)
    assert genommen == []


def test_fremde_kennungen_gehen_nicht(klient, zweiter_klient, db, zwei):
    """⚠️ Eine Liste von Kennungen ist der bequemste Weg, fremde Post mitzunehmen."""
    from conftest import anmelden, zweiten_benutzer_anlegen

    server_a, server_b, *_ = zwei
    _, geheimnis2 = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)

    antwort = zweiter_klient.post("/api/nachrichten/flags", json={"ids": _ids(db, *ALLE), "gelesen": True})

    assert antwort.status_code == 404
    assert (server_a.anmeldungen, server_b.anmeldungen) == (0, 0)
    assert server_a.stores() == server_b.stores() == []
    db.expire_all()
    assert db.query(Nachricht).filter(Nachricht.gelesen.is_(True)).count() == 0


def test_ein_postfach_scheitert_der_rest_geht_und_es_steht_da(klient, db, zwei):
    server_a, server_b, _, _, kaputt = zwei
    kaputt.add("imap-b.example")
    ids = _ids(db, *ALLE)

    antwort = klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": True})

    assert antwort.status_code == 200, antwort.text
    stand = antwort.json()
    assert sorted(stand["gesetzt"]) == sorted(ids[:4])
    assert sorted(stand["nicht_gesetzt"]) == sorted(ids[4:])
    db.expire_all()
    assert [db.get(Nachricht, k).gelesen for k in ids] == [True] * 4 + [False] * 2


def test_scheitert_alles_kommt_der_fehler(klient, db, zwei):
    *_, kaputt = zwei
    kaputt.add("imap-b.example")

    antwort = klient.post("/api/nachrichten/flags", json={"ids": _ids(db, "B INBOX 1"), "gelesen": True})

    assert antwort.status_code == 502


def test_neu_nummerierter_ordner_bekommt_keinen_befehl(klient, db, zwei):
    """Unter den alten UIDs lägen fremde Mails: dieselbe Prüfung wie beim Verschieben."""
    server_a, *_ = zwei
    server_a.ordner["Archive"]["uidvalidity"] = 200
    ids = _ids(db, "A INBOX 1", "A Archive 1")

    antwort = klient.post("/api/nachrichten/flags", json={"ids": ids, "gelesen": True})

    assert antwort.status_code == 200
    assert antwort.json()["nicht_gesetzt"] == [ids[1]]
    assert server_a.stores() == ["STORE + INBOX [1]"]

    nur = klient.post("/api/nachrichten/flags", json={"ids": [ids[1]], "gelesen": True})
    assert nur.status_code == 409
    assert nur.json()["detail"] == "ordner_veraltet"


def test_ohne_wunsch_und_ohne_auswahl_eine_kennung(klient, db, zwei):
    ids = _ids(db, "A INBOX 1")
    assert klient.post("/api/nachrichten/flags", json={"ids": ids}).json()["detail"] == "nichts_zu_setzen"
    assert klient.post("/api/nachrichten/flags", json={"ids": [], "gelesen": True}).json()["detail"] == (
        "nichts_ausgewaehlt"
    )


def test_die_einzelne_route_bleibt(klient, db, zwei):
    server_a, *_ = zwei
    (kennung,) = _ids(db, "A INBOX 1")
    antwort = klient.post(f"/api/nachrichten/{kennung}/flags", json={"gelesen": True})
    assert antwort.status_code == 200
    assert antwort.json()["gelesen"] is True
    assert handeln.flags_setzen  # derselbe Dienst steht für den Sammelweg bereit
