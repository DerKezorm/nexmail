"""Die Favoriten der Ordnerspalte, am Konto gespeichert (29.11.2026).

Bis 0.35.3 hielt der Browser sie in ``localStorage`` (``nexmail.favoriten``); die Oberfläche lädt eine solche Liste
einmal hoch, wenn die des Kontos noch leer ist. Die iPhone-App liest und schreibt dieselbe Liste über
``/api/app/1/favorites`` (Zweitschrift in ``routers/app1.py``).

⚠️ **Nur eigene Ordner.** Gespeichert wird nur, was über die Postfächer der Person ihr gehört; Fremdes, Unbekanntes und
Kaputtes fällt still weg, Doppelte auch, die Reihenfolge bleibt. Auch beim Lesen zählt nur, was ihr heute noch gehört:
Ein gelöschter Ordner oder ein entferntes Postfach verschwindet aus der Antwort, ohne dass jemand speichern muss.
"""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..deps import AngemeldeterBenutzer, DbSession
from ..models import Benutzer, Konto, Ordner

router = APIRouter(prefix="/api/favoriten", tags=["favoriten"])

#: Mehr hat niemand angeheftet; die Grenze hält nur Unsinn aus der Datenbank.
HOECHSTENS = 200


class Favoriten(BaseModel):
    #: Ordnerkennungen als Zeichenketten, in der Reihenfolge der Anzeige.
    ordner: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=1000)


def _gespeichert(person: Benutzer) -> list[str]:
    """Was am Konto steht; Kaputtes zählt als „keine Favoriten“."""
    try:
        wert = json.loads(person.favoriten) if person.favoriten else []
    except ValueError:
        return []
    return [w for w in wert if isinstance(w, str)] if isinstance(wert, list) else []


def nur_eigene(db, person: Benutzer, kennungen: list[str]) -> list[str]:
    """Die Kennungen, deren Ordner der Person gehören, ohne Doppelte, höchstens ``HOECHSTENS``, Reihenfolge bleibt."""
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
    gesehen: set[int] = set()
    for zahl in zahlen:
        if zahl in eigene and zahl not in gesehen:
            gesehen.add(zahl)
            raus.append(str(zahl))
            if len(raus) >= HOECHSTENS:
                break
    return raus


@router.get("", response_model=Favoriten)
def lesen(person: AngemeldeterBenutzer, db: DbSession) -> Favoriten:
    return Favoriten(ordner=nur_eigene(db, person, _gespeichert(person)))


@router.put("", response_model=Favoriten)
def schreiben(eingabe: Favoriten, person: AngemeldeterBenutzer, db: DbSession) -> Favoriten:
    """Die ganze Liste ersetzen (Stern im Ordnermenü, Umsortieren, die einmalige Übernahme aus dem Browser)."""
    sauber = nur_eigene(db, person, eingabe.ordner)
    person.favoriten = json.dumps(sauber)
    db.commit()
    return Favoriten(ordner=sauber)
