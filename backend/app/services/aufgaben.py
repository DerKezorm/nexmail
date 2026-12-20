"""Aufgaben: Mails, die noch etwas von einem wollen.

⚠️ **Eine Aufgabe zeigt auf eine Mail, sie kopiert sie nicht.** Angeklickt
oeffnet sie die Mail; abgehakt bleibt die Mail, wo sie ist. nexmail wird kein
Aufgabenverwalter — es merkt sich nur, was noch offen ist.

⚠️ **Und sie ueberlebt ihre Mail.** Wer im Papierkorb aufraeumt, soll nicht
lautlos seine Aufgabenliste mitloeschen. Eine Aufgabe, die genau dann
verschwindet, wenn man sie braucht, ist schlimmer als keine.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Aufgabe, Benutzer, Nachricht
from ..meldung import Meldung

logger = logging.getLogger("nexmail.aufgaben")


class AufgabenFehler(Meldung):
    """Mit einem Satz, den man zeigen kann."""


@dataclass
class Sicht:
    """Eine Aufgabe, wie die Oberflaeche sie braucht.

    ``nachricht_id`` ist die **aktuelle** Kennung, frisch nachgeschlagen —
    nicht die gespeicherte. ``verwaist`` heisst: Die Mail ist nicht mehr da.
    """

    aufgabe: Aufgabe
    nachricht_id: int | None
    verwaist: bool


def _jetzt() -> datetime:
    return datetime.now(timezone.utc)


#: Mails, die nexmail gerade selbst verschoben hat und deren Zielordner noch
#: nicht nachgezogen ist: ``(benutzer_id, message_id)`` → Frist (``time.monotonic``).
#:
#: ⚠️ **Ohne das zeigte die Aufgabe nach dem eigenen Verschieben kurz „Mail
#: nicht mehr da“.** ``handeln`` entfernt die Zeile im Quellordner sofort, die
#: neue im Ziel entsteht erst beim Nachziehen im Hintergrund (bei vollem
#: Zielordner Sekunden). Dazwischen findet ``_wiederfinden`` nichts. Die Mail
#: ist aber nicht weg, nur unterwegs: Die Aufgabe ist dann nicht verwaist, nur
#: ohne Verweis, bis das Nachziehen fertig ist oder die Frist abläuft.
_UNTERWEGS: dict[tuple[str, str], float] = {}
_UNTERWEGS_SCHLOSS = threading.Lock()
#: Länger wartet niemand auf das Nachziehen; danach gilt wieder, was die Datenbank weiß.
UNTERWEGS_HOECHSTENS = 60.0


def unterwegs(benutzer_id: str, message_ids: list[str]) -> None:
    """Diese Mails verschiebt nexmail gerade (vor dem Entfernen der Zeilen aufrufen)."""
    jetzt = time.monotonic()
    frist = jetzt + UNTERWEGS_HOECHSTENS
    with _UNTERWEGS_SCHLOSS:
        # ⚠️ Erst ausfegen: Scheitert ein Zug zwischen hier und dem Nachziehen, ruft niemand ``angekommen``, und eine
        # Mail ohne Aufgabe liest ihren Eintrag nie. So trägt der Merker nie mehr als die Züge der letzten Frist.
        for schluessel in [s for s, f in _UNTERWEGS.items() if f < jetzt]:
            del _UNTERWEGS[schluessel]
        for mid in message_ids:
            if mid:
                _UNTERWEGS[(benutzer_id, mid)] = frist


def angekommen(benutzer_id: str, message_ids: list[str]) -> None:
    """Das Nachziehen ist durch (gelungen oder nicht): Ab jetzt zählt die Datenbank."""
    with _UNTERWEGS_SCHLOSS:
        for mid in message_ids:
            _UNTERWEGS.pop((benutzer_id, mid), None)


def ist_unterwegs(benutzer_id: str, message_id: str) -> bool:
    if not message_id:
        return False
    with _UNTERWEGS_SCHLOSS:
        frist = _UNTERWEGS.get((benutzer_id, message_id))
        if frist is None:
            return False
        if frist < time.monotonic():
            del _UNTERWEGS[(benutzer_id, message_id)]
            return False
        return True


def verwaist(benutzer: Benutzer, aufgabe: Aufgabe, mail: Nachricht | None) -> bool:
    """Die Mail ist nicht mehr da, und nexmail schiebt sie auch nicht gerade selbst."""
    return mail is None and not ist_unterwegs(benutzer.id, aufgabe.message_id)


def _wiederfinden(db: Session, benutzer: Benutzer, aufgabe: Aufgabe) -> Nachricht | None:
    """Die Mail zur Aufgabe — auch wenn sie inzwischen woanders liegt.

    ⚠️ **Zuerst ueber die ``Message-ID``.** Wer eine Mail vom Telefon aus in
    einen anderen Ordner schiebt, bekommt beim naechsten Abgleich eine neue
    Zeile mit neuer Kennung; die gespeicherte zeigt ins Leere. Die
    ``Message-ID`` vergibt der absendende Server und bleibt.

    Nur wenn eine Mail gar keine hat — es gibt solche —, zaehlt die Zeile.
    """
    if aufgabe.message_id:
        treffer = db.execute(
            select(Nachricht).where(
                Nachricht.benutzer_id == benutzer.id,
                Nachricht.message_id == aufgabe.message_id,
            )
        ).scalars().first()
        if treffer is not None:
            return treffer

    if aufgabe.nachricht_id is None:
        return None
    zeile = db.get(Nachricht, aufgabe.nachricht_id)
    return zeile if zeile is not None and zeile.benutzer_id == benutzer.id else None


def mails_der_aufgabe(db: Session, benutzer: Benutzer, aufgabe: Aufgabe) -> list[Nachricht]:
    """Jede Fassung der Mail zur Aufgabe in ihrem Postfach, fuer Schlagworte
    ueber ``/api/v1`` (Issue #17).

    ⚠️ **Alle Fassungen, nicht die erste.** Liegt dieselbe Mail als Kopie in
    zwei Ordnern, traegt sonst nur eine davon das Schlagwort, und welche,
    haengt an der Reihenfolge der Datenbank. Wer „traité" setzt, meint die
    Mail, nicht eine ihrer Zeilen.

    ⚠️ **Nur im Postfach der Aufgabe.** Dieselbe Message-ID kann in einem
    zweiten Postfach liegen (eine Mail an beide Adressen); das steht vielleicht
    gar nicht am Schluessel, der fragt.
    """
    if aufgabe.message_id:
        abfrage = select(Nachricht).where(
            Nachricht.benutzer_id == benutzer.id,
            Nachricht.message_id == aufgabe.message_id,
        )
        if aufgabe.konto_id:
            abfrage = abfrage.where(Nachricht.konto_id == aufgabe.konto_id)
        treffer = list(db.execute(abfrage.order_by(Nachricht.id)).scalars().all())
        if treffer:
            return treffer
    mail = _wiederfinden(db, benutzer, aufgabe)
    if mail is None or (aufgabe.konto_id and mail.konto_id != aufgabe.konto_id):
        return []
    return [mail]


def alle(
    db: Session, benutzer: Benutzer, *, mit_gesendeten: bool = False, mit_versteckten: bool = False
) -> list[Sicht]:
    """Offene zuerst, in der gezogenen Reihenfolge; Erledigte darunter.

    ⚠️ **Erledigte verschwinden nicht.** Wer gerade abgehakt hat, will es
    einen Moment lang noch sehen — und wer sich vertan hat, will es
    zurueckholen koennen, ohne die Mail zu suchen.

    ⚠️ **Nur Gesendetes schon** (``Aufgabe.nur_gesendet``): Die Aufgabe lebt
    beim Empfaenger des Webhooks, hier stuende sie fuer immer offen.
    ``mit_gesendeten`` braucht nur das Fenster, das sagt, wohin eine Mail
    schon ging.

    ⚠️ **Eigene Liste aus** (``Benutzer.aufgaben_eigene``, MAIL-2 AC-16):
    Eigene Zeilen bleiben gespeichert, stehen aber nicht in der Liste, bis der
    Schalter wieder an ist. ``mit_versteckten`` braucht nur die Antwort auf
    „Zu Aufgabe machen", die auch eine versteckte Aufgabe nennen kann.
    """
    abfrage = select(Aufgabe).where(Aufgabe.benutzer_id == benutzer.id)
    if not mit_gesendeten:
        abfrage = abfrage.where(Aufgabe.nur_gesendet.is_(False))
    if not benutzer.aufgaben_eigene and not mit_versteckten:
        abfrage = abfrage.where(Aufgabe.fern_art != "")
    zeilen = db.execute(
        abfrage.order_by(
            # SQLite sortiert NULL zuerst — genau richtig: offen vor erledigt.
            Aufgabe.erledigt.is_(None).desc(),
            Aufgabe.reihenfolge,
            Aufgabe.id,
        )
    ).scalars().all()

    heraus: list[Sicht] = []
    for a in zeilen:
        mail = _wiederfinden(db, benutzer, a)
        if mail is not None and mail.id != a.nachricht_id:
            # Die Mail ist umgezogen — die Aufgabe zieht mit.
            a.nachricht_id = mail.id
        heraus.append(
            Sicht(aufgabe=a, nachricht_id=mail.id if mail else None, verwaist=verwaist(benutzer, a, mail))
        )
    db.commit()
    return heraus


def vorhandene(db: Session, benutzer: Benutzer, nachricht: Nachricht) -> Aufgabe | None:
    """Die Aufgabe, die es zu dieser Mail schon gibt, auch eine versteckte oder nur gesendete.

    ⚠️ **Ohne ``Message-ID`` zaehlt die Zeile** (20.12.2026). Sonst sah jede
    Mail ohne Kennung aus wie jede andere ohne: Die zweite Aufgabe daraus
    scheiterte an der Eindeutigkeit, und dieselbe Mail zweimal gab ein Doppel.
    Zieht eine solche Mail um, findet die Zeile sie nicht mehr; dann entsteht
    eine zweite Aufgabe, wie es ohne bestaendige Kennung nicht anders geht.
    """
    abfrage = select(Aufgabe).where(Aufgabe.benutzer_id == benutzer.id)
    if nachricht.message_id:
        abfrage = abfrage.where(Aufgabe.message_id == nachricht.message_id)
    else:
        abfrage = abfrage.where(Aufgabe.message_id == "", Aufgabe.nachricht_id == nachricht.id)
    return db.execute(abfrage.order_by(Aufgabe.id)).scalars().first()


def anlegen(db: Session, benutzer: Benutzer, nachricht_id: int) -> Aufgabe:
    nachricht = db.get(Nachricht, nachricht_id)
    if nachricht is None or nachricht.benutzer_id != benutzer.id:
        raise AufgabenFehler("nachricht_unbekannt")

    schon = vorhandene(db, benutzer, nachricht)
    if schon is not None:
        # ⚠️ Kein Fehler. Zweimal „zu Aufgabe machen" ist ein Verklicken,
        # keine Ausnahme — und eine Fehlermeldung dafuer waere Schikane.
        return schon

    # Neue Aufgaben kommen nach oben: Was man gerade vorgemerkt hat, ist das,
    # woran man denkt.
    kleinste = db.execute(
        select(Aufgabe.reihenfolge)
        .where(Aufgabe.benutzer_id == benutzer.id)
        .order_by(Aufgabe.reihenfolge)
        .limit(1)
    ).scalar()

    aufgabe = Aufgabe(
        benutzer_id=benutzer.id,
        konto_id=nachricht.konto_id,
        nachricht_id=nachricht.id,
        message_id=nachricht.message_id,
        betreff=nachricht.betreff,
        von_name=nachricht.von_name,
        von_adresse=nachricht.von_adresse,
        mail_datum=nachricht.datum,
        reihenfolge=(kleinste if kleinste is not None else 0) - 1,
    )
    db.add(aufgabe)
    db.commit()
    logger.info("A message was turned into a task.")
    return aufgabe


def eine(db: Session, benutzer: Benutzer, aufgabe_id: int) -> Aufgabe:
    aufgabe = db.get(Aufgabe, aufgabe_id)
    if aufgabe is None or aufgabe.benutzer_id != benutzer.id:
        raise AufgabenFehler("aufgabe_unbekannt")
    return aufgabe


def abhaken(db: Session, benutzer: Benutzer, aufgabe_id: int, erledigt: bool) -> Aufgabe:
    aufgabe = eine(db, benutzer, aufgabe_id)
    # ⚠️ **Schon erledigt bleibt erledigt, mit der alten Zeit** (20.12.2026): Ein zweiter Haken (``/api/v1``, MCP,
    # ein Doppelklick) setzte die Zeit neu, und ein Webhook-Empfänger sah eine erledigte Aufgabe wandern.
    if not erledigt:
        aufgabe.erledigt = None
    elif aufgabe.erledigt is None:
        aufgabe.erledigt = _jetzt()
    db.commit()
    return aufgabe


def faelligkeit(
    db: Session, benutzer: Benutzer, aufgabe_id: int, wann: datetime | None
) -> Aufgabe:
    aufgabe = eine(db, benutzer, aufgabe_id)
    aufgabe.faellig = wann
    db.commit()
    return aufgabe


def entfernen(db: Session, benutzer: Benutzer, aufgabe_id: int) -> None:
    db.delete(eine(db, benutzer, aufgabe_id))
    db.commit()
    logger.info("A task was removed.")


def ordnen(db: Session, benutzer: Benutzer, reihenfolge: list[int]) -> None:
    """Die gezogene Reihenfolge uebernehmen.

    ⚠️ **Nur was mitkommt, wird umgestellt.** Wer eine Kennung schickt, die
    ihm nicht gehoert oder die es nicht gibt, stellt damit nichts um — und
    bekommt auch keinen Fehler: Die Liste kann sich zwischen Laden und Ziehen
    geaendert haben, und ein Abbruch mitten im Sortieren waere die schlechteste
    Antwort darauf.
    """
    meine = {
        a.id: a
        for a in db.execute(
            select(Aufgabe).where(Aufgabe.benutzer_id == benutzer.id)
        ).scalars().all()
    }
    for platz, kennung in enumerate(reihenfolge):
        if kennung in meine:
            meine[kennung].reihenfolge = platz
    db.commit()


def offene(db: Session, benutzer: Benutzer) -> int:
    """Wie viele noch offen sind — fuer die Zahl an der Leiste."""
    abfrage = select(Aufgabe.id).where(
        Aufgabe.benutzer_id == benutzer.id,
        Aufgabe.erledigt.is_(None),
        Aufgabe.nur_gesendet.is_(False),
    )
    if not benutzer.aufgaben_eigene:
        abfrage = abfrage.where(Aufgabe.fern_art != "")
    return len(db.execute(abfrage).all())
