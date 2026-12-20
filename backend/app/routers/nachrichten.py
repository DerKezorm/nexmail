"""Nachrichten lesen.

⚠️ **Jede Abfrage geht durch ``benutzer_id``.** Nicht durch verstreute
``where``-Bedingungen. Ein vergessenes Filter wäre
hier kein Anzeigefehler, sondern fremde Post.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, false, func, or_, select
from sqlalchemy.orm.exc import StaleDataError

from ..config import get_settings
from ..db import einstellung_lesen
from ..deps import AngemeldeterBenutzer, DbSession
from ..models import Anhang, Konto, Nachricht, Ordner, utcnow
from ..services import (
    abbestellen as abbestelldienst,
    abgleich,
    absenderpruefung,
    aliase as aliasdienst,
    anmeldebremse,
    bereinigen,
    bildfreigaben,
    bildvermittler,
    ereignisse as ereignisdienst,
    handeln,
    imap as imapdienst,
    kidienst,
    konten as kontendienst,
    mime,
    postfachnetz,
    schlagworte as schlagwortdienst,
    vorladen as vorladedienst,
    zeit as zeitdienst,
    wiedervorlage as wiedervorlagedienst,
)
from .einstellungen import SCHLUESSEL_ZEITZONE
from ..meldung import MeldungHttp

logger = logging.getLogger("nexmail.nachrichten")

router = APIRouter(prefix="/api/nachrichten", tags=["nachrichten"])


#: Seit 20.12.2026 in ``mime``, weil Ordner und Kalender denselben Kopf brauchen.
_anhang_disposition = mime.anhang_disposition


class Person(BaseModel):
    name: str = ""
    adresse: str = ""


class Zeile(BaseModel):
    id: int
    konto_id: str
    ordner_id: int
    von: Person
    #: Die ersten Empfänger. In Gesendet und Entwürfe ist das, wer die Zeile
    #: benennt; der Absender ist dort man selbst. ``Voll`` trägt alle.
    an: list[Person] = []
    betreff: str
    anreisser: str
    datum: datetime
    gelesen: bool
    markiert: bool
    beantwortet: bool
    hat_anhang: bool
    #: ``hoch`` | ``normal`` | ``niedrig`` — beim Abgleich aus den Kopfzeilen
    #: gedeutet. Die Liste zeigt bei ``hoch`` ein Ausrufezeichen.
    wichtigkeit: str = "normal"
    groesse: int
    #: Wie viele Nachrichten der Strang hat — ueber alle Ordner. 1 heisst:
    #: kein Strang. Nur bei ``gruppiert=true`` groesser als 1.
    strang_anzahl: int = 1
    strang_ungelesen: int = 0
    #: Der Schluessel, mit dem sich der Strang aufklappen laesst.
    thread_key: str = ""
    #: Die Schlagwort-Atome dieser Mail — die Oberflaeche macht daraus die
    #: Farbmarken (Definitionen kommen aus /api/schlagworte).
    schlagworte: list[str] = []
    #: Hat die Mail die Absenderpruefung beim gewohnten Pruefer ihres
    #: Postfachs bestanden? Nur dann fragt die Oberflaeche nach dem
    #: Markenlogo (``services/absenderpruefung.py``, Diskussion #4).
    absender_geprueft: bool = False


class AnhangZeile(BaseModel):
    id: int
    dateiname: str
    mime: str
    groesse: int
    inline: bool


class Abbestellweg(BaseModel):
    #: ``einklick`` | ``seite`` | ``mail`` (``services/abbestellen.py``)
    art: str
    #: Die Seite oder die ``mailto:``-Adresse. Bei ``einklick`` geht sie nicht
    #: durch die Oberfläche, der Server liest sie aus der gespeicherten Mail.
    ziel: str
    #: Was die Rückfrage nennt: die Domain oder die Adresse.
    stelle: str
    #: Ging die Abmeldung schon hinaus?
    erledigt: bool = False


class Voll(Zeile):
    kopie: list[Person]
    #: Bereinigt und mit ausgeklinkten Bildern.
    html: str
    text: str
    #: Wie viele Bilder noch ausgeklinkt sind. ⚠️ **Nicht die Spalte, sondern
    #: der Stand fuer diese Antwort:** Ist der Absender freigegeben oder steht
    #: „Bilder immer anzeigen" an, sind die Bilder schon drin — dann ist die
    #: Zahl 0, und der Hinweisbalken erscheint gar nicht erst.
    geblockte_bilder: int
    #: Ob dieser Absender dauerhaft freigegeben ist — der Balken bietet dann
    #: kein zweites Mal „immer laden" an.
    absender_freigegeben: bool = False
    #: Legt die Mail eigene Farben fest? Dann rechnet sie mit hellem Grund und
    #: bekommt ihn auch — siehe ``bereinigen.faerbt_sich_selbst``.
    faerbt_sich_selbst: bool = False
    anhaenge: list[AnhangZeile]
    #: Wie man sich von dieser Liste abmeldet; ``None`` heißt: kein Knopf.
    abbestellen: Abbestellweg | None = None


def _abbestellweg(nachricht: Nachricht, vertraut: dict[str, str]) -> Abbestellweg | None:
    weg = abbestelldienst.weg(nachricht, vertraut)
    if weg is None:
        return None
    return Abbestellweg(
        art=weg.art,
        ziel="" if weg.art == "einklick" else weg.ziel,
        stelle=weg.stelle,
        erledigt=nachricht.abbestellt_am is not None,
    )


def _personen(roh: str) -> list[Person]:
    try:
        return [Person(name=e.get("n", ""), adresse=e.get("a", "")) for e in json.loads(roh or "[]")]
    except (ValueError, AttributeError):
        return []


def _vertraut(db, nachrichten) -> dict[str, str]:
    """Die gewohnten Pruefer der Postfaecher dieser Zeilen, einmal je Abruf."""
    return absenderpruefung.vertraute_pruefer(db, {n.konto_id for n in nachrichten})


#: ⚠️ Eine Rundmail hat Hunderte Empfänger, und die Liste holt bis zu 500 Zeilen.
ZEILE_EMPFAENGER = 10


def _zeile(n: Nachricht, vertraut: dict[str, str] | None = None) -> Zeile:
    return Zeile(
        id=n.id,
        konto_id=n.konto_id,
        ordner_id=n.ordner_id,
        von=Person(name=n.von_name, adresse=n.von_adresse),
        an=_personen(n.an_json)[:ZEILE_EMPFAENGER],
        betreff=n.betreff,
        anreisser=n.anreisser,
        datum=n.datum,
        gelesen=n.gelesen,
        markiert=n.markiert,
        beantwortet=n.beantwortet,
        hat_anhang=n.hat_anhang,
        wichtigkeit=n.wichtigkeit,
        groesse=n.groesse,
        thread_key=n.thread_key,
        schlagworte=schlagwortdienst.atome_lesen(n),
        absender_geprueft=absenderpruefung.geprueft(n, vertraut or {}),
    )


@router.get("", response_model=list[Zeile])
def liste(
    person: AngemeldeterBenutzer,
    db: DbSession,
    ordner_id: int | None = None,
    #: Ohne Ordner: alle Posteingänge. Das ist die zusammengeführte Ansicht.
    nur_posteingaenge: bool = False,
    suche: str = "",
    #: ``alle`` | ``ungelesen`` | ``markiert``
    #:
    #: ⚠️ **Im Server gefiltert, nicht im Browser.** Die Oberfläche hält nur
    #: die neuesten Zeilen eines Ordners — ein Filter darin fände die
    #: markierte Mail von vor drei Monaten nie und meldete „keine".
    filter: str = "alle",
    #: Kommagetrennte Postfach-Kennungen. Leer heißt: alle Postfächer.
    #:
    #: ⚠️ **Die Einschränkung gehört in den Server, nicht in den Browser.**
    #: Die Oberfläche hält nur die neuesten 200 Zeilen. Wer sie erst holt und
    #: dann nach Postfach aussiebt, zeigt bei einem vollen Posteingang womöglich
    #: drei Mails und behauptet damit, mehr gebe es nicht.
    konto_ids: str = "",
    grenze: int = Query(default=100, le=500),
    versatz: int = 0,
    #: Weiterlesen **hinter** dieser Zeile: ``<ISO-Datum>,<id>``.
    #:
    #: ⚠️ **Nicht über ``versatz`` blättern.** Die Liste steht nach Datum,
    #: und oben kommt ständig Neues dazu. Trifft zwischen zwei Seiten eine
    #: Mail ein, rutscht alles um eins nach unten: Seite 2 beginnt mit der
    #: letzten Zeile von Seite 1. Der Betreiber sieht Nachrichten doppelt und
    #: eine andere gar nicht — und hält es für einen Abgleichfehler.
    #:
    #: Deshalb der Merkpunkt: „gib mir, was älter ist als das hier". Die
    #: Kennung muss mit, weil zwei Mails dieselbe Sekunde tragen können.
    nach: str = "",
    #: Nur Mails mit diesem Schlagwort-Atom.
    #:
    #: ⚠️ **Im Server gefiltert, nicht im Browser** — dieselbe Regel wie beim
    #: ungelesen-Filter: Die Oberflaeche haelt nur die neuesten Zeilen; ein
    #: Filter darin faende die markierte Mail von vor drei Monaten nie.
    schlagwort: str = "",
    #: Einen Strang zu einer Zeile zusammenfassen.
    #:
    #: ⚠️ **Gezeigt wird die neueste Nachricht im gerade sichtbaren Bereich**,
    #: gezaehlt wird ueber **alle** Ordner. Das klingt widerspruechlich und ist
    #: es nicht: Im Posteingang will man sehen, was dort zuletzt ankam — aber
    #: wissen, dass man schon geantwortet hat.
    gruppiert: bool = False,
) -> list[Zeile]:
    abfrage = select(Nachricht).where(Nachricht.benutzer_id == person.id)

    gewuenscht = [k for k in konto_ids.split(",") if k]
    if gewuenscht:
        # ⚠️ Über die Ordner des Postfachs, und die Postfächer selbst noch
        # einmal am Benutzer geprüft: Eine fremde Kennung darf hier nichts
        # herausholen, auch wenn sie echt ist.
        erlaubte = (
            select(Ordner.id)
            .join(Konto, Konto.id == Ordner.konto_id)
            .where(Konto.benutzer_id == person.id, Konto.id.in_(gewuenscht))
        )
        abfrage = abfrage.where(Nachricht.ordner_id.in_(erlaubte))

    if ordner_id is not None:
        abfrage = abfrage.where(Nachricht.ordner_id == ordner_id)
    elif nur_posteingaenge:
        eingaenge = (
            select(Ordner.id)
            .join(Konto, Konto.id == Ordner.konto_id)
            .where(Konto.benutzer_id == person.id, Ordner.rolle == "posteingang")
        )
        abfrage = abfrage.where(Nachricht.ordner_id.in_(eingaenge))

    if filter == "ungelesen":
        abfrage = abfrage.where(Nachricht.gelesen.is_(False))
    elif filter == "markiert":
        abfrage = abfrage.where(Nachricht.markiert.is_(True))
    elif filter == "anhang":
        abfrage = abfrage.where(Nachricht.hat_anhang.is_(True))
    elif filter == "an_mich":
        # ⚠️ **Hauptadressen und Aliasse, klein verglichen.** ``an_json`` trägt
        # sie schon klein; eine Adresse fremder Schreibweise fände sonst nichts.
        eigene = {k.adresse.lower() for k in kontendienst.meine(db, person)}
        for konto in kontendienst.meine(db, person):
            eigene.update(a.adresse.lower() for a in aliasdienst.lesen(konto))
        abfrage = abfrage.where(or_(*(Nachricht.an_json.contains(f'"{a}"') for a in eigene), false()))

    if schlagwort:
        abfrage = abfrage.where(schlagwortdienst.traegt_atom(schlagwort))
        # ⚠️ **Papierkorb und Spam nur ohne gewaehlten Ordner heraus.** Die
        # Liste eines Schlagworts (nexmail-ios, ``/api/app/1``) fragt ueber alle
        # Ordner, und dort gehoert Weggeworfenes nicht hinein — dieselbe Regel
        # wie die Zahl am Schlagwort. Das Web dagegen filtert IN einem Ordner;
        # wer im Papierkorb nach einem Schlagwort sucht, soll es dort finden.
        if ordner_id is None:
            abfrage = abfrage.where(schlagwortdienst.ausserhalb_papierkorb_und_spam())

    if suche.strip():
        muster = f"%{suche.strip()}%"
        abfrage = abfrage.where(
            Nachricht.betreff.ilike(muster)
            | Nachricht.von_name.ilike(muster)
            | Nachricht.von_adresse.ilike(muster)
            | Nachricht.anreisser.ilike(muster)
        )

    if nach:
        merk_datum, _, merk_id = nach.rpartition(",")
        try:
            grenz_datum = datetime.fromisoformat(merk_datum)
            grenz_id = int(merk_id)
        except ValueError:
            # ⚠️ Ein kaputter Merkpunkt darf nicht in „dann eben von vorn"
            # umschlagen — sonst hängt das Nachladen in einer Schleife und
            # zeigt immer wieder dieselben Zeilen.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="merkpunkt_unbrauchbar",
            ) from None
        if grenz_datum.tzinfo is None:
            grenz_datum = grenz_datum.replace(tzinfo=timezone.utc)
        abfrage = abfrage.where(
            (Nachricht.datum < grenz_datum)
            | ((Nachricht.datum == grenz_datum) & (Nachricht.id < grenz_id))
        )

    # ⚠️ Die Kennung als zweites Ordnungsmerkmal — ohne sie ist die Reihenfolge
    # bei gleicher Sekunde nicht festgelegt, und der Merkpunkt trifft mal die
    # eine, mal die andere Zeile.
    abfrage = abfrage.order_by(Nachricht.datum.desc(), Nachricht.id.desc())
    if gruppiert:
        return _gruppiert(db, person, abfrage, grenze, versatz)

    abfrage = abfrage.limit(grenze).offset(versatz)
    gefunden = list(db.execute(abfrage).scalars().all())
    vertraut = _vertraut(db, gefunden)
    return [_zeile(n, vertraut) for n in gefunden]


def _gruppiert(db, person, abfrage, grenze: int, versatz: int) -> list[Zeile]:
    """Je Strang eine Zeile.

    ⚠️ **Ein Fensterausdruck statt einer Schleife.** Die Alternative waere,
    alles zu holen und in Python zu gruppieren — das bricht genau dann, wenn es
    darauf ankommt: bei einem vollen Posteingang. Fensterausdruecke kann SQLite
    seit 3.25.
    """
    rang = (
        func.row_number()
        .over(
            partition_by=Nachricht.thread_key,
            order_by=(Nachricht.datum.desc(), Nachricht.id.desc()),
        )
        .label("rang")
    )
    innen = abfrage.add_columns(rang).subquery()

    aussen = (
        select(Nachricht)
        .join(innen, Nachricht.id == innen.c.id)
        .where(innen.c.rang == 1)
        .order_by(Nachricht.datum.desc(), Nachricht.id.desc())
        .limit(grenze)
        .offset(versatz)
    )
    kopfzeilen = list(db.execute(aussen).scalars().all())
    if not kopfzeilen:
        return []

    # ⚠️ **Gezaehlt wird ueber alle Ordner** — sonst fehlt im Strang die
    # eigene Antwort, und das ist der Nutzen der Ansicht.
    schluessel = [n.thread_key for n in kopfzeilen if n.thread_key]
    zaehler: dict[str, tuple[int, int]] = {}
    if schluessel:
        for key, anzahl, ungelesen in db.execute(
            select(
                Nachricht.thread_key,
                func.count(Nachricht.id),
                func.sum(case((Nachricht.gelesen.is_(False), 1), else_=0)),
            )
            .where(
                Nachricht.benutzer_id == person.id,
                Nachricht.thread_key.in_(schluessel),
            )
            .group_by(Nachricht.thread_key)
        ).all():
            zaehler[key] = (int(anzahl or 0), int(ungelesen or 0))

    heraus = []
    vertraut = _vertraut(db, kopfzeilen)
    for n in kopfzeilen:
        anzahl, ungelesen = zaehler.get(n.thread_key, (1, 0 if n.gelesen else 1))
        zeile = _zeile(n, vertraut)
        zeile.strang_anzahl = anzahl
        zeile.strang_ungelesen = ungelesen
        heraus.append(zeile)
    return heraus


@router.get("/strang/{schluessel:path}", response_model=list[Zeile])
def strang(schluessel: str, person: AngemeldeterBenutzer, db: DbSession) -> list[Zeile]:
    """Alle Nachrichten eines Strangs — ueber alle Ordner, aelteste zuerst.

    ⚠️ **Aelteste zuerst**, anders als die Liste. Ein Gespraech liest man von
    vorn; die Liste dagegen zeigt, was zuletzt passiert ist.
    """
    zeilen = db.execute(
        select(Nachricht)
        .where(Nachricht.benutzer_id == person.id, Nachricht.thread_key == schluessel)
        .order_by(Nachricht.datum, Nachricht.id)
        .limit(200)
    ).scalars().all()
    vertraut = _vertraut(db, zeilen)
    return [_zeile(n, vertraut) for n in zeilen]


class SchlagwortAuswahl(BaseModel):
    ids: list[int]


class Schlagwortstand(BaseModel):
    beruehrt: int


def _schlagwort_zuweisen(
    atom: str, ids: list[int], person, db, setzen: bool
) -> Schlagwortstand:
    """⚠️ **Erst der Server, dann lokal** — der Dienst haelt die Reihenfolge.

    Ein Server ohne eigene Keywords (PERMANENTFLAGS ohne ``\\*``) antwortet
    mit der KENNUNG ``schlagworte_nicht_unterstuetzt``; die Oberflaeche
    uebersetzt sie. Kein deutscher Satz als ``detail``.
    """
    nachrichten = _auswahl(db, person, ids)
    try:
        beruehrt = schlagwortdienst.zuweisen(db, person, nachrichten, atom, setzen)
    except schlagwortdienst.SchlagwortFehler as fehler:
        kennung = str(fehler)
        if kennung == "schlagwort_unbekannt":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from fehler
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=kennung
        ) from fehler
    return Schlagwortstand(beruehrt=beruehrt)


# ⚠️ **Vor den ``/{nachricht_id}``-Routen registriert.** FastAPI nimmt die
# erste passende Route; staenden diese beiden dahinter, wuerde ein Atom wie
# „flags" oder „bilder" von ``POST /{nachricht_id}/…`` geschluckt und als
# kaputte Zahl gemeldet — dasselbe Muster wie bei /api/aufgaben/reihenfolge.
@router.post("/schlagworte/{atom}", response_model=Schlagwortstand)
def schlagwort_geben(
    atom: str, auswahl: SchlagwortAuswahl, person: AngemeldeterBenutzer, db: DbSession
) -> Schlagwortstand:
    """Ein Schlagwort an Mails haengen — als IMAP-Keyword, Mehrfachauswahl
    inbegriffen."""
    return _schlagwort_zuweisen(atom, auswahl.ids, person, db, setzen=True)


@router.delete("/schlagworte/{atom}", response_model=Schlagwortstand)
def schlagwort_nehmen(
    atom: str, auswahl: SchlagwortAuswahl, person: AngemeldeterBenutzer, db: DbSession
) -> Schlagwortstand:
    return _schlagwort_zuweisen(atom, auswahl.ids, person, db, setzen=False)


class WiedervorlageWunsch(BaseModel):
    nachricht_id: int
    #: Wann die Mail zurueckkommt — ISO, wird als UTC gespeichert.
    aufwachen: datetime


class WiedervorlageZeile(BaseModel):
    id: int
    konto_id: str
    #: Die **aktuelle** lokale Zeile der Mail, frisch ueber die Message-ID
    #: nachgeschlagen. ``null`` heisst: gerade in keiner lokalen Zeile.
    nachricht_id: int | None
    message_id: str
    aufwachen: datetime
    zurueck_pfad: str
    betreff: str


def _wiedervorlage_zeile(s: wiedervorlagedienst.Sicht) -> WiedervorlageZeile:
    e = s.eintrag
    return WiedervorlageZeile(
        id=e.id,
        konto_id=e.konto_id,
        nachricht_id=s.nachricht_id,
        message_id=e.message_id,
        aufwachen=e.aufwachen,
        zurueck_pfad=e.zurueck_pfad,
        betreff=e.betreff_abzug,
    )


# ⚠️ Ebenfalls **vor** den ``/{nachricht_id}``-Routen — sonst wuerde
# „wiedervorlage" als kaputte Zahl gemeldet, dasselbe Muster wie oben.
@router.get("/wiedervorlage", response_model=list[WiedervorlageZeile])
def wiedervorlage_liste(person: AngemeldeterBenutzer, db: DbSession) -> list[WiedervorlageZeile]:
    """Alle wartenden Eintraege — Ordnerbaum-Zahl und Listen-Marken haengen daran."""
    return [_wiedervorlage_zeile(s) for s in wiedervorlagedienst.alle(db, person)]


@router.post("/wiedervorlage", response_model=WiedervorlageZeile, status_code=status.HTTP_201_CREATED)
def wiedervorlage_anlegen(
    wunsch: WiedervorlageWunsch, person: AngemeldeterBenutzer, db: DbSession
) -> WiedervorlageZeile:
    """Eine Mail bis zu einem Zeitpunkt weglegen.

    Erst der IMAP-MOVE in den Wiedervorlage-Ordner, dann der Eintrag —
    scheitert das Verschieben, entsteht **kein** Eintrag. Zweimal weggelegt
    ersetzt den Eintrag (neues Aufwachen), erzeugt keinen zweiten.
    """
    try:
        eintrag = wiedervorlagedienst.weglegen(db, person, wunsch.nachricht_id, wunsch.aufwachen)
    except wiedervorlagedienst.WiedervorlageFehler as fehler:
        kennung = str(fehler)
        if kennung == "wiedervorlage_nachricht_fehlt":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from fehler
        # KENNUNG, kein deutscher Satz — die Oberflaeche uebersetzt.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=kennung) from fehler
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    return _wiedervorlage_zeile(
        wiedervorlagedienst.Sicht(eintrag=eintrag, nachricht_id=None)
    )


@router.delete("/wiedervorlage/{eintrag_id}", status_code=status.HTTP_204_NO_CONTENT)
def wiedervorlage_entfernen(
    eintrag_id: int, person: AngemeldeterBenutzer, db: DbSession
) -> None:
    """Einen Merker von Hand wegnehmen — die Mail bleibt, wo sie liegt.

    ⚠️ Der Ausweg fuer einen Eintrag, dessen Aufwecken dauerhaft scheitert:
    Ohne diese Route wuerde der Benutzer ihn nie los. Fremder Besitz
    antwortet wie „gibt es nicht".
    """
    try:
        wiedervorlagedienst.entfernen(db, person, eintrag_id)
    except wiedervorlagedienst.WiedervorlageFehler as fehler:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from fehler


def _meine(db, person, nachricht_id: int) -> Nachricht:
    nachricht = db.get(Nachricht, nachricht_id)
    # Erst holen, dann Besitzer prüfen - und bei fremdem Besitz dasselbe
    # melden wie bei „gibt es nicht".
    if nachricht is None or nachricht.benutzer_id != person.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return nachricht


def _koerper_sicherstellen(db, nachricht: Nachricht) -> None:
    """Den Körper nachholen, falls er noch nie geholt wurde.

    ⚠️ **Verschwindet die Mail beim Warten, ist sie 404** wie in ``_meine``
    (20.12.2026): Schloss, Faden und Mailserver lassen dem Abgleich Zeit, sie zu
    entfernen.
    """
    if nachricht.koerper_geholt is not None:
        return
    try:
        _koerper_nachholen(db, nachricht)
    except abgleich.NachrichtWeg as fehler:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from fehler


def _koerper_nachholen(db, nachricht: Nachricht) -> None:
    # ⚠️ **Mit Frist (die App) in einem eigenen Faden.** Der Abruf lässt sich
    # nicht abbrechen; läuft die Frist ab, antwortet die App „gleich noch einmal",
    # und die Mail liegt beim nächsten Versuch schon da.
    kennung = nachricht.id
    frist = abgleich.KOERPER_FRIST.get()
    if frist is not None:
        abgleich.koerper_mit_frist(kennung, frist)
        if not abgleich.noch_da(db, nachricht):
            raise abgleich.NachrichtWeg(kennung)
        return
    konto = db.get(Konto, nachricht.konto_id)
    if konto is None:
        # Das Postfach ist samt seinen Mails gegangen.
        raise abgleich.NachrichtWeg(kennung)
    with abgleich.HALTER.schloss(konto.id):
        # ⚠️ Wer das Schloss vor uns hatte, kann die Mail schon geholt haben
        # (das Vorladen, 15.12.2026); dann nicht ein zweites Mal.
        if not abgleich.noch_da(db, nachricht):
            raise abgleich.NachrichtWeg(kennung)
        if nachricht.koerper_geholt is not None:
            return
        klient = imapdienst.fuer_konto(db, konto)
        try:
            abgleich.koerper_holen(klient, db, nachricht)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass


def _bildadresse(marke_fuer: str) -> str:
    """Die Adresse, unter der der Vermittler dieses Bild ausliefert.

    ⚠️ **Mit dem Vorbau.** Der Lesebereich ist ein ``srcdoc``-Rahmen; relative
    Adressen darin loesen sich gegen das **Elterndokument** auf. Ein blosses
    ``/api/bilder/…`` landete unter einem Unterpfad an der Wurzel der Domain —
    derselbe Fallstrick wie beim Cookie-Pfad und bei ``lib/basis.ts``.
    """
    return f"{get_settings().url_base}/api/bilder/{bildvermittler.marke_ausstellen(marke_fuer)}"


def _koerper_fuer_anzeige(nachricht: Nachricht, mit_bildern: bool) -> str:
    """Der Nachrichtentext, wie ihn der Lesebereich zeigen darf.

    ⚠️ **``cid_einsetzen`` gehoert in beide Wege.** Bis zum 02.09.2026 setzte
    nur ``GET /{id}`` die eingebetteten Bilder ein; „Bilder anzeigen" gab den
    Rohtext zurueck. Wer den Knopf drueckte, verlor damit ausgerechnet die
    Bilder, die schon da waren — Logo und Bildschirmfotos derselben Mail.
    """
    return _koerper_und_nachzuegler(nachricht, mit_bildern)[0]


def _koerper_und_nachzuegler(nachricht: Nachricht, mit_bildern: bool) -> tuple[str, int]:
    """Wie ``_koerper_fuer_anzeige``, dazu die Zahl der Hintergrundbilder aus dem Bestand.

    ⚠️ **Mails, die vor Issue #25 geholt wurden, tragen ``url()`` noch im
    ``style``.** Sie werden hier beim Öffnen ausgeklinkt; ihre Bilder zählen
    nicht in ``geblockte_bilder``, deshalb kommt die Zahl mit zurück.
    """
    html = bereinigen.cid_einsetzen(nachricht.koerper_html, _inline_quellen(nachricht))
    html, nachzuegler = bereinigen.hintergruende_ausklinken(html)
    if mit_bildern:
        html = bereinigen.bilder_vermitteln(html, _bildadresse)
        html = bereinigen.hintergruende_vermitteln(html, _bildadresse)
    return html, nachzuegler


#: So lange wartet eine Anfrage auf eine Änderung.
#: ⚠️ **Unter den zehn Sekunden von ``docker stop``.** uvicorn wartet beim
#: Herunterfahren auf laufende Anfragen. Wäre die Zeit länger, träfe jedes
#: offene Fenster das Beenden des Containers mit einem harten Abbruch.
EREIGNIS_WARTEN = 8.0


class Ereignisstand(BaseModel):
    stand: int


@router.get("/ereignisse", response_model=Ereignisstand)
async def ereignisse(
    person: AngemeldeterBenutzer, db: DbSession, seit: int = -1
) -> Ereignisstand:
    """Warten, bis sich etwas getan hat. Das offene Fenster fragt immer wieder.

    ⚠️ **Eine Frage je acht Sekunden statt einer stehenden Leitung.** Jede
    Runde geht durch die Anmeldung, also wirkt „überall abmelden" sofort, und
    kein Proxy muss etwas von einem Datenstrom wissen.

    ⚠️ **``async``, und die Sitzung geht vorher zu.** Eine gewöhnliche Adresse
    hielte einen Faden des Servers fest, und zwei Dutzend Reiter stünden dann
    jedem anderen Aufruf im Weg. Geprüft wird nur eine Zahl im Speicher.
    """
    kennung = person.id
    db.close()
    ende = time.monotonic() + EREIGNIS_WARTEN
    while time.monotonic() < ende:
        jetzt = ereignisdienst.stand(kennung)
        if jetzt != seit:
            return Ereignisstand(stand=jetzt)
        await asyncio.sleep(1)
    return Ereignisstand(stand=ereignisdienst.stand(kennung))


@router.get("/{nachricht_id}", response_model=Voll)
def eine(nachricht_id: int, person: AngemeldeterBenutzer, db: DbSession) -> Voll:
    """Eine Nachricht mit Körper — der wird beim ersten Mal geholt."""
    nachricht = _meine(db, person, nachricht_id)
    _koerper_sicherstellen(db, nachricht)

    freigegeben = bildfreigaben.darf_laden(db, person, nachricht.von_adresse)
    html_roh = nachricht.koerper_html or ""
    eingebettet = {
        a.id: mime.ist_eingebettet(a.cid, a.mime, html_roh) for a in nachricht.anhaenge
    }
    # ⚠️ **Die Büroklammer heilt beim Öffnen.** Bis 0.24.3 zählte ein PDF mit
    # Content-ID nicht als Anhang (Issue #14); bei solchen Mails steht
    # ``hat_anhang`` noch falsch in der Zeile. Ein Abruf beim Server ist dafür
    # nicht nötig, die Anhänge liegen schon da.
    echte = any(not drin for drin in eingebettet.values())
    if nachricht.koerper_geholt is not None and nachricht.hat_anhang != echte:
        nachricht.hat_anhang = echte
        db.commit()
    vertraut = _vertraut(db, [nachricht])
    grund = _zeile(nachricht, vertraut).model_dump()
    grund["an"] = _personen(nachricht.an_json)
    html, nachzuegler = _koerper_und_nachzuegler(nachricht, mit_bildern=freigegeben)
    return Voll(
        **grund,
        abbestellen=_abbestellweg(nachricht, vertraut),
        kopie=_personen(nachricht.kopie_json),
        html=html,
        text=nachricht.koerper_text,
        geblockte_bilder=0 if freigegeben else nachricht.geblockte_bilder + nachzuegler,
        absender_freigegeben=freigegeben,
        faerbt_sich_selbst=bereinigen.faerbt_sich_selbst(nachricht.koerper_html),
        anhaenge=[
            AnhangZeile(
                id=a.id,
                dateiname=a.dateiname,
                mime=a.mime,
                groesse=a.groesse,
                inline=eingebettet[a.id],
            )
            for a in nachricht.anhaenge
        ],
    )


class Vorladen(BaseModel):
    #: Falsch: Der Text liegt schon da, die Mail ist zu groß, oder es läuft schon.
    gestartet: bool


@router.post("/{nachricht_id}/vorladen", response_model=Vorladen, status_code=202)
def vorladen(nachricht_id: int, person: AngemeldeterBenutzer, db: DbSession) -> Vorladen:
    """Den Text einer Mail im Hintergrund holen, die gleich jemand öffnen wird.

    Die Oberfläche fragt das für die Nachbarn der offenen Mail (15.12.2026):
    Wer weiterblättert, findet die nächste dann fertig vor, auch jenseits
    dessen, was der Abgleich ohnehin vorlädt. Antwortet sofort.
    """
    nachricht = _meine(db, person, nachricht_id)
    if nachricht.koerper_geholt is not None or nachricht.groesse > vorladedienst.MAX_GROESSE:
        return Vorladen(gestartet=False)
    return Vorladen(
        gestartet=vorladedienst.einzeln_anstossen(nachricht.id, nachricht.konto_id)
    )


@router.post("/{nachricht_id}/abbestellen", response_model=Abbestellweg)
def abbestellen(
    nachricht_id: int, person: AngemeldeterBenutzer, request: Request, db: DbSession
) -> Abbestellweg:
    """Die Abmeldung mit einem Klick hinausschicken (RFC 8058).

    ⚠️ **Nur für ``einklick``, und die Adresse steht in der Datenbank.** Die
    beiden anderen Wege gehen über den Browser, ein Mensch bestätigt dort.

    ⚠️ **Ein zweiter Klick schickt nichts mehr.** Ein doppeltes ``POST`` wäre
    harmlos, sähe im Protokoll des Absenders aber aus wie ein Automat.

    ⚠️ **Die Bremse hängt davor, wie am KI-Dienst.** Hier ruft der Server eine
    fremde Adresse auf; wer eine Mailbox voller Listen hat, soll nexmail nicht
    als Werkzeug benutzen können.
    """
    nachricht = _meine(db, person, nachricht_id)
    try:
        weg = abbestelldienst.einklick_weg(nachricht, _vertraut(db, [nachricht]))
    except abbestelldienst.AbbestellFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_409_CONFLICT) from fehler
    if nachricht.abbestellt_am is None:
        anmeldebremse.fremdaufruf("abbestellen", person.benutzername)
        try:
            abbestelldienst.einklick_senden(weg.ziel)
        except abbestelldienst.AbbestellFehler as fehler:
            raise MeldungHttp.aus(fehler, status.HTTP_502_BAD_GATEWAY) from fehler
        nachricht.abbestellt_am = utcnow()
        db.commit()
    return Abbestellweg(art=weg.art, ziel="", stelle=weg.stelle, erledigt=True)


class Zusammenfassung(BaseModel):
    #: ⚠️ **Blosser Text.** Die Oberfläche setzt ihn als Text und rendert nichts.
    text: str
    #: War die Mail zu lang, ging nur ihr Anfang hinaus.
    gekuerzt: bool


class Zusammenfassungsauftrag(BaseModel):
    #: Die Sprache der Oberfläche (``de``, ``en``).
    sprache: str = Field(default="en", max_length=8)


def _sprache(wert: str) -> str:
    """``de-DE`` zu ``de``: Der Dienst vergleicht gegen seine kurze Liste."""
    return wert.partition("-")[0].lower()


def _fuer_ki(
    db: DbSession, person: AngemeldeterBenutzer, request: Request, nachricht_id: int
) -> tuple[Nachricht, str, str]:
    """Mail, Absender und Text für den KI-Dienst, nach allen Prüfungen."""
    nachricht = _meine(db, person, nachricht_id)
    anmeldebremse.ki_aufruf("ki-text", person.benutzername)
    if not kidienst.fremde_post_fuer(db, person):
        raise MeldungHttp.aus(
            kidienst.KiFehler("ki_nicht_eingeschaltet"), status.HTTP_400_BAD_REQUEST
        )

    _koerper_sicherstellen(db, nachricht)
    text = nachricht.koerper_text or bereinigen.text_aus_html(
        nachricht.koerper_html or "", laenge=kidienst.MAX_ZEICHEN + 1
    )
    return nachricht, f"{nachricht.von_name} <{nachricht.von_adresse}>".strip(), text


@router.post("/{nachricht_id}/zusammenfassung", response_model=Zusammenfassung)
def zusammenfassung(
    nachricht_id: int,
    eingabe: Zusammenfassungsauftrag,
    person: AngemeldeterBenutzer,
    request: Request,
    db: DbSession,
) -> Zusammenfassung:
    """Eine eingegangene Mail zusammenfassen lassen.

    ⚠️ **Es wird nichts gespeichert außer der Liste „Was hinausging".** Wer die
    Mail neu öffnet, fragt neu; die Antwort eines Modells gehört nicht
    dauerhaft neben die Mail, als wäre sie ein Teil davon.
    """
    nachricht, absender, text = _fuer_ki(db, person, request, nachricht_id)
    try:
        raus, gekuerzt = kidienst.zusammenfassen(
            person,
            db,
            absender=absender,
            betreff=nachricht.betreff,
            text=text,
            sprache=_sprache(eingabe.sprache),
        )
    except kidienst.KiFehler as fehler:
        raise kidienst.als_antwort(fehler) from fehler
    return Zusammenfassung(text=raus, gekuerzt=gekuerzt)


class Frageauftrag(Zusammenfassungsauftrag):
    frage: str = Field(max_length=2_000)


class Antwortauftrag(Zusammenfassungsauftrag):
    #: Was in der Antwort stehen soll, in den Worten des Menschen.
    hinweis: str = Field(default="", max_length=2_000)


@router.post("/{nachricht_id}/uebersetzung", response_model=Zusammenfassung)
def uebersetzung(
    nachricht_id: int,
    eingabe: Zusammenfassungsauftrag,
    person: AngemeldeterBenutzer,
    request: Request,
    db: DbSession,
) -> Zusammenfassung:
    """Eine eingegangene Mail übersetzen lassen, gespeichert wird nichts."""
    _, _, text = _fuer_ki(db, person, request, nachricht_id)
    try:
        raus, gekuerzt = kidienst.uebersetzen(
            person, db, text=text, sprache=_sprache(eingabe.sprache)
        )
    except kidienst.KiFehler as fehler:
        raise kidienst.als_antwort(fehler) from fehler
    return Zusammenfassung(text=raus, gekuerzt=gekuerzt)


@router.post("/{nachricht_id}/frage", response_model=Zusammenfassung)
def frage(
    nachricht_id: int,
    eingabe: Frageauftrag,
    person: AngemeldeterBenutzer,
    request: Request,
    db: DbSession,
) -> Zusammenfassung:
    """Eine Frage zu einer eingegangenen Mail beantworten lassen."""
    nachricht, absender, text = _fuer_ki(db, person, request, nachricht_id)
    try:
        raus, gekuerzt = kidienst.frage_beantworten(
            person,
            db,
            absender=absender,
            betreff=nachricht.betreff,
            text=text,
            frage=eingabe.frage,
            sprache=_sprache(eingabe.sprache),
        )
    except kidienst.KiFehler as fehler:
        raise kidienst.als_antwort(fehler) from fehler
    return Zusammenfassung(text=raus, gekuerzt=gekuerzt)


@router.post("/{nachricht_id}/antwortentwurf", response_model=Zusammenfassung)
def antwortentwurf(
    nachricht_id: int,
    eingabe: Antwortauftrag,
    person: AngemeldeterBenutzer,
    request: Request,
    db: DbSession,
) -> Zusammenfassung:
    """Eine Antwort entwerfen lassen. Sie geht nur ins Fenster, nie hinaus."""
    nachricht, absender, text = _fuer_ki(db, person, request, nachricht_id)
    try:
        raus, gekuerzt = kidienst.antwort_entwerfen(
            person,
            db,
            absender=absender,
            betreff=nachricht.betreff,
            text=text,
            hinweis=eingabe.hinweis,
            sprache=_sprache(eingabe.sprache),
        )
    except kidienst.KiFehler as fehler:
        raise kidienst.als_antwort(fehler) from fehler
    return Zusammenfassung(text=raus, gekuerzt=gekuerzt)


class Html(BaseModel):
    html: str


class BilderEingabe(BaseModel):
    #: „Von diesem Absender immer laden" — der zweite Knopf im Hinweisbalken.
    absender_merken: bool = False


@router.post("/{nachricht_id}/bilder", response_model=Html)
def bilder_anzeigen(
    nachricht_id: int,
    eingabe: BilderEingabe,
    person: AngemeldeterBenutzer,
    db: DbSession,
) -> Html:
    """Die Bilder anzeigen — auf ausdrücklichen Wunsch.

    ⚠️ **Das ist eine Entscheidung des Menschen, kein Vorgang.** Bis hierher
    hat niemand die Adressen angefasst; danach weiß der Absender, dass und wann
    seine Mail geöffnet wurde. Neu seit dem 02.09.2026: Es weiß es der
    **Server**, nicht der Browser — der Absender sieht die Adresse dieser
    Installation und sonst nichts. Kein Verweis auf die Herkunft, kein Keks,
    keine Kennung des Lesers.
    """
    nachricht = _meine(db, person, nachricht_id)
    if eingabe.absender_merken:
        bildfreigaben.merken(db, person, nachricht.von_adresse)
    return Html(html=_koerper_fuer_anzeige(nachricht, mit_bildern=True))


#: Wie groß ein eingebettetes Bild höchstens sein darf, um im Lesebereich
#: mitgeliefert zu werden. ⚠️ Base64 bläht auf etwa 4/3 auf, und das Ganze
#: landet in einer JSON-Antwort - ohne Grenze macht ein Bildschirmfoto aus
#: einer Mail eine Antwort von zehn Megabyte. Darüber bleibt das Bild als
#: Anhang erreichbar, nur eben nicht im Text.
MAX_INLINE = 2 * 1024 * 1024


def _bildtyp(anhang: Anhang) -> str | None:
    """Der Medientyp, unter dem dieser Anhang als Bild taugt — oder ``None``.

    ⚠️ **Streng prüfen, nicht nur ``startswith``.** Der Typ kommt aus der Mail
    (``get_content_type()`` reicht dort auch ``image/png" onerror="…``
    wörtlich durch) und landet in einem ``src``-Attribut — **nach** der
    nh3-Bereinigung, die dieses Attribut also nie sieht.

    ⚠️ **Und der Dateiname als Rückfall.** Geschäftsmails hängen ihr Logo gern
    als ``application/octet-stream`` an; wer nur dem deklarierten Typ glaubt,
    lässt es weg, und im Lesebereich klafft eine Lücke, die nach einem Fehler
    aussieht. Am 02.09.2026 an zwei echten Mails aufgefallen. Geraten wird nur
    aus der Endung, und auch das Ergebnis muss die strenge Prüfung bestehen.
    """
    if re.fullmatch(r"image/[A-Za-z0-9.+-]+", anhang.mime):
        return anhang.mime
    geraten, _ = mimetypes.guess_type(anhang.dateiname or "")
    if geraten and re.fullmatch(r"image/[A-Za-z0-9.+-]+", geraten):
        return geraten
    return None


def _inline_quellen(nachricht: Nachricht) -> dict[str, str]:
    """Für jedes ``cid:`` eine Adresse, die der Lesebereich anzeigen kann.

    ⚠️ **Beigelegt, nicht verlinkt.** Der Lesebereich läuft in einem
    ``<iframe sandbox>`` ohne ``allow-same-origin``: Der Rahmen hat eine
    fremde Herkunft und bekäme bei einer Adresse wie ``/api/…`` weder
    Sitzungskeks noch Antwort. Ein Verweis dorthin wäre ein kaputtes Bild.
    """
    quellen: dict[str, str] = {}
    ordner = get_settings().blob_dir
    for anhang in nachricht.anhaenge:
        if not anhang.cid or not anhang.blob_hash:
            continue
        # ⚠️ **Streng prüfen, nicht nur ``startswith``.** Der Typ kommt aus
        # der Mail (``get_content_type()`` reicht dort auch
        # ``image/png" onerror="…`` wörtlich durch) und landet unten in einem
        # ``src``-Attribut — **nach** der nh3-Bereinigung, die dieses Attribut
        # also nie sieht. Nur ein sauberer Medientyp darf da hinein.
        typ = _bildtyp(anhang)
        if typ is None:
            continue
        if anhang.groesse > MAX_INLINE:
            logger.info("An inline image was too large to embed (%s bytes).", anhang.groesse)
            continue
        datei = ordner / anhang.blob_hash
        if not datei.is_file():
            continue
        roh = base64.b64encode(datei.read_bytes()).decode("ascii")
        quellen[anhang.cid] = f"data:{typ};base64,{roh}"
    return quellen


@router.get("/{nachricht_id}/anhang/{anhang_id}")
def anhang(nachricht_id: int, anhang_id: int, person: AngemeldeterBenutzer, db: DbSession):
    """Einen Anhang ausliefern.

    ⚠️ **Immer als Download, nie zur Anzeige im Browser.** Ein HTML-Anhang,
    den der Browser rendert, läuft unter nexmails eigener Herkunft - und damit
    an der ganzen Bereinigung vorbei. Deshalb ``attachment`` und ein
    unverfänglicher Typ.
    """
    nachricht = _meine(db, person, nachricht_id)
    zeile = db.get(Anhang, anhang_id)
    if zeile is None or zeile.nachricht_id != nachricht.id or not zeile.blob_hash:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    datei = get_settings().blob_dir / zeile.blob_hash
    if not datei.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    return FileResponse(
        datei,
        media_type="application/octet-stream",
        headers={"content-disposition": _anhang_disposition(zeile.dateiname)},
    )


class AnNexpaper(BaseModel):
    #: ``created`` oder ``duplicate`` (nexpaper kennt die Datei schon).
    status: str = ""


class AnNexpaperWohin(BaseModel):
    #: V38: der Tresor (aus ``GET /api/nexpaper/tresore``); leer: der, den nexpaper ab Werk nimmt.
    tresor: int | None = Field(default=None, ge=1, le=2**31 - 1)


@router.post("/{nachricht_id}/anhang/{anhang_id}/nexpaper", response_model=AnNexpaper)
def anhang_an_nexpaper(
    nachricht_id: int,
    anhang_id: int,
    person: AngemeldeterBenutzer,
    db: DbSession,
    wohin: AnNexpaperWohin | None = None,
) -> AnNexpaper:
    """Einen Anhang als Dokument an nexpaper, über die per „Verbinden“ gemachte Verbindung (V19, ``documents.add``),
    in den gewählten Tresor (V38, als zuletzt genutzter gemerkt). Ohne Verbindung ``nexpaper_nicht_verbunden``."""
    from ..services import nexpaper
    from . import nexpaper as nexpaperwege

    tresor = wohin.tresor if wohin is not None else None

    nachricht = _meine(db, person, nachricht_id)
    zeile = db.get(Anhang, anhang_id)
    if zeile is None or zeile.nachricht_id != nachricht.id or not zeile.blob_hash:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    datei = get_settings().blob_dir / zeile.blob_hash
    if not datei.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    try:
        ergebnis = nexpaper.senden(str(person.id), zeile.dateiname, datei.read_bytes(), tresor)
    except nexpaper.NexpaperFehler as f:
        raise nexpaperwege.http(f) from f
    nexpaperwege.merken(db, str(person.id), tresor)
    return AnNexpaper(status=str(ergebnis.get("status", "")))


@router.get("/{nachricht_id}/roh")
def roh(nachricht_id: int, person: AngemeldeterBenutzer, db: DbSession):
    """Die Mail als ``.eml`` — zum Herunterladen und Aufbewahren.

    ⚠️ **Ungefiltert, und das ist der Sinn.** Eine ``.eml`` ist die Mail, wie
    sie ankam: mit allen Kopfzeilen, allen Teilen, allen Anhängen. Genau das
    braucht man, um sie in ein anderes Programm zu tragen oder jemandem zu
    zeigen, der sie prüfen soll.

    ⚠️ **Deshalb als Download, nie zur Anzeige.** ``content-disposition:
    attachment`` und ein unverfänglicher Typ: Ein Browser, der das rendert,
    liefe an der ganzen Bereinigung vorbei.
    """
    nachricht = _meine(db, person, nachricht_id)
    konto = db.get(Konto, nachricht.konto_id)

    inhalt = abgleich.roh_holen(db, konto, nachricht)
    if not inhalt:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="nachricht_weg",
        )

    return Response(
        content=inhalt,
        media_type="application/octet-stream",
        headers={
            "content-disposition": _anhang_disposition(mime.eml_dateiname(nachricht.betreff))
        },
    )


#: Die Beschriftungen des Druckkopfes. Zwei Sprachen, weil die Oberfläche
#: beide spricht — das Dokument entsteht aber im Server, wo i18next nicht
#: hinreicht. Die Oberfläche schickt ihre Sprache als ``?sprache=`` mit.
#:
#: ⚠️ **Das ist eine zweite Pflegestelle neben ``frontend/src/i18n/``.** Die
#: dortige Drei-Zeilen-Regel („eine Datei daneben und ein Eintrag in SPRACHEN —
#: sonst nichts") gilt hier nicht: Eine dritte Sprache braucht auch hier einen
#: Eintrag, sonst fällt sie unten auf Englisch zurück. Dasselbe gilt für
#: ``zitat_text``/``zitat_html`` in ``services/verfassen.py``.
_DRUCK_TEXTE = {
    "de": {
        "von": "Von",
        "an": "An",
        "kopie": "Kopie",
        "datum": "Datum",
        "anhaenge": "Anhänge",
        "kein_betreff": "(Kein Betreff)",
    },
    "en": {
        "von": "From",
        "an": "To",
        "kopie": "Cc",
        "datum": "Date",
        "anhaenge": "Attachments",
        "kein_betreff": "(No subject)",
    },
}

#: Schwarz auf Weiß mit Systemschrift — ein Druckbogen, keine App-Ansicht.
#: Bewusst ohne App-Assets und ohne fremde Quellen: Das Dokument muss für
#: sich stehen, auch wenn es jemand als Datei ablegt.
_DRUCK_STIL = """
  body { margin: 0 auto; max-width: 720px; padding: 24px;
         font: 400 14px/1.6 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         color: #000; background: #fff; overflow-wrap: break-word; }
  h1 { margin: 0 0 16px; font-size: 20px; line-height: 1.3; }
  table.kopf { border-collapse: collapse; margin: 0 0 16px; }
  table.kopf th { padding: 2px 16px 2px 0; text-align: left; vertical-align: top;
                  font-weight: 600; white-space: nowrap; }
  table.kopf td { padding: 2px 0; }
  .inhalt { border-top: 1px solid #000; padding-top: 16px; line-height: normal; }
  /* Outlooks Absätze, wie im Leserahmen (lib/leserahmen.ts, Issue #11). */
  .MsoNormal, .MsoPlainText, .MsoNoSpacing { margin: 0; }
  .MsoListParagraph, .MsoListParagraphCxSpFirst,
  .MsoListParagraphCxSpMiddle, .MsoListParagraphCxSpLast { margin: 0 0 0 36pt; }
  pre { white-space: pre-wrap; font: inherit; margin: 0; }
  img { max-width: 100%; height: auto; }
  /* Ausgeklinkte Bilder haben kein src mehr — ein leerer Bildrahmen im
     Ausdruck wäre nur ein Rätsel. */
  img:not([src]) { display: none; }
  table { max-width: 100%; }
  @media print { @page { margin: 2cm; } body { padding: 0; } }
"""


def _druck_person(p: Person) -> str:
    if p.name and p.adresse:
        return f"{p.name} <{p.adresse}>"
    return p.name or p.adresse


@router.get("/{nachricht_id}/druck", response_class=HTMLResponse)
def druck(
    nachricht_id: int, person: AngemeldeterBenutzer, db: DbSession, sprache: str = "de"
) -> HTMLResponse:
    """Die Nachricht als eigenständige Druckseite.

    ⚠️ **Dieses Dokument rendert unter nexmails eigener Herkunft** — anders
    als der Lesebereich, der in einem abgeschotteten Rahmen läuft. Deshalb
    zwei Vorkehrungen: Der Bestand wird hier **noch einmal** durch die
    Bereinigung geschickt, obwohl er bereinigt gespeichert ist (ein
    vergifteter Bestand — ältere Fassung, fremde Sicherung — darf nicht zu
    ausführbarem Code werden), und die Antwort trägt eine eigene, noch
    engere Inhaltsregel. Kein ``<script>``, keine App-Assets, keine fremden
    Quellen.

    Bilder bleiben ausgeklinkt wie im Lesebereich; nur die ``cid:``-Bilder
    aus der Mail selbst werden beigelegt — die funken niemanden an.
    """
    nachricht = _meine(db, person, nachricht_id)
    # Auch aus dem Kontextmenü druckbar, ohne die Mail vorher zu öffnen.
    _koerper_sicherstellen(db, nachricht)

    # ⚠️ Eine Sprache, die ``_DRUCK_TEXTE`` nicht kennt, fällt auf **Englisch**
    # zurück, nicht auf Deutsch — nach außen ist Englisch die Verkehrssprache,
    # und ein französischer Betreiber kann mit „From/To" mehr anfangen als mit
    # „Von/An".
    kuerzel = sprache.lower()[:2]
    texte = _DRUCK_TEXTE.get(kuerzel, _DRUCK_TEXTE["en"])

    # ⚠️ Erst ``fuer_druck``, dann ``cid:`` einsetzen — andersherum würfe die
    # Bereinigung die eingesetzten ``data:``-Adressen wieder hinaus, weil
    # ``data:`` bei fremdem HTML mit Absicht kein erlaubtes Schema ist.
    inhalt = bereinigen.cid_einsetzen(
        bereinigen.fuer_druck(nachricht.koerper_html), _inline_quellen(nachricht)
    )
    if not inhalt:
        inhalt = f"<pre>{escape(nachricht.koerper_text)}</pre>"

    # Die Uhrzeit in der eingestellten Zeitzone — ein Ausdruck mit UTC-Zeit
    # sähe für jeden außerhalb Londons falsch aus.
    # ⚠️ Über ``zeit.zone_der_anwendung`` — die weicht zwar auch auf UTC aus,
    # aber nicht stumm. Siehe services/zeit.py.
    zone = zeitdienst.zone_der_anwendung(db)
    datum = nachricht.datum
    if datum.tzinfo is None:
        datum = datum.replace(tzinfo=timezone.utc)
    muster = "%d.%m.%Y %H:%M" if kuerzel == "de" else "%Y-%m-%d %H:%M"
    datum_text = datum.astimezone(zone).strftime(muster)

    zeilen: list[tuple[str, str]] = [
        (texte["von"], _druck_person(Person(name=nachricht.von_name, adresse=nachricht.von_adresse)))
    ]
    an = [_druck_person(p) for p in _personen(nachricht.an_json)]
    if an:
        zeilen.append((texte["an"], ", ".join(an)))
    kopie = [_druck_person(p) for p in _personen(nachricht.kopie_json)]
    if kopie:
        zeilen.append((texte["kopie"], ", ".join(kopie)))
    zeilen.append((texte["datum"], datum_text))
    # Nur echte Anhänge — die Inline-Bilder stehen ohnehin im Text.
    html_roh = nachricht.koerper_html or ""
    namen = [
        a.dateiname
        for a in nachricht.anhaenge
        if a.dateiname and not mime.ist_eingebettet(a.cid, a.mime, html_roh)
    ]
    if namen:
        zeilen.append((texte["anhaenge"], ", ".join(namen)))

    kopf = "".join(
        f"<tr><th>{escape(name)}</th><td>{escape(wert)}</td></tr>" for name, wert in zeilen
    )
    betreff = escape(nachricht.betreff) or texte["kein_betreff"]

    dokument = (
        f'<!doctype html><html lang="{kuerzel}"><head><meta charset="utf-8">'
        f"<title>{betreff}</title><style>{_DRUCK_STIL}</style></head><body>"
        f"<h1>{betreff}</h1>"
        f'<table class="kopf">{kopf}</table>'
        f'<div class="inhalt">{inhalt}</div>'
        "</body></html>"
    )
    return HTMLResponse(
        dokument,
        # ⚠️ Zusätzlich zur Regel der Middleware — bei zwei Kopfzeilen setzt
        # der Browser beide durch, die engere gewinnt. Diese hier hält auch
        # dann, wenn die allgemeine Regel je gelockert wird: nichts laden,
        # nichts ausführen, nur die eingebetteten Stile und ``data:``-Bilder.
        headers={
            "content-security-policy": (
                "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
            )
        },
    )


@router.get("/{nachricht_id}/inline/{anhang_id}")
def inline_bild(nachricht_id: int, anhang_id: int, person: AngemeldeterBenutzer, db: DbSession):
    """Ein Inline-Bild (``cid:``) für den Lesebereich.

    Anders als beim Anhang wird hier im Browser angezeigt — aber nur, wenn der
    Teil auch wirklich ein Bild ist. Sonst wäre das der Weg an der
    Bereinigung vorbei, den der Anhang-Endpunkt gerade verschließt.
    """
    nachricht = _meine(db, person, nachricht_id)
    zeile = db.get(Anhang, anhang_id)
    if zeile is None or zeile.nachricht_id != nachricht.id or not zeile.blob_hash:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    typ = _bildtyp(zeile)
    if typ is None or not zeile.mime.startswith("image/"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    datei = get_settings().blob_dir / zeile.blob_hash
    if not datei.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    # ⚠️ **Zur Anzeige nur Rasterbilder** (20.12.2026). Ein SVG ist ein
    # Dokument mit Skripten; direkt geöffnet liefe es unter nexmails Herkunft,
    # und davor stand allein die Inhaltsregel. Alles andere geht als Download,
    # und die Antwort trägt ihre eigene, strenge Regel.
    anzeigen = typ in _RASTERBILDER
    return FileResponse(
        datei,
        media_type=typ if anzeigen else "application/octet-stream",
        headers={
            "Content-Disposition": "inline" if anzeigen else "attachment",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


#: Was ``inline_bild`` zur Anzeige ausliefert.
_RASTERBILDER = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp"}


class Flagwunsch(BaseModel):
    gelesen: bool | None = None
    markiert: bool | None = None


@router.post("/{nachricht_id}/flags", response_model=Zeile)
def flags_setzen(
    nachricht_id: int, wunsch: Flagwunsch, person: AngemeldeterBenutzer, db: DbSession
) -> Zeile:
    """Gelesen und markiert setzen — **auf dem Server**, nicht nur hier.

    ⚠️ Wer das nur lokal merkt, hat eine Anwendung, die ihrem Besitzer etwas
    vormacht: Auf dem Telefon steht die Mail weiter ungelesen da, und beim
    nächsten Abgleich springt sie hier zurück. Deshalb erst STORE, dann
    speichern — und wenn der Server nicht mitspielt, wird auch lokal nichts
    geändert.
    """
    nachricht = _meine(db, person, nachricht_id)
    konto = db.get(Konto, nachricht.konto_id)

    with abgleich.HALTER.schloss(konto.id):
        # ⚠️ **Beim Warten kann der Abgleich sie entfernt haben** (20.12.2026): Dann
        # gibt es sie nicht mehr, und ihre alte UID hieße beim Server vielleicht
        # schon eine andere Mail.
        if not abgleich.noch_da(db, nachricht):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        klient = imapdienst.fuer_konto(db, konto)
        try:
            zustand = klient.select_folder(nachricht.ordner.pfad, readonly=False)
            # ⚠️ Neu nummeriert und noch nicht abgeglichen: Die UID meinte eine
            # fremde Mail (20.12.2026), dieselbe Prüfung wie beim Verschieben.
            try:
                handeln._uidvaliditaet_pruefen(zustand, nachricht.ordner)
            except handeln.HandelnFehler as fehler:
                raise MeldungHttp.aus(fehler) from fehler
            if wunsch.gelesen is not None:
                if wunsch.gelesen:
                    klient.add_flags([nachricht.uid], [rb"\Seen"])
                else:
                    klient.remove_flags([nachricht.uid], [rb"\Seen"])
                nachricht.gelesen = wunsch.gelesen
            if wunsch.markiert is not None:
                if wunsch.markiert:
                    klient.add_flags([nachricht.uid], [rb"\Flagged"])
                else:
                    klient.remove_flags([nachricht.uid], [rb"\Flagged"])
                nachricht.markiert = wunsch.markiert
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    # Der Ordnerzähler hängt daran.
    nachricht.ordner.ungelesen = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == nachricht.ordner_id, Nachricht.gelesen.is_(False))
        .count()
    )
    try:
        db.commit()
    except StaleDataError as fehler:
        # Während der Server den Befehl ausführte, ist sie verschwunden.
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from fehler
    ereignisdienst.melden(person.id)
    return _zeile(nachricht)


# --- Handeln ------------------------------------------------------------- #


class Auswahl(BaseModel):
    ids: list[int]


class Verschiebewunsch(Auswahl):
    ordner_id: int


class Zugergebnis(BaseModel):
    bewegt: int
    #: Mails einer Auswahl aus mehreren Ordnern, die liegenblieben, weil ihr
    #: Postfach nicht mitmachte. Der Rest ist trotzdem erledigt.
    nicht_bewegt: int = 0
    #: Was zum Zurücknehmen gebraucht wird. Die Oberfläche schickt es
    #: unverändert an /zurueck.
    rueckweg: dict | None = None


def _auswahl(db, person, ids: list[int]) -> list[Nachricht]:
    if not ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="nichts_ausgewaehlt")
    # ⚠️ Jede einzelne durch dieselbe Besitzprüfung. Eine Liste von Kennungen
    # ist der bequemste Weg, fremde Post mitzunehmen.
    return [_meine(db, person, kennung) for kennung in ids]


def _zug(db, person, tun) -> Zugergebnis:
    try:
        weg = tun()
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    except imapdienst.Verbindungsfehler as fehler:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=fehler.text) from fehler
    # ⚠️ **Die anderen Geräte sollen es auch erfahren.** Der Takt sieht darin
    # nichts Neues: Die Datenbank kennt den Stand ja schon.
    ereignisdienst.melden(person.id)
    return Zugergebnis(
        bewegt=len(weg.message_ids), nicht_bewegt=weg.nicht_bewegt, rueckweg=asdict(weg)
    )


@router.post("/verschieben", response_model=Zugergebnis)
def verschieben(wunsch: Verschiebewunsch, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    nachrichten = _auswahl(db, person, wunsch.ids)
    ziel = db.get(Ordner, wunsch.ordner_id)
    if ziel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    # Der Zielordner muss dem Benutzer gehören - sonst wäre das ein Weg,
    # eigene Post in ein fremdes Postfach zu schieben.
    konto = db.get(Konto, ziel.konto_id)
    if konto is None or konto.benutzer_id != person.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return _zug(db, person, lambda: handeln.verschieben(db, nachrichten, ziel))


@router.post("/loeschen", response_model=Zugergebnis)
def loeschen(auswahl: Auswahl, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    """In den Papierkorb — nicht endgültig. Dafür gibt es „Ordner leeren"."""
    nachrichten = _auswahl(db, person, auswahl.ids)
    return _zug(db, person, lambda: handeln.in_rolle(db, nachrichten, "papierkorb"))


@router.post("/endgueltig", response_model=Zugergebnis)
def endgueltig(auswahl: Auswahl, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    """⚠️ Ohne Rückweg, darum kein ``rueckweg``. Nur aus Papierkorb und Junk."""
    nachrichten = _auswahl(db, person, auswahl.ids)
    try:
        geloescht, liegen = handeln.endgueltig_loeschen(db, nachrichten)
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    ereignisdienst.melden(person.id)
    return Zugergebnis(bewegt=geloescht, nicht_bewegt=liegen)


@router.post("/archivieren", response_model=Zugergebnis)
def archivieren(auswahl: Auswahl, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    nachrichten = _auswahl(db, person, auswahl.ids)
    return _zug(db, person, lambda: handeln.in_rolle(db, nachrichten, "archiv"))


class Flagauswahl(Auswahl):
    gelesen: bool | None = None
    markiert: bool | None = None


class Flagstand(BaseModel):
    #: Kennungen, die jetzt so stehen wie gewünscht.
    gesetzt: list[int]
    #: Kennungen, deren Postfach nicht mitmachte oder die es nicht mehr gibt.
    nicht_gesetzt: list[int] = []
    #: Ordner-Kennung zu ihrer Zahl der Ungelesenen, vom Server gezählt.
    ungelesen: dict[int, int] = {}


@router.post("/flags", response_model=Flagstand)
def flags_sammeln(wunsch: Flagauswahl, person: AngemeldeterBenutzer, db: DbSession) -> Flagstand:
    """Gelesen und markiert für eine ganze Auswahl, wie ``POST /{id}/flags`` für eine.

    ⚠️ **Ein Aufruf statt einer je Mail** (20.12.2026): je Postfach eine
    Anmeldung, je Ordner ein Befehl (``handeln.flags_setzen``). Scheitert ein
    Teil, steht er in ``nicht_gesetzt``; scheitert alles, kommt der Fehler wie
    beim einzelnen Weg.
    """
    if wunsch.gelesen is None and wunsch.markiert is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="nichts_zu_setzen")
    nachrichten = _auswahl(db, person, list(dict.fromkeys(wunsch.ids)))
    try:
        ergebnis = handeln.flags_setzen(db, nachrichten, gelesen=wunsch.gelesen, markiert=wunsch.markiert)
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    except imapdienst.Verbindungsfehler as fehler:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=fehler.text) from fehler
    ereignisdienst.melden(person.id)
    return Flagstand(
        gesetzt=ergebnis.gesetzt, nicht_gesetzt=ergebnis.nicht_gesetzt, ungelesen=ergebnis.ungelesen
    )


@router.post("/junk", response_model=Zugergebnis)
def junk(auswahl: Auswahl, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    nachrichten = _auswahl(db, person, auswahl.ids)
    return _zug(db, person, lambda: handeln.in_rolle(db, nachrichten, "junk"))


class Rueckteil(BaseModel):
    konto_id: str
    quelle_pfad: str
    ziel_pfad: str
    message_ids: list[str]
    text: str = ""
    #: Gesetzt, wenn der Zug über eine Kontogrenze ging. ⚠️ Fehlte bis zum
    #: 27.09.2026: Pydantic verwarf das Feld still, und Rückgängig suchte im
    #: falschen Postfach.
    ziel_konto_id: str = ""


class Rueckwunsch(Rueckteil):
    #: Bei einer Auswahl aus mehreren Ordnern: je Ordner ein Rückweg.
    teile: list[Rueckteil] = []


def _rueckweg(teil: Rueckteil) -> handeln.Rueckweg:
    return handeln.Rueckweg(
        konto_id=teil.konto_id,
        quelle_pfad=teil.quelle_pfad,
        ziel_pfad=teil.ziel_pfad,
        message_ids=teil.message_ids,
        ziel_konto_id=teil.ziel_konto_id,
    )


@router.post("/zurueck", response_model=Zugergebnis)
def zurueck(wunsch: Rueckwunsch, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    """Einen Zug zurücknehmen.

    ⚠️ Das Postfach wird geprüft, nicht geglaubt: Die Oberfläche schickt hier
    zurück, was sie bekommen hat — und das kommt aus dem Browser.
    """
    # ⚠️ **Beide Postfächer**, nicht nur das erste: Mit einer fremden
    # ``ziel_konto_id`` holte man sonst fremde Post in das eigene. Und **jeder
    # Teil**: Ein ``teile`` kommt genauso aus dem Browser.
    for teil in [wunsch, *wunsch.teile]:
        for kennung in {teil.konto_id, teil.ziel_konto_id} - {""}:
            konto = db.get(Konto, kennung)
            if konto is None or konto.benutzer_id != person.id:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    weg = _rueckweg(wunsch)
    weg.teile = [_rueckweg(teil) for teil in wunsch.teile]
    try:
        anzahl = handeln.zurueck(db, weg)
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    finally:
        # Auch wenn ein Teil scheiterte: Die anderen haben sich bewegt.
        ereignisdienst.melden(person.id)
    return Zugergebnis(bewegt=anzahl)


@router.post("/ordner/{ordner_id}/leeren", response_model=Zugergebnis)
def leeren(ordner_id: int, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    """⚠️ Der einzige Vorgang ohne Rückweg. Nur Papierkorb und Junk."""
    ordner = db.get(Ordner, ordner_id)
    if ordner is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    konto = db.get(Konto, ordner.konto_id)
    if konto is None or konto.benutzer_id != person.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    try:
        anzahl = handeln.ordner_leeren(db, ordner)
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    ereignisdienst.melden(person.id)
    return Zugergebnis(bewegt=anzahl)


@router.post("/ordner/{ordner_id}/gelesen", response_model=Zugergebnis)
def ordner_gelesen(ordner_id: int, person: AngemeldeterBenutzer, db: DbSession) -> Zugergebnis:
    """Alles Ungelesene in einem Ordner als gelesen markieren.

    ⚠️ **Ein Befehl für alle.** Bei dreihundert Ungelesenen wären es sonst
    dreihundert Umläufe zum Server.
    """
    ordner = db.get(Ordner, ordner_id)
    if ordner is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    konto = db.get(Konto, ordner.konto_id)
    if konto is None or konto.benutzer_id != person.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    try:
        anzahl = handeln.ordner_als_gelesen(db, konto, ordner)
    except handeln.HandelnFehler as fehler:
        # 400, außer die Meldung sagt anders (``OrdnerVeraltetFehler``: 409).
        raise MeldungHttp.aus(fehler) from fehler
    ereignisdienst.melden(person.id)
    return Zugergebnis(bewegt=anzahl)


class Abgleichergebnis(BaseModel):
    neu: int
    entfernt: int
    ordner: int


def _warten(sekunden: float) -> None:
    """Eigene Stelle, damit die Tests die Wartezeit sehen, ohne sie abzusitzen."""
    time.sleep(sekunden)


@router.post("/abgleichen", response_model=Abgleichergebnis)
def abgleichen(
    person: AngemeldeterBenutzer, db: DbSession, konto_id: str | None = None
) -> Abgleichergebnis:
    """Von Hand anstoßen. Der Takt im Hintergrund kommt später."""
    konten = kontendienst.meine(db, person)
    if konto_id:
        konten = [k for k in konten if k.id == konto_id]
        if not konten:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    neu = entfernt = ordner = 0
    for konto in konten:
        if not konto.aktiv:
            continue
        beginn = time.monotonic()
        try:
            runden = abgleich.konto_abgleichen(db, konto)
        except imapdienst.Verbindungsfehler as fehler:
            text, art = fehler.text, fehler.art
            # ⚠️ **Dieselbe Einheitsmeldung wie beim Verbindungstest** (20.12.2026, ``services/postfachnetz``). Die
            # Serveradresse ändern geht ohne Test; danach las ein gewöhnlicher Benutzer an ``letzter_fehler_art``
            # in ``GET /api/konten`` und an der Dauer dieser Antwort ab, ob im eigenen Netz ein Port offen ist.
            # Eine Absage der Anmeldung bleibt erkennbar (dann hat ein Mailserver geantwortet), der Betreiber
            # liest alles genau.
            if (
                not person.ist_betreiber
                and art != imapdienst.Fehlerart.ANMELDUNG
                and postfachnetz.nicht_im_internet(konto.imap_server)
            ):
                art = imapdienst.Fehlerart.NICHT_ERREICHBAR
                text = imapdienst.satz(
                    "im_eigenen_netz_nicht_erreichbar", server=konto.imap_server, port=konto.imap_port
                )
                rest = beginn + kontendienst.PRUEF_ZEITGRENZE - time.monotonic()
                if rest > 0:
                    _warten(rest)
            konto.letzter_fehler = text
            konto.letzter_fehler_art = art
            db.commit()
            continue
        for runde in runden.values():
            neu += runde.neu
            entfernt += runde.entfernt
            ordner += 1

    return Abgleichergebnis(neu=neu, entfernt=entfernt, ordner=ordner)
