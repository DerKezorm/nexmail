"""Die Suche.

⚠️ **Zwei Dinge machen eine Suche unbrauchbar**, und beide sind still:

1. Sie findet die Mail eines **anderen Benutzers**. Der Volltextindex kennt
   keine Benutzer — die Einschränkung muss ausdrücklich davor.
2. Sie **stürzt an einem Bindestrich ab**. „Mayer-Schulz" ist für FTS5 Syntax,
   nicht Text, und der Fehler kommt als Serverfehler zurück.

Dazu die Falle mit den Auslösern: Der Index wird von SQLite gepflegt, nicht von
Python. Wenn ein Auslöser fehlt oder falsch hängt, findet die Suche zu wenig,
ohne dass irgendwo etwas rot wird.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.db import engine
from app.models import Benutzer, Konto, Nachricht, Ordner, neue_id
from app.services import benutzer as benutzerdienst, suche
from conftest import zweiten_benutzer_anlegen


@pytest.fixture
def person(db) -> Benutzer:
    return benutzerdienst.anlegen(db, "betreiber", "sehr-geheim-123")


def _postfach(db, person: Benutzer, adresse: str = "ich@example.org") -> tuple[Konto, Ordner]:
    konto = Konto(
        id=neue_id(),
        benutzer_id=person.id,
        anzeigename="Ich",
        adresse=adresse,
        imap_server="imap.example.org",
        imap_port=993,
        imap_sicherheit="ssl",
        imap_benutzer=adresse,
        smtp_server="smtp.example.org",
        smtp_port=465,
        smtp_sicherheit="ssl",
        smtp_benutzer=adresse,
    )
    db.add(konto)
    db.flush()
    ordner = Ordner(konto_id=konto.id, pfad="INBOX", name="INBOX", rolle="posteingang")
    db.add(ordner)
    db.commit()
    return konto, ordner


def _mail(
    db,
    person: Benutzer,
    konto: Konto,
    ordner: Ordner,
    uid: int,
    betreff: str,
    von_name: str = "Absender",
    von_adresse: str = "wer@example.org",
    text_: str = "",
    anreisser: str = "",
) -> Nachricht:
    n = Nachricht(
        benutzer_id=person.id,
        konto_id=konto.id,
        ordner_id=ordner.id,
        uid=uid,
        betreff=betreff,
        von_name=von_name,
        von_adresse=von_adresse,
        anreisser=anreisser,
        koerper_text=text_,
        datum=datetime.now(timezone.utc) - timedelta(minutes=uid),
    )
    db.add(n)
    db.commit()
    return n


@pytest.fixture
def postfach(db, person):
    konto, ordner = _postfach(db, person)
    _mail(db, person, konto, ordner, 1, "Rechnung März", von_name="Müller")
    _mail(db, person, konto, ordner, 2, "Angebot Dachdecker", von_adresse="dach@example.org")
    _mail(db, person, konto, ordner, 3, "Urlaubsfotos", anreisser="Grüße vom Gardasee")
    return person, konto, ordner


# --- Was gefunden werden muss -------------------------------------------- #


def test_findet_ueber_den_betreff(db, postfach):
    person, _, _ = postfach
    treffer = suche.suchen(db, person, "Rechnung")
    assert [n.betreff for n in treffer] == ["Rechnung März"]


def test_findet_ueber_den_absender(db, postfach):
    person, _, _ = postfach
    assert len(suche.suchen(db, person, "dach@example.org")) == 1


def test_findet_im_anreisser(db, postfach):
    """Der Anreißer steht immer da — auch bei Mails, deren Text nie geholt wurde."""
    person, _, _ = postfach
    assert len(suche.suchen(db, person, "Gardasee")) == 1


def test_umlaute_muessen_nicht_getippt_werden(db, postfach):
    """⚠️ „Muller" findet „Müller". Sonst scheitert die Suche im deutschen Alltag."""
    person, _, _ = postfach
    assert len(suche.suchen(db, person, "Muller")) == 1
    assert len(suche.suchen(db, person, "Müller")) == 1


def test_wortanfang_genuegt(db, postfach):
    """Wer „rech" tippt, meint „Rechnung" — so verhält sich jedes Suchfeld."""
    person, _, _ = postfach
    assert len(suche.suchen(db, person, "rech")) == 1


@pytest.fixture
def mit_eszett(db, person):
    konto, ordner = _postfach(db, person)
    _mail(db, person, konto, ordner, 1, "Neue Adresse: Hauptstraße 5")
    _mail(db, person, konto, ordner, 2, "Termin in der Bahnhofstrasse")
    _mail(db, person, konto, ordner, 3, "Grüße aus der Großstadt")
    _mail(db, person, konto, ordner, 4, "Die Maße des Tischs")
    return person


@pytest.mark.parametrize(
    "eingabe, betreffe",
    [
        ("Hauptstrasse", {"Neue Adresse: Hauptstraße 5"}),
        ("HAUPTSTRASSE", {"Neue Adresse: Hauptstraße 5"}),
        ("hauptstraße", {"Neue Adresse: Hauptstraße 5"}),
        ("Bahnhofstraße", {"Termin in der Bahnhofstrasse"}),
        ("BAHNHOFSTRAẞE", {"Termin in der Bahnhofstrasse"}),
        ("grossstadt", {"Grüße aus der Großstadt"}),
        ("Grüsse", {"Grüße aus der Großstadt"}),
        ("grüße", {"Grüße aus der Großstadt"}),
        ("Masse", {"Die Maße des Tischs"}),
        ("masse des", {"Die Maße des Tischs"}),
        # Der Wortanfang beim letzten Wort bleibt: „Hauptstr“ meint die Straße.
        ("Adresse Hauptstr", {"Neue Adresse: Hauptstraße 5"}),
        ("Strasse Termin", set()),
    ],
)
def test_ss_und_eszett_finden_einander(db, mit_eszett, eingabe, betreffe):
    """„Strasse“ findet „Straße“ und umgekehrt, in jeder Schreibung; ein ganzes Wort bleibt ein ganzes Wort
    („Strasse“ allein ist nicht „Bahnhofstrasse“)."""
    assert {n.betreff for n in suche.suchen(db, mit_eszett, eingabe)} == betreffe


def test_die_varianten_bleiben_gedeckelt():
    """Ein Wort mit vielen ``ss`` macht keine Anfrage mit Tausenden Varianten."""
    begriff = suche.begriff_bauen("s" * 40)
    assert begriff.count(" OR ") < 20
    assert suche.begriff_bauen("Rechnung März") == '"Rechnung" "März"*'


# --- Was nicht umfallen darf --------------------------------------------- #


@pytest.mark.parametrize(
    "eingabe",
    ["Mayer-Schulz", '"Angebot"', "was?!", "^hoch", "a*b", "(klammer)", "[eckig]", "-", '"'],
)
def test_sonderzeichen_werfen_die_suche_nicht_um(db, postfach, eingabe):
    """⚠️ Für FTS5 ist das Syntax, nicht Text. Roh eingesetzt gibt es einen 500er."""
    person, _, _ = postfach
    suche.suchen(db, person, eingabe)  # kein Fehler ist das Ergebnis


def test_leere_eingabe_gibt_nichts_statt_alles(db, postfach):
    person, _, _ = postfach
    assert suche.suchen(db, person, "   ") == []


# --- Trennung ------------------------------------------------------------- #


def test_die_suche_findet_nie_die_post_des_anderen(db, postfach):
    """⚠️ **Der wichtigste Test der Datei.**

    Der Volltextindex geht über die ganze Tabelle und kennt keine Benutzer.
    Ohne die ausdrückliche Einschränkung liefert eine Suche nach einem
    Allerweltswort die Mails aller Benutzer.
    """
    person, _, _ = postfach
    anderer, _ = zweiten_benutzer_anlegen(db)
    konto2, ordner2 = _postfach(db, anderer, "anderer@example.org")
    _mail(db, anderer, konto2, ordner2, 1, "Rechnung März", von_name="Müller")

    meine = suche.suchen(db, person, "Rechnung")
    seine = suche.suchen(db, anderer, "Rechnung")

    assert len(meine) == 1
    assert len(seine) == 1
    assert meine[0].id != seine[0].id
    assert all(n.benutzer_id == person.id for n in meine)


# --- Bereiche -------------------------------------------------------------- #


def test_bereich_ordner_schraenkt_ein(db, postfach):
    person, konto, ordner = postfach
    zweiter = Ordner(konto_id=konto.id, pfad="Archiv", name="Archiv", rolle="archiv")
    db.add(zweiter)
    db.commit()
    _mail(db, person, konto, zweiter, 9, "Rechnung April")

    assert len(suche.suchen(db, person, "Rechnung", bereich="alle")) == 2
    assert len(suche.suchen(db, person, "Rechnung", bereich="ordner", ordner_id=ordner.id)) == 1


def test_bereich_postfach_schraenkt_ein(db, postfach):
    person, konto, _ = postfach
    konto2, ordner2 = _postfach(db, person, "zweites@example.org")
    _mail(db, person, konto2, ordner2, 1, "Rechnung Mai")

    assert len(suche.suchen(db, person, "Rechnung", bereich="alle")) == 2
    treffer = suche.suchen(db, person, "Rechnung", bereich="postfach", konto_id=konto.id)
    assert len(treffer) == 1


# --- Die Auslöser ---------------------------------------------------------- #


def test_ein_nachgeholter_text_wird_auffindbar(db, postfach):
    """⚠️ Texte kommen erst beim Öffnen. Ohne Änderungs-Auslöser blieben sie unsichtbar."""
    person, konto, ordner = postfach
    n = _mail(db, person, konto, ordner, 5, "Ohne Text")

    assert suche.suchen(db, person, "Hebebuehne") == []

    n.koerper_text = "Die Hebebuehne steht bereit."
    db.commit()

    assert len(suche.suchen(db, person, "Hebebuehne")) == 1


def test_gelesen_setzen_laesst_den_index_heil(db, postfach):
    """Der Änderungs-Auslöser hängt an einer Spaltenliste — er darf hier nicht feuern.

    Geprüft wird die Folge, nicht die Innerei: Nach dem Markieren muss dieselbe
    Suche noch dasselbe finden.
    """
    person, konto, ordner = postfach
    for n in db.query(Nachricht).all():
        n.gelesen = True
    db.commit()

    assert len(suche.suchen(db, person, "Rechnung")) == 1


def test_geloeschte_verschwinden_aus_dem_index(db, postfach):
    person, _, _ = postfach
    db.query(Nachricht).filter(Nachricht.betreff == "Rechnung März").delete()
    db.commit()

    assert suche.suchen(db, person, "Rechnung") == []


def test_index_laesst_sich_neu_bauen(db, postfach):
    """Nach einer Wiederherstellung ist das der einzige Weg zurück zur Suche.

    ⚠️ Die Sicherung bringt ``nachricht`` mit, aber kein Auslöser hat dabei
    gefeuert. Der Index ist dann leer, und die Suche findet nichts.
    """
    person, _, _ = postfach
    with engine.begin() as v:
        v.execute(text("INSERT INTO nachricht_fts(nachricht_fts) VALUES ('delete-all')"))

    assert suche.suchen(db, person, "Rechnung") == []

    suche.neu_aufbauen(db)

    assert len(suche.suchen(db, person, "Rechnung")) == 1


def test_ein_leerer_index_wird_beim_start_gefuellt(db, postfach):
    """⚠️ **Beim ersten Lauf genau so aufgefallen.**

    Der Index kam mit einem Update dazu, die Nachrichten waren älter — die
    Auslöser hatten für sie nie gefeuert. Die Suche fand null und sagte dazu
    nichts.
    """
    person, _, _ = postfach
    with engine.begin() as v:
        v.execute(text("INSERT INTO nachricht_fts(nachricht_fts) VALUES ('delete-all')"))
        v.execute(text("DELETE FROM einstellung WHERE schluessel = 'suche_index'"))
    assert suche.suchen(db, person, "Rechnung") == []

    # Das ist, was beim Start passiert.
    suche.schema_anlegen(engine)

    assert len(suche.suchen(db, person, "Rechnung")) == 1


def test_ein_gefuellter_index_wird_beim_start_nicht_neu_gebaut(db, postfach):
    """Sonst kostet jeder Neustart bei 250.000 Nachrichten spürbar Zeit."""
    person, konto, ordner = postfach
    # Eine Zeile am Index vorbei entfernen: Wird neu gebaut, ist sie weg.
    with engine.begin() as v:
        v.execute(text("INSERT INTO nachricht_fts(nachricht_fts, rowid, betreff, von_name, von_adresse, anreisser, koerper_text) VALUES ('delete', (SELECT id FROM nachricht WHERE betreff='Rechnung März'), 'Rechnung März', 'Müller', 'wer@example.org', '', '')"))

    suche.schema_anlegen(engine)

    # Nicht neu gebaut - der Eintrag fehlt weiterhin.
    assert suche.suchen(db, person, "Rechnung") == []


def test_der_index_waechst_beim_loeschen_und_das_verdichten_holt_es_zurueck(db, postfach):
    """⚠️ **Ein Löschen macht den Volltextindex größer, nicht kleiner.**

    FTS5 trägt die Löschung als eigenen Eintrag nach; die alten Segmente
    bleiben stehen, bis sie jemand zusammenschiebt. Am 03.09.2026 an `data-dev`
    gemessen: Nach dem Löschen aller 2.717 Nachrichten war `nachricht_fts_data`
    von 492.588 auf 497.759 Byte **gewachsen**. Erst `optimize` holte es auf
    30 Byte herunter — rund 291 Byte toter Index je gelöschter Nachricht.

    Gemessen wird die Größe des Indexspeichers, nicht die Laufzeit.
    """
    from sqlalchemy import text as _text

    from app.services import suche

    person, konto, ordner = postfach
    for i in range(60):
        db.add(
            Nachricht(
                benutzer_id=person.id, konto_id=konto.id, ordner_id=ordner.id, uid=1000 + i,
                betreff=f"Quartalsbericht {i} Rechnung Angebot", von_adresse="wer@example.org",
                von_name="Wer", anreisser="Ein längerer Anreißer mit vielen Wörtern darin.",
                datum=datetime.now(timezone.utc),
            )
        )
    db.commit()

    def indexgroesse() -> int:
        return db.execute(
            _text("select coalesce(sum(length(block)), 0) from nachricht_fts_data")
        ).scalar_one()

    nach_dem_fuellen = indexgroesse()
    assert nach_dem_fuellen > 0, "Der Index ist leer — dann prüft der Test nichts."

    db.execute(_text("delete from nachricht"))
    db.commit()
    nach_dem_loeschen = indexgroesse()

    suche.index_verdichten(db)
    nach_dem_verdichten = indexgroesse()

    assert nach_dem_verdichten < nach_dem_loeschen, (
        f"Verdichten hat nichts gebracht: {nach_dem_loeschen} -> {nach_dem_verdichten} Byte."
    )


# --- Den Index neu bauen: nur der Betreiber, ein Lauf zur Zeit (20.12.2026) -----------------------------------------


def test_den_index_baut_nur_der_betreiber_neu(klient, zweiter_klient, db):
    from conftest import anmelden, einrichten

    einrichten(klient)
    _, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)

    fremd = zweiter_klient.post("/api/suche/index-neu-bauen")
    assert fremd.status_code == 403
    assert fremd.json()["detail"] == "nur_betreiber"
    assert "nachrichten" not in fremd.text

    eigen = klient.post("/api/suche/index-neu-bauen")
    assert eigen.status_code == 200, eigen.text
    assert eigen.json() == {"nachrichten": 0}


def test_ein_zweiter_neubau_waehrend_des_ersten_bekommt_409(klient, monkeypatch):
    """Der erste Lauf hält die Sperre; der zweite wartet nicht dahinter, sondern hört es gleich."""
    from conftest import einrichten

    einrichten(klient)
    gerufen = []
    monkeypatch.setattr(suche, "neu_aufbauen", lambda db: gerufen.append(1) or 0)
    assert suche.NEUBAU.acquire(blocking=False)
    try:
        antwort = klient.post("/api/suche/index-neu-bauen")
    finally:
        suche.NEUBAU.release()
    assert antwort.status_code == 409
    assert antwort.json()["detail"] == "index_neubau_laeuft"
    assert gerufen == []
    # Danach geht es wieder: die Sperre bleibt nicht hängen.
    assert klient.post("/api/suche/index-neu-bauen").status_code == 200
    assert klient.post("/api/suche/index-neu-bauen").status_code == 200
    assert gerufen == [1, 1]


def test_das_suchfeld_nimmt_so_viele_zeichen_wie_der_server():
    """⚠️ Darüber antwortete der Server mit 422, und die Oberfläche zeigte
    „nichts gefunden“ (20.12.2026). Beide Grenzen bleiben aneinander."""
    import re
    from pathlib import Path

    from app.routers.suche import Suchwunsch

    grenze = next(m.max_length for m in Suchwunsch.model_fields["text"].metadata if hasattr(m, "max_length"))
    datei = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Kopfleiste.tsx"
    treffer = re.search(r"export const SUCHE_MAX = (\d+)", datei.read_text(encoding="utf-8"))
    assert treffer, "SUCHE_MAX fehlt in Kopfleiste.tsx"
    assert int(treffer.group(1)) == grenze
