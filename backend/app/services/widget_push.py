"""Die Widgets der iPhone- und iPad-App: was sie zeigen, und wann sie hören, dass es sich geändert hat.

``GET /api/app/1/widget`` (``bild``) gibt ihnen alles in einer Antwort, denn iOS lässt einem Widget wenige Sekunden.
Wann ein Anstoß hinausgeht (WidgetKits eigener Push ab iOS 26, Ticket unter ``PUT /api/app/1/widgets/push``),
entscheidet das Gerätemodul (``nexgeraete.WidgetPushes``, geraete 0.2.0): nur wenn ``picture`` anders ist als beim
letzten Mal, gesammelt, mit Abstand und nie an das Gerät, das es selbst getan hat.

⚠️ **``picture`` ist weniger als ``bild``.** Apple gibt Widgets ein Tagesbudget an Anstößen. Einen kostet, was an den
ungelesenen Mails je Postfach anders ist: neue Post, gelesen, verschoben, gelöscht, gleich von wo. Gelesene markierte
Mails und die Punkte der Briefuhr für Gelesenes stehen in der Antwort, sind aber keinen eigenen Anstoß wert; sie gehen
mit dem nächsten mit.

⚠️ **Gehört wird am Commit** (``aenderungswache``), nicht an einzelnen Stellen. Nur Farbton und Symbol eines Postfachs
stehen in keinem Trigger, die meldet ``routers/konten.aendern`` selbst.
"""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import aenderungswache
from ..models import Konto, Nachricht, Ordner, utcnow
from ..vendor import nexgeraete
from . import geraete_store

#: Wie viele Mails das größte Widget nennt, und wie viel Textanfang eine Zeile zeigt.
ZEILEN = 6
ANREISSER = 160
#: So weit zurück zeichnen Briefuhr und Posttag, und höchstens so viele Punkte.
EINGANG_STUNDEN = 36
EINGANG_GRENZE = 80


class WidgetMail(BaseModel):
    id: int
    konto_id: str
    von_name: str
    von_adresse: str
    betreff: str
    anreisser: str
    datum: datetime
    markiert: bool
    hat_anhang: bool


class WidgetPostfach(BaseModel):
    id: str
    anzeigename: str
    adresse: str
    farbe: int
    farbton: str
    #: Der Ordner des Posteingangs und was darin ungelesen ist.
    posteingang: int
    ungelesen: int


class WidgetEingang(BaseModel):
    konto_id: str
    datum: datetime
    gelesen: bool


class WidgetBild(BaseModel):
    #: Ungelesen in allen Posteingängen, dieselbe Zahl wie am App-Symbol.
    ungelesen: int
    postfaecher: list[WidgetPostfach]
    #: Die neuesten ungelesenen Mails der Posteingänge, die neueste zuerst.
    neueste: list[WidgetMail]
    markiert_anzahl: int
    markierte: list[WidgetMail]
    #: Wann in den letzten anderthalb Tagen Post kam; ohne Absender und Betreff.
    eingaenge: list[WidgetEingang]


def _mail(n: Nachricht) -> WidgetMail:
    return WidgetMail(
        id=n.id,
        konto_id=n.konto_id,
        von_name=n.von_name,
        von_adresse=n.von_adresse,
        betreff=n.betreff,
        anreisser=n.anreisser[:ANREISSER],
        datum=n.datum,
        markiert=n.markiert,
        hat_anhang=n.hat_anhang,
    )


def _postfaecher(db: Session, benutzer_id: str) -> tuple[list[WidgetPostfach], list[int]]:
    """Die Postfächer in ihrer Reihenfolge, die einen Posteingang haben, dazu alle Posteingangs-Ordner."""
    zeilen = db.execute(
        select(Konto, Ordner.id)
        .join(Ordner, Ordner.konto_id == Konto.id)
        .where(Konto.benutzer_id == benutzer_id, Ordner.rolle == "posteingang")
        .order_by(Konto.reihenfolge, Konto.angelegt, Ordner.name, Ordner.id)
    ).all()
    eingaenge = [ordner_id for _, ordner_id in zeilen]
    ungelesen: dict[int, int] = {
        ordner_id: anzahl
        for ordner_id, anzahl in db.execute(
            select(Nachricht.ordner_id, func.count())
            .where(Nachricht.ordner_id.in_(eingaenge), Nachricht.gelesen.is_(False))
            .group_by(Nachricht.ordner_id)
        )
    }
    raus: dict[str, WidgetPostfach] = {}
    for konto, ordner_id in zeilen:
        if konto.id in raus:
            raus[konto.id].ungelesen += ungelesen.get(ordner_id, 0)
            continue
        raus[konto.id] = WidgetPostfach(
            id=konto.id,
            anzeigename=konto.anzeigename,
            adresse=konto.adresse,
            farbe=konto.farbe,
            farbton=konto.farbton or "",
            posteingang=ordner_id,
            ungelesen=ungelesen.get(ordner_id, 0),
        )
    return list(raus.values()), eingaenge


