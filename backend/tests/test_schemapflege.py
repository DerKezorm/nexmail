"""Die Schemapflege beim Start: Tabellen, Spalten - und Indizes.

⚠️ **Indizes waren die Luecke, und sie war unsichtbar.**
``Base.metadata.create_all`` legt einen Index nur zusammen mit einer NEUEN
Tabelle an. Steht die Tabelle schon, sieht es sie nicht an. Ein Index, der
spaeter zu ``models.py`` dazukommt, entsteht damit auf einer frischen
Installation und auf keiner gewachsenen - also genau dort nicht, wo er
gebraucht wird. Nichts meldet einen Fehler; die Anwendung wird nur langsam.

Am 03.09.2026 belegt: ``models.py`` deklariert ``betreff_kern`` mit
``index=True``, in der gewachsenen ``data-dev/nexmail.db`` fehlte
``ix_nachricht_betreff_kern``.
"""

from __future__ import annotations

import logging
import warnings

import shutil
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal, _einstellungen, _fehlende_indizes, _kontakt_umbauen, engine, init_db
from app.models import Base, Kontakt


def _indizes(tabelle: str) -> set[str]:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Skipped unsupported reflection of expression-based index")
        return {i["name"] for i in inspect(engine).get_indexes(tabelle)}


def test_ein_fehlender_index_wird_beim_start_nachgelegt():
    """Der Fall aus dem Betrieb: Spalte da, Index nicht."""
    assert "ix_nachricht_betreff_kern" in _indizes("nachricht")

    with engine.begin() as verbindung:
        verbindung.execute(text("DROP INDEX ix_nachricht_betreff_kern"))
    assert "ix_nachricht_betreff_kern" not in _indizes("nachricht")

    init_db()

    assert "ix_nachricht_betreff_kern" in _indizes("nachricht"), (
        "Die Schemapflege hat den fehlenden Index nicht nachgelegt."
    )


def test_ein_zweiter_start_legt_nichts_noch_einmal_an():
    """⚠️ **Sonst waere jeder Start ein Indexbau.**

    Der Teilindex ``ix_nachricht_ungelesen`` traegt ein ``sqlite_where``. Wer
    ihn beim Vergleich nicht wiedererkennt, legt ihn bei jedem Hochfahren neu
    an - auf einer grossen Tabelle sind das Sekunden bei jedem Start, und der
    Grund stuende nirgends.
    """
    assert "ix_nachricht_ungelesen" in _indizes("nachricht")
    assert _fehlende_indizes() == [], (
        "Direkt nach init_db() gilt noch etwas als fehlend: "
        + ", ".join(_fehlende_indizes())
    )


def test_jeder_index_aus_dem_modell_steht_wirklich_in_der_datenbank():
    """Die Bodenschwelle: Der Test muss ueberhaupt etwas angesehen haben.

    ⚠️ Ohne die untere Grenze bestuende er auch dann, wenn das Modell
    gar keine Indizes mehr deklariert - und genau dann waere er wertlos.
    """
    gezaehlt = 0
    pruefer = inspect(engine)
    vorhandene = set(pruefer.get_table_names())
    for tabelle in Base.metadata.sorted_tables:
        if tabelle.name not in vorhandene:
            continue
        with warnings.catch_warnings():
            # Der Index auf ``lower(benutzername)`` (Kontenmodul) ist ein Ausdrucksindex; SQLAlchemy kann ihn nicht lesen.
            warnings.filterwarnings("ignore", message="Skipped unsupported reflection of expression-based index")
            da = {i["name"] for i in pruefer.get_indexes(tabelle.name)}
        for index in tabelle.indexes:
            gezaehlt += 1
            assert index.name in da, f"{index.name} fehlt in {tabelle.name}."
    assert gezaehlt >= 20, f"Nur {gezaehlt} Indizes angesehen - da stimmt etwas nicht."


def test_das_ankunftsdatum_wird_genau_einmal_nachgetragen(klient, db):
    """⚠️ **Und danach nie wieder über die ganze Tabelle.**

    Die Spalte ``angekommen`` kam nach den ersten Abgleichen dazu; Zeilen davor
    stehen auf NULL, und das Papierkorb-Aufräumen misst daran die Verweildauer.
    Nachgetragen werden muss das, aber genau einmal: Ohne Marke lief bei jedem
    Hochfahren ein ``UPDATE ... WHERE angekommen IS NULL`` über die ganze
    Tabelle, auch wenn es null Zeilen trifft. Es gibt keinen Index auf
    ``angekommen``; gemessen 327 ms bei 250.000 Zeilen, bei jedem Start.
    """
    from app.db import einstellung_lesen

    assert einstellung_lesen(db, "ankunft_nachgetragen") == "1", (
        "Der Start hat die Marke nicht gesetzt — dann läuft der Scan wieder bei jedem Mal."
    )


# --- Der Umbau der Kontakttabelle ------------------------------------------ #
#
# ⚠️ **Der erste Umbau, den die Schemapflege selbst macht.** Bis zum
# 05.09.2026 legte sie nur an. ``kontakt.adresse`` darf seither leer sein, und
# die alte Tabellenbedingung ``UNIQUE (benutzer_id, adresse)`` liesse je
# Benutzer genau EINEN Kontakt ohne Adresse zu. SQLite kann sie nicht loeschen;
# die Tabelle wird neu angelegt und umkopiert.

#: Die Tabelle, wie sie bis zum 04.09.2026 angelegt wurde: ohne die
#: CardDAV-Spalten, mit der Tabellenbedingung auf der Adresse. Woertlich aus
#: einer gewachsenen Entwicklungsdatenbank.
ALTE_KONTAKTTABELLE = (
    "CREATE TABLE kontakt (id INTEGER NOT NULL, benutzer_id VARCHAR(32) NOT NULL, "
    "name VARCHAR(320) NOT NULL, adresse VARCHAR(320) NOT NULL, firma VARCHAR(320) NOT NULL, "
    "telefon VARCHAR(120) NOT NULL, notiz TEXT NOT NULL, quelle VARCHAR(16) NOT NULL, "
    "verwendet INTEGER NOT NULL, angelegt DATETIME NOT NULL, PRIMARY KEY (id), "
    "CONSTRAINT uq_kontakt_adresse UNIQUE (benutzer_id, adresse))"
)


