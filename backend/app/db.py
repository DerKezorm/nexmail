"""SQLite-Verbindung, Schemapflege und das Laden des Daten-Schluessels.

⚠️ **``/data`` gehoert auf lokale Platte, nie auf eine SMB- oder
NFS-Freigabe.** Das ist der eine Weg, auf dem SQLite tatsaechlich Daten
verliert - die Sperren funktionieren ueber Netzlaufwerke nicht zuverlaessig.
Steht so auch in der README; hier, weil es hier passiert.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import time
import warnings
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from . import crypto, sperrwache
from .config import get_settings
from .models import Base, Geheimnis, Kontakt

logger = logging.getLogger("nexmail.db")

_einstellungen = get_settings()

engine = create_engine(
    f"sqlite:///{_einstellungen.db_path}",
    connect_args={"check_same_thread": False},
    future=True,
)


@event.listens_for(engine, "connect")
def _sqlite_einstellen(dbapi_connection, _record) -> None:
    """WAL, Fremdschluessel, und eine Wartezeit statt eines Fehlers.

    ⚠️ ``busy_timeout`` ist kein Detail. Ohne ihn scheitert ein Schreiber
    sofort, wenn gerade ein anderer schreibt - bei mehreren Abgleich-Faeden
    also staendig. Mit ihm wartet er; gemessen lagen 95 % der Bloecke unter
    4 ms, der schlechteste bei 179 ms.
    """
    zeiger = dbapi_connection.cursor()
    zeiger.execute("PRAGMA journal_mode=WAL")
    zeiger.execute("PRAGMA foreign_keys=ON")
    zeiger.execute("PRAGMA busy_timeout=10000")
    zeiger.execute("PRAGMA synchronous=NORMAL")
    zeiger.close()


# Wer die Schreibsperre lange hält, und wer an ihr scheitert (Issue #9).
sperrwache.einrichten(engine)


SessionLocal =sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# --- Schemapflege ------------------------------------------------------- #


def _fehlende_tabellen() -> list[str]:
    vorhanden = set(inspect(engine).get_table_names())
    return [name for name in Base.metadata.tables if name not in vorhanden]


def _leere_installation() -> bool:
    """Gibt es ueberhaupt schon etwas, das man verlieren koennte?

    ⚠️ **Gezaehlt werden Tabellen, nicht Bytes.** Der naheliegende Weg - "ist
    die Datei leer?" - ist falsch, und zwar unauffaellig: Sobald sich irgendwer
    verbunden und ``journal_mode=WAL`` gesetzt hat, steht ein Dateikopf drin,
    und die Datei ist nicht mehr null Byte gross. Beim allerersten Start wurde
    damit gehorsam eine Kopie einer leeren Datenbank angelegt - sie schuetzt
    nichts und verbraucht einen der fuenf Plaetze. Genau so steht es in
    Nexview, und genau so ist es hier beim ersten Probelauf passiert.
    """
    return not inspect(engine).get_table_names()


def _sichern() -> None:
    """Kopie vor einer Schemaaenderung.

    ⚠️ **Bei einer brandneuen Installation wird nicht gesichert.** Die Pruefung
    meldet dort zwangslaeufig "alles fehlt", und es entstuende die Kopie einer
    leeren Datenbank: Sie schuetzt nichts, verbraucht aber einen der fuenf
    Plaetze - und wer nach dem ersten Start in die Liste sieht, fragt sich zu
    Recht, wovor die schuetzen soll. (Genau dieser Fehler steckte in Nexview.)
    """
    ordner = _einstellungen.data_dir / "sicherungen"
    ordner.mkdir(parents=True, exist_ok=True)
    stempel = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    ziel = ordner / f"nexmail-{stempel}.db"
    # ⚠️ **SQLites Sicherung, nie eine Dateikopie.** Sie liest auch, was noch in
    # ``nexmail.db-wal`` liegt. Und wer die offene Datei selbst oeffnet und
    # schliesst, loescht unter Linux damit alle Sperren dieses Prozesses auf
    # ihr. Am 01.11.2026 auf docker-live: Danach raeumte das naechste fremde
    # Programm, das nur las, ``-wal`` und ``-shm`` weg. Die App schrieb 34
    # Minuten in die geloeschte Datei und antwortete dann mit „disk I/O error".
    quelle = sqlite3.connect(str(_einstellungen.db_path))
    try:
        kopie = sqlite3.connect(str(ziel))
        try:
            quelle.backup(kopie)
        finally:
            kopie.close()
    finally:
        quelle.close()
    logger.info("Database backed up to %s before a schema change.", ziel)

    # ⚠️ **Hier wird nicht aufgeraeumt.** Wie viele Ruecksetzpunkte liegen
    # bleiben, stellt der Betreiber ein - und diese Funktion laeuft, bevor die
    # Datenbank lesbar ist, kennt die Zahl also nicht. Zwei Aufraeumer mit
    # verschiedenen Zahlen waeren schlimmer als einer: Die Zahl in der
    # Oberflaeche waere dann eine Behauptung, die ein Update stillschweigend
    # widerruft. Geraeumt wird einmal beim Start, in
    # ``services.sicherungsliste.aufraeumen``.


def _dek_laden(db: Session) -> None:
    """Den Daten-Schluessel holen oder beim ersten Start anlegen.

    ⚠️ Passt der KEK nicht zum verpackten DEK, wird hier **abgebrochen** und
    nicht weitergemacht. Ein Server, der mit falschem Schluessel hochfaehrt,
    zeigt lauter leere Zugangsdaten an - und der erste Reflex ist dann, sie
    neu einzutragen und damit die alten zu ueberschreiben.
    """
    zeile = db.get(Geheimnis, "dek")
    if zeile is None:
        dek = crypto.dek_erzeugen()
        db.add(Geheimnis(schluessel="dek", wert=crypto.dek_verpacken(dek)))
        db.commit()
        logger.info("A new data key was created and wrapped with the current secret key.")
    else:
        dek = crypto.dek_auspacken(zeile.wert)
    crypto.dek_setzen(dek)


def kek_wechseln(db: Session) -> None:
    """Den DEK mit dem *aktuellen* KEK neu verpacken.

    Das ist der ganze Aufwand eines Schluesselwechsels: Der Daten-Schluessel
    bleibt derselbe, alle verschluesselten Werte bleiben gueltig. Aufzurufen,
    nachdem ``NEXMAIL_SECRET_KEY`` geaendert wurde - **waehrend der alte noch
    geladen ist**.
    """
    zeile = db.get(Geheimnis, "dek")
    if zeile is None:
        raise RuntimeError("Es gibt keinen Daten-Schluessel zum Umverpacken.")
    get_settings.cache_clear()
    zeile.wert = crypto.dek_verpacken(crypto._dek())  # noqa: SLF001 - bewusst
    db.commit()
    logger.info("The data key was re-wrapped with the new secret key.")


def _fehlende_spalten() -> list[str]:
    """Spalten, die das Modell kennt und die Datenbank noch nicht.

    ⚠️ **``create_all`` legt nur Tabellen an, keine Spalten.** Nach einem
    Update mit einem neuen Feld läuft die Anwendung sonst gegen ein „no such
    column" — und zwar erst beim ersten Zugriff, weit weg vom Start. SQLite
    kann ``ADD COLUMN`` ohne Umbau; mehr braucht es hier nicht.

    Nur **Hinzufügen**. Umbenennen und Löschen bleiben Handarbeit: Beides kann
    Daten kosten, und das soll keine Automatik entscheiden.
    """
    pruefer = inspect(engine)
    ergaenzt: list[str] = []
    vorhandene_tabellen = set(pruefer.get_table_names())

    for tabelle in Base.metadata.sorted_tables:
        if tabelle.name not in vorhandene_tabellen:
            continue  # Die legt create_all gleich ganz an.
        da = {s["name"] for s in pruefer.get_columns(tabelle.name)}
        for spalte in tabelle.columns:
            if spalte.name in da:
                continue
            if not spalte.nullable and spalte.default is None and spalte.server_default is None:
                # Ohne Vorgabe ließe sich die Spalte nicht füllen - das muss
                # jemand von Hand entscheiden.
                logger.warning(
                    "Column %s.%s is missing and has no default; add it manually.",
                    tabelle.name,
                    spalte.name,
                )
                continue
            typ = spalte.type.compile(engine.dialect)
            vorgabe = spalte.default.arg if spalte.default is not None else None
            if callable(vorgabe):
                vorgabe = None
            # ⚠️ **Eine Vorgabe in der Tabelle geht vor.** Sie gilt auch fuer
            # eine aeltere Fassung, die die Spalte nicht kennt und nach einem
            # Rueckweg Zeilen anlegt (Anmeldung mit Anbietern, 0.21).
            tabellenvorgabe = getattr(spalte.server_default, "arg", None)
            if isinstance(tabellenvorgabe, str):
                vorgabe = tabellenvorgabe
            teile = [f'ALTER TABLE "{tabelle.name}" ADD COLUMN "{spalte.name}" {typ}']
            if isinstance(vorgabe, str):
                teile.append(f"DEFAULT '{vorgabe}'")
            elif isinstance(vorgabe, bool):
                teile.append(f"DEFAULT {1 if vorgabe else 0}")
            elif isinstance(vorgabe, (int, float)):
                teile.append(f"DEFAULT {vorgabe}")
            with engine.begin() as verbindung:
                verbindung.execute(text(" ".join(teile)))
            ergaenzt.append(f"{tabelle.name}.{spalte.name}")
    return ergaenzt


def _fehlende_indizes() -> list[str]:
    """Indizes, die das Modell kennt und die Datenbank noch nicht.

    ⚠️ **``create_all`` legt Indizes nur mit einer NEUEN Tabelle an.**
    Steht die Tabelle schon, sieht es sie gar nicht an. Ein Index, der spaeter
    zu ``models.py`` dazukommt, entsteht damit auf einer frischen Installation
    und auf keiner gewachsenen - also ueberall dort nicht, wo er gebraucht
    wird. Und es faellt nirgends auf: kein Fehler beim Start, keine Meldung,
    nur eine Anwendung, die bei genug Bestand langsam wird.

    Am 03.09.2026 nachgesehen und belegt: ``models.py`` deklariert
    ``betreff_kern`` mit ``index=True``, in ``data-dev/nexmail.db`` steht
    ``ix_nachricht_betreff_kern`` nicht. Die Spalte war per ``ALTER TABLE``
    nachgezogen worden, der Index blieb aus.

    Nur **Anlegen**, nie Loeschen - dieselbe Regel wie bei den Spalten. Ein
    Index, den jemand von Hand angelegt hat, geht niemanden etwas an.
    """
    pruefer = inspect(engine)
    ergaenzt: list[str] = []
    vorhandene_tabellen = set(pruefer.get_table_names())

    for tabelle in Base.metadata.sorted_tables:
        if tabelle.name not in vorhandene_tabellen:
            continue  # Die legt create_all samt ihren Indizes an.
        with warnings.catch_warnings():
            # ⚠️ Der Index auf ``lower(benutzername)`` (Kontenmodul) ist ein Ausdrucksindex; SQLAlchemy kann ihn nicht
            # lesen und warnt bei jedem Start. Er steht nicht im Modell, hier wird er nicht gebraucht.
            warnings.filterwarnings("ignore", message="Skipped unsupported reflection of expression-based index")
            da = {i["name"] for i in pruefer.get_indexes(tabelle.name)}
        for index in tabelle.indexes:
            if index.name in da:
                continue
            # ⚠️ **Vorher sagen, dass es dauert.** Ein Index ueber eine
            # Nachrichtentabelle mit Hunderttausenden Zeilen entsteht beim
            # Start, bevor die Anwendung antwortet. Ohne diese Zeile sieht ein
            # langer Start aus wie ein Haenger, und der Betreiber startet neu -
            # mitten im Indexbau.
            logger.info("Creating missing index %s on %s ...", index.name, tabelle.name)
            index.create(bind=engine)
            ergaenzt.append(index.name)
    return ergaenzt


def _kontakt_umbauen() -> bool:
    """Die Eindeutigkeit der Adresse aus der Tabelle in einen Teilindex heben.

    ⚠️ **Der erste Umbau, den die Schemapflege selbst macht.** Bis zum
    05.09.2026 galt „nur anlegen, nie umbauen", und das bleibt die Regel fuer
    alles, was Daten kosten kann. Hier kostet es keine: Die Zeilen werden mit
    denselben Werten in eine frisch angelegte Tabelle kopiert.

    Der Anlass: ``kontakt.adresse`` darf leer sein (CardDAV liefert Menschen
    ohne E-Mail-Adresse), und die alte Tabellenbedingung
    ``UNIQUE (benutzer_id, adresse)`` liesse je Benutzer genau EINEN solchen
    Kontakt zu. SQLite kann eine Tabellenbedingung nicht loeschen; der einzige
    Weg ist der aus der SQLite-Dokumentation: umbenennen, neu anlegen,
    umkopieren, alte Tabelle weg. Vorher eine Kopie.

    ⚠️ **Erkannt wird am ``CREATE TABLE`` in ``sqlite_master``**, nicht an
    einer Marke. Nach dem Umbau steht dort kein ``UNIQUE`` mehr; eine Marke
    fiele bei jeder Wiederherstellung aus einer Sicherung aus, und dann liefe
    der Umbau gegen eine Tabelle, die ihn nicht braucht.

    ⚠️ **Die alten Indizes muessen vorher weg.** Nach dem Umbenennen haengen
    sie an der alten Tabelle, tragen aber weiter ihre Namen, und Indexnamen
    sind in SQLite je Datenbank eindeutig: ``CREATE INDEX ix_kontakt_name``
    fuer die neue Tabelle scheiterte sonst.

    ⚠️ **Spalten, die die alte Tabelle nicht hatte, bekommen ihren Vorgabewert
    ausdruecklich.** Ein rohes ``INSERT ... SELECT`` kennt die Vorgaben aus
    ``models.py`` nicht, und ``NOT NULL`` ohne Wert wuerfe den Umbau um.
    Genau das ist der Fall beim Sprung von einer Fassung ohne CardDAV.
    """
    with engine.connect() as verbindung:
        anlage = verbindung.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'kontakt'")
        ).scalar()
    if not anlage or "UNIQUE" not in anlage.upper():
        return False

    logger.info("Rebuilding table kontakt: the address becomes optional ...")
    _sichern()
    tabelle = Kontakt.__table__
    with engine.begin() as verbindung:
        alte = {zeile[1] for zeile in verbindung.execute(text("PRAGMA table_info(kontakt)"))}
        verbindung.execute(text("ALTER TABLE kontakt RENAME TO kontakt_alt"))
        for (name,) in verbindung.execute(
            text(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND tbl_name = 'kontakt_alt' AND sql IS NOT NULL"
            )
        ).all():
            verbindung.execute(text(f'DROP INDEX "{name}"'))
        tabelle.create(bind=verbindung)

        ziel = [f'"{spalte.name}"' for spalte in tabelle.columns]
        quelle = [
            f'"{spalte.name}"' if spalte.name in alte else _vorgabe_als_sql(spalte)
            for spalte in tabelle.columns
        ]
        verbindung.execute(
            text(
                f"INSERT INTO kontakt ({', '.join(ziel)}) "
                f"SELECT {', '.join(quelle)} FROM kontakt_alt"
            )
        )
        verbindung.execute(text("DROP TABLE kontakt_alt"))
    return True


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


def _ohne_autoincrement() -> list:
    """Die Tabellen, die laut Modell ``AUTOINCREMENT`` haben und in der Datenbank noch nicht.

    ⚠️ **Erkannt am ``CREATE TABLE`` in ``sqlite_master``**, wie bei ``_kontakt_umbauen``: Nach einer
    Wiederherstellung aus einer alten Sicherung steht dort wieder die alte Fassung, eine Marke waere dann falsch.
    """
    with engine.connect() as verbindung:
        anlagen = dict(
            verbindung.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")).all()
        )
    return [
        tabelle
        for tabelle in Base.metadata.sorted_tables
        if tabelle.dialect_options["sqlite"].get("autoincrement")
        and tabelle.name in anlagen
        and "AUTOINCREMENT" not in (anlagen[tabelle.name] or "").upper()
    ]


def _kennungen_nachruesten(schon_gesichert: bool) -> list[str]:
    """Bestehende Tabellen mit ``AUTOINCREMENT`` neu anlegen, damit keine Kennung je wieder vergeben wird.

    Seit 20.12.2026 setzt das Modell es fuer jede ganzzahlige Kennung (``models.Base``); ``create_all`` legt so aber
    nur neue Tabellen an. SQLite kann ``AUTOINCREMENT`` nicht nachtraeglich einschalten, und eine eigene Zaehlung neben
    SQLite muesste jede Stelle kennen, die Zeilen anlegt (auch die Bausteine und rohes SQL). Darum der Weg aus der
    SQLite-Dokumentation („Making Other Kinds Of Table Schema Changes“): neue Tabelle anlegen, umkopieren, alte weg,
    umbenennen, Indizes und Ausloeser wieder anlegen.

    ⚠️ **Die Kennungen bleiben, wie sie sind.** Der Volltextindex (``content_rowid='id'``), die Aenderungen fuer die
    App, Aufgaben und jede Verweisspalte zeigen weiter auf dieselbe Zeile; der Index wird nicht neu gebaut.

    ⚠️ **Je Tabelle eine Transaktion, und ohne Fremdschluessel.** Mit ``foreign_keys=ON`` loescht ``DROP TABLE``
    vorher jede Zeile, also per ``ON DELETE CASCADE`` alle Anhaenge (bei ``nachricht``) oder alle Mails (bei
    ``ordner``). Das Pragma wirkt nur ausserhalb einer Transaktion, deshalb eine eigene Verbindung am Treiber. Bricht
    der Umbau ab (Container gestoppt, Platte voll), rollt SQLite die Transaktion zurueck, und die alte Tabelle steht
    unveraendert; der naechste Start versucht es wieder. ``legacy_alter_table`` haelt das Umbenennen davon ab,
    Ausloeser anderer Tabellen zu pruefen, die mitten im Umbau auf die fehlende Tabelle zeigen.

    ⚠️ **Die hoechste je vergebene Kennung ist im Bestand nicht mehr zu sehen**, wenn die oberste Zeile schon weg
    ist. Gezaehlt wird darum auch, was in ``_VERWEISE`` steht, allen voran die Aenderungsliste der App: Dort steht
    jede entfernte Mail und jeder entfernte Ordner der letzten Zeit.

    ⚠️ **Spalten, die das Modell nicht mehr kennt, haelt die Tabelle auf.** Sie fielen beim Umkopieren weg; das
    entscheidet keine Automatik (dieselbe Regel wie in ``_fehlende_spalten``). Die Tabelle bleibt dann, wie sie ist.
    """
    tabellen = _ohne_autoincrement()
    if not tabellen:
        return []
    if not schon_gesichert:
        _sichern()

    umgebaut: list[str] = []
    for tabelle in tabellen:
        beginn = time.monotonic()
        # ⚠️ Vorher sagen, dass es dauert (wie in ``_fehlende_indizes``): sonst sieht ein langer Start wie ein Haenger
        # aus, und wer dann neu startet, faengt den Umbau von vorn an.
        logger.info(
            "Rebuilding table %s (%s rows) so that no id is ever given out twice; do not stop nexmail now ...",
            tabelle.name,
            _zeilen(tabelle.name),
        )
        try:
            zeilen = _mit_autoincrement_neu_anlegen(tabelle)
        except _NichtUmbauen as grund:
            logger.warning("Table %s keeps its ids as before: %s", tabelle.name, grund)
            continue
        except sqlite3.Error:
            logger.exception("Rebuilding table %s failed; it is unchanged and is tried again at the next start.",
                             tabelle.name)
            continue
        logger.info(
            "Table %s rebuilt: %s rows in %.1f s.", tabelle.name, zeilen, time.monotonic() - beginn
        )
        umgebaut.append(tabelle.name)
    if umgebaut:
        # ⚠️ **Das WAL waechst beim Umbau auf die Groesse der kopierten Tabelle** (gemessen 20.12.2026: 118 MB bei
        # 52.000 Mails) und schrumpft danach nicht von selbst; die frei gewordenen Seiten der Datenbank dagegen
        # nimmt SQLite fuer neue Zeilen wieder. Beim Start liest niemand sonst, also hier einmal auf null.
        verbindung = _treiberverbindung()
        try:
            verbindung.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            verbindung.close()
    return umgebaut


def _zeilen(name: str) -> int:
    with engine.connect() as verbindung:
        return verbindung.execute(text(f'SELECT count(*) FROM "{name}"')).scalar() or 0


class _NichtUmbauen(Exception):
    pass


def _mit_autoincrement_neu_anlegen(tabelle) -> int:
    """Eine Tabelle umbauen (siehe ``_kennungen_nachruesten``). Gibt die Zahl der Zeilen zurueck."""
    from sqlalchemy.schema import CreateIndex, CreateTable

    name = tabelle.name
    neu = f"{name}__neu"
    zitiert = engine.dialect.identifier_preparer.format_table(tabelle)
    anlage = str(CreateTable(tabelle).compile(dialect=engine.dialect)).strip()
    kopf = f"CREATE TABLE {zitiert} ("
    if not anlage.startswith(kopf):
        raise _NichtUmbauen("unexpected table definition")
    anlage = f'CREATE TABLE "{neu}" (' + anlage[len(kopf):]
    kennung = next(iter(tabelle.primary_key.columns)).name

    verbindung = _treiberverbindung()
    try:
        verbindung.execute("PRAGMA foreign_keys=OFF")
        verbindung.execute("PRAGMA busy_timeout=10000")
        verbindung.execute("BEGIN IMMEDIATE")
        try:
            alte = [zeile[1] for zeile in verbindung.execute(f'PRAGMA table_info("{name}")')]
            fremd = sorted(set(alte) - {spalte.name for spalte in tabelle.columns})
            if fremd:
                raise _NichtUmbauen("columns the model does not know: " + ", ".join(fremd))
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
            verbindung.execute(anlage)
            ziel = [f'"{spalte.name}"' for spalte in tabelle.columns]
            quelle = [
                f'"{spalte.name}"' if spalte.name in alte else _vorgabe_als_sql(spalte) for spalte in tabelle.columns
            ]
            verbindung.execute(
                f'INSERT INTO "{neu}" ({", ".join(ziel)}) SELECT {", ".join(quelle)} FROM "{name}" '
                f'ORDER BY "{kennung}"'
            )
            verbindung.execute(f'DROP TABLE "{name}"')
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
        return vorher[0]
    finally:
        verbindung.close()


def _treiberverbindung() -> sqlite3.Connection:
    """Eine Verbindung am Treiber, ohne SQLAlchemys Transaktionen: ``BEGIN`` und ``COMMIT`` stehen hier selbst."""
    return sqlite3.connect(str(_einstellungen.db_path), isolation_level=None, timeout=30)


def _verweise_ins_leere(verbindung, name: str) -> int:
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


def _vorgabe_als_sql(spalte) -> str:
    """Der Vorgabewert einer Spalte als SQL-Literal, fuer ein rohes INSERT."""
    vorgabe = spalte.default.arg if spalte.default is not None else None
    if vorgabe is None or callable(vorgabe):
        return "NULL"
    if isinstance(vorgabe, bool):
        return "1" if vorgabe else "0"
    if isinstance(vorgabe, (int, float)):
        return str(vorgabe)
    return "'" + str(vorgabe).replace("'", "''") + "'"


def init_db() -> None:
    """Datenbank auf den Stand der laufenden Fassung bringen.

    Wird bei jedem Start aufgerufen: Nach einem Update fehlen der bestehenden
    Datenbank die Tabellen, die inzwischen dazugekommen sind.
    """
    fehlend = _fehlende_tabellen()
    gesichert = False
    if fehlend and not _leere_installation():
        _sichern()
        gesichert = True

    Base.metadata.create_all(bind=engine)

    # ⚠️ **Vor den Spalten und Indizes.** Der Umbau legt die Tabelle aus dem
    # Modell neu an, samt allem, was seither dazukam; danach fehlt dort nichts.
    if _kontakt_umbauen():
        gesichert = True
        logger.info("Schema updated, table kontakt rebuilt (the address is optional now).")

    neue_spalten = _fehlende_spalten()
    if neue_spalten:
        logger.info("Schema updated, columns added: %s", ", ".join(neue_spalten))
    if "benutzer.theme" in neue_spalten:
        # ⚠️ **E23, genau einmal (mit der Spalte von konten 1.1.0):** Adressen von vor dem Update gelten als
        # bestaetigt. Sonst zeigte das Profil jedem Bestandskonto „Adresse noch nicht bestaetigt", obwohl die
        # Adresse seit Jahren gilt. Neu eingetragene, noch nicht bestaetigte Adressen bleiben unbestaetigt.
        with engine.begin() as verbindung:
            bewiesen = verbindung.execute(
                text(
                    "UPDATE benutzer SET kontaktadresse_bewiesen = 1 "
                    "WHERE kontaktadresse != '' AND kontaktadresse_zaehlt = 1"
                )
            ).rowcount
        if bewiesen:
            logger.info("Addresses of before the update count as confirmed: %s", bewiesen)

    # ⚠️ **Nach den Spalten, vor den Indizes.** Der Umbau kopiert nur, was beide Fassungen kennen, und legt die Indizes
    # des Modells selbst an.
    umgebaut = _kennungen_nachruesten(gesichert)
    if umgebaut:
        logger.info("Schema updated, ids are never given out twice in: %s", ", ".join(umgebaut))

    # ⚠️ **Nach den Spalten.** Ein Index kann auf einer Spalte stehen,
    # die es eine Zeile weiter oben noch nicht gab.
    neue_indizes = _fehlende_indizes()
    if neue_indizes:
        logger.info("Schema updated, indexes added: %s", ", ".join(sorted(neue_indizes)))

    if fehlend:
        logger.info("Schema updated, tables added: %s", ", ".join(sorted(fehlend)))

    # ⚠️ **Der Volltextindex steht nicht in ``Base.metadata``.** FTS5 ist eine
    # virtuelle Tabelle; SQLAlchemy kennt sie nicht und ``create_all`` legt
    # sie nicht an. Wer das vergisst, hat eine Suche, die beim ersten Start
    # mit „no such table" umfällt.
    from .services.suche import schema_anlegen

    schema_anlegen(engine)

    from .services import aenderungen

    aenderungen.schema_anlegen(engine)

    _einstellungen.blob_dir.mkdir(parents=True, exist_ok=True)

    with SessionLocal() as db:
        _dek_laden(db)

    # Das Kontenmodul: der eindeutige Index auf den kleingeschriebenen Benutzernamen, erst nach dem Zaehlen.
    from .services import konten_wanderung

    konten_wanderung.laufen(engine)

    # Die Anmeldung ueber Anbieter: Liste von 0.21 nachziehen, und was 0.21 nach
    # einem Rueckweg geaendert hat. Braucht den Datenschluessel (Geheimnisse).
    from .services import oidc_wanderung

    oidc_wanderung.laufen(engine)


def datenbank_ersetzen(neue_datei: Path) -> None:
    """Die laufende Datenbank durch eine andere ersetzen (Wiederherstellung).

    ⚠️ **Erst alle Verbindungen schliessen.** Solange eine offen ist, haelt
    SQLite die Begleitdatei ``-wal`` fest: Unter Windows scheitert das
    Loeschen sichtbar, unter Linux ginge es still durch und liesse einen
    Schreiber an einer geloeschten Datei zurueck.
    """
    engine.dispose()
    ziel = _einstellungen.db_path
    for rest in ("-wal", "-shm"):
        Path(str(ziel) + rest).unlink(missing_ok=True)
    shutil.copy2(neue_datei, ziel)
    logger.info("Database replaced from a backup.")


def einstellung_lesen(db: Session, schluessel: str, vorgabe: str = "") -> str:
    from .models import Einstellung

    zeile = db.get(Einstellung, schluessel)
    return zeile.wert if zeile is not None else vorgabe


def einstellung_schreiben(db: Session, schluessel: str, wert: str) -> None:
    from .models import Einstellung

    zeile = db.get(Einstellung, schluessel)
    if zeile is None:
        db.add(Einstellung(schluessel=schluessel, wert=wert))
    else:
        zeile.wert = wert
    db.commit()


def hat_benutzer(db: Session) -> bool:
    """Gibt es schon ein Konto? Entscheidet, ob die Einrichtung offen ist."""
    from .models import Benutzer

    return db.execute(select(Benutzer.id).limit(1)).first() is not None
