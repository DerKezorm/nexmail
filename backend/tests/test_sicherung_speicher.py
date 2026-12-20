"""Die Karte „Speicher" (Modul ``sicherung``): unter „Datenbank" stehen der Suchindex und die gespeicherten Mailtexte.

nexmail belegt dafür den Haken ``parts()`` (``services/sicherung_haken.py``), wie nexpaper seinen Suchindex. Die
Karte gehört dem Betreiber und zählt die ganze Instanz, nicht die eigenen Postfächer.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.db import engine
from app.models import Benutzer, Konto, Nachricht, Ordner, neue_id
from app.services import sicherung_haken
from app.vendor import nexsicherung
from app.vendor.nexsicherung import Part
from conftest import anmelden, einrichten, zweiten_benutzer_anlegen

KARTE = "/api/server/storage"


def _postfach(db, person: Benutzer, adresse: str) -> tuple[Konto, Ordner]:
    konto = Konto(
        id=neue_id(), benutzer_id=person.id, anzeigename="Postfach", adresse=adresse,
        imap_server="imap.example.org", imap_port=993, imap_sicherheit="ssl", imap_benutzer=adresse,
        smtp_server="smtp.example.org", smtp_port=465, smtp_sicherheit="ssl", smtp_benutzer=adresse,
    )
    db.add(konto)
    db.flush()
    ordner = Ordner(konto_id=konto.id, pfad="INBOX", name="INBOX", rolle="posteingang")
    db.add(ordner)
    db.commit()
    return konto, ordner


def _mail(db, person, konto, ordner, uid: int, text_: str = "", html: str = "") -> None:
    db.add(Nachricht(
        benutzer_id=person.id, konto_id=konto.id, ordner_id=ordner.id, uid=uid, betreff=f"Betreff {uid}",
        von_name="Absender", von_adresse="wer@example.org", koerper_text=text_, koerper_html=html,
        koerper_geholt=datetime.now(timezone.utc) if (text_ or html) else None,
        datum=datetime.now(timezone.utc) - timedelta(minutes=uid),
    ))
    db.commit()


def _teile(antwort) -> dict[str, dict]:
    assert antwort.status_code == 200, antwort.text
    return {teil["key"]: teil for teil in antwort.json()["parts"]}


@pytest.fixture
def bestand(klient, db):
    """Zwei Benutzer mit je einem Postfach; Mails mit Text, mit HTML, mit Umlauten und ohne gespeicherten Text."""
    einrichten(klient)
    betreiber = db.query(Benutzer).filter_by(benutzername="betreiber").one()
    zweiter, geheimnis = zweiten_benutzer_anlegen(db)
    eins = _postfach(db, betreiber, "ich@example.org")
    zwei = _postfach(db, zweiter, "du@example.org")
    texte = [
        (betreiber, eins, "Grüße vom Gardasee " * 40, ""),
        (betreiber, eins, "", "<p>Angebot Dachdecker</p>" * 30),
        (betreiber, eins, "", ""),
        (zweiter, zwei, "Rechnung März " * 50, "<p>Rechnung März</p>" * 50),
        (zweiter, zwei, "", ""),
    ]
    for uid, (person, (konto, ordner), text_, html) in enumerate(texte, start=1):
        _mail(db, person, konto, ordner, uid, text_, html)
    nexsicherung.space.forget()
    yield {"texte": sum(len(t.encode()) + len(h.encode()) for _, _, t, h in texte), "geheimnis": geheimnis}
    nexsicherung.space.forget()


def test_die_karte_nennt_suchindex_und_mailtexte_unter_der_datenbank(klient, bestand):
    teile = _teile(klient.get(KARTE))
    assert teile["index"]["within"] == "database"
    assert teile["cache"]["within"] == "database"
    # Bytes, nicht Zeichen: „ü" und „ä" zählen zwei; beide Benutzer zusammen.
    assert teile["cache"]["bytes"] == bestand["texte"]
    assert teile["index"]["bytes"] > 0
    # Die bisherigen Teile bleiben, in derselben Reihenfolge, die Anteile gleich hinter der Datenbank.
    schluessel = [teil["key"] for teil in klient.get(KARTE).json()["parts"]]
    assert schluessel[:3] == ["database", "index", "cache"]
    assert "attachments" not in schluessel or schluessel.index("attachments") > 2


def test_die_anteile_zaehlen_nicht_zur_summe(klient, bestand):
    antwort = klient.get(KARTE).json()
    ohne_anteile = sum(teil["bytes"] for teil in antwort["parts"] if teil["key"] not in ("index", "cache"))
    assert {"index", "cache"} <= {teil["key"] for teil in antwort["parts"]}
    assert antwort["used"] == ohne_anteile


def test_mehr_text_macht_index_und_zwischenspeicher_groesser(klient, db, bestand):
    vorher = _teile(klient.get(KARTE))
    betreiber = db.query(Benutzer).filter_by(benutzername="betreiber").one()
    konto = db.query(Konto).filter_by(adresse="ich@example.org").one()
    ordner = db.query(Ordner).filter_by(konto_id=konto.id).one()
    neu = " ".join(f"wort{n}" for n in range(400))
    _mail(db, betreiber, konto, ordner, 99, neu)
    nexsicherung.space.forget()
    nachher = _teile(klient.get(KARTE))
    assert nachher["cache"]["bytes"] == vorher["cache"]["bytes"] + len(neu.encode())
    assert nachher["index"]["bytes"] > vorher["index"]["bytes"]


def test_ein_gewoehnlicher_benutzer_sieht_die_karte_nicht(klient, zweiter_klient, bestand):
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", bestand["geheimnis"])
    antwort = zweiter_klient.get(KARTE)
    assert antwort.status_code == 403
    assert "parts" not in antwort.text


def test_die_anteile_sind_nie_groesser_als_die_datenbank(klient, monkeypatch):
    """Auch wenn die Dateien gerade kleiner gemessen werden als ihr Inhalt (WAL eben zurückgeschrieben)."""
    monkeypatch.setattr(nexsicherung.space, "measure", lambda *_a, **_k: [Part("database", 1000), Part("backups", 7)])
    monkeypatch.setattr(sicherung_haken, "_davon_in_der_datenbank", lambda: [("index", 600), ("cache", 900)])
    teile = {teil.key: teil for teil in sicherung_haken.Haken().parts()}
    assert teile["index"].bytes + teile["cache"].bytes <= teile["database"].bytes
    assert teile["index"].bytes == 600 and teile["cache"].bytes == 400
    assert teile["backups"].bytes == 7


def test_geht_das_zaehlen_schief_bleibt_die_karte_wie_bisher(klient, monkeypatch):
    monkeypatch.setattr(nexsicherung.space, "measure", lambda *_a, **_k: [Part("database", 1000)])
    monkeypatch.setattr(sicherung_haken, "_davon_in_der_datenbank", lambda: [])
    assert [teil.key for teil in sicherung_haken.Haken().parts()] == ["database"]


def test_die_karte_fragt_die_datenbank_nur_wenige_male(klient, db, bestand):
    """Wächter gegen einen späteren Durchlauf je Mail: die Zahl der Abfragen hängt nicht am Bestand."""
    def zaehlen() -> int:
        abfragen: list[str] = []

        def mitschreiben(_conn, _cursor, statement, *_rest):
            abfragen.append(statement)

        event.listen(engine, "before_cursor_execute", mitschreiben)
        try:
            sicherung_haken._davon_in_der_datenbank()
        finally:
            event.remove(engine, "before_cursor_execute", mitschreiben)
        return len(abfragen)

    wenig = zaehlen()
    betreiber = db.query(Benutzer).filter_by(benutzername="betreiber").one()
    konto = db.query(Konto).filter_by(adresse="ich@example.org").one()
    ordner = db.query(Ordner).filter_by(konto_id=konto.id).one()
    for uid in range(100, 140):
        _mail(db, betreiber, konto, ordner, uid, f"Text {uid}")
    assert wenig <= 4
    assert zaehlen() == wenig