def _neueste(db: Session, eingaenge: list[int], bedingung: Any) -> list[WidgetMail]:
    return [
        _mail(n)
        for n in db.scalars(
            select(Nachricht)
            .where(Nachricht.ordner_id.in_(eingaenge), bedingung)
            .order_by(Nachricht.datum.desc(), Nachricht.id.desc())
            .limit(ZEILEN)
        )
    ]


def bild(db: Session, benutzer_id: str, jetzt: datetime | None = None) -> WidgetBild:
    """Alles, was die Widgets dieses Menschen zeichnen."""
    jetzt = jetzt or utcnow()
    postfaecher, eingaenge = _postfaecher(db, benutzer_id)
    markiert = Nachricht.markiert.is_(True)
    return WidgetBild(
        ungelesen=sum(p.ungelesen for p in postfaecher),
        postfaecher=postfaecher,
        neueste=_neueste(db, eingaenge, Nachricht.gelesen.is_(False)),
        markiert_anzahl=db.scalar(
            select(func.count()).select_from(Nachricht).where(Nachricht.ordner_id.in_(eingaenge), markiert)
        )
        or 0,
        markierte=_neueste(db, eingaenge, markiert),
        eingaenge=[
            WidgetEingang(konto_id=konto_id, datum=datum, gelesen=gelesen)
            for konto_id, datum, gelesen in db.execute(
                select(Nachricht.konto_id, Nachricht.datum, Nachricht.gelesen)
                .where(
                    Nachricht.ordner_id.in_(eingaenge),
                    Nachricht.datum >= jetzt - timedelta(hours=EINGANG_STUNDEN),
                    Nachricht.datum <= jetzt + timedelta(minutes=5),
                )
                .order_by(Nachricht.datum.desc(), Nachricht.id.desc())
                .limit(EINGANG_GRENZE)
            )
        ],
    )


def picture(store: geraete_store.GeraeteStore, account_id: Any) -> dict[str, Any]:
    """Was einen Anstoß wert ist: die ungelesenen Mails je Postfach, so wie die Widgets sie zeichnen."""
    postfaecher, eingaenge = _postfaecher(store.db, str(account_id))
    return {
        "postfaecher": [p.model_dump(mode="json") for p in postfaecher],
        "neueste": [
            m.model_dump(mode="json") for m in _neueste(store.db, eingaenge, Nachricht.gelesen.is_(False))
        ],
    }


@contextmanager
def _stores() -> Iterator[geraete_store.GeraeteStore]:
    from ..db import SessionLocal

    with SessionLocal() as db:
        yield geraete_store.store_fuer(db)


#: Die eine dieses Servers: ``routers/geraete.py`` gibt sie dem ``app_router``, ``main`` startet ihren Takt.
#: ⚠️ **Ohne ``kind``**: Wer „Neue Mail“ auf einem Gerät abschaltet, will keine Mitteilung, aber weiter ein Widget,
#: das stimmt.
WIDGETS = nexgeraete.WidgetPushes(
    geraete_store.KONFIGURATION,
    _stores,
    picture,
    send=lambda url, rumpf: geraete_store.senden(url, rumpf),
)

#: Einmal gebunden: Die Beobachtung am Commit ruft es mit den Benutzern und dem Gerät, das gehandelt hat.
note = WIDGETS.note
if note not in aenderungswache.MELDEN:
    aenderungswache.MELDEN.append(note)


__all__ = ["WIDGETS", "WidgetBild", "bild", "note", "picture"]
