"""Kennungen nie zweimal: der einmalige Umbau bestehender Tabellen auf ``AUTOINCREMENT`` (20.12.2026).

Seit 20.12.2026 setzt das Modell ``AUTOINCREMENT`` fuer jede ganzzahlige Kennung (``models.Base``); ``create_all``
legt so aber nur neue Tabellen an. SQLite kann es nicht nachtraeglich einschalten, und eine eigene Zaehlung neben
SQLite muesste jede Stelle kennen, die Zeilen anlegt (auch die Bausteine und rohes SQL). Darum der Weg aus der
SQLite-Dokumentation („Making Other Kinds Of Table Schema Changes“): neue Tabelle anlegen, umkopieren, alte weg,
umbenennen, Indizes und Ausloeser wieder anlegen. Er laeuft beim ersten Start nach dem Update auf jeder Installation,
auch auf einer mit einer Million Mails und knapper Platte. Deshalb:

⚠️ **Die Kennungen bleiben, wie sie sind.** Der Volltextindex (``content_rowid='id'``), die Aenderungen fuer die App,
Aufgaben und jede Verweisspalte zeigen weiter auf dieselbe Zeile; der Index wird nicht neu gebaut.

⚠️ **Je Tabelle eine Transaktion, und ohne Fremdschluessel.** Mit ``foreign_keys=ON`` loescht ``DROP TABLE`` vorher
jede Zeile, also per ``ON DELETE CASCADE`` alle Anhaenge (bei ``nachricht``) oder alle Mails (bei ``ordner``). Das
Pragma wirkt nur ausserhalb einer Transaktion, deshalb eine eigene Verbindung am Treiber. Bricht der Umbau ab
(Container gestoppt, Platte voll), rollt SQLite zurueck, und die alte Tabelle steht unveraendert.

⚠️ **Erst pruefen, dann sichern, dann umbauen.** Ob eine Tabelle umgebaut werden kann (Doppelte gegen eine
Eindeutigkeit, die die alte Tabelle nicht kannte), wird vorher billig entschieden. Gesichert wird nur, wenn in diesem
Start wirklich eine Tabelle umgebaut wird, und je Fassung einmal: Eine Sicherung bei jedem Start verdraengte die
Ruecksetzpunkte des Betreibers (es bleiben fuenf).

⚠️ **Nie zweimal an derselben Stelle scheitern, nie in einer Schleife haengen.** Der Stand steht in ``einstellung``
unter ``ZUSTAND``: was gescheitert ist (bis zur naechsten Fassung ausgelassen) und welcher Umbau begonnen, aber nie
geendet hat. Startet eine Plattform (Unraid, TrueNAS, autoheal, ein ungeduldiger Mensch) den Container mitten im
Umbau neu, darf ein zweiter Versuch folgen; nach ``VERSUCHE`` unfertigen startet nexmail mit der alten Tabelle.
``NEXMAIL_KENNUNGEN_UMBAUEN=true`` stoesst den Umbau dann bewusst an.

⚠️ **Nie die Platte volllaufen lassen, nie das Startfenster sprengen.** Vorher wird gemessen: freier Platz gegen
Sicherung plus Kopie plus Journal, geschaetzte Dauer gegen ``BUDGET_SEKUNDEN`` (die Haelfte des Anlaufs im
``Dockerfile``). Kleine Tabellen werden immer umgebaut, grosse, soweit sie hineinpassen; was liegen bleibt, nennt
das Protokoll mit Grund, und nexmail startet normal. Der Ablauf steht in ``nachruesten``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import time

from sqlalchemy import text

from . import __version__
from .config import get_settings
from .models import Base

logger = logging.getLogger("nexmail.db")

#: Der Stand des Umbaus in ``einstellung``.
ZUSTAND = "kennungen_umbau"
#: So viele unfertige Versuche je Tabelle und Fassung, dann wird sie ausgelassen.
VERSUCHE = 2
#: So lange darf der Umbau beim Start hoechstens dauern: die Haelfte der zehn Minuten Anlauf im ``Dockerfile``.
BUDGET_SEKUNDEN = 300
#: Vorsichtige Annahme fuer das Tempo, solange nichts gemessen ist: geschriebene Bytes je Sekunde.
ANNAHME_BYTES_JE_SEKUNDE = 20 * 2**20
#: So viel wird zur Probe geschrieben, wenn die Annahme das Budget sprengt.
PROBE_BYTES = 64 * 2**20
#: Was SQLite beim Umbau schreibt, gemessen am Vielfachen der genutzten Datenbank: die Kopie, ihr Journal (gemessen
#: 1,7-fach der kopierten Tabelle) und das Zurueckschreiben aus dem Journal.
SCHREIBFAKTOR = 2.5
#: Zuschlag auf den Platzbedarf: ein Zwanzigstel der Datenbank, mindestens 64 MB.
RESERVE_ANTEIL = 0.05
RESERVE_MINDESTENS = 64 * 2**20

#: Wo eine Kennung ausserhalb ihrer Tabelle stehen bleibt, nachdem die Zeile weg ist (ohne ``ON DELETE``). Beim
#: Nachruesten zaehlt die hoechste davon mit: Eine neue Zeile soll auch ueber diese alten Verweise nichts treffen.
_VERWEISE: dict[str, tuple[str, ...]] = {
    "nachricht": (
        "SELECT max(CAST(kennung AS INTEGER)) FROM aenderung WHERE art = 'nachricht'",
        "SELECT max(nachricht_id) FROM aufgabe",
    ),
    "ordner": ("SELECT max(CAST(kennung AS INTEGER)) FROM aenderung WHERE art = 'ordner'",),
    "kontakt": ("SELECT max(kontakt_id) FROM kontaktgruppe_mitglied",),
    "kontaktgruppe": ("SELECT max(gruppe_id) FROM kontaktgruppe_mitglied",),
}

_HINWEIS_ERZWINGEN = "set NEXMAIL_KENNUNGEN_UMBAUEN=true for one start to rebuild them"
_VARIABLE = "NEXMAIL_KENNUNGEN_UMBAUEN=true"


class NichtUmbauen(Exception):
    """Diese Tabelle laesst sich (so) nicht umbauen; der Grund steht im Text, englisch, fuers Protokoll."""


def _treiberverbindung() -> sqlite3.Connection:
    """Eine Verbindung am Treiber, ohne SQLAlchemys Transaktionen: ``BEGIN`` und ``COMMIT`` stehen hier selbst."""
    return sqlite3.connect(str(get_settings().db_path), isolation_level=None, timeout=30)


def _mb(zahl: float) -> str:
    return f"{zahl / 2**20:,.0f} MB"


# --- Was umzubauen ist ---------------------------------------------------- #


def ohne_autoincrement() -> list:
    """Die Tabellen, die laut Modell ``AUTOINCREMENT`` haben und in der Datenbank noch nicht.

    ⚠️ **Erkannt am ``CREATE TABLE`` in ``sqlite_master``**, wie bei ``db._kontakt_umbauen``: Nach einer
    Wiederherstellung aus einer alten Sicherung steht dort wieder die alte Fassung, eine Marke waere dann falsch.
    """
    from .db import engine

    with engine.connect() as verbindung:
        anlagen = dict(verbindung.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")).all())
    return [
        tabelle
        for tabelle in Base.metadata.sorted_tables
        if tabelle.dialect_options["sqlite"].get("autoincrement")
        and tabelle.name in anlagen
        and "AUTOINCREMENT" not in (anlagen[tabelle.name] or "").upper()
    ]


def _zustand_lesen() -> dict:
    from .db import engine

    with engine.connect() as verbindung:
        roh = verbindung.execute(
            text("SELECT wert FROM einstellung WHERE schluessel = :s"), {"s": ZUSTAND}
        ).scalar()
    try:
        zustand = json.loads(roh) if roh else {}
    except ValueError:
        zustand = {}
    if zustand.get("fassung") != __version__:
        # ⚠️ Eine neue Fassung darf es wieder versuchen: Sie bringt vielleicht genau die Behebung mit.
        zustand = {"fassung": __version__, "gesichert": False, "ausgelassen": {}, "begonnen": {}}
    # ``laeufe``: begonnene Laeufe, die nie bis zum Ende kamen (Absturz, ``docker kill``, ein Fehler vor der
    # Schleife). ``sicherung_gescheitert``: Sicherungen, die nicht gelangen.
    zustand.setdefault("ausgelassen", {})
    zustand.setdefault("begonnen", {})
    zustand.setdefault("laeufe", 0)
    zustand.setdefault("sicherung_gescheitert", 0)
    return zustand


def _zustand_schreiben(zustand: dict) -> None:
    """⚠️ **Eine eigene kleine Transaktion**, fest auf der Platte, bevor der naechste Schritt beginnt."""
    from .db import engine

    with engine.begin() as verbindung:
        verbindung.execute(
            text(
                "INSERT INTO einstellung (schluessel, wert) VALUES (:s, :w) "
                "ON CONFLICT(schluessel) DO UPDATE SET wert = :w"
            ),
            {"s": ZUSTAND, "w": json.dumps(zustand, sort_keys=True)},
        )


# --- Der Plan je Tabelle -------------------------------------------------- #


def _vorgabe(spalte) -> str | None:
    """Die feste Vorgabe einer Spalte als SQL-Literal, ``None`` ohne (oder mit einer ausgerechneten wie ``utcnow``)."""
    vorgabe = spalte.default.arg if spalte.default is not None else None
    if vorgabe is not None and not callable(vorgabe):
        if isinstance(vorgabe, bool):
            return "1" if vorgabe else "0"
        if isinstance(vorgabe, (int, float)):
            return str(vorgabe)
        return "'" + str(vorgabe).replace("'", "''") + "'"
    tabellenvorgabe = getattr(spalte.server_default, "arg", None)
    if isinstance(tabellenvorgabe, str):
        return "'" + tabellenvorgabe.replace("'", "''") + "'"
    return None


def _plan(verbindung: sqlite3.Connection, tabelle) -> dict:
    """Wie die Tabelle umgebaut wird, oder ``NichtUmbauen`` mit dem Grund. Liest nur.

    ⚠️ **Die neue Tabelle entsteht aus dem Modell, aber sie verliert nichts, was die alte hatte:**

    * Spalten, die das Modell nicht kennt, kommen mit ihrer alten Erklaerung (``PRAGMA table_info``) und ihren Werten
      mit. Bis zum 20.12.2026 verschwand in der Geschichte von ``models.py`` keine Spalte; eine Datenbank, die doch
      eine hat (von Hand, aus einer Vorabfassung), verliert sie so nicht und wird trotzdem umgebaut.
    * ``_fehlende_spalten`` legt nachgezogene Spalten ohne ``NOT NULL`` an. Wo das Modell ``NOT NULL`` sagt, kann die
      alte Tabelle also NULL enthalten. Mit fester Vorgabe wird daraus beim Kopieren die Vorgabe
      (``COALESCE``); ohne bleibt die Spalte so nachsichtig wie bisher, statt mittendrin zu scheitern.
    * Eine Eindeutigkeit des Modells, die die alte Tabelle verletzt, haelt den Umbau vorher auf, nicht mittendrin.
    """
    from sqlalchemy.schema import CreateColumn, CreateTable

    from .db import engine

    name = tabelle.name
    dialekt = engine.dialect
    alte = {z[1]: z for z in verbindung.execute(f'PRAGMA table_info("{name}")')}
    if not alte:
        raise NichtUmbauen("the table is missing")
    zeilen = verbindung.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]

    nachsichtig: set[str] = set()
    quelle: dict[str, str] = {}
    for spalte in tabelle.columns:
        vorgabe = _vorgabe(spalte)
        if spalte.name in alte:
            ausdruck = f'"{spalte.name}"'
            if not spalte.nullable and not alte[spalte.name][3]:
                if vorgabe is not None:
                    ausdruck = f'COALESCE("{spalte.name}", {vorgabe})'
                elif verbindung.execute(
                    f'SELECT 1 FROM "{name}" WHERE "{spalte.name}" IS NULL LIMIT 1'
                ).fetchone():
                    nachsichtig.add(spalte.name)
        else:
            ausdruck = vorgabe if vorgabe is not None else "NULL"
            if not spalte.nullable and vorgabe is None and zeilen:
                nachsichtig.add(spalte.name)
        quelle[spalte.name] = ausdruck
    fremd = [z for n, z in alte.items() if n not in quelle]

    # Die Eindeutigkeiten des Modells am Bestand pruefen, mit den Werten, die die neue Tabelle bekaeme.
    gruppen: list[tuple[str, list[str], str]] = []
    for bedingung in tabelle.constraints:
        if type(bedingung).__name__ == "UniqueConstraint":
            gruppen.append((bedingung.name or "unique", [s.name for s in bedingung.columns], ""))
    for index in tabelle.indexes:
        if index.unique:
            wo = index.dialect_options["sqlite"].get("where")
            bedingung = str(wo.compile(dialect=dialekt, compile_kwargs={"literal_binds": True})) if wo is not None else ""
            gruppen.append((index.name, [s.name for s in index.columns], bedingung))
    for gruppe, spalten, bedingung in gruppen:
        ausdruecke = [quelle[s] for s in spalten]
        wo = " AND ".join([f"{a} IS NOT NULL" for a in ausdruecke] + ([f"({bedingung})"] if bedingung else []))
        if verbindung.execute(
            f'SELECT 1 FROM "{name}" WHERE {wo} GROUP BY {", ".join(ausdruecke)} HAVING count(*) > 1 LIMIT 1'
        ).fetchone():
            raise NichtUmbauen(f"duplicate values against {gruppe} ({', '.join(spalten)})")

    # Die Anlage: das ``CREATE TABLE`` des Modells, Spalte fuer Spalte angepasst.
    zitiert = dialekt.identifier_preparer.format_table(tabelle)
    anlage = str(CreateTable(tabelle).compile(dialect=dialekt)).strip()
    kopf = f"CREATE TABLE {zitiert} (\n\t"
    if not anlage.startswith(kopf) or not anlage.endswith("\n)"):
        raise NichtUmbauen("unexpected table definition")
    teile = anlage[len(kopf):-2].split(", \n\t")
    spalten = list(tabelle.columns)
    for i, spalte in enumerate(spalten):
        erklaert = str(CreateColumn(spalte).compile(dialect=dialekt))
        if i >= len(teile) or teile[i] != erklaert:
            raise NichtUmbauen("unexpected table definition")
        if spalte.name in nachsichtig:
            teile[i] = erklaert.replace(" NOT NULL", "", 1)
    for _cid, spaltenname, typ, nicht_null, vorgabe, _pk in fremd:
        teile.insert(
            len(spalten),
            f'"{spaltenname}" {typ or ""}'.rstrip()
            + (" NOT NULL" if nicht_null else "")
            + (f" DEFAULT {vorgabe}" if vorgabe is not None else ""),
        )
    neu = f"{name}__neu"
    return {
        "neu": neu,
        "anlage": f'CREATE TABLE "{neu}" (\n\t' + ", \n\t".join(teile) + "\n)",
        "ziel": [f'"{s.name}"' for s in spalten] + [f'"{z[1]}"' for z in fremd],
        "quelle": [quelle[s.name] for s in spalten] + [f'"{z[1]}"' for z in fremd],
        "kennung": next(iter(tabelle.primary_key.columns)).name,
        "zeilen": zeilen,
        "nachsichtig": sorted(nachsichtig),
        "fremd": [z[1] for z in fremd],
    }


# --- Platz und Zeit ------------------------------------------------------- #


def _groessen() -> dict:
    """Die Datenbank in Bytes: belegt (ohne freie Seiten), Datei und Journal. Ohne die Tabellen abzulaufen.

    ⚠️ **Bewusst grob und vorsichtig.** Die Groesse jeder Tabelle genau (``dbstat``) hiesse, bei einer Million Mails
    Gigabytes zu lesen, und das bei jedem Start, an dem nicht umgebaut wird. Gerechnet wird also, als waere die ganze
    belegte Datenbank umzukopieren; die grossen Tabellen (``nachricht`` samt Indizes) sind ohnehin fast alles.
    """
    pfad = get_settings().db_path
    verbindung = _treiberverbindung()
    try:
        seiten = verbindung.execute("PRAGMA page_count").fetchone()[0]
        frei = verbindung.execute("PRAGMA freelist_count").fetchone()[0]
        groesse = verbindung.execute("PRAGMA page_size").fetchone()[0]
    finally:
        verbindung.close()
    wal = os.path.getsize(f"{pfad}-wal") if os.path.exists(f"{pfad}-wal") else 0
    return {"belegt": (seiten - frei) * groesse, "datei": seiten * groesse, "wal": wal}


def _bedarf(groessen: dict, sichern: bool, mit_grossen: bool = True) -> int:
    """Spitzenbedarf an Platz: die Sicherung, die Kopie samt Journal, ein Zuschlag.

    Gemessen am 20.12.2026: 52.000 echte Mails (98 MB) brauchten das 2,6-Fache der Datei, 500.000 kuenstliche
    (3,4 GB) auf dem Gipfel 9,8 GB mehr als vorher, also das 2,9-Fache. Diese Rechnung ergibt dort 11,9 GB.
    """
    belegt = groessen["belegt"]
    reserve = max(RESERVE_MINDESTENS, int(belegt * RESERVE_ANTEIL))
    # Ohne die grossen Tabellen (``PROBE_ZEILEN`` Zeilen und weniger je Tabelle) ist die Kopie klein: Sie steckt in der
    # Reserve. Mit ihnen wird gerechnet, als waere die ganze belegte Datenbank umzukopieren.
    kopie = int(belegt * SCHREIBFAKTOR) if mit_grossen else 0
    return (belegt + groessen["wal"] if sichern else 0) + kopie + reserve


def _schreibtempo_messen() -> float:
    """Bytes je Sekunde, gemessen: ``PROBE_BYTES`` in den Datenordner schreiben, mit ``fsync``, und wieder weg."""
    ziel = get_settings().data_dir / ".schreibprobe"
    block = os.urandom(2**20)
    beginn = time.monotonic()
    try:
        with open(ziel, "wb") as datei:
            for _ in range(PROBE_BYTES // len(block)):
                datei.write(block)
            datei.flush()
            os.fsync(datei.fileno())
        dauer = max(time.monotonic() - beginn, 1e-3)
    finally:
        ziel.unlink(missing_ok=True)
    return PROBE_BYTES / dauer


def _umbauzeit_messen(tabelle) -> float:
    """Sekunden fuer den Umbau dieser Tabelle, gemessen an einem Fuenfzigstel und hochgerechnet.

    ⚠️ **Auf der echten Datenbank, bis zum Zurueckschreiben.** Am 20.12.2026 bei 500.000 Mails geschaetzt, 63 s
    gebraucht: eine Stichprobe im Speicher samt Schreibprobe sagte 18 s, eine zurueckgerollte Transaktion 24 s. Es
    fehlte das Teure: Nach dem ``COMMIT`` schreibt SQLite das Journal (Gigabytes) verstreut in die Datei zurueck. Hier
    laeuft dasselbe wie in ``_umbauen`` (Zeilen in eine neue Tabelle, Indizes, ``COMMIT``, Zurueckschreiben), nur
    mit weniger Zeilen, und die Tabelle der Stichprobe geht danach wieder weg. Ihr Platz bleibt frei fuer neue Mails.
    Kleine Tabellen kosten nichts und werden nicht gemessen.
    """
    from sqlalchemy.schema import CreateIndex

    from .db import engine

    name = tabelle.name
    verbindung = _treiberverbindung()
    try:
        plan = _plan(verbindung, tabelle)
        if plan["zeilen"] <= PROBE_ZEILEN:
            return 0.0
        neu, probe = plan["neu"], f"{name}__probe"
        stichprobe = max(PROBE_ZEILEN, plan["zeilen"] // PROBE_TEIL)
        anlage = plan["anlage"].replace(f'CREATE TABLE "{neu}"', f'CREATE TABLE "{probe}"', 1)
        indizes = []
        for index in tabelle.indexes:
            sql = str(CreateIndex(index).compile(dialect=engine.dialect))
            kopf, _, rest = sql.partition(" ON ")
            befehl, _, index_name = kopf.rpartition(" ")
            indizes.append(f'{befehl} "{index_name}__probe" ON "{probe}" ({rest.partition(" (")[2]}')
        # Ein Rest von einem Start, der mitten in der Messung endete.
        verbindung.execute(f'DROP TABLE IF EXISTS "{probe}"')
        beginn = time.monotonic()
        verbindung.execute("BEGIN IMMEDIATE")
        try:
            verbindung.execute(anlage)
            verbindung.execute(
                f'INSERT INTO "{probe}" ({", ".join(plan["ziel"])}) SELECT {", ".join(plan["quelle"])} '
                f'FROM "{name}" ORDER BY "{plan["kennung"]}" LIMIT {stichprobe}'
            )
            for sql in indizes:
                verbindung.execute(sql)
            verbindung.execute("COMMIT")
        except BaseException:
            if verbindung.in_transaction:
                verbindung.execute("ROLLBACK")
            raise
        verbindung.execute("PRAGMA wal_checkpoint(PASSIVE)")
        dauer = time.monotonic() - beginn
        verbindung.execute(f'DROP TABLE IF EXISTS "{probe}"')
        return dauer * plan["zeilen"] / stichprobe
    finally:
        verbindung.close()


def _annahme(groessen: dict, sichern: bool) -> float:
    """Sekunden fuer Sicherung und Umbau aller Tabellen nach vorsichtigen Annahmen, ohne etwas zu messen."""
    belegt = groessen["belegt"]
    geschrieben = (belegt if sichern else 0) + belegt * SCHREIBFAKTOR
    return geschrieben / ANNAHME_BYTES_JE_SEKUNDE + belegt / ANNAHME_RECHNEN_BYTES_JE_SEKUNDE


def _sicherungsdauer(groessen: dict) -> float:
    """Sekunden fuer die Sicherung, gemessen mit der Schreibprobe."""
    return SICHERUNG_ZUSCHLAG * (groessen["belegt"] + groessen["wal"]) / _schreibtempo_messen()


#: Vorsichtige Annahme fuer das Rechnen, solange nichts gemessen ist: Bytes der Datenbank je Sekunde (gemessen am
#: 20.12.2026 auf einem schnellen Rechner: 55 MB/s; ein kleines NAS rechnet drei- bis viermal langsamer).
ANNAHME_RECHNEN_BYTES_JE_SEKUNDE = 15 * 2**20
#: Gemessen wird an diesem Teil der Zeilen, mindestens an ``PROBE_ZEILEN``.
PROBE_TEIL = 50
PROBE_ZEILEN = 5000
#: Zuschlag auf die gemessene Dauer. Gemessen am 20.12.2026 bei 500.000 Mails: Der echte Umbau brauchte das 2,6-Fache
#: der hochgerechneten Stichprobe auf schneller Platte (59 s), das 2-Fache bei 20 MB/s (8 min); dazu kommen das
#: Sortieren fuer die Indizes der ganzen Tabelle und das Loeschen der alten. Lieber zu lang geschaetzt als ein Start,
#: der das Fenster sprengt.
ZUSCHLAG = 3.0
#: Zuschlag auf die Schreibprobe fuer die Sicherung: Sie schreibt der Reihe nach, wie die Probe. Gemessen am
#: 20.12.2026: 4 s statt 2 s auf schneller Platte, 75 s statt 170 s bei 20 MB/s (die Datenbank liess sich dort
#: packen, die Zufallsbytes der Probe nicht).
SICHERUNG_ZUSCHLAG = 1.5


# --- Der Ablauf ----------------------------------------------------------- #


def nachruesten(schon_gesichert: bool, sichern) -> list[str]:
    """Bestehende Tabellen einmal mit ``AUTOINCREMENT`` neu anlegen. Gibt die umgebauten Tabellen zurueck.

    ``sichern`` ist ``db._sichern``; ``schon_gesichert`` heisst, dieser Start hat schon einen Ruecksetzpunkt angelegt.

    ⚠️ **Erst das Billige, dann das Teure** (20.12.2026): der Zustand, dann der Platz, dann ``_plan`` (ganze Durchgaenge
    fuer NULL und Doppelte), dann die Dauer (Schreibprobe, Stichprobe samt ``COMMIT``). Was wegen der Dauer liegen
    bleibt, steht danach mit Grund in ``ausgelassen``: Spaetere Starts planen und messen nicht mehr, sie schreiben nur
    ihre eine Zeile. ⚠️ **Ins Fenster kommt, was hineinpasst:** kleine Tabellen kosten nichts und werden immer
    umgebaut, grosse aufsteigend nach Aufwand, solange Sicherung plus Summe unter ``BUDGET_SEKUNDEN`` bleiben.

    ⚠️ **Der Start scheitert hier nie.** ``db.init_db`` faengt jede Ausnahme; ``laeufe`` zaehlt Laeufe, die nicht bis
    zum Ende kamen, damit ein Fehler vor der Schleife sich nicht bei jedem Start wiederholt.
    """
    tabellen = ohne_autoincrement()
    if not tabellen:
        return []
    erzwingen = get_settings().kennungen_umbauen
    zustand = _zustand_lesen()
    ausgelassen, begonnen = zustand["ausgelassen"], zustand["begonnen"]

    if not erzwingen and zustand["sicherung_gescheitert"] >= VERSUCHE:
        logger.warning(
            "The tables for unique ids are not rebuilt: the backup before it failed %s times. %s",
            zustand["sicherung_gescheitert"], _WEG,
        )
        return []
    if not erzwingen and zustand["laeufe"] >= VERSUCHE:
        # ``begonnen`` nennt die Tabellen, in denen ein Lauf stehen blieb (seit 20.12.2026 auch in der Zeile); leer
        # heisst, er kam nie bis zur ersten Tabelle (Platz, Pruefen, Messen, Sicherung).
        stehen = [f"{name} ({zahl}x)" for name, zahl in sorted(begonnen.items())]
        logger.warning(
            "The tables for unique ids are not rebuilt: the rebuild did not finish %s times, %s. %s",
            zustand["laeufe"],
            "it stopped in table " + ", ".join(stehen) if stehen else "it stopped before the first table",
            _WEG,
        )
        return []

    liegen: list[str] = []
    kandidaten = []
    for tabelle in tabellen:
        name = tabelle.name
        if not erzwingen and name in ausgelassen:
            liegen.append(f"{name} ({ausgelassen[name]})")
        elif not erzwingen and begonnen.get(name, 0) >= VERSUCHE:
            liegen.append(f"{name} ({begonnen[name]} attempts did not finish)")
        else:
            kandidaten.append(tabelle)
    if not kandidaten:
        _liegen_melden(liegen)
        return []

    # Ab hier kann es teuer werden: Kommt dieser Lauf nicht bis zum Ende, zaehlt der naechste Start ihn mit.
    zustand["laeufe"] += 1
    _zustand_schreiben(zustand)
    try:
        umgebaut = _ablauf(zustand, kandidaten, liegen, schon_gesichert, sichern, erzwingen)
    finally:
        _liegen_melden(liegen)
    zustand["laeufe"] = 0
    _zustand_schreiben(zustand)
    return umgebaut


_WEG = "nexmail starts with the tables as they are; set " + _VARIABLE + " for one start to rebuild them."


def _liegen_melden(liegen: list[str]) -> None:
    if liegen:
        # ⚠️ Je Start genau eine Zeile, nicht eine je Tabelle und Versuch.
        logger.warning(
            "These tables can give out the id of a deleted row again, they were left out of the rebuild: %s; %s.",
            "; ".join(liegen),
            _HINWEIS_ERZWINGEN,
        )


def _ablauf(zustand: dict, kandidaten: list, liegen: list[str], schon_gesichert: bool, sichern, erzwingen: bool):
    ausgelassen, begonnen = zustand["ausgelassen"], zustand["begonnen"]
    zeilen = {t.name: _zeilen(t.name) for t in kandidaten}
    klein = [t for t in kandidaten if zeilen[t.name] <= PROBE_ZEILEN]
    gross = [t for t in kandidaten if zeilen[t.name] > PROBE_ZEILEN]

    # 1. Platz: billig, und er kann sich bis zum naechsten Start aendern, darum ohne Vermerk.
    neu_sichern = not schon_gesichert and not zustand["gesichert"]
    groessen = _groessen()
    frei = shutil.disk_usage(get_settings().data_dir).free
    bedarf = _bedarf(groessen, neu_sichern, mit_grossen=bool(gross))
    if frei < bedarf and gross:
        bedarf_klein = _bedarf(groessen, neu_sichern, mit_grossen=False)
        if frei >= bedarf_klein:
            _platz_melden(frei, bedarf, "the large tables " + ", ".join(t.name for t in gross) + " wait")
            liegen.extend(f"{t.name} (not enough free space)" for t in gross)
            gross, bedarf = [], bedarf_klein
    if frei < bedarf:
        _platz_melden(frei, bedarf, "nexmail starts as before")
        return []

    # 2. Pruefen: was so nie umgebaut werden kann, wird vermerkt.
    offen = []
    for tabelle in klein + gross:
        name = tabelle.name
        verbindung = _treiberverbindung()
        try:
            _plan(verbindung, tabelle)
        except NichtUmbauen as grund:
            ausgelassen[name] = str(grund)
            liegen.append(f"{name} ({grund})")
            continue
        except Exception as fehler:  # noqa: BLE001 - eine Tabelle haelt die anderen nicht auf
            ausgelassen[name] = f"could not be checked: {fehler}"
            liegen.append(f"{name} ({ausgelassen[name]})")
            logger.exception("Checking table %s for the rebuild failed.", name)
            continue
        finally:
            verbindung.close()
        offen.append(tabelle)
    if not offen:
        return []
    # ⚠️ **Die kleinen zuerst.** Bricht der Start in der grossen ab, sind die anderen schon fertig. Die Reihenfolge ist
    # sonst gleich: Fremdschluessel sind beim Umbau aus, und die Kennungen bleiben.
    offen.sort(key=lambda t: zeilen[t.name])

    # 3. Dauer: erst die Annahme fuer alles; reicht sie nicht, je grosse Tabelle gemessen und ins Fenster genommen.
    dauer = _annahme(groessen, neu_sichern)
    if dauer > BUDGET_SEKUNDEN and not erzwingen:
        offen, dauer = _ins_fenster(offen, zeilen, groessen, neu_sichern, ausgelassen, liegen)
        if not offen:
            return []

    # ⚠️ Vorher sagen, womit zu rechnen ist: sonst sieht ein langer Start wie ein Haenger aus. ``dauer`` ist die
    # vorsichtige Schaetzung, nach der oben entschieden wurde (Annahme oder Stichprobe mal ``ZUSCHLAG``), und dient
    # hier nur der Anzeige; sie bleibt vorsichtig, darum heisst sie Obergrenze (20.12.2026: unter 2 s gebraucht bei
    # 52.000 Mails, angekuendigt 23 s).
    logger.info(
        "Rebuilding %s tables so that no id is ever given out twice: %s rows, at most about %s s; do not stop "
        "nexmail now.",
        len(offen),
        f"{sum(zeilen[t.name] for t in offen):,}",
        max(1, round(dauer)),
    )
    if neu_sichern:
        try:
            sichern()
        except Exception:  # noqa: BLE001 - nie ohne Sicherung umbauen, aber der Start geht weiter
            zustand["sicherung_gescheitert"] += 1
            logger.exception("The backup before rebuilding the tables for unique ids failed; nothing is rebuilt now.")
            return []
    zustand["gesichert"] = True
    zustand["sicherung_gescheitert"] = 0
    _zustand_schreiben(zustand)

    umgebaut: list[str] = []
    for tabelle in offen:
        name = tabelle.name
        begonnen[name] = begonnen.get(name, 0) + 1
        _zustand_schreiben(zustand)
        beginn = time.monotonic()
        logger.info("Rebuilding table %s (%s rows) ...", name, f"{zeilen[name]:,}")
        try:
            anzahl, plan = _umbauen(tabelle)
        except NichtUmbauen as grund:
            ausgelassen[name] = str(grund)
            logger.warning("Table %s keeps its ids as before: %s.", name, grund)
        except Exception as fehler:  # noqa: BLE001 - die Tabelle bleibt, die naechste laeuft
            ausgelassen[name] = f"failed: {fehler}"
            logger.exception(
                "Rebuilding table %s failed; it is unchanged. It is tried again with the next version, or set %s "
                "for one start.",
                name,
                _VARIABLE,
            )
        else:
            ausgelassen.pop(name, None)
            umgebaut.append(name)
            logger.info("Table %s rebuilt: %s rows in %.1f s.%s", name, anzahl, time.monotonic() - beginn,
                        _nachsicht_text(plan))
        begonnen.pop(name, None)
        _zustand_schreiben(zustand)

    if umgebaut:
        # ⚠️ **Das Journal waechst beim Umbau auf die Groesse der kopierten Tabelle** (gemessen: 118 MB bei 52.000
        # Mails) und schrumpft nicht von selbst; die frei gewordenen Seiten nimmt SQLite fuer neue Zeilen wieder.
        verbindung = _treiberverbindung()
        try:
            verbindung.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            verbindung.close()
    return umgebaut


def _ins_fenster(offen: list, zeilen: dict, groessen: dict, neu_sichern: bool, ausgelassen: dict, liegen: list):
    """Was in ``BUDGET_SEKUNDEN`` passt: die Sicherung zuerst, dann die Tabellen aufsteigend nach gemessener Dauer.

    Kleine Tabellen kosten nichts und werden nicht gemessen. Was nicht hineinpasst, wird mit seiner Dauer vermerkt.
    Passt schon die Sicherung nicht, bleibt alles liegen: nie ohne Sicherung.
    """
    sicherung = _sicherungsdauer(groessen) if neu_sichern else 0.0
    if sicherung > BUDGET_SEKUNDEN:
        for tabelle in offen:
            ausgelassen[tabelle.name] = f"the backup before it would take about {_minuten(sicherung)} minutes"
            liegen.append(f"{tabelle.name} ({ausgelassen[tabelle.name]})")
        _fenster_melden(sicherung, "the backup alone")
        return [], 0.0
    geschaetzt = []
    for tabelle in offen:
        try:
            dauer = ZUSCHLAG * _umbauzeit_messen(tabelle) if zeilen[tabelle.name] > PROBE_ZEILEN else 0.0
        except Exception as fehler:  # noqa: BLE001 - nicht messbar heisst: nicht im Fenster
            logger.exception("Timing table %s for the rebuild failed.", tabelle.name)
            ausgelassen[tabelle.name] = f"could not be timed: {fehler}"
            liegen.append(f"{tabelle.name} ({ausgelassen[tabelle.name]})")
            continue
        geschaetzt.append((dauer, zeilen[tabelle.name], tabelle))
    gewaehlt, summe = [], sicherung
    for dauer, _anzahl, tabelle in sorted(geschaetzt, key=lambda e: (e[0], e[1])):
        if summe + dauer <= BUDGET_SEKUNDEN:
            gewaehlt.append(tabelle)
            summe += dauer
        else:
            ausgelassen[tabelle.name] = f"would take about {_minuten(dauer)} minutes"
            liegen.append(f"{tabelle.name} ({ausgelassen[tabelle.name]})")
            _fenster_melden(dauer, f"table {tabelle.name}")
    return gewaehlt, summe


def _minuten(sekunden: float) -> int:
    return max(1, round(sekunden / 60))


def _fenster_melden(dauer: float, was: str) -> None:
    logger.warning(
        "Rebuilding %s for unique ids would take about %s minutes: longer than a start should, so it waits. To "
        "rebuild it, set %s for one start and give it the time: past ten minutes Docker shows it as unhealthy until "
        "it is done, so pause anything that restarts unhealthy containers.",
        was, _minuten(dauer), _VARIABLE,
    )


def _platz_melden(frei: int, bedarf: int, folge: str) -> None:
    logger.warning(
        "Not enough free space to rebuild the tables for unique ids: %s free, %s needed (a backup, a copy of the "
        "tables and their journal), so %s. Free up space next to the data folder (for example old backups under "
        "Settings, Server, Storage and backups) and restart, the rebuild runs then.",
        _mb(frei), _mb(bedarf), folge,
    )


def _nachsicht_text(plan: dict) -> str:
    teile = []
    if plan["fremd"]:
        teile.append(" Kept columns the model does not know: " + ", ".join(plan["fremd"]) + ".")
    if plan["nachsichtig"]:
        teile.append(" Kept these columns nullable, they hold NULL: " + ", ".join(plan["nachsichtig"]) + ".")
    return "".join(teile)


def _zeilen(name: str) -> int:
    from .db import engine

    with engine.connect() as verbindung:
        return verbindung.execute(text(f'SELECT count(*) FROM "{name}"')).scalar() or 0


def _umbauen(tabelle) -> tuple[int, dict]:
    """Eine Tabelle umbauen, in einer Transaktion. Gibt die Zahl der Zeilen und den Plan zurueck."""
    from sqlalchemy.schema import CreateIndex

    from .db import engine

    name = tabelle.name
    verbindung = _treiberverbindung()
    try:
        verbindung.execute("PRAGMA foreign_keys=OFF")
        verbindung.execute("PRAGMA busy_timeout=10000")
        verbindung.execute("BEGIN IMMEDIATE")
        try:
            # ⚠️ Noch einmal, unter der Schreibsperre: Seit der Pruefung kann sich der Bestand geaendert haben.
            plan = _plan(verbindung, tabelle)
            neu, kennung = plan["neu"], plan["kennung"]
            indizes = verbindung.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? AND sql IS NOT NULL",
                (name,),
            ).fetchall()
            ausloeser = [
                sql
                for (sql,) in verbindung.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (name,)
                )
            ]
            vorher = verbindung.execute(f'SELECT count(*), max("{kennung}") FROM "{name}"').fetchone()
            leer_vorher = _verweise_ins_leere(verbindung, name)

            verbindung.execute(f'DROP TABLE IF EXISTS "{neu}"')
            verbindung.execute(plan["anlage"])
            verbindung.execute(
                f'INSERT INTO "{neu}" ({", ".join(plan["ziel"])}) SELECT {", ".join(plan["quelle"])} FROM "{name}" '
                f'ORDER BY "{kennung}"'
            )
            verbindung.execute(f'DROP TABLE "{name}"')
            # ``legacy_alter_table`` haelt das Umbenennen davon ab, Ausloeser anderer Tabellen zu pruefen, die mitten
            # im Umbau auf die fehlende Tabelle zeigen.
            verbindung.execute("PRAGMA legacy_alter_table=ON")
            verbindung.execute(f'ALTER TABLE "{neu}" RENAME TO "{name}"')
            verbindung.execute("PRAGMA legacy_alter_table=OFF")

            for index in tabelle.indexes:
                verbindung.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
            da = {
                index_name
                for (index_name,) in verbindung.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ?", (name,)
                )
            }
            # Was jemand von Hand angelegt hat, kommt mit (dieselbe Regel wie in ``_fehlende_indizes``).
            for index_name, sql in indizes:
                if index_name not in da:
                    verbindung.execute(sql)
            for sql in ausloeser:
                verbindung.execute(sql)

            hoechste = vorher[1] or 0
            for abfrage in _VERWEISE.get(name, ()):
                try:
                    hoechste = max(hoechste, verbindung.execute(abfrage).fetchone()[0] or 0)
                except sqlite3.OperationalError:
                    pass  # Die Tabelle des Verweises gibt es in dieser Fassung noch nicht.
            if hoechste:
                verbindung.execute("DELETE FROM sqlite_sequence WHERE name = ?", (name,))
                verbindung.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (name, hoechste))

            nachher = verbindung.execute(f'SELECT count(*), max("{kennung}") FROM "{name}"').fetchone()
            if tuple(nachher) != tuple(vorher):
                raise sqlite3.DatabaseError(f"rows differ after the copy: {tuple(vorher)} != {tuple(nachher)}")
            if _verweise_ins_leere(verbindung, name) != leer_vorher:
                raise sqlite3.DatabaseError("foreign keys changed by the copy")
            verbindung.execute("COMMIT")
        except BaseException:
            # ⚠️ Bei voller Platte hat SQLite womoeglich schon selbst zurueckgerollt; ein zweites ROLLBACK verdeckte
            # dann den eigentlichen Fehler.
            if verbindung.in_transaction:
                verbindung.execute("ROLLBACK")
            raise
        return vorher[0], plan
    finally:
        verbindung.close()


def _verweise_ins_leere(verbindung: sqlite3.Connection, name: str) -> int:
    """Wie viele Fremdschluessel von und auf diese Tabelle ins Leere zeigen.

    Vorher und nachher gezaehlt, nicht „null verlangt“: Was schon vor dem Umbau ins Leere zeigte (etwa aus der Zeit
    vor den Fremdschluesseln), laesst der Umbau, wie es ist; er darf nur nichts dazutun.
    """
    kinder = {name} | {
        tabelle.name
        for tabelle in Base.metadata.sorted_tables
        if any(fk.column.table.name == name for fk in tabelle.foreign_keys)
    }
    da = {n for (n,) in verbindung.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return sum(
        len(verbindung.execute(f'PRAGMA foreign_key_check("{kind}")').fetchall()) for kind in sorted(kinder & da)
    )
