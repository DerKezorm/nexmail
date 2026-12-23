"""Postfächer: vorschlagen, prüfen, anlegen, auflisten, entfernen.

Der Weg in der Oberfläche ist absichtlich in dieser Reihenfolge gebaut:

    Adresse eintippen  →  /vorschlag  →  Felder gefüllt (oder von Hand)
                       →  /pruefen    →  beide Wege gemeldet
                       →  /           →  angelegt, Ordner übernommen

⚠️ **Geprüft wird vor dem Anlegen, nicht danach.** Ein Postfach, das in der
Liste steht und nicht funktioniert, sieht aus wie ein Fehler von nexmail.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from ..deps import AngemeldeterBenutzer, DbSession
from ..models import Nachricht
from ..services import (
    abgleich,
    imap as imapdienst,
    konten as kontendienst,
    ordner as ordnerdienst,
    postfachwache,
    widget_push,
    wiedervorlage as wiedervorlagedienst,
)
from ..services import anmeldebremse, anmeldewache, postfachnetz
from ..services import aliase as aliasdienst
from ..services.aliase import Alias
from ..services.konten import Zugangsdaten
from ..meldung import MeldungHttp

logger = logging.getLogger("nexmail.konten")

router = APIRouter(prefix="/api/konten", tags=["konten"])


# --- Formen -------------------------------------------------------------- #


class Serverteil(BaseModel):
    server: str = ""
    port: int = 0
    sicherheit: str = "ssl"
    benutzer: str = ""


class AliasEingabe(BaseModel):
    """Eine zusaetzliche Absenderadresse.

    ⚠️ **Geprueft wird im Dienst, nicht hier.** Pydantic wuerde eine rohe
    englische Meldung erzeugen; nexmail nennt eine Kennung, die die Oberflaeche
    uebersetzt.
    """

    adresse: str = Field(max_length=320)
    name: str = Field(default="", max_length=120)


class AliasAntwort(BaseModel):
    adresse: str
    name: str = ""


class VorschlagAntwort(BaseModel):
    gefunden: bool
    quelle: str = ""
    anbietername: str = ""
    app_passwort_noetig: bool = False
    app_passwort_wo: str = ""
    imap: Serverteil = Serverteil()
    smtp: Serverteil = Serverteil()


class Eingabe(BaseModel):
    anzeigename: str = Field(default="", max_length=120)
    absendername: str = Field(default="", max_length=120)
    adresse: str = Field(min_length=3, max_length=320)
    imap_server: str = Field(min_length=1, max_length=255)
    imap_port: int = 993
    imap_sicherheit: str = "ssl"
    imap_benutzer: str = Field(min_length=1, max_length=320)
    #: ⚠️ **Leer ist erlaubt, wenn eine Zustimmung mitkommt.** Google und
    #: Microsoft nehmen ueber IMAP kein Passwort mehr an; ein Pflichtfeld hier
    #: hiesse, dort ein erfundenes einzutippen.
    imap_passwort: str = Field(default="", max_length=500)
    smtp_server: str = Field(min_length=1, max_length=255)
    smtp_port: int = 587
    smtp_sicherheit: str = "starttls"
    smtp_benutzer: str = Field(min_length=1, max_length=320)
    smtp_passwort: str = Field(default="", max_length=500)
    #: Freie Schlagworte zum Gruppieren der Postfächer in der Ordnerspalte.
    tags: list[str] | None = None
    #: Zusaetzliche Absenderadressen. ⚠️ Nicht mitgeschickt heisst unveraendert.
    aliase: list[AliasEingabe] | None = None
    #: Statt der Passwoerter: eine erteilte Zustimmung (OAuth).
    oauth_zugang_id: str = Field(default="", max_length=32)
    #: Neue Post sofort sehen. ⚠️ Nicht mitgeschickt heisst unveraendert.
    idle_aktiv: bool | None = None
    #: Farbe wie in nextasks: einer der elf Namen oder ``#rrggbb``, leer =
    #: automatisch. ⚠️ Nicht mitgeschickt heisst unveraendert.
    farbton: str | None = Field(
        default=None,
        pattern=r"^(|red|orange|yellow|green|teal|blue|indigo|purple|pink|brown|gray|#[0-9a-f]{6})$",
    )
    #: Ein Symbol aus nextasks' Liste, leer = kein Symbol (der Punkt bleibt).
    symbol: str | None = Field(default=None, pattern=r"^[a-z0-9-]{0,40}$")

    def als_zugangsdaten(self) -> Zugangsdaten:
        felder = self.model_dump()
        # ⚠️ Aus den Pydantic-Zeilen die Datenklasse des Dienstes machen; der
        # Dienst kennt Pydantic nicht und soll es auch nicht kennen.
        felder["aliase"] = (
            None if self.aliase is None else [Alias(a.adresse, a.name) for a in self.aliase]
        )
        return Zugangsdaten(**felder)


class PruefEingabe(Eingabe):
    """Wie ``Eingabe``, dazu die Kennung eines bestehenden Postfachs.

    ⚠️ **Im Bearbeiten-Formular kommt kein Passwort mit**, solange niemand das
    Feld anfasst; die Oberfläche kennt das gespeicherte nicht. Bis 0.36.2
    prüfte der Test dann mit einem leeren Passwort und meldete bei jedem
    Postfach „abgewiesen“, während der Abgleich daneben lief (01.12.2026).
    """

    konto_id: str = Field(default="", max_length=32)

    def als_zugangsdaten(self) -> Zugangsdaten:
        return Eingabe.model_validate(self.model_dump(exclude={"konto_id"})).als_zugangsdaten()


class Aenderung(Eingabe):
    """Wie ``Eingabe``, aber die Passwörter dürfen leer bleiben.

    ⚠️ **Leer heißt „unverändert", nicht „leer".** Die Oberfläche kann ein
    gespeichertes Passwort nicht anzeigen — sie schickt deshalb nichts, wenn
    niemand das Feld angefasst hat. Mit dem geerbten ``min_length=1`` scheiterte
    das an einer rohen Pydantic-Meldung („String should have at least 1
    character"), die weder sagt, welches Feld gemeint ist, noch auf Deutsch
    steht. Genau so gemeldet am 01.09.2026.
    """

    imap_passwort: str = Field(default="", max_length=500)
    smtp_passwort: str = Field(default="", max_length=500)
    #: ⚠️ **Nicht mitgeschickt heißt unverändert**, wie beim Passwort. Leer
    #: heißt ausdrücklich „zurück aufs Passwort", eine Kennung „über diese
    #: Zustimmung anmelden".
    oauth_zugang_id: str | None = Field(default=None, max_length=32)


class TeilAntwort(BaseModel):
    ok: bool
    art: str = ""
    text: str = ""


class OrdnerAntwort(BaseModel):
    # ⚠️ **Die Zähler kommen vom Server, nicht aus der geladenen Liste.**
    # Die Oberfläche hält nur die Nachrichten des offenen Ordners; wer daraus
    # zählt, zeigt bei allen anderen Ordnern null. Gemeldet wurde:
    # Ungelesene Einträge waren nur beim ausgewählten Postfach zu sehen.
    #: 0 beim Verbindungstest - da existiert der Ordner noch nicht in der
    #: Datenbank. Nach dem Anlegen traegt er seine echte Kennung.
    id: int = 0
    pfad: str
    name: str
    rolle: str
    #: Was ein Mensch zugewiesen hat; leer heisst „selbst erkannt". Die
    #: Oberflaeche setzt daran den Haken im Menue „Verwenden als".
    rolle_von_hand: str = ""
    waehlbar: bool
    #: Wie viele Nachrichten nexmail von diesem Ordner kennt.
    anzahl: int = 0
    #: Wie viele davon ungelesen sind.
    ungelesen: int = 0
    abonniert: bool
    #: Der Präfix des persönlichen Namensraums dieses Postfachs (``INBOX.``
    #: oder leer). ⚠️ Damit zeigt die Oberfläche ``INBOX.Rechnungen`` oben,
    #: wie Thunderbird, statt als Unterordner des Posteingangs (Issue #12).
    namensraum: str = ""
    #: Ob das der Wiedervorlage-Ordner ist. Sein Pfad hängt am Namensraum;
    #: die Oberfläche soll das nicht nachrechnen.
    wiedervorlage: bool = False


class BefundAntwort(BaseModel):
    ok: bool
    imap: TeilAntwort
    smtp: TeilAntwort
    ordner: list[OrdnerAntwort]
    #: Kann der Server MOVE? Sonst wird verschoben mit COPY + \Deleted.
    kann_move: bool = False


class KontoAntwort(BaseModel):
    id: str
    #: 'anmeldung', wenn der Mailserver die Zugangsdaten ablehnt - die
    #: Oberflaeche macht daraus den roten Banner. Leer = alles in Ordnung.
    stoerung: str = ""
    #: Wie das Postfach in der Ordnerspalte heißt.
    anzeigename: str
    #: Wie der Empfänger den Absender sieht. Leer = wie ``anzeigename``.
    absendername: str
    adresse: str
    farbe: int
    #: Gewählte Farbe (Name oder ``#rrggbb``); leer = ``farbe``.
    farbton: str = ""
    #: Symbol aus nextasks' Liste; leer = Punkt.
    symbol: str = ""
    aktiv: bool
    imap_server: str
    smtp_server: str
    # ⚠️ **Alles außer den Passwörtern.** Die Oberfläche braucht die
    # Servereinstellungen, um sie zum Bearbeiten vorzulegen — die Passwörter
    # verlassen den Server nie, auch nicht verschlüsselt.
    imap_port: int
    imap_sicherheit: str
    imap_benutzer: str
    smtp_port: int
    smtp_sicherheit: str
    smtp_benutzer: str
    zuletzt_geprueft: datetime | None
    letzter_fehler: str
    #: Die Kennung dazu (Fehlerart.*) - daraus macht die Oberflaeche den Satz
    #: in der eingestellten Sprache. Leer bei Altbestand: dann bleibt der
    #: gespeicherte Satz die Rueckfallebene.
    letzter_fehler_art: str = ""
    anzahl_ordner: int
    tags: list[str]
    #: Zusaetzliche Absenderadressen dieses Postfachs.
    aliase: list[AliasAntwort] = []
    #: 'google', 'microsoft' — oder leer bei einem gewoehnlichen
    #: IMAP-Postfach. Die Kachel zeigt daran, woher das Postfach kommt; ohne
    #: das saehe ein Google-Postfach aus wie jedes andere und niemand wuesste,
    #: warum dort keine Passwortfelder stehen.
    oauth_art: str = ""
    #: Welche Zustimmung das Postfach trägt. ⚠️ **Das Formular braucht sie**,
    #: sonst stand beim Bearbeiten immer „Mit Passwort" da, auch bei einem
    #: Google-Postfach (Issue #8).
    oauth_zugang_id: str = ""
    #: Wie viele Kalender an derselben Zustimmung haengen. ⚠️ **Die Zahl
    #: gehoert in die Rueckfrage**, sonst hakt man „Kalender mit entfernen" an,
    #: ohne zu wissen, wie viele das sind.
    oauth_kalender: int = 0
    idle_aktiv: bool = False
    #: Was die Postfachwache gerade tut: ``lauscht``, ``getrennt``, ``kein_idle``
    #: oder leer. Sonst sähe man nicht, dass ein Server kein IDLE kann.
    idle_zustand: str = ""


def _antwort(konto) -> KontoAntwort:
    return KontoAntwort(
        id=konto.id,
        anzeigename=konto.anzeigename,
        stoerung=konto.stoerung or "",
        absendername=konto.absendername,
        adresse=konto.adresse,
        farbe=konto.farbe,
        farbton=konto.farbton or "",
        symbol=konto.symbol or "",
        aktiv=konto.aktiv,
        imap_server=konto.imap_server,
        smtp_server=konto.smtp_server,
        imap_port=konto.imap_port,
        imap_sicherheit=konto.imap_sicherheit,
        imap_benutzer=konto.imap_benutzer,
        smtp_port=konto.smtp_port,
        smtp_sicherheit=konto.smtp_sicherheit,
        smtp_benutzer=konto.smtp_benutzer,
        zuletzt_geprueft=konto.zuletzt_geprueft,
        letzter_fehler=konto.letzter_fehler,
        letzter_fehler_art=konto.letzter_fehler_art or "",
        anzahl_ordner=len(konto.ordner),
        tags=kontendienst.tags_lesen(konto),
        aliase=[AliasAntwort(adresse=a.adresse, name=a.name) for a in aliasdienst.lesen(konto)],
        oauth_art=konto.oauth_zugang.art if konto.oauth_zugang else "",
        oauth_zugang_id=konto.oauth_zugang_id or "",
        oauth_kalender=len(konto.oauth_zugang.kalender) if konto.oauth_zugang else 0,
        idle_aktiv=konto.idle_aktiv,
        idle_zustand=postfachwache.zustand(konto.id),
    )


def _befund_antwort(befund) -> BefundAntwort:
    return BefundAntwort(
        ok=befund.ok,
        imap=TeilAntwort(ok=befund.imap.ok, art=befund.imap.art, text=befund.imap.text),
        smtp=TeilAntwort(ok=befund.smtp.ok, art=befund.smtp.art, text=befund.smtp.text),
        ordner=[
            OrdnerAntwort(
                pfad=o.pfad,
                name=o.name,
                rolle=o.rolle,
                waehlbar=o.waehlbar,
                abonniert="abonniert" in o.kennzeichen,
            )
            for o in befund.ordner
        ],
        kann_move=any(k.upper() == "MOVE" for k in befund.faehigkeiten),
    )


# --- Wohin geprüft werden darf (seit 20.12.2026, ``services/postfachnetz``) ---------------------------------------- #


def _warten(sekunden: float) -> None:
    """Eigene Stelle, damit die Tests die Wartezeit sehen, ohne sie abzusitzen."""
    time.sleep(sekunden)


def _ziel_vorher(request: Request, person, daten: Zugangsdaten):
    """Vor dem Verbindungstest eines gewöhnlichen Benutzers: Server, die er nie ansprechen darf, gleich ablehnen (400
    ``postfach_adresse_unerlaubt``, ohne eine Verbindung), und an die Bremse. Gibt die Bremse und je Teil zurück, ob
    sein Server im eigenen Netz liegt; beim Betreiber ``None``."""
    if person.ist_betreiber:
        return None
    wache = anmeldebremse.torwaechter(request, "postfach-pruefen", person.benutzername)
    try:
        imap_art = postfachnetz.pruefen(daten.imap_server)
        smtp_art = postfachnetz.pruefen(daten.smtp_server)
    except postfachnetz.ZielFehler as fehler:
        wache.fehlgeschlagen()
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler
    return wache, imap_art == postfachnetz.HEIMNETZ, smtp_art == postfachnetz.HEIMNETZ


def _ziel_nachher(lage, befund, daten: Zugangsdaten, beginn: float) -> None:
    """Nach dem Test: Im eigenen Netz sagt ein Fehlschlag nur „nicht erreichbar oder kein Mailserver“, und zwar erst
    nach der vollen Frist, damit weder der Satz noch die Dauer verrät, ob dort ein Port offen ist. Die Absage der
    Anmeldung bleibt, wie sie ist (dann hat ein Mailserver geantwortet). Zählt den Versuch an der Bremse."""
    if lage is None:
        return
    wache, imap_drinnen, smtp_drinnen = lage
    vereinheitlicht = False
    for teil, drinnen, server, port in (
        (befund.imap, imap_drinnen, daten.imap_server, daten.imap_port),
        (befund.smtp, smtp_drinnen, daten.smtp_server, daten.smtp_port),
    ):
        # Dieselbe Entscheidung wie an jeder anderen Tür (``postfachnetz.verbergen``); ``lage`` gibt es nur für
        # gewöhnliche Benutzer, und ``drinnen`` spart die zweite Auflösung im Internet.
        if drinnen and not teil.ok and postfachnetz.verbergen(False, teil.art, server):
            teil.art = imapdienst.Fehlerart.NICHT_ERREICHBAR
            teil.text = imapdienst.satz(postfachnetz.EINHEITSSATZ, server=server, port=port)
            vereinheitlicht = True
    if befund.ok:
        wache.geschafft()
    else:
        wache.fehlgeschlagen()
    if vereinheitlicht:
        rest = beginn + kontendienst.PRUEF_ZEITGRENZE - time.monotonic()
        if rest > 0:
            _warten(rest)


# --- Adressen ------------------------------------------------------------ #


class NurAdresse(BaseModel):
    adresse: str = Field(min_length=3, max_length=320)


@router.post("/vorschlag", response_model=VorschlagAntwort)
def vorschlag(eingabe: NurAdresse, person: AngemeldeterBenutzer) -> VorschlagAntwort:
    """Serverdaten zur Adresse suchen — Autoconfig zuerst, Tabelle danach.

    Findet nichts etwas, ist das **kein Fehler**: Dann trägt man sie von Hand
    ein, und das ist der Hauptweg. Jedes IMAP-Postfach muss ohne Vorwissen von
    nexmail funktionieren.

    ⚠️ **Ins eigene Netz sucht der Betreiber, andere nur mit dem Schalter fürs eigene Netz** (``services/anbieter._darf``).
    Ohne ihn sieht eine Domäne im eigenen Netz für einen gewöhnlichen Benutzer aus wie eine ohne Angaben.
    """
    gefunden = kontendienst.vorschlag_fuer(eingabe.adresse.strip(), eigenes_netz=person.ist_betreiber)
    if gefunden is None:
        return VorschlagAntwort(gefunden=False)

    from ..services.anbieter import benutzer_bilden

    adresse = eingabe.adresse.strip()
    return VorschlagAntwort(
        gefunden=True,
        quelle=gefunden.quelle,
        anbietername=gefunden.anbietername,
        app_passwort_noetig=gefunden.app_passwort_noetig,
        app_passwort_wo=gefunden.app_passwort_wo,
        imap=Serverteil(
            server=gefunden.imap.server,
            port=gefunden.imap.port,
            sicherheit=gefunden.imap.sicherheit,
            benutzer=benutzer_bilden(adresse, gefunden.imap.benutzerform),
        ),
        smtp=Serverteil(
            server=gefunden.smtp.server,
            port=gefunden.smtp.port,
            sicherheit=gefunden.smtp.sicherheit,
            benutzer=benutzer_bilden(adresse, gefunden.smtp.benutzerform),
        ),
    )


@router.post("/pruefen", response_model=BefundAntwort)
def pruefen(
    eingabe: PruefEingabe, person: AngemeldeterBenutzer, db: DbSession, request: Request
) -> BefundAntwort:
    """Beide Wege prüfen, ohne etwas zu speichern.

    ⚠️ **Mit einer Zustimmung wird der Token geprueft, nicht ein Passwort.**
    Ohne das scheitert der Test bei Google und Microsoft zwangslaeufig — und
    weil er beim Anlegen Pflicht ist, liesse sich dort gar kein Postfach
    einrichten.
    """
    wo, token = _wie_anmelden(db, person, eingabe)
    daten = eingabe.als_zugangsdaten()
    if eingabe.konto_id:
        try:
            konto = kontendienst.eines(db, person, eingabe.konto_id)
        except kontendienst.KontoFehler as fehler:
            raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler
        _gespeicherte_passwoerter(konto, daten)
    beginn = time.monotonic()
    lage = _ziel_vorher(request, person, daten)
    befund = kontendienst.pruefen(daten, wo, token)
    _ziel_nachher(lage, befund, daten, beginn)
    if eingabe.konto_id and not token:
        # Ohne Passwort weist der Server ab; der Grund ist dann hier bekannt.
        for teil, passwort in ((befund.imap, daten.imap_passwort), (befund.smtp, daten.smtp_passwort)):
            if not passwort and teil.art == imapdienst.Fehlerart.ANMELDUNG:
                teil.text = imapdienst.satz("passwort_neu_eingeben")
    return _befund_antwort(befund)


def _gleicher_server(alt: str, neu: str) -> bool:
    return alt.strip().lower() == neu.strip().lower()


def _gespeicherte_passwoerter(konto, daten: Zugangsdaten) -> None:
    """Leere Passwörter aus dem gespeicherten Postfach füllen.

    ⚠️ **Nur zum selben Server.** Sonst ließe sich das gespeicherte Passwort
    mit einer übernommenen Sitzung an einen beliebigen Server schicken und
    dort mitlesen. Wer die Serveradresse ändert, tippt das Passwort neu.
    """
    imap_pw, smtp_pw = kontendienst.passwoerter_lesen(konto)
    if not daten.imap_passwort and _gleicher_server(konto.imap_server, daten.imap_server):
        daten.imap_passwort = imap_pw
    if not daten.smtp_passwort and _gleicher_server(konto.smtp_server, daten.smtp_server):
        daten.smtp_passwort = smtp_pw


def _wie_anmelden(db, person, eingabe: Eingabe) -> tuple[str, str]:
    """Wo das App-Passwort steht — und, bei OAuth, das Zugriffstoken.

    ⚠️ **Eine Stelle, nicht zwei.** Der Verbindungstest laeuft an zwei Orten:
    beim Pruefen **und** beim Anlegen (das der Oberflaeche bewusst nicht
    glaubt). Am 03.09.2026 hatte nur der erste den Token bekommen — der Test
    wurde gruen, das Anlegen scheiterte danach mit „app-spezifisches Passwort
    noetig". Dieselbe Lehre wie bei den sechsundzwanzig IMAP-Verbindungen: Wer
    denselben Griff zweimal schreibt, vergisst ihn einmal.
    """
    from ..models import OauthZugang
    from ..services import mailoauth

    wo = kontendienst.app_passwort_wo(eingabe.adresse)
    if not eingabe.oauth_zugang_id:
        return wo, ""

    zugang = db.get(OauthZugang, eingabe.oauth_zugang_id)
    if zugang is None or zugang.benutzer_id != person.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="oauth_zugang_unbekannt"
        )
    try:
        token = mailoauth.zugriffstoken(db, zugang)
    except mailoauth.OauthFehler as f:
        raise MeldungHttp.aus(f, status.HTTP_400_BAD_REQUEST) from f
    # ⚠️ Mit Zustimmung ist der App-Passwort-Hinweis falsch: Er schickt den
    # Betreiber ein Passwort erzeugen, das hier gar nicht gebraucht wird.
    return "", token


@router.get("", response_model=list[KontoAntwort])
def liste(person: AngemeldeterBenutzer, db: DbSession) -> list[KontoAntwort]:
    return [_antwort(k) for k in kontendienst.meine(db, person)]


@router.post("", response_model=KontoAntwort, status_code=status.HTTP_201_CREATED)
def anlegen(eingabe: Eingabe, person: AngemeldeterBenutzer, db: DbSession, request: Request) -> KontoAntwort:
    """Anlegen — nach erfolgreicher Prüfung, und mit den Ordnern.

    ⚠️ Die Prüfung läuft hier **noch einmal**, auch wenn die Oberfläche sie
    schon gemacht hat. Ein Aufruf, der der Oberfläche glaubt, legt bei jedem
    zweiten Werkzeug ein kaputtes Postfach an.
    """
    wo, token = _wie_anmelden(db, person, eingabe)
    daten = eingabe.als_zugangsdaten()
    beginn = time.monotonic()
    lage = _ziel_vorher(request, person, daten)
    befund = kontendienst.pruefen(daten, wo, token)
    _ziel_nachher(lage, befund, daten, beginn)

    if not befund.ok:
        schlimm = befund.imap if not befund.imap.ok else befund.smtp
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=schlimm.text)

    try:
        konto = kontendienst.anlegen(db, person, eingabe.als_zugangsdaten())
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler

    kontendienst.ordner_uebernehmen(db, konto, befund.ordner)
    db.refresh(konto)
    # Gleich alle Ordner holen, nicht nur den Posteingang (Issue #35).
    abgleich.neues_postfach(konto.id)
    return _antwort(konto)


@router.put("/{konto_id}", response_model=KontoAntwort)
def aendern(
    konto_id: str, eingabe: Aenderung, person: AngemeldeterBenutzer, db: DbSession
) -> KontoAntwort:
    """Ein bestehendes Postfach ändern.

    ⚠️ **Ein leeres Passwortfeld heißt „unverändert".** Die Oberfläche kann ein
    gespeichertes Passwort nicht anzeigen; würde sie das leere Feld
    übernehmen, verlöre jeder seinen Zugang, der nur den Anzeigenamen ändert.

    ⚠️ **Eine neue Serveradresse geht durch denselben Riegel wie beim Anlegen** (seit 20.12.2026,
    ``postfachnetz``): Der Abgleich spräche sie danach an. Eine unveränderte bleibt, wie sie ist, auch eine, die heute
    nicht mehr angenommen würde: Bestehende Postfächer laufen weiter.
    """
    if not person.ist_betreiber:
        try:
            vorher = kontendienst.eines(db, person, konto_id)
        except kontendienst.KontoFehler as fehler:
            raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler
        neu = [
            server
            for server, alt in ((eingabe.imap_server, vorher.imap_server), (eingabe.smtp_server, vorher.smtp_server))
            if not _gleicher_server(alt, server)
        ]
        try:
            postfachnetz.pruefen(*neu)
        except postfachnetz.ZielFehler as fehler:
            raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler
    try:
        konto = kontendienst.aendern(db, person, konto_id, eingabe.als_zugangsdaten())
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler

    # ⚠️ **Neue Zugangsdaten heissen: die Stoerung ist erst mal erledigt.**
    # Sonst stuende der rote Banner nach dem Korrigieren noch bis zu zwei
    # Minuten da (naechster Takt) und saehe aus, als haette das Speichern
    # nichts genuetzt. Stimmt es wieder nicht, setzt der naechste Abgleich
    # die Marke erneut - nichts geht verloren.
    if konto.stoerung:
        konto.stoerung = ""
        db.commit()
    # Farbton und Symbol stehen in keinem Trigger des Änderungs-Feeds; die Widgets der App zeichnen den Ton.
    widget_push.note({person.id})
    # Und die Zählung der Absagen gilt für die alten Zugangsdaten.
    anmeldewache.vergessen(konto.id)
    postfachwache.nachsehen()
    return _antwort(konto)


@router.get("/{konto_id}/ordner", response_model=list[OrdnerAntwort])
def ordner(konto_id: str, person: AngemeldeterBenutzer, db: DbSession) -> list[OrdnerAntwort]:
    try:
        konto = kontendienst.eines(db, person, konto_id)
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler

    rang = {
        "posteingang": 0,
        "gesendet": 1,
        "entwuerfe": 2,
        "archiv": 3,
        "junk": 4,
        "papierkorb": 5,
        "eigen": 6,
    }
    # ⚠️ **Gezaehlt wird jetzt, nicht abgelesen.** Bis zum 02.09.2026 kamen die
    # beiden Zahlen aus der Spalte am Ordner, und die Oberflaeche zaehlte fuer
    # den GEOEFFNETEN Ordner daneben noch einmal selbst — ueber die geladene
    # Liste, die gefiltert und auf eine Seite begrenzt ist. Zwei Quellen fuer
    # dieselbe Zahl: Der Baum zeigte 16, ein Klick in den Ordner machte 11
    # daraus, ein Klick daneben wieder 16. Am 02.09.2026 gemeldet.
    #
    # ⚠️ **Der Preis ist gemessen und klein.** Eine Gruppenabfrage ueber alle
    # Ordner eines Postfachs kostet 5,6 ms — der Teilindex ``… where gelesen = 0`` traegt das.
    stand = {
        o_id: (gesamt, ungelesen)
        for o_id, gesamt, ungelesen in db.execute(
            select(
                Nachricht.ordner_id,
                func.count(Nachricht.id),
                func.count(case((Nachricht.gelesen.is_(False), 1))),
            )
            .where(Nachricht.konto_id == konto.id)
            .group_by(Nachricht.ordner_id)
        ).all()
    }

    return [
        OrdnerAntwort(
            id=o.id,
            pfad=o.pfad,
            name=o.name,
            rolle=o.rolle,
            rolle_von_hand=o.rolle_von_hand or "",
            waehlbar=o.waehlbar,
            abonniert=o.abonniert,
            anzahl=stand.get(o.id, (0, 0))[0],
            ungelesen=stand.get(o.id, (0, 0))[1],
            namensraum=konto.namensraum or "",
            wiedervorlage=wiedervorlagedienst.ist_ordner(o.pfad, konto),
        )
        for o in sorted(konto.ordner, key=lambda o: (rang.get(o.rolle, 9), o.name.lower()))
    ]


#: ⚠️ **Die Länge prüft ``ordnerdienst.name_pruefen``, nicht das Schema**
#: (20.12.2026): Mit ``max_length=100`` kam ein 422 ohne Kennung, und die
#: Oberfläche sagte nur „Das hat nicht geklappt.“ Die Schranke hier fängt nur
#: Unsinn ab; ab ``MAX_NAME`` sagt die Meldung, ab wann.
ORDNERNAME_SCHRANKE = 1000


class NeuerOrdner(BaseModel):
    name: str = Field(min_length=1, max_length=ORDNERNAME_SCHRANKE)
    #: Unter welchem Ordner er entstehen soll. Leer heißt: oberste Ebene.
    eltern_id: int | None = None


class Nachziehstand(BaseModel):
    #: Falsch: Der Ordner wird schon geholt oder wurde gerade erst gefragt.
    gestartet: bool


@router.post(
    "/{konto_id}/ordner/{ordner_id}/nachziehen",
    response_model=Nachziehstand,
    status_code=status.HTTP_202_ACCEPTED,
)
def ordner_nachziehen(
    konto_id: str, ordner_id: int, person: AngemeldeterBenutzer, db: DbSession
) -> Nachziehstand:
    """Einen Ordner beim Öffnen im Hintergrund nachziehen (Issue #35).

    Anstoßen, nicht abwarten: Was kommt, meldet ``/api/nachrichten/ereignisse``,
    und die Liste lädt von selbst nach. Fremde und unbekannte Ordner sind 404.
    """
    try:
        konto = kontendienst.eines(db, person, konto_id)
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler
    ordner = next((o for o in konto.ordner if o.id == ordner_id), None)
    if ordner is None or not ordner.waehlbar:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ordner_unbekannt")
    if not konto.aktiv:
        return Nachziehstand(gestartet=False)
    return Nachziehstand(gestartet=abgleich.ordner_nachziehen(konto.id, ordner.id))


@router.post("/{konto_id}/ordner", response_model=OrdnerAntwort, status_code=status.HTTP_201_CREATED)
def ordner_anlegen(
    konto_id: str, wunsch: NeuerOrdner, person: AngemeldeterBenutzer, db: DbSession
) -> OrdnerAntwort:
    """Einen Ordner beim Anbieter anlegen.

    ⚠️ **Nicht nur in nexmail.** Ein Ordner, den nur diese Anwendung kennt,
    wäre auf dem Telefon nicht da und beim nächsten Abgleich wieder weg — die
    Ordnerliste des Servers ist die Wahrheit.
    """
    try:
        konto = kontendienst.eines(db, person, konto_id)
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler

    eltern = None
    if wunsch.eltern_id is not None:
        eltern = next((o for o in konto.ordner if o.id == wunsch.eltern_id), None)
        if eltern is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="elternordner_unbekannt",
            )

    try:
        neu = ordnerdienst.anlegen(db, konto, wunsch.name, eltern)
    except ordnerdienst.OrdnerFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler
    except imapdienst.Verbindungsfehler as fehler:
        postfachnetz.nachfrist(fehler, _warten)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=fehler.text) from fehler

    return OrdnerAntwort(
        id=neu.id,
        pfad=neu.pfad,
        name=neu.name,
        rolle=neu.rolle,
        waehlbar=neu.waehlbar,
        abonniert=neu.abonniert,
        namensraum=konto.namensraum or "",
    )


class OrdnerName(BaseModel):
    name: str = Field(min_length=1, max_length=ORDNERNAME_SCHRANKE)


@router.put("/{konto_id}/ordner/{ordner_id}", response_model=OrdnerAntwort)
def ordner_umbenennen(
    konto_id: str,
    ordner_id: int,
    wunsch: OrdnerName,
    person: AngemeldeterBenutzer,
    db: DbSession,
) -> OrdnerAntwort:
    """Einen Ordner beim Anbieter umbenennen — Unterordner kommen mit."""
    try:
        konto = kontendienst.eines(db, person, konto_id)
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler

    ziel = next((o for o in konto.ordner if o.id == ordner_id), None)
    if ziel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    try:
        neu = ordnerdienst.umbenennen(db, konto, ziel, wunsch.name)
    except ordnerdienst.OrdnerFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler
    except imapdienst.Verbindungsfehler as fehler:
        postfachnetz.nachfrist(fehler, _warten)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=fehler.text) from fehler

    return OrdnerAntwort(
        id=neu.id,
        pfad=neu.pfad,
        name=neu.name,
        rolle=neu.rolle,
        waehlbar=neu.waehlbar,
        abonniert=neu.abonniert,
    )


class OrdnerRolle(BaseModel):
    #: Eine Rolle aus ``ZUWEISBARE_ROLLEN``; leer heisst „wieder selbst erkennen".
    rolle: str = Field(default="", max_length=16)


@router.put("/{konto_id}/ordner/{ordner_id}/rolle", response_model=list[OrdnerAntwort])
def ordner_rolle(
    konto_id: str,
    ordner_id: int,
    wunsch: OrdnerRolle,
    person: AngemeldeterBenutzer,
    db: DbSession,
) -> list[OrdnerAntwort]:
    """Einem Ordner von Hand sagen, was er ist: Papierkorb, Archiv, …

    ⚠️ **Die Antwort ist der ganze Baum, nicht der eine Ordner.** Eine
    Zuweisung aendert bis zu drei Zeilen: den Ordner selbst, den erkannten
    Ordner derselben Rolle (er tritt zurueck) und eine aeltere Zuweisung von
    Hand (sie faellt). Wer nur eine Zeile zurueckgibt, laesst die Oberflaeche
    zwei Papierkoerbe zeigen, bis jemand neu laedt.
    """
    try:
        konto = kontendienst.eines(db, person, konto_id)
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler

    ziel = next((o for o in konto.ordner if o.id == ordner_id), None)
    if ziel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    try:
        ordnerdienst.rolle_zuweisen(db, konto, ziel, wunsch.rolle.strip())
    except ordnerdienst.OrdnerFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler

    return ordner(konto_id, person, db)


@router.delete("/{konto_id}/ordner/{ordner_id}")
def ordner_entfernen(
    konto_id: str, ordner_id: int, person: AngemeldeterBenutzer, db: DbSession
) -> dict[str, int]:
    """Einen Ordner beim Anbieter löschen — samt Inhalt.

    ⚠️ **Ohne Rückweg.** Die Oberfläche fragt vorher und nennt die Zahl der
    Nachrichten; hier wird nur noch ausgeführt.
    """
    try:
        konto = kontendienst.eines(db, person, konto_id)
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler

    ziel = next((o for o in konto.ordner if o.id == ordner_id), None)
    if ziel is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    try:
        return {"nachrichten": ordnerdienst.entfernen(db, konto, ziel)}
    except ordnerdienst.OrdnerFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_400_BAD_REQUEST) from fehler
    except imapdienst.Verbindungsfehler as fehler:
        postfachnetz.nachfrist(fehler, _warten)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=fehler.text) from fehler


class Postfachumfang(BaseModel):
    nachrichten: int
    ordner: int
    entwuerfe: int
    ausgang: int
    regeln: int
    signaturen: int


@router.get("/{konto_id}/umfang", response_model=Postfachumfang)
def umfang(konto_id: str, person: AngemeldeterBenutzer, db: DbSession) -> Postfachumfang:
    """Was am Postfach hängt, für die Rückfrage vor dem Entfernen (Zahlen vor der Frage)."""
    try:
        return Postfachumfang(**kontendienst.umfang(db, person, konto_id))
    except kontendienst.KontoFehler as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler


@router.delete("/{konto_id}", status_code=status.HTTP_204_NO_CONTENT)
def entfernen(
    konto_id: str,
    person: AngemeldeterBenutzer,
    db: DbSession,
    kalender_mit: bool = False,
) -> None:
    """⚠️ **Die Kalender gehen nur mit, wenn es jemand ausdrücklich will.**

    Sie hängen an der **Zustimmung**, nicht am Postfach — ein Postfach zu
    entfernen könnte sie also stehen lassen, und das wäre auch verteidigbar.
    Nur weiß das niemand, der beides in einem Zug angelegt hat: Für ihn ist der
    Kalender danach ein Waisenkind. Deshalb fragt die Oberfläche mit einem
    Haken, vorbelegt mit **aus** — nichts wird still gelöscht.
    """
    try:
        kontendienst.entfernen(db, person, konto_id, kalender_mit=kalender_mit)
    # ⚠️ Der Aliasfehler gehört mit hierher. Er kommt aus demselben Aufruf,
    # trägt genauso eine Kennung — und ungefangen wäre er ein 500 mit
    # Rückverfolg, wo eine übersetzbare Meldung hingehört.
    except (kontendienst.KontoFehler, aliasdienst.AliasFehler) as fehler:
        raise MeldungHttp.aus(fehler, status.HTTP_404_NOT_FOUND) from fehler
