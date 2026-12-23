"""SQLite-Verbindung, Schemapflege und das Laden des Daten-Schluessels.

⚠️ **``/data`` gehoert auf lokale Platte, nie auf eine SMB- oder
NFS-Freigabe.** Das ist der eine Weg, auf dem SQLite tatsaechlich Daten
verliert - die Sperren funktionieren ueber Netzlaufwerke nicht zuverlaessig.
Steht so auch in der README; hier, weil es hier passiert.
"""

from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import warnings
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from . import aenderungswache, crypto, sperrwache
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

# Wessen Post ein Commit geändert hat, für die Widgets der App.
aenderungswache.einrichten(engine, SessionLocal)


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
    if zeile is not None:
        _schluessel_muss_da_sein()
    if zeile is None:
        dek = crypto.dek_erzeugen()
        db.add(Geheimnis(schluessel="dek", wert=crypto.dek_verpacken(dek)))
        db.commit()
        logger.info("A new data key was created and wrapped with the current secret key.")
    else:
        dek = crypto.dek_auspacken(zeile.wert)
    crypto.dek_setzen(dek)


def _schluessel_muss_da_sein() -> None:
    """Vorhandene Daten brauchen ihren Schluessel; einen neuen anzulegen hilft ihnen nicht (20.12.2026).

    ⚠️ **Hier wird kein Schluessel geschrieben.** ``Settings.resolved_secret_key`` legt ``secret.key`` an, wenn sie
    fehlt, und das ist beim ersten Start richtig. Mit einem verpackten Datenschluessel in der Datenbank oeffnet ein
    neuer ihn nie: Bis dahin stand im Protokoll erst „A new encryption key was generated", dann brach der Start ab,
    und die neue Datei lag an der Stelle, an die die alte aus der Sicherung zurueck muss.
    """
    einstellungen = get_settings()
    if einstellungen.secret_key.strip():
        return
    pfad = einstellungen.key_path
    try:
        vorhanden = pfad.read_text(encoding="utf-8").strip() if pfad.exists() else ""
    except OSError:
        vorhanden = ""
    if vorhanden:
        return
    raise crypto.SchluesselFehler(  # noqa: NXM001 - Startabbruch wie in crypto.dek_auspacken, siehe test_meldungen.py
        f"nexmail has stored data, but its key file {pfad} is missing or empty and NEXMAIL_SECRET_KEY is not set. "
        "No new key was written: a new one cannot open the stored mailbox passwords. Put secret.key from your "
        f"backup of the data folder back to {pfad} (next to nexmail.db), or set NEXMAIL_SECRET_KEY to its "
        "content, then start nexmail again."
    )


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


def _aufgabe_umbauen(schon_gesichert: bool) -> bool:
    """Die Eindeutigkeit ``uq_aufgabe_mail`` aus der Tabelle in einen Teilindex heben (20.12.2026).

    Bis 0.40.3 stand sie als ``UNIQUE (benutzer_id, message_id)`` in der Tabelle; eine zweite Aufgabe aus einer Mail
    ohne ``Message-ID`` scheiterte daran. Eine Tabelle ohne ``AUTOINCREMENT`` baut ``umbau.nachruesten`` ohnehin
    aus dem Modell neu und nimmt die Bedingung dabei mit; hier bleibt nur der Rest: eine Tabelle, die schon
    ``AUTOINCREMENT`` traegt (eine Vorabfassung) oder die der Umbau ausgelassen hat, aber trotzdem noch die alte
    Bedingung. Dieselbe Erkennung wie bei ``_kontakt_umbauen``: am ``CREATE TABLE``, nicht an einer Marke.
    """
    from . import umbau
    from .models import Aufgabe

    with engine.connect() as verbindung:
        anlage = verbindung.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'aufgabe'")
        ).scalar()
    if not anlage or "UQ_AUFGABE_MAIL" not in anlage.upper() or "AUTOINCREMENT" not in anlage.upper():
        # Ohne ``AUTOINCREMENT`` entscheidet ``umbau`` (mit seinem Vermerk, seinen Versuchen, seiner Sicherung).
        return False
    logger.info("Rebuilding table aufgabe: tasks from messages without a Message-ID ...")
    if not schon_gesichert:
        _sichern()
    umbau._umbauen(Aufgabe.__table__)  # noqa: SLF001 - derselbe Weg wie beim Umbau der Kennungen
    return True


