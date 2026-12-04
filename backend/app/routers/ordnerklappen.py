"""Was in der Ordnerspalte auf- und zugeklappt ist, am Konto gespeichert (Issue #32, 04.12.2026).

Bis 0.39.1 hielt jeder Browser das selbst in ``localStorage`` (``nexmail.ordner_offen`` für die offenen Ordner mit
Unterordnern, ``nexmail.eingeklappt`` für die zugeklappten Postfächer). Gemeldet: Nach Schließen des Browsers und neuer
Anmeldung war alles wieder zu. Ein Browser, der beim Schließen seine Website-Daten löscht, nimmt beides mit; am Konto
übersteht es das, und jeder Browser der Person sieht denselben Baum.

⚠️ **„Noch nie gespeichert“ ist nicht „alles zu“.** ``gespeichert`` sagt der Oberfläche, ob am Konto schon etwas steht.
Ohne das könnte sie nicht entscheiden, ob sie den Stand des Browsers einmal hinaufschicken oder den des Kontos übernehmen
soll; „alles zugeklappt“ ist eine leere Liste und genauso gültig.

⚠️ **Nur Eigenes.** Gespeichert und zurückgegeben wird nur, was der Person heute über ihre Postfächer gehört; Fremdes,
Unbekanntes und Kaputtes fällt still weg, ebenso Doppelte. Ein gelöschter Ordner verschwindet beim Lesen von selbst.
"""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..deps import AngemeldeterBenutzer, DbSession
from ..models import Benutzer, Konto, Ordner

router = APIRouter(prefix="/api/ordnerklappen", tags=["ordnerklappen"])

#: Wer 80 Ordner in vier Postfächern hat, kommt hier nicht an; die Grenze hält nur Unsinn fern.
HOECHSTENS_ORDNER = 5000
HOECHSTENS_POSTFAECHER = 500


class Klappeingabe(BaseModel):
    #: Kennungen der Ordner, deren Unterordner zu sehen sind.
    offen: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=20000)
    #: Kennungen der Postfächer, die zugeklappt sind.
    zu: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=2000)


class Klappzustand(Klappeingabe):
    #: Steht am Konto schon ein Stand? Sonst darf der Browser seinen einmal hinaufschicken.
    gespeichert: bool = False


def _gelesen(person: Benutzer) -> tuple[list[str], list[str]] | None:
    """Was am Konto steht, oder ``None``, wenn noch nie etwas gespeichert wurde. Kaputtes zählt als nie gespeichert."""
    if not person.ordnerklappen:
        return None
    try:
        wert = json.loads(person.ordnerklappen)
    except ValueError:
        return None
    if not isinstance(wert, dict):
        return None

    def liste(schluessel: str) -> list[str]:
        roh = wert.get(schluessel)
        return [w for w in roh if isinstance(w, str)] if isinstance(roh, list) else []

    return liste("offen"), liste("zu")


def _eigene_ordner(db, person: Benutzer, kennungen: list[str]) -> list[str]:
    zahlen: list[int] = []
    for kennung in kennungen:
        kennung = kennung.strip()
        if kennung.isascii() and kennung.isdigit() and len(kennung) <= 18:
            zahlen.append(int(kennung))
    if not zahlen:
        return []
    eigene = set(
        db.scalars(
            select(Ordner.id)
            .join(Konto, Konto.id == Ordner.konto_id)
            .where(Konto.benutzer_id == person.id, Ordner.id.in_(set(zahlen)))
        )
    )
    raus: list[str] = []
    for zahl in dict.fromkeys(zahlen):
        if zahl in eigene:
            raus.append(str(zahl))
            if len(raus) >= HOECHSTENS_ORDNER:
                break
    return raus


def _eigene_postfaecher(db, person: Benutzer, kennungen: list[str]) -> list[str]:
    gewuenscht = [k.strip() for k in kennungen if k.strip()]
    if not gewuenscht:
        return []
    eigene = set(
        db.scalars(select(Konto.id).where(Konto.benutzer_id == person.id, Konto.id.in_(set(gewuenscht))))
    )
    return [k for k in dict.fromkeys(gewuenscht) if k in eigene][:HOECHSTENS_POSTFAECHER]


@router.get("", response_model=Klappzustand)
def lesen(person: AngemeldeterBenutzer, db: DbSession) -> Klappzustand:
    stand = _gelesen(person)
    if stand is None:
        return Klappzustand()
    offen, zu = stand
    return Klappzustand(
        offen=_eigene_ordner(db, person, offen), zu=_eigene_postfaecher(db, person, zu), gespeichert=True
    )


@router.put("", response_model=Klappzustand)
def schreiben(eingabe: Klappeingabe, person: AngemeldeterBenutzer, db: DbSession) -> Klappzustand:
    """Den ganzen Stand ersetzen (jeder Klick auf einen Pfeil, die einmalige Übernahme aus dem Browser)."""
    offen = _eigene_ordner(db, person, eingabe.offen)
    zu = _eigene_postfaecher(db, person, eingabe.zu)
    person.ordnerklappen = json.dumps({"offen": offen, "zu": zu})
    db.commit()
    return Klappzustand(offen=offen, zu=zu, gespeichert=True)
