"""Regeln — was mit einer Nachricht geschehen soll, bevor man sie sieht.

Der Lauf ist absichtlich schlicht: Regeln von oben nach unten, jede prüft ihre
Bedingungen, die erste mit ``stopp`` beendet den Lauf.

⚠️ **Ohne ``stopp`` ist eine Regelkette schwer zu deuten.** Eine Nachricht
läuft sonst durch alle Regeln, und die letzte schiebt sie dorthin, wo die
erste sie gerade weggeholt hat. „Meine Regeln tun nichts" heißt fast immer:
Sie tun zu viel.

⚠️ **Regeln laufen im Abgleich, nicht beim Anzeigen.** Sonst hinge das
Ergebnis davon ab, ob jemand hinsieht — und auf dem Telefon läge die Mail
noch im Posteingang, während sie hier schon einsortiert ist.

⚠️ **Im Text wird nur gesucht, was schon da ist.** Der Abgleich holt Kopfdaten,
nicht Texte; eine Bedingung auf den Inhalt trifft deshalb auf den Anreißer zu,
nicht auf die ganze Mail. Das steht auch in der Oberfläche — eine Bedingung,
die stiller weniger prüft als angenommen, ist schlimmer als keine.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from ..models import Benutzer, Nachricht, Ordner, Regel
from ..meldung import Meldung

logger = logging.getLogger("nexmail.regeln")

#: Worauf sich eine Bedingung beziehen kann.
FELDER = ("von", "an", "betreff", "inhalt")
#: Wie verglichen wird. Alles ohne Rücksicht auf Groß- und Kleinschreibung —
#: eine Regel, die an einem großen A scheitert, ist eine Falle.
VERGLEICHE = ("enthaelt", "enthaelt_nicht", "ist", "beginnt", "endet")
#: Was geschehen kann.
AKTIONEN = ("verschieben", "gelesen", "markieren", "schlagwort", "loeschen")

#: So viele Mails bekommen ein Schlagwort in einem Zug. „Jetzt anwenden" läuft
#: über ganze Ordner, und ein STORE mit dreitausend UIDs passt in keine Zeile.
SCHLAGWORT_BLOCK = 500


class RegelFehler(Meldung, RuntimeError):
    """Etwas, das der Betreiber lesen soll."""


def _liste(roh: str) -> list[dict]:
    try:
        wert = json.loads(roh or "[]")
        return [e for e in wert if isinstance(e, dict)]
    except (ValueError, TypeError):
        return []


def pruefen(bedingungen: list[dict], aktionen: list[dict]) -> None:
    """Was die Oberfläche schickt, bevor es in die Datenbank geht."""
    if not bedingungen:
        raise RegelFehler("regel_ohne_bedingung")
    if not aktionen:
        raise RegelFehler("regel_ohne_aktion")

    for b in bedingungen:
        if b.get("feld") not in FELDER:
            raise RegelFehler("feld_unbekannt", feld=b.get("feld"))
        if b.get("vergleich") not in VERGLEICHE:
            raise RegelFehler("vergleich_unbekannt", vergleich=b.get("vergleich"))
        if not str(b.get("wert", "")).strip():
            raise RegelFehler("bedingung_ohne_wert")

    for a in aktionen:
        if a.get("art") not in AKTIONEN:
            raise RegelFehler("aktion_unbekannt", aktion=a.get("art"))
        if a.get("art") == "verschieben" and not str(a.get("wert", "")).strip():
            raise RegelFehler("verschieben_ohne_ziel")
        if a.get("art") == "schlagwort" and not str(a.get("wert", "")).strip():
            raise RegelFehler("regel_ohne_schlagwort")


def ziele_pruefen(db: Session, person: Benutzer, konto_id: str, aktionen: list[dict]) -> None:
    """Jeder Zielordner von „Verschieben" gehört der Person, und zum Postfach der Regel, wenn sie eines hat.

    ⚠️ **Seit 0.37.0 (die App legt Regeln aus einer Mail an).** Angewandt hätte der Lauf ein fremdes Ziel ohnehin
    nicht (``_ziel_bestimmen``), aber gespeichert stand die Regel da und tat still nichts. Fremd und „gibt es nicht"
    melden dasselbe.
    """
    for a in aktionen:
        if a.get("art") != "verschieben":
            continue
        try:
            ordner = db.get(Ordner, int(str(a.get("wert", "")).strip()))
        except (TypeError, ValueError):
            ordner = None
        if (
            ordner is None
            or ordner.konto is None
            or ordner.konto.benutzer_id != person.id
            or (konto_id and ordner.konto_id != konto_id)
        ):
            raise RegelFehler("regel_ziel_unbekannt")


# --- Prüfen ---------------------------------------------------------------- #


def _personen(roh: str) -> list[str]:
    """Name und Adresse jedes Empfängers, je als eigener Wert."""
    werte: list[str] = []
    for eintrag in _liste(roh):
        for schluessel in ("a", "n"):
            wert = str(eintrag.get(schluessel) or "").strip()
            if wert:
                werte.append(wert)
    return werte


def _feldwerte(nachricht: Nachricht, feld: str) -> list[str]:
    """Die Werte, gegen die eine Bedingung auf ``feld`` prüft.

    ⚠️ **Jeder Wert für sich, nicht alles in einer Zeile** (20.12.2026). Bis
    dahin war „An" der JSON-Text der Empfänger (``[{"n": …, "a": …}]``) und der
    Inhalt Anreißer plus Text hintereinander. „Enthält" traf daran, „ist",
    „beginnt mit" und „endet auf" nie: Keine Adresse steht am Anfang eines
    JSON-Texts, und kein Text ist gleich sich selbst mit vorgesetztem Anreißer.
    Jetzt zählt der Name und die Adresse jedes Empfängers einzeln, beim
    Absender ebenso, und beim Inhalt der Text, wenn er da ist (sonst der
    Anreißer, siehe Kopf der Datei).
    """
    if feld == "von":
        return [w for w in (nachricht.von_name or "", nachricht.von_adresse or "") if w.strip()]
    if feld == "an":
        return _personen(nachricht.an_json) + _personen(nachricht.kopie_json)
    if feld == "betreff":
        return [nachricht.betreff or ""]
    # „inhalt": Was da ist. Siehe Kopf der Datei.
    return [nachricht.koerper_text or nachricht.anreisser or ""]


def _trifft_zu(nachricht: Nachricht, bedingung: dict) -> bool:
    werte = [w.strip().lower() for w in _feldwerte(nachricht, bedingung.get("feld", ""))]
    nadel = str(bedingung.get("wert", "")).strip().lower()
    if not nadel:
        return False
    vergleich = bedingung.get("vergleich")
    if vergleich == "enthaelt":
        return any(nadel in w for w in werte)
    if vergleich == "enthaelt_nicht":
        # ⚠️ In keinem Wert, nicht „in irgendeinem nicht": Sonst träfe „An
        # enthält nicht anna" auf eine Mail an Anna und Bernd, schon wegen Bernd.
        return all(nadel not in w for w in werte)
    if vergleich == "ist":
        return any(w == nadel for w in werte)
    if vergleich == "beginnt":
        return any(w.startswith(nadel) for w in werte)
    if vergleich == "endet":
        return any(w.endswith(nadel) for w in werte)
    return False


def regel_trifft(nachricht: Nachricht, regel: Regel) -> bool:
    bedingungen = _liste(regel.bedingungen_json)
    if not bedingungen:
        # ⚠️ Eine Regel ohne Bedingung trifft **nicht** auf alles zu. Sie ist
        # kaputt, und kaputt heißt hier: tut nichts. Alles andere wäre ein
        # Postfach, das sich über Nacht selbst leert.
        return False
    treffer = (_trifft_zu(nachricht, b) for b in bedingungen)
    return all(treffer) if regel.verknuepfung != "oder" else any(treffer)


# --- Anwenden -------------------------------------------------------------- #


def meine(db: Session, person: Benutzer, konto_id: str = "") -> list[Regel]:
    frage = select(Regel).where(Regel.benutzer_id == person.id)
    return sorted(
        (
            r
            for r in db.execute(frage).scalars().all()
            if not konto_id or not r.konto_id or r.konto_id == konto_id
        ),
        key=lambda r: (r.reihenfolge, r.id),
    )


def anwenden(db: Session, person: Benutzer, nachrichten: list[Nachricht]) -> dict[str, int]:
    """Die Regeln auf eine Handvoll Nachrichten anwenden.

    Gibt zurück, wie oft welche Aktion gegriffen hat. Das Verschieben läuft
    über ``handeln`` — also mit IMAP-Befehl und Abgleich, nicht nur lokal.
    """
    from . import abgleich, handeln as handelndienst
    from . import schlagworte as schlagwortdienst

    stand = {
        "geprueft": 0,
        "getroffen": 0,
        "verschoben": 0,
        "gelesen": 0,
        "markiert": 0,
        "verschlagwortet": 0,
    }
    if not nachrichten:
        return stand

    regeln = [r for r in meine(db, person) if r.aktiv]
    if not regeln:
        return stand

    # ⚠️ **Nach Zielordner sammeln, dann einmal verschieben.** Je Nachricht
    # einzeln hieße: je Nachricht eine IMAP-Verbindung. Bei zwanzig neuen
    # Mails dauert der Abgleich dann Minuten.
    zu_verschieben: dict[int, list[Nachricht]] = {}
    # ⚠️ **Gelesen und markiert gehen auf den Server, und zwar vor dem
    # Verschieben.** Bis 0.22.2 setzte die Regel nur die Spalte hier; der
    # nächste Abgleich las die Flags des Servers und nahm den Haken wieder
    # weg, und auf dem Telefon stand die Mail ohnehin weiter ungelesen.
    # MOVE und COPY nehmen die Flags mit, deshalb zuerst setzen.
    zu_lesen: dict[int, dict[int, Nachricht]] = {}
    zu_markieren: dict[int, dict[int, Nachricht]] = {}
    # ⚠️ **Das Schlagwort ist ein IMAP-Keyword und geht denselben Weg:** vor dem
    # Verschieben, denn danach trägt die Mail eine andere UID. Gemerkt wird das
    # Atom, nicht der Name: Umbenennen ändert nur die Anzeige.
    zu_schlagworten: dict[str, dict[int, Nachricht]] = {}

    for nachricht in nachrichten:
        stand["geprueft"] += 1
        getroffen = False
        for regel in regeln:
            if regel.konto_id and regel.konto_id != nachricht.konto_id:
                continue
            if not regel_trifft(nachricht, regel):
                continue
            getroffen = True

            for aktion in _liste(regel.aktionen_json):
                art = aktion.get("art")
                if art == "gelesen" and not nachricht.gelesen:
                    zu_lesen.setdefault(nachricht.ordner_id, {})[nachricht.id] = nachricht
                elif art == "markieren" and not nachricht.markiert:
                    zu_markieren.setdefault(nachricht.ordner_id, {})[nachricht.id] = nachricht
                elif art == "schlagwort":
                    atom = str(aktion.get("wert", "")).strip()
                    vorhanden = {a.lower() for a in schlagwortdienst.atome_lesen(nachricht)}
                    if atom and atom.lower() not in vorhanden:
                        zu_schlagworten.setdefault(atom, {})[nachricht.id] = nachricht
                elif art in ("verschieben", "loeschen"):
                    ziel = _ziel_bestimmen(db, nachricht, aktion, art)
                    if ziel is not None and ziel.id != nachricht.ordner_id:
                        zu_verschieben.setdefault(ziel.id, []).append(nachricht)

            if regel.stopp:
                break
        if getroffen:
            stand["getroffen"] += 1

    db.commit()

    stand["gelesen"] += _flag_setzen(db, zu_lesen, rb"\Seen", "gelesen")
    stand["markiert"] += _flag_setzen(db, zu_markieren, rb"\Flagged", "markiert")
    stand["verschlagwortet"] += _schlagworte_setzen(db, person, zu_schlagworten)

    for ordner_id, gruppe in zu_verschieben.items():
        ziel = db.get(Ordner, ordner_id)
        if ziel is None:
            continue
        # Eine Nachricht kann durch zwei Regeln in zwei Ordner gewiesen
        # werden. Der erste Treffer gewinnt; alles andere wäre ein Zug ins
        # Nichts, weil die Zeile nach dem ersten Verschieben nicht mehr da ist.
        frisch = [n for n in gruppe if db.get(Nachricht, n.id) is not None]
        if not frisch:
            continue
        try:
            handelndienst.verschieben(db, frisch, ziel)
            # ⚠️ Gezählt wird, was umzog, nicht was gemeint war (20.12.2026):
            # Was beim Warten auf das Postfach fortging, bleibt draußen, und
            # ein gescheiterter Teil einer gemischten Auswahl auch. Umgezogen
            # ist, wessen Zeile das Verschieben in dieser Sitzung entfernt hat.
            stand["verschoben"] += sum(1 for n in frisch if inspect(n).was_deleted)
        except abgleich.NachrichtWeg:
            # Beim Warten auf das Postfach schon fortgegangen: nichts zu tun.
            continue
        except handelndienst.HandelnFehler as fehler:
            # ⚠️ Eine Regel, die nicht greift, darf den Abgleich nicht
            # abbrechen - sonst kommt wegen einer krummen Regel gar keine Post
            # mehr an.
            logger.warning("A rule could not move messages: %s", fehler)

    if stand["getroffen"]:
        logger.info("Rules matched %s of %s message(s).", stand["getroffen"], stand["geprueft"])
    return stand


def _flag_setzen(
    db: Session, gruppen: dict[int, dict[int, Nachricht]], flag: bytes, spalte: str
) -> int:
    """Ein Flag je Ordner in einem Zug setzen, erst beim Server, dann hier.

    Scheitert der Server, bleibt die Spalte, wie sie ist: Ein Haken, den nur
    nexmail kennt, wäre beim nächsten Abgleich ohnehin wieder weg.
    """
    from . import abgleich, handeln as handelndienst, imap as imapdienst

    gesetzt = 0
    for ordner_id, nachrichten in gruppen.items():
        ordner = db.get(Ordner, ordner_id)
        if ordner is None or not nachrichten:
            continue
        try:
            with abgleich.HALTER.schloss(ordner.konto_id):
                # ⚠️ Was beim Warten auf das Schloss verschwand, bleibt draußen (20.12.2026).
                da = abgleich.noch_vorhanden(db, list(nachrichten.values()))
                if not da:
                    continue
                uids = [n.uid for n in da]
                klient = imapdienst.fuer_konto(db, ordner.konto)
                try:
                    # Neu nummeriert und noch nicht abgeglichen: keine Flags an fremde Mails (20.12.2026).
                    handelndienst._uidvaliditaet_pruefen(
                        klient.select_folder(ordner.pfad, readonly=False), ordner
                    )
                    for i in range(0, len(uids), 500):
                        klient.add_flags(uids[i : i + 500], [flag])
                finally:
                    try:
                        klient.logout()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as fehler:  # noqa: BLE001
            # ⚠️ Wie beim Verschieben: Eine Regel, die nicht greift, darf den
            # Abgleich nicht abbrechen.
            logger.warning("A rule could not set %s: %s", spalte, fehler)
            continue
        for nachricht in da:
            setattr(nachricht, spalte, True)
        gesetzt += len(uids)
    db.commit()
    return gesetzt


def _schlagworte_setzen(
    db: Session, person: Benutzer, gruppen: dict[str, dict[int, Nachricht]]
) -> int:
    """Je Schlagwort über ``schlagworte.zuweisen``: erst der Server, dann hier.

    ⚠️ **Auch ein gelöschtes Schlagwort hält nichts auf.** Die Regel kennt nur
    das Atom; gibt es die Definition nicht mehr, greift diese eine Aktion nicht,
    und Verschieben und Gelesen laufen trotzdem.
    """
    from . import schlagworte as schlagwortdienst

    gesetzt = 0
    for atom, nachrichten in gruppen.items():
        zeilen = list(nachrichten.values())
        for start in range(0, len(zeilen), SCHLAGWORT_BLOCK):
            try:
                gesetzt += schlagwortdienst.zuweisen(
                    db, person, zeilen[start : start + SCHLAGWORT_BLOCK], atom, True
                )
            except Exception as fehler:  # noqa: BLE001
                # Wie beim Verschieben: Eine Regel, die nicht greift, darf den
                # Abgleich nicht abbrechen.
                db.rollback()
                logger.warning("A rule could not set a tag: %s", fehler)
                break
    return gesetzt


def _ziel_bestimmen(db: Session, nachricht: Nachricht, aktion: dict, art: str) -> Ordner | None:
    if art == "loeschen":
        return (
            db.execute(
                select(Ordner).where(
                    Ordner.konto_id == nachricht.konto_id, Ordner.rolle == "papierkorb"
                )
            )
            .scalars()
            .first()
        )
    try:
        ordner = db.get(Ordner, int(str(aktion.get("wert", "")).strip()))
    except (TypeError, ValueError):
        return None
    # ⚠️ Nie in ein fremdes Postfach. Eine Regel mit einem alten Zielordner
    # würde sonst Post quer über Konten schieben.
    if ordner is None or ordner.konto_id != nachricht.konto_id:
        return None
    return ordner


def rueckwirkend(db: Session, person: Benutzer, ordner: Ordner) -> dict[str, int]:
    """Die Regeln auf einen bestehenden Ordner anwenden.

    ⚠️ **Das ist der Grund, warum Regeln überhaupt benutzt werden.** Wer sie
    anlegt, hat schon dreitausend Mails im Posteingang - eine Regel, die erst
    ab morgen gilt, räumt nichts auf.
    """
    nachrichten = (
        db.execute(select(Nachricht).where(Nachricht.ordner_id == ordner.id)).scalars().all()
    )
    return anwenden(db, person, list(nachrichten))


__all__ = [
    "AKTIONEN",
    "FELDER",
    "RegelFehler",
    "VERGLEICHE",
    "anwenden",
    "meine",
    "pruefen",
    "regel_trifft",
    "rueckwirkend",
]