#: Ein Name, der wie eine Adresse beginnt: Schema, dann ``://``.
_ADRESSE_VORN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def _herkunft_bereinigen() -> int:
    """Zugangsdaten aus ``herkunft`` (und aus einem Namen, der nur die Adresse ist) vorhandener Kalender und
    Adressbuecher nehmen (20.12.2026). Gibt die Zahl der geaenderten Zeilen zurueck.

    Bis dahin stand bei einer Adresse wie ``https://name:wert@rechner/…`` der Teil ``name:wert@rechner`` als
    Herkunft da und ging in ``GET /api/kalender`` hinaus. ⚠️ **Nur die angezeigten Felder**: ``url`` bleibt, wie sie
    ist, sonst ginge ein Abo, das seine Zugangsdaten in der Adresse traegt, nicht mehr. Bei jedem Start, weil es
    nichts kostet (wenige Zeilen, nur die mit ``@``) und auch nach einer Wiederherstellung aus einer alten Sicherung
    gelten muss; ein zweiter Lauf findet nichts mehr.
    """
    from .services import adresse

    geaendert = 0
    with engine.begin() as verbindung:
        da = {n for (n,) in verbindung.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))}
        for tabelle in ("kalender", "adressbuch"):
            if tabelle not in da:
                continue
            for kennung, herkunft, name in verbindung.execute(
                text(f"SELECT id, herkunft, name FROM {tabelle} WHERE herkunft LIKE '%@%' OR name LIKE '%//%@%'")
            ).all():
                neue_herkunft = adresse.rechner(herkunft) if "@" in (herkunft or "") else herkunft
                # Nur ein Name, der eine Adresse ist (Schema vorn); „Team // anna@example.org“ hat jemand so gewollt.
                neuer_name = adresse.ohne_zugang(name) if _ADRESSE_VORN.match(name or "") else name
                if (neue_herkunft, neuer_name) == (herkunft, name):
                    continue
                verbindung.execute(
                    text(f"UPDATE {tabelle} SET herkunft = :h, name = :n WHERE id = :i"),
                    {"h": neue_herkunft, "n": neuer_name or name, "i": kennung},
                )
                geaendert += 1
    return geaendert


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
    from . import umbau

    # ⚠️ **Der Start scheitert nie am Umbau** (20.12.2026): Was immer darin schiefgeht, nexmail startet mit den
    # Tabellen, wie sie sind; ``umbau`` zaehlt den unfertigen Lauf und versucht es nach zwei nicht mehr von selbst.
    try:
        umgebaut = umbau.nachruesten(gesichert, _sichern)
    except Exception:  # noqa: BLE001
        logger.exception("Rebuilding the tables for unique ids failed; nexmail starts with the tables as they are.")
        umgebaut = []
    if umgebaut:
        logger.info("Schema updated, ids are never given out twice in: %s", ", ".join(umgebaut))
        gesichert = True
    try:
        if _aufgabe_umbauen(gesichert):
            logger.info("Schema updated, table aufgabe rebuilt (tasks from messages without a Message-ID).")
    except Exception:  # noqa: BLE001
        logger.exception("Rebuilding table aufgabe failed; nexmail starts with the table as it is.")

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

    bereinigt = _herkunft_bereinigen()
    if bereinigt:
        logger.info("Credentials were taken out of the shown origin of %s calendar(s) or address book(s).", bereinigt)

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