def _alte_kontakttabelle(zeilen: list[tuple[str, str, str]]) -> None:
    with engine.begin() as verbindung:
        verbindung.execute(text("DROP TABLE kontakt"))
        verbindung.execute(text(ALTE_KONTAKTTABELLE))
        verbindung.execute(text("CREATE INDEX ix_kontakt_name ON kontakt (benutzer_id, name)"))
        verbindung.execute(text("CREATE INDEX ix_kontakt_benutzer_id ON kontakt (benutzer_id)"))
        for benutzer, name, adresse in zeilen:
            verbindung.execute(
                text(
                    "INSERT INTO kontakt (benutzer_id, name, adresse, firma, telefon, notiz, "
                    "quelle, verwendet, angelegt) VALUES (:b, :n, :a, '', '', '', 'hand', 3, "
                    "'2026-09-01 10:00:00')"
                ),
                {"b": benutzer, "n": name, "a": adresse},
            )


def _anlage(tabelle: str) -> str:
    with engine.connect() as verbindung:
        return (
            verbindung.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"),
                {"t": tabelle},
            ).scalar()
            or ""
        )


def test_die_kontakttabelle_wird_beim_start_umgebaut():
    """⚠️ **Der Fall beim Update.** Die Zeilen bleiben mit ihren Werten, die
    neuen Spalten tragen ihre Vorgabe statt NULL, zwei Kontakte ohne Adresse
    stehen nebeneinander, und eine gefuellte Adresse gibt es weiterhin nur
    einmal."""
    _alte_kontakttabelle([("u1", "Anna", "anna@example.org"), ("u1", "Bernd", "bernd@example.org")])
    assert "UNIQUE" in _anlage("kontakt")

    init_db()

    assert "UNIQUE" not in _anlage("kontakt").upper()
    with SessionLocal() as db:
        alle = db.query(Kontakt).order_by(Kontakt.name).all()
        assert [(k.name, k.adresse, k.verwendet) for k in alle] == [
            ("Anna", "anna@example.org", 3),
            ("Bernd", "bernd@example.org", 3),
        ]
        assert alle[0].roh == "" and alle[0].href == "" and alle[0].schmutzig is False

        db.add_all([Kontakt(benutzer_id="u1", name="Werkstatt"), Kontakt(benutzer_id="u1", name="Oma")])
        db.commit()
        assert db.query(Kontakt).filter(Kontakt.adresse == "").count() == 2

        db.add(Kontakt(benutzer_id="u1", name="Anna II", adresse="anna@example.org"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    # Jeder Index des Modells steht an der neuen Tabelle, nicht an der alten.
    assert {i.name for i in Kontakt.__table__.indexes} <= _indizes("kontakt")


def test_der_umbau_laeuft_nur_einmal():
    """⚠️ Sonst waere jeder Start ein Umbau samt Ruecksetzpunkt, und nach
    fuenf Starts bestuende die Liste der Ruecksetzpunkte nur noch daraus."""
    _alte_kontakttabelle([("u1", "Anna", "anna@example.org")])
    init_db()

    assert _kontakt_umbauen() is False
    with SessionLocal() as db:
        assert db.query(Kontakt).count() == 1


def test_vor_dem_umbau_liegt_ein_ruecksetzpunkt_mit_dem_alten_stand():
    """Geht der Umbau schief, muss der Stand von DAVOR greifbar sein.

    ⚠️ **Mit den Zeilen, nicht nur mit der Tabelle.** Frisch geschriebene
    Zeilen liegen im WAL, und eine Kopie der Hauptdatei allein hat sie nicht;
    SQLites Sicherung liest beides.
    """
    _alte_kontakttabelle([("u1", "Anna", "anna@example.org")])
    ordner = _einstellungen.data_dir / "sicherungen"
    vorher = set(ordner.glob("*.db")) if ordner.is_dir() else set()

    init_db()

    neu = set(ordner.glob("*.db")) - vorher
    assert len(neu) == 1
    kopie = sqlite3.connect(neu.pop())
    try:
        alt = kopie.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'kontakt'"
        ).fetchone()[0]
        assert "UNIQUE" in alt
        assert kopie.execute("SELECT count(*) FROM kontakt").fetchone()[0] == 1
    finally:
        kopie.close()


def test_der_ruecksetzpunkt_ist_keine_dateikopie(monkeypatch):
    """⚠️ **Eine Dateikopie der offenen Datenbank nimmt der App die Sperren.**

    Unter Linux löscht das Schließen irgendeines Griffs auf die Datei alle
    Sperren des Prozesses. Das nächste fremde Programm, das nur liest, hält sich
    danach für den Letzten und räumt ``-wal`` und ``-shm`` weg. Die App schreibt
    weiter in die gelöschte Datei, und jede neue Verbindung endet mit „disk I/O
    error". So stand docker-live am 01.11.2026. Unter Windows gibt es diese
    Sperren nicht, deshalb wird hier der Griff selbst verboten.
    """
    import shutil

    from app import db as datenbank

    def verboten(*_a, **_k):
        raise AssertionError("Die offene Datenbank wurde als Datei kopiert.")

    monkeypatch.setattr(shutil, "copy2", verboten)
    monkeypatch.setattr(shutil, "copy", verboten)
    monkeypatch.setattr(shutil, "copyfile", verboten)

    datenbank._sichern()


# --- Kennungen nie zweimal: der Umbau des Bestands ------------------------- #
#
# ⚠️ Seit 20.12.2026 traegt jede ganzzahlige Kennung ``AUTOINCREMENT``
# (``models.Base``). Ohne das gab SQLite nach dem Loeschen der hoechsten Zeile
# deren Kennung an die naechste neue. Eine bestehende Datenbank wird beim Start
# einmal umgebaut (``umbau.nachruesten``).

#: ``sqlite_master`` einer frischen 0.40.3, also genau das, was beim Update vorliegt.
SCHEMA_0403 = Path(__file__).parent / "daten" / "schema-0.40.3.sql"


def _bestand_von_0403() -> None:
    """Die Datenbank durch eine im Zustand von 0.40.3 ersetzen, mit Luecken und geloeschten hoechsten Zeilen.

    Nachrichten 1, 2, 5, 7 und 9, die 9 ist geloescht; Ordner 1 bis 3, der 3 ist geloescht; Kontakte 1 bis 4, der
    4 ist geloescht, seine Zuordnung zur Gruppe blieb stehen. Dazu ein Index und ein Ausloeser von Hand. Eingefuegt wird ueber das ORM, wie die alte Fassung es
    tat; die Ausloeser der alten Fassung schreiben Volltextindex und Aenderungsliste.
    """
    from app.models import Anhang, Aufgabe, Benutzer, Konto, Kontaktgruppe, KontaktgruppeMitglied, Nachricht, Ordner
    from app.services import suche

    engine.dispose()
    pfad = _einstellungen.db_path
    for rest in ("", "-wal", "-shm"):
        Path(str(pfad) + rest).unlink(missing_ok=True)
    roh = sqlite3.connect(pfad)
    try:
        roh.executescript(SCHEMA_0403.read_text(encoding="utf-8"))
        roh.execute("INSERT INTO einstellung (schluessel, wert) VALUES ('suche_index', ?)", (suche.KENNUNG,))
        roh.commit()
    finally:
        roh.close()
    assert "AUTOINCREMENT" not in _anlage("nachricht").upper()

    with SessionLocal() as db:
        person = Benutzer(benutzername="anna", anzeigename="Anna", passwort_hash="x")
        db.add(person)
        db.flush()
        konto = Konto(
            benutzer_id=person.id, anzeigename="Privat", adresse="anna@example.com",
            imap_server="imap.example.com", imap_benutzer="anna", smtp_server="smtp.example.com",
            smtp_benutzer="anna",
        )
        db.add(konto)
        db.flush()
        for kennung, pfad_ in ((1, "INBOX"), (2, "Archiv"), (3, "Alt")):
            db.add(Ordner(id=kennung, konto_id=konto.id, pfad=pfad_, name=pfad_))
        db.flush()
        for kennung in (1, 2, 5, 7, 9):
            db.add(Nachricht(
                id=kennung, benutzer_id=person.id, konto_id=konto.id, ordner_id=1 if kennung < 9 else 3,
                uid=kennung, betreff=f"Rechnung {kennung}", von_adresse="post@example.org",
                message_id=f"<m{kennung}@example.org>", koerper_text=f"Betrag {kennung} Euro",
            ))
        db.flush()
        db.add(Anhang(nachricht_id=5, dateiname="rechnung.pdf", groesse=10))
        db.add(Aufgabe(benutzer_id=person.id, konto_id=konto.id, nachricht_id=7, message_id="<m7@example.org>"))
        for kennung in (1, 2, 3, 4):
            db.add(Kontakt(id=kennung, benutzer_id=person.id, name=f"K{kennung}", adresse=f"k{kennung}@example.org"))
        db.add(Kontaktgruppe(id=1, benutzer_id=person.id, name="Verein"))
        db.add(KontaktgruppeMitglied(benutzer_id=person.id, gruppe_id=1, kontakt_id=4))
        db.commit()
    with engine.begin() as verbindung:
        # Wie der Abgleich: an der ORM-Schicht vorbei.
        verbindung.execute(text("DELETE FROM nachricht WHERE id = 9"))
        verbindung.execute(text("DELETE FROM ordner WHERE id = 3"))
        verbindung.execute(text("DELETE FROM kontakt WHERE id = 4"))
        # Von Hand angelegt, nicht aus dem Modell: Auch das muss den Umbau ueberstehen.
        verbindung.execute(text("CREATE INDEX von_hand_absender ON nachricht (von_adresse)"))
        verbindung.execute(text(
            "CREATE TRIGGER von_hand_zaehler AFTER INSERT ON nachricht BEGIN "
            "UPDATE einstellung SET wert = wert + 1 WHERE schluessel = 'von_hand'; END"
        ))
    engine.dispose()


def _stand() -> dict:
    """Alles, was der Umbau nicht aendern darf: Zeilen, Indizes, Ausloeser, Suchtreffer."""
    roh = sqlite3.connect(_einstellungen.db_path)
    roh.row_factory = sqlite3.Row
    try:
        stand: dict = {}
        for (name,) in roh.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT LIKE 'nachricht_fts%' ORDER BY name"
        ).fetchall():
            stand[f"zeilen:{name}"] = sorted(
                (tuple(sorted(dict(z).items(), key=lambda p: p[0])) for z in roh.execute(f'SELECT * FROM "{name}"')),
                key=repr,
            )
        stand["indizes"] = dict(roh.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
        ).fetchall())
        stand["ausloeser"] = dict(roh.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall())
        stand["suche"] = [z[0] for z in roh.execute(
            "SELECT rowid FROM nachricht_fts WHERE nachricht_fts MATCH 'Betrag' ORDER BY rowid"
        )]
        return stand
    finally:
        roh.close()


def _ohne_autoincrement_in_sqlite() -> list[str]:
    with engine.connect() as verbindung:
        anlagen = dict(verbindung.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")).all())
    return sorted(
        t.name for t in Base.metadata.sorted_tables
        if t.dialect_options["sqlite"].get("autoincrement") and "AUTOINCREMENT" not in anlagen[t.name].upper()
    )


def test_ein_bestand_von_0403_wird_beim_start_umgebaut_und_behaelt_alles():
    _bestand_von_0403()
    vorher = _stand()
    assert vorher["suche"] == [1, 2, 5, 7]
    assert _ohne_autoincrement_in_sqlite()

    init_db()

    assert _ohne_autoincrement_in_sqlite() == []
    nachher = _stand()
    assert nachher["suche"] == vorher["suche"]
    assert nachher["ausloeser"] == vorher["ausloeser"]
    # Dazu kommt genau der Teilindex, der die alte Tabellenbedingung der Aufgaben ersetzt (20.12.2026).
    assert {n: q for n, q in nachher["indizes"].items() if n != "uq_aufgabe_mail"} == vorher["indizes"]
    assert "uq_aufgabe_mail" in nachher["indizes"]
    for schluessel, zeilen in vorher.items():
        # Einstellungen und den Datenschluessel schreibt jeder erste Start.
        if schluessel.startswith("zeilen:") and schluessel not in ("zeilen:einstellung", "zeilen:geheimnis"):
            assert nachher[schluessel] == zeilen, schluessel
    with engine.connect() as verbindung:
        assert verbindung.execute(text("PRAGMA foreign_key_check")).all() == []
        # Der Volltextindex passt zu seiner Tabelle, ohne neu gebaut worden zu sein.
        verbindung.execute(text("INSERT INTO nachricht_fts(nachricht_fts) VALUES ('integrity-check')"))
        ziel = {z[2] for z in verbindung.execute(text("PRAGMA foreign_key_list(anhang)"))}
        assert ziel == {"nachricht"}


def test_nach_dem_umbau_ist_jede_neue_kennung_hoeher_als_jede_je_vergebene():
    """⚠️ **Auch als die schon geloeschte hoechste.** Die 9, der Ordner 3 und der Kontakt 4 stehen nirgends mehr in
    ihrer Tabelle, wohl aber in der Aenderungsliste der App und in der Zuordnung zur Gruppe."""
    from app.models import Nachricht, Ordner

    _bestand_von_0403()
    init_db()

    with SessionLocal() as db:
        person_id = db.execute(text("SELECT id FROM benutzer")).scalar()
        konto_id = db.execute(text("SELECT id FROM konto")).scalar()
        ordner = Ordner(konto_id=konto_id, pfad="Neu", name="Neu")
        kontakt = Kontakt(benutzer_id=person_id, name="Neu", adresse="neu@example.org")
        db.add_all([ordner, kontakt])
        db.flush()
        mail = Nachricht(benutzer_id=person_id, konto_id=konto_id, ordner_id=1, uid=99, betreff="Neu")
        db.add(mail)
        db.commit()
        assert (mail.id, ordner.id, kontakt.id) == (10, 4, 5)


def _sicherungen() -> set:
    ordner = _einstellungen.data_dir / "sicherungen"
    return set(ordner.glob("*.db")) if ordner.is_dir() else set()


def _alte_anlage(tabelle: str) -> str:
    """Das ``CREATE TABLE`` einer Tabelle, wie 0.40.3 es schrieb."""
    for anweisung in SCHEMA_0403.read_text(encoding="utf-8").split(";\n"):
        if anweisung.strip().startswith(f"CREATE TABLE {tabelle} ("):
            return anweisung.strip()
    raise AssertionError(tabelle)


def _allein_alt(tabelle: str, anlage: str, zeilen: list[str]) -> None:
    """Eine frische Datenbank, nur diese eine Tabelle in alter Gestalt: Was jetzt gesichert wird, gilt ihr."""
    engine.dispose()
    roh = sqlite3.connect(_einstellungen.db_path)
    try:
        roh.execute(f'DROP TABLE "{tabelle}"')
        roh.execute(anlage)
        for zeile in zeilen:
            roh.execute(zeile)
        roh.commit()
    finally:
        roh.close()
    assert _ohne_autoincrement_in_sqlite() == [tabelle]


class _Abbruch(BaseException):
    """Wie ``docker kill``: nichts faengt es, der Prozess ist weg."""


def _gestoert(monkeypatch, wenn, fehler) -> None:
    """Die Verbindung des Umbaus, die beim Umbenennen der neuen Tabelle ``fehler`` wirft (``wenn`` nennt sie)."""
    from app import umbau

    echte = umbau._treiberverbindung

    class Gestoert:
        def __init__(self) -> None:
            self._v = echte()

        def execute(self, sql, *argumente):
            if sql.startswith("ALTER TABLE") and f'"{wenn}__neu"' in sql:
                raise fehler
            return self._v.execute(sql, *argumente)

        @property
        def in_transaction(self) -> bool:
            return self._v.in_transaction

        def close(self) -> None:
            self._v.close()

    monkeypatch.setattr(umbau, "_treiberverbindung", Gestoert)


def test_die_angekuendigte_dauer_ist_eine_obergrenze(caplog):
    """Die Zahl vor dem Umbau ist die vorsichtige Schaetzung, nach der entschieden wird (Annahme oder Stichprobe mal
    ``ZUSCHLAG``): gemessen am 20.12.2026 unter 2 s bei 52.000 Mails, angekuendigt 23 s. Sie heisst darum, was sie ist."""
    _bestand_von_0403()
    caplog.set_level(logging.INFO, logger="nexmail")
    init_db()
    zeile = [r.getMessage() for r in caplog.records if "so that no id is ever given out twice" in r.getMessage()]
    assert len(zeile) == 1 and ", at most about " in zeile[0], zeile


def test_ein_zweiter_start_baut_nicht_noch_einmal_um():
    from app import umbau

    _bestand_von_0403()
    init_db()
    vorher = _sicherungen()
    assert len(vorher) == 1, "Vor dem Umbau gehoert genau ein Ruecksetzpunkt."
    anlage = _anlage("nachricht")

    init_db()

    assert umbau.ohne_autoincrement() == []
    assert _sicherungen() == vorher
    assert _anlage("nachricht") == anlage


def test_ein_abgebrochener_umbau_laesst_die_alte_tabelle_heil(monkeypatch, caplog):
    """⚠️ **Der schlimmste Augenblick: die alte Tabelle ist schon weg, die neue heisst noch anders.** Dort meldet
    SQLite hier „Platte voll“. Der Start geht weiter, alles steht wie vorher."""
    from app import umbau

    _bestand_von_0403()
    vorher = _stand()
    _gestoert(monkeypatch, "nachricht", sqlite3.OperationalError("database or disk is full"))

    init_db()

    assert "nachricht" in {t.name for t in umbau.ohne_autoincrement()}
    nachher = _stand()
    assert nachher["suche"] == vorher["suche"]
    assert nachher["ausloeser"] == vorher["ausloeser"]
    assert nachher["zeilen:nachricht"] == vorher["zeilen:nachricht"]
    assert nachher["zeilen:anhang"] == vorher["zeilen:anhang"]
    assert "Rebuilding table nachricht failed" in caplog.text


def test_ein_umbau_der_jedes_mal_scheitert_sichert_einmal_und_versucht_es_nicht_bei_jedem_start(monkeypatch, caplog):
    """⚠️ Sonst kopiert jeder Start minutenlang, um an derselben Stelle zu scheitern, und jede Sicherung verdraengt
    einen Ruecksetzpunkt des Betreibers. Erst die naechste Fassung oder die Variable versucht es wieder."""
    from app import umbau

    _bestand_von_0403()
    _gestoert(monkeypatch, "nachricht", sqlite3.OperationalError("database or disk is full"))
    init_db()
    assert len(_sicherungen()) == 1
    caplog.clear()

    init_db()
    init_db()

    assert len(_sicherungen()) == 1
    assert "Rebuilding table nachricht" not in caplog.text
    assert caplog.text.count("left out of the rebuild") == 2, "Je Start genau eine Zeile."
    assert "NEXMAIL_KENNUNGEN_UMBAUEN=true" in caplog.text
    assert [t.name for t in umbau.ohne_autoincrement()] == ["nachricht"]

    monkeypatch.undo()
    monkeypatch.setattr(umbau.get_settings(), "kennungen_umbauen", True)
    init_db()
    assert _ohne_autoincrement_in_sqlite() == []
    assert len(_sicherungen()) == 1, "Fuer dieselbe Fassung gibt es den Ruecksetzpunkt schon."


def test_zwei_unfertige_versuche_dann_startet_nexmail_mit_der_alten_tabelle(monkeypatch, caplog):
    """⚠️ **Kein Start in der Schleife.** Wird der Container mitten im Umbau neu gestartet (Unraid, TrueNAS, autoheal,
    ein ungeduldiger Mensch), faengt der Umbau sonst jedes Mal von vorn an, und nexmail kommt nie an."""
    from app import umbau

    _bestand_von_0403()
    vorher = _stand()
    _gestoert(monkeypatch, "nachricht", _Abbruch())
    for _ in range(2):
        with pytest.raises(_Abbruch):
            init_db()
    assert len(_sicherungen()) == 1
    caplog.clear()

    init_db()

    assert "Rebuilding table nachricht" not in caplog.text
    assert caplog.text.count("the rebuild did not finish 2 times") == 1, "Eine Zeile je Start."
    assert "it stopped in table nachricht (2x)" in caplog.text, "Die Zeile nennt die Tabelle, in der er stehen blieb."
    assert [t.name for t in umbau.ohne_autoincrement()] == ["nachricht"]
    assert len(_sicherungen()) == 1
    assert _stand()["zeilen:nachricht"] == vorher["zeilen:nachricht"]

    monkeypatch.undo()
    monkeypatch.setattr(umbau.get_settings(), "kennungen_umbauen", True)
    init_db()
    assert _ohne_autoincrement_in_sqlite() == []
    assert _stand()["zeilen:nachricht"] == vorher["zeilen:nachricht"]


def test_ein_unfertiger_versuch_darf_einmal_wiederholt_werden(monkeypatch):
    _bestand_von_0403()
    _gestoert(monkeypatch, "nachricht", _Abbruch())
    with pytest.raises(_Abbruch):
        init_db()
    monkeypatch.undo()

    init_db()

    assert _ohne_autoincrement_in_sqlite() == []
    assert len(_sicherungen()) == 1


def test_bei_zu_wenig_platz_wird_nichts_angefangen(monkeypatch, caplog):
    """⚠️ **Nie die Platte volllaufen lassen.** Keine Sicherung, kein Umbau, eine Zeile mit den Zahlen, normaler
    Start; ist wieder Platz, baut der naechste Start um."""
    import collections

    from app import umbau

    _bestand_von_0403()
    vorher = _stand()
    echte = shutil.disk_usage
    Belegung = collections.namedtuple("Belegung", "total used free")
    monkeypatch.setattr(umbau.shutil, "disk_usage", lambda _pfad: Belegung(10 * 2**30, 10 * 2**30 - 2**20, 2**20))
    geplant = _zaehler(monkeypatch, umbau, "_plan")

    init_db()

    assert geplant == [], "Erst das Billige: ohne Platz keine Durchgaenge durch die Tabellen."
    assert _sicherungen() == set()
    assert len(_ohne_autoincrement_in_sqlite()) > 20
    assert _stand()["zeilen:nachricht"] == vorher["zeilen:nachricht"]
    assert "Not enough free space" in caplog.text and "1 MB free" in caplog.text

    monkeypatch.setattr(umbau.shutil, "disk_usage", echte)
    init_db()
    assert _ohne_autoincrement_in_sqlite() == []


def test_ein_umbau_laenger_als_das_startfenster_wartet_auf_die_variable(monkeypatch, caplog):
    """⚠️ Ein sehr grosser Bestand auf langsamer Platte: geschaetzt wird mit der Annahme, und sprengt die das Budget,
    mit einer Messung. Bleibt es zu lang, startet nexmail normal und sagt, wie man den Umbau anstoesst."""
    from app import umbau

    _bestand_von_0403()
    gemessen = []
    monkeypatch.setattr(umbau, "ANNAHME_BYTES_JE_SEKUNDE", 1)

    def langsam() -> float:
        gemessen.append(True)
        return 10.0

    monkeypatch.setattr(umbau, "ANNAHME_RECHNEN_BYTES_JE_SEKUNDE", 1)
    monkeypatch.setattr(umbau, "_schreibtempo_messen", langsam)

    init_db()

    assert gemessen == [True]
    assert _sicherungen() == set()
    assert len(_ohne_autoincrement_in_sqlite()) > 20
    assert "would take about" in caplog.text and "NEXMAIL_KENNUNGEN_UMBAUEN=true" in caplog.text

    monkeypatch.setattr(umbau.get_settings(), "kennungen_umbauen", True)
    init_db()
    assert _ohne_autoincrement_in_sqlite() == []


def test_die_messung_vor_einem_grossen_umbau_laeuft_wirklich_und_hinterlaesst_nichts(monkeypatch, caplog):
    """Die Stichprobe kopiert Zeilen und Indizes in eine eigene Tabelle und raeumt sie weg, die Schreibprobe eine Datei
    in den Datenordner. Beides muss gegen die echte Tabelle durchlaufen und darf nichts liegen lassen."""
    from app import umbau

    _bestand_von_0403()
    init_db()
    ohne_messung = _stand()["indizes"]
    _bestand_von_0403()
    monkeypatch.setattr(umbau, "ANNAHME_BYTES_JE_SEKUNDE", 1)
    monkeypatch.setattr(umbau, "ANNAHME_RECHNEN_BYTES_JE_SEKUNDE", 1)
    gemessen = []
    echte = umbau._umbauzeit_messen

    def mitzaehlen(tabelle) -> float:
        dauer = echte(tabelle)
        gemessen.append((tabelle.name, dauer))
        return dauer

    monkeypatch.setattr(umbau, "PROBE_ZEILEN", 2)
    monkeypatch.setattr(umbau, "_umbauzeit_messen", mitzaehlen)

    init_db()

    assert dict(gemessen)["nachricht"] > 0
    assert _ohne_autoincrement_in_sqlite() == []
    with engine.connect() as verbindung:
        assert not verbindung.execute(
            text("SELECT name FROM sqlite_master WHERE name GLOB '*__neu*' OR name GLOB '*__probe*'")
        ).all()
    assert _stand()["indizes"] == ohne_messung
    assert not (_einstellungen.data_dir / ".schreibprobe").exists()
    assert "would take about" not in caplog.text


def test_eine_spalte_die_das_modell_nicht_kennt_kommt_mit():
    """Bis zum 20.12.2026 verschwand keine Spalte aus dem Modell; kommt doch eine vor (von Hand, aus einer
    Vorabfassung), geht sie samt Werten mit, und die Tabelle wird trotzdem umgebaut."""
    _bestand_von_0403()
    with engine.begin() as verbindung:
        verbindung.execute(text("ALTER TABLE signatur ADD COLUMN von_hand TEXT NOT NULL DEFAULT 'bleibt'"))
        verbindung.execute(text(
            "INSERT INTO signatur (id, benutzer_id, konto_id, name, html, standard, angelegt, von_hand) "
            "VALUES (5, 'u1', '', 'Kurz', '<p>Gruss</p>', 0, '2026-12-01 10:00:00', 'eigener Wert')"
        ))

    init_db()

    assert _ohne_autoincrement_in_sqlite() == []
    with engine.connect() as verbindung:
        spalte = [z for z in verbindung.execute(text("PRAGMA table_info(signatur)")) if z[1] == "von_hand"]
        assert spalte and spalte[0][3] == 1 and spalte[0][4] == "'bleibt'"
        assert verbindung.execute(text("SELECT von_hand, name FROM signatur WHERE id = 5")).one() == (
            "eigener Wert", "Kurz"
        )


def test_null_in_einer_spalte_die_das_modell_nicht_leer_kennt_bricht_den_umbau_nicht():
    """``_fehlende_spalten`` zieht Spalten ohne ``NOT NULL`` nach. Mit fester Vorgabe wird NULL zur Vorgabe, ohne
    bleibt die Spalte so nachsichtig wie vorher; der Umbau findet in beiden Faellen statt."""
    anlage = _alte_anlage("regel").replace("name VARCHAR(200) NOT NULL", "name VARCHAR(200)").replace(
        "angelegt DATETIME NOT NULL", "angelegt DATETIME"
    )
    _allein_alt("regel", anlage, [
        "INSERT INTO regel (id, benutzer_id, konto_id, name, aktiv, reihenfolge, verknuepfung, bedingungen_json, "
        "aktionen_json, stopp, angelegt) VALUES (3, 'u1', '', NULL, 1, 0, 'und', '[]', '[]', 0, NULL)",
    ])

    init_db()

    assert _ohne_autoincrement_in_sqlite() == []
    with engine.connect() as verbindung:
        assert verbindung.execute(text("SELECT name, angelegt FROM regel WHERE id = 3")).one() == ("", None)
        erklaert = {z[1]: z[3] for z in verbindung.execute(text("PRAGMA table_info(regel)"))}
    assert erklaert["name"] == 1 and erklaert["angelegt"] == 0


def test_doppelte_gegen_eine_neue_eindeutigkeit_halten_den_umbau_vorher_auf_und_sichern_nie(caplog):
    """⚠️ Vorher geprueft, nicht mittendrin gescheitert, und fuer eine Tabelle, die so nie umgebaut werden kann,
    entsteht weder beim ersten noch bei einem weiteren Start eine Sicherung."""
    anlage = _alte_anlage("schlagwort").replace(", \n\tCONSTRAINT uq_schlagwort_atom UNIQUE (benutzer_id, atom)", "")
    assert "UNIQUE" not in anlage
    zeile = (
        "INSERT INTO schlagwort (benutzer_id, name, atom, farbe, angelegt) "
        "VALUES ('u1', 'Wichtig', 'wichtig', 1, '2026-12-01 10:00:00')"
    )
    _allein_alt("schlagwort", anlage, [zeile, zeile])

    init_db()
    init_db()

    assert _sicherungen() == set()
    assert _ohne_autoincrement_in_sqlite() == ["schlagwort"]
    assert "schlagwort (duplicate values against uq_schlagwort_atom (benutzer_id, atom))" in caplog.text
    with engine.connect() as verbindung:
        assert verbindung.execute(text("SELECT count(*) FROM schlagwort")).scalar() == 2


def test_eine_aeltere_fassung_mit_der_alten_kontakttabelle_kommt_in_einem_start_auf_den_stand():
    """Von vor dem 05.09.2026: erst der Umbau der Kontakte, dann der der Kennungen, und ein Ruecksetzpunkt genuegt."""
    _bestand_von_0403()
    _alte_kontakttabelle([("u1", "Anna", "anna@example.org"), ("u1", "Bernd", "bernd@example.org")])
    vorher = _stand()

    init_db()

    assert _ohne_autoincrement_in_sqlite() == []
    assert len(list((_einstellungen.data_dir / "sicherungen").glob("*.db"))) == 1
    nachher = _stand()
    assert nachher["zeilen:nachricht"] == vorher["zeilen:nachricht"]
    assert nachher["suche"] == vorher["suche"]
    with SessionLocal() as db:
        assert [k.name for k in db.query(Kontakt).order_by(Kontakt.id)] == ["Anna", "Bernd"]


def test_ein_bestand_von_0403_kommt_durch_den_ganzen_start_mit_umbau_und_nachholen():
    """Der echte Start, nicht nur ``init_db``: erst der Umbau der Kennungen, danach im selben Start das einmalige
    Nachholen unzerlegter Mails (``abgleich.unzerlegte_neu_holen``), das Zeilen in ``anhang`` loescht und Mails
    aendert. Es muss auf den umgebauten Tabellen laufen, und ein zweiter Start tut keins von beidem noch einmal."""
    from fastapi.testclient import TestClient

    from app.db import einstellung_lesen
    from app.main import app
    from app.models import Anhang, Nachricht

    _bestand_von_0403()
    with SessionLocal() as db:
        db.add(Anhang(nachricht_id=2, teil_id="1", dateiname="Anhang-1.alternative", mime="multipart/alternative"))
        db.query(Nachricht).filter(Nachricht.id == 2).update({"koerper_text": ""})
        db.commit()

    with TestClient(app):
        pass

    assert _ohne_autoincrement_in_sqlite() == []
    with SessionLocal() as db:
        assert einstellung_lesen(db, "unzerlegte_neu_geholt") == "1"
        assert db.get(Nachricht, 2).koerper_geholt is None
        assert [a.nachricht_id for a in db.query(Anhang)] == [5]
    with engine.connect() as verbindung:
        assert verbindung.execute(text("PRAGMA foreign_key_check")).all() == []
    sicherungen = _sicherungen()

    with TestClient(app):
        pass

    assert _sicherungen() == sicherungen


def _zaehler(monkeypatch, modul, name, ergebnis=None):
    """Ersetzt ``modul.name`` durch einen Zaehler; ``ergebnis`` ist eine Funktion oder eine Ausnahme."""
    aufrufe = []
    echte = getattr(modul, name)

    def ersatz(*argumente, **benannt):
        aufrufe.append(argumente)
        if isinstance(ergebnis, BaseException):
            raise ergebnis
        return (ergebnis or echte)(*argumente, **benannt)

    monkeypatch.setattr(modul, name, ersatz)
    return aufrufe


def test_ein_unerwarteter_fehler_in_einer_tabelle_haelt_die_anderen_und_den_start_nicht_auf(monkeypatch, caplog):
    """⚠️ Nicht nur ``sqlite3.Error``: Auch ein Programmierfehler laesst die Tabelle, wie sie war, und vermerkt sie;
    die uebrigen werden umgebaut, und ein spaeterer Start versucht sie nicht noch einmal."""
    from app import umbau

    _bestand_von_0403()
    echte = umbau._umbauen

    def kaputt_bei_ordner(tabelle):
        if tabelle.name == "ordner":
            raise RuntimeError("kaputt")
        return echte(tabelle)

    aufrufe = _zaehler(monkeypatch, umbau, "_umbauen", kaputt_bei_ordner)
    init_db()

    assert _ohne_autoincrement_in_sqlite() == ["ordner"]
    assert "Rebuilding table ordner failed" in caplog.text
    versucht = [a[0].name for a in aufrufe]
    assert {"nachricht", "kontakt", "anhang"} <= set(versucht)

    aufrufe.clear()
    init_db()
    init_db()
    assert aufrufe == []
    assert "ordner (failed: kaputt)" in caplog.text


def test_eine_gescheiterte_sicherung_baut_nichts_um_und_haelt_nach_zwei_still(monkeypatch, caplog):
    """⚠️ **Nie ohne Sicherung umbauen**, und eine Sicherung, die nicht gelingt (Platte schreibgeschuetzt, Rechte),
    darf nicht bei jedem Start Minuten kosten. Der Start laeuft in jedem Fall."""
    from app import db as datenbank

    _bestand_von_0403()
    vorher = _stand()
    aufrufe = _zaehler(monkeypatch, datenbank, "_sichern", OSError("read-only file system"))

    init_db()
    init_db()
    assert len(aufrufe) == 2
    assert len(_ohne_autoincrement_in_sqlite()) > 20
    assert _stand()["zeilen:nachricht"] == vorher["zeilen:nachricht"]
    caplog.clear()

    init_db()

    assert len(aufrufe) == 2
    assert caplog.text.count("the backup before it failed 2 times") == 1
    assert "NEXMAIL_KENNUNGEN_UMBAUEN=true" in caplog.text


def test_ein_fehler_vor_der_schleife_laesst_den_start_laufen_und_wiederholt_sich_nicht_ewig(monkeypatch, caplog):
    from app import umbau

    _bestand_von_0403()
    aufrufe = _zaehler(monkeypatch, umbau, "_groessen", RuntimeError("kaputt"))

    init_db()
    init_db()
    assert len(aufrufe) == 2
    assert caplog.text.count("nexmail starts with the tables as they are") >= 2
    caplog.clear()

    init_db()

    assert len(aufrufe) == 2
    assert "the rebuild did not finish 2 times, it stopped before the first table" in caplog.text


def _nachricht_ist_gross(monkeypatch):
    """Im kleinen Bestand ist ``nachricht`` (4 Zeilen) die einzige grosse Tabelle; die Annahme sprengt das Fenster."""
    from app import umbau

    monkeypatch.setattr(umbau, "PROBE_ZEILEN", 3)
    monkeypatch.setattr(umbau, "ANNAHME_BYTES_JE_SEKUNDE", 1)


def test_ueber_dem_fenster_werden_die_kleinen_tabellen_umgebaut_und_die_grosse_wartet(monkeypatch, caplog):
    """⚠️ Kleine Tabellen kosten Millisekunden: Sie warten nicht auf die grosse. Und ein spaeterer Start plant und
    misst nicht noch einmal, er schreibt nur seine Zeile."""
    from app import umbau

    _bestand_von_0403()
    _nachricht_ist_gross(monkeypatch)
    _zaehler(monkeypatch, umbau, "_sicherungsdauer", lambda _g: 60.0)
    gemessen = _zaehler(monkeypatch, umbau, "_umbauzeit_messen", lambda t: 400.0 if t.name == "nachricht" else 0.0)

    init_db()

    assert [a[0].name for a in gemessen] == ["nachricht"], "Kleine Tabellen werden nicht gemessen."
    assert _ohne_autoincrement_in_sqlite() == ["nachricht"]
    assert len(_sicherungen()) == 1
    assert "Rebuilding table nachricht for unique ids would take about 20 minutes" in caplog.text

    geplant = _zaehler(monkeypatch, umbau, "_plan")
    geschrieben = _zaehler(monkeypatch, umbau, "_schreibtempo_messen", lambda: 1e9)
    gemessen.clear()
    caplog.clear()
    init_db()

    assert (geplant, gemessen, geschrieben) == ([], [], [])
    assert caplog.text.count("nachricht (would take about 20 minutes)") == 1
    assert len(_sicherungen()) == 1


def test_passt_die_sicherung_allein_nicht_ins_fenster_bleibt_alles(monkeypatch, caplog):
    from app import umbau

    _bestand_von_0403()
    _nachricht_ist_gross(monkeypatch)
    _zaehler(monkeypatch, umbau, "_sicherungsdauer", lambda _g: 900.0)
    gemessen = _zaehler(monkeypatch, umbau, "_umbauzeit_messen", lambda _t: 0.0)

    init_db()

    assert _sicherungen() == set()
    assert len(_ohne_autoincrement_in_sqlite()) > 20
    assert gemessen == []
    assert "the backup alone for unique ids would take about 15 minutes" in caplog.text

    caplog.clear()
    init_db()
    assert "the backup before it would take about 15 minutes" in caplog.text
    assert _sicherungen() == set()


def test_reicht_der_platz_nur_fuer_die_kleinen_tabellen_werden_die_umgebaut(monkeypatch, caplog):
    """Der Platzbedarf richtet sich nach dem, was umgebaut wird; die grosse wartet ohne Vermerk, denn Platz kann
    bis zum naechsten Start frei werden."""
    import collections

    from app import umbau

    _bestand_von_0403()
    monkeypatch.setattr(umbau, "PROBE_ZEILEN", 3)
    groessen = umbau._groessen()
    klein, alles = umbau._bedarf(groessen, True, mit_grossen=False), umbau._bedarf(groessen, True)
    assert klein < alles
    Belegung = collections.namedtuple("Belegung", "total used free")
    frei = (klein + alles) // 2
    monkeypatch.setattr(umbau.shutil, "disk_usage", lambda _pfad: Belegung(10 * 2**30, 0, frei))

    init_db()

    assert _ohne_autoincrement_in_sqlite() == ["nachricht"]
    assert "the large tables nachricht wait" in caplog.text
    assert "nachricht (not enough free space)" in caplog.text

    monkeypatch.undo()
    init_db()
    assert _ohne_autoincrement_in_sqlite() == []


# --- Aufgaben aus Mails ohne Message-ID (20.12.2026) ------------------------ #
#
# ⚠️ Bis 0.40.3 stand ``UNIQUE (benutzer_id, message_id)`` in der Tabelle; die zweite Aufgabe aus einer Mail ohne
# Kennung gab 500. Seitdem ein Teilindex; der Bestand muss ihn beim Start bekommen.


def _zwei_aufgaben_ohne_kennung() -> None:
    from app.models import Aufgabe

    with SessionLocal() as db:
        person_id = db.execute(text("SELECT id FROM benutzer")).scalar()
        db.add_all([
            Aufgabe(benutzer_id=person_id, nachricht_id=1, message_id=""),
            Aufgabe(benutzer_id=person_id, nachricht_id=2, message_id=""),
        ])
        db.commit()


def test_ein_bestand_von_0403_nimmt_danach_zwei_aufgaben_ohne_message_id():
    _bestand_von_0403()
    assert "UQ_AUFGABE_MAIL" in _anlage("aufgabe").upper()

    init_db()

    assert "UQ_AUFGABE_MAIL" not in _anlage("aufgabe").upper()
    assert "uq_aufgabe_mail" in _indizes("aufgabe")
    _zwei_aufgaben_ohne_kennung()
    with SessionLocal() as db:
        # Die alte Aufgabe mit Kennung bleibt, und die Eindeutigkeit gilt fuer Kennungen weiter.
        person_id = db.execute(text("SELECT id FROM benutzer")).scalar()
        assert db.execute(text("SELECT count(*) FROM aufgabe")).scalar() == 3
        from app.models import Aufgabe

        db.add(Aufgabe(benutzer_id=person_id, nachricht_id=7, message_id="<m7@example.org>"))
        with pytest.raises(IntegrityError):
            db.commit()


def test_eine_aufgabentabelle_mit_autoincrement_und_alter_bedingung_wird_auch_umgebaut():
    """Eine Vorabfassung: ``AUTOINCREMENT`` schon da, die Tabellenbedingung noch. ``umbau`` sieht sie nicht an."""
    _bestand_von_0403()
    init_db()
    alt = _alte_anlage("aufgabe").replace("id INTEGER NOT NULL,", "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,", 1)
    alt = alt.replace("PRIMARY KEY (id), ", "", 1)
    assert "AUTOINCREMENT" in alt and "PRIMARY KEY (id)" not in alt
    engine.dispose()
    roh = sqlite3.connect(_einstellungen.db_path)
    try:
        zeilen = roh.execute("SELECT id, benutzer_id, message_id FROM aufgabe").fetchall()
        roh.execute("DROP TABLE aufgabe")
        roh.execute(alt)
        for kennung, person_id, message_id in zeilen:
            roh.execute(
                "INSERT INTO aufgabe (id, benutzer_id, konto_id, message_id, betreff, von_name, von_adresse, "
                "reihenfolge, angelegt, fern_art, fern_id, fern_url, fern_liste, fern_geloescht, nur_gesendet) "
                "VALUES (?, ?, '', ?, '', '', '', 0, '2026-12-01 00:00:00', '', '', '', '', 0, 0)",
                (kennung, person_id, message_id),
            )
        roh.commit()
    finally:
        roh.close()
    assert "UQ_AUFGABE_MAIL" in _anlage("aufgabe").upper()

    init_db()

    assert "UQ_AUFGABE_MAIL" not in _anlage("aufgabe").upper()
    assert "AUTOINCREMENT" in _anlage("aufgabe").upper()
    _zwei_aufgaben_ohne_kennung()
    init_db()  # ein zweiter Start baut nichts mehr um


# --- Zugangsdaten in der angezeigten Herkunft (20.12.2026) ------------------ #


def test_zugangsdaten_in_der_herkunft_eines_bestands_von_0403_werden_beim_start_entfernt():
    """Bis 0.40.3 stand bei ``https://name:wert@rechner/…`` der Teil ``name:wert@rechner`` als Herkunft da, beim Abo
    ohne Namen auch als Name. Beides wird beim Start gekuerzt; die Adresse bleibt, sonst ginge das Abo nicht mehr."""
    from app.models import Adressbuch, Kalender

    _bestand_von_0403()
    mit = "https://anna:geheim-1@dav.example.org:8443/cal/a.ics"
    with SessionLocal() as db:
        person_id = db.execute(text("SELECT id FROM benutzer")).scalar()
        db.add_all([
            Kalender(id="k1", benutzer_id=person_id, name=mit, art="ics", herkunft="anna:geheim-1@dav.example.org:8443",
                     url=mit),
            Kalender(id="k2", benutzer_id=person_id, name="Arbeit", art="caldav", herkunft="iCloud",
                     url="https://caldav.example.com/anna@example.org/arbeit/"),
            Adressbuch(id="b1", benutzer_id=person_id, name="Privat", art="carddav",
                       herkunft="vera:geheim-2@dav.example.org", url="https://vera:geheim-2@dav.example.org/b/"),
        ])
        db.commit()

    init_db()
    init_db()  # ein zweiter Start findet nichts mehr und aendert nichts

    with SessionLocal() as db:
        k1, k2, b1 = db.get(Kalender, "k1"), db.get(Kalender, "k2"), db.get(Adressbuch, "b1")
        assert (k1.herkunft, k1.name, k1.url) == ("dav.example.org:8443", "https://dav.example.org:8443/cal/a.ics", mit)
        assert (k2.herkunft, k2.name) == ("iCloud", "Arbeit")
        assert (b1.herkunft, b1.name, b1.url) == ("dav.example.org", "Privat", "https://vera:geheim-2@dav.example.org/b/")


def test_ein_frei_gewaehlter_name_mit_schraegstrichen_und_at_uebersteht_den_start():
    """Nur ein Name, der wie eine Adresse beginnt, wird gekuerzt; „Team // anna@example.org“ hat jemand so gewollt."""
    from app.models import Adressbuch, Kalender

    _bestand_von_0403()
    frei = "Team // anna@example.org"
    mit = "webcal://anna:geheim-1@dav.example.org/cal/a.ics"
    with SessionLocal() as db:
        person_id = db.execute(text("SELECT id FROM benutzer")).scalar()
        db.add_all([
            Kalender(id="k1", benutzer_id=person_id, name=frei, art="ics", herkunft="dav.example.org",
                     url="https://dav.example.org/cal/b.ics"),
            Kalender(id="k2", benutzer_id=person_id, name=mit, art="ics", herkunft="dav.example.org", url=mit),
            Adressbuch(id="b1", benutzer_id=person_id, name="Verein // kasse@example.org", art="carddav",
                       herkunft="nexfolk", url="https://dav.example.org/b/"),
        ])
        db.commit()

    init_db()
    init_db()

    with SessionLocal() as db:
        assert db.get(Kalender, "k1").name == frei
        assert db.get(Kalender, "k2").name == "webcal://dav.example.org/cal/a.ics"
        assert db.get(Adressbuch, "b1").name == "Verein // kasse@example.org"
