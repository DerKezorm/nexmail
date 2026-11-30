"""Benutzerverwaltung — was der Anwendung gehoert, nicht dem Einzelnen.

⚠️ **Nur der Betreiber.** ``ist_betreiber`` ist dabei ein Haken, kein Rang: Er
sagt nicht, was dieser Mensch darf, sondern was andere mit ihm nicht duerfen.

⚠️ **Kein offenes Anmelden.** Wer hineindarf, entscheidet der Betreiber
einzeln. nexmail ist der Mail-Client eines Haushalts, keine Plattform.
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..deps import AktiveSitzung, Betreiber, DbSession
from ..meldung import Meldung, MeldungHttp
from ..models import Benutzer, Einladung
from ..services import anmeldebremse
from ..services import benutzer as benutzerdienst
from ..services import kidienst
from ..services import einladung as einladungsdienst
from ..services import konten_store as kontenstore
from ..services import kontenpost
from ..services import systempost
from ..vendor import nexkonten

logger = logging.getLogger("nexmail.benutzer")

router = APIRouter(prefix="/api/benutzer", tags=["benutzer"])


class BenutzerZeile(BaseModel):
    id: str
    benutzername: str
    anzeigename: str
    ist_betreiber: bool
    zwei_faktor_aktiv: bool
    angelegt: datetime
    #: Wie viele Postfaecher an ihm haengen — die Liste soll etwas aussagen.
    postfaecher: int
    #: ⚠️ **Der Riegel des Betreibers je Konto**, nicht die Wahl des Benutzers.
    #: Ab Werk erlaubt: Die Spalte ist die Ausnahmeliste, nicht die
    #: Einladungsliste — der bewusste Akt ist der Riegel der Installation.
    ki_erlaubt: bool
    #: Die Kennung im Anmeldemodul (ganze Zahl), fuer „Verknuepfung loesen".
    nummer: int = 0
    #: Die Anmeldeanbieter, mit denen das Konto verknuepft ist (Marken in der Liste).
    anbieter: list[dict] = []
    #: Seit dem Kontenmodul: die Adresse (klein in der Liste), ob ein anderes Konto sie auch hat (Hinweis), ob es
    #: ein Passwort gibt (ein Konto nur ueber Anbieter bekommt per Link ein erstes).
    kontaktadresse: str = ""
    adresse_doppelt: bool = False
    hat_kennwort: bool = True
    #: Seit der Kontenliste des Moduls (konten 0.3.9, ``ListedAccount``): ob die Adresse zaehlt (bestaetigt), wie
    #: viele Passkeys das Konto hat (ein Passkey zaehlt als zweiter Faktor), ob die Kontosperre nach Fehlversuchen
    #: gerade haelt, wann eine Sitzung oder ein gekoppeltes Geraet zuletzt da war (``None``: keine laufende, also
    #: unbekannt) und der Stand des Profilbilds (``None``: keins; wie ``Ich.profilbild``).
    kontaktadresse_zaehlt: bool = True
    passkeys: int = 0
    gesperrt: bool = False
    zuletzt_gesehen: datetime | None = None
    profilbild: str | None = None
    #: konten 1.1.0: vom Betreiber gesperrt seit (leer: nicht), geloescht am (leer: nicht) und wann es dann
    #: endgueltig geht (30 Tage danach, ``manage.purge_at``).
    gesperrt_seit: datetime | None = None
    geloescht_am: datetime | None = None
    endgueltig_am: datetime | None = None


class EinladungsZeile(BaseModel):
    id: str
    #: Nur bei Einladungen von vorher; neue tragen keinen Namen (der Eingeladene waehlt ihn).
    benutzername: str
    anzeigename: str
    adresse: str
    angelegt: datetime
    laeuft_ab: datetime
    abgelaufen: bool
    #: Dasselbe unter dem Namen des Kontenmoduls (``ListedInvite.expired``, konten 0.3.10): abgelaufene bleiben in der
    #: Liste, bis der Betreiber sie zuruecknimmt.
    expired: bool = False
    #: Der Link, einmal in der Antwort auf das Einladen (seit der Kontenliste des Moduls auch, wenn er per Mail ging:
    #: „danach immer der Link zum Kopieren“); in der Liste nie.
    link: str = ""
    #: Ob die Einladung per Mail hinausging (nur in der Antwort auf das Einladen).
    gemailt: bool = False


class Bestand(BaseModel):
    benutzer: list[BenutzerZeile]
    einladungen: list[EinladungsZeile]
    #: Ohne Postausgang laesst sich niemand einladen — das sagt die Oberflaeche
    #: **vorher**, statt den Betreiber gegen einen Fehler laufen zu lassen.
    postausgang_da: bool
    #: Ohne oeffentliche Adresse waere der Link in der Mail unbrauchbar.
    adresse_da: bool


class Einladen(BaseModel):
    #: ⚠️ **Wird nicht mehr verwendet** (Entwurf: Der Betreiber gibt keinen Benutzernamen mehr vor). Das Feld bleibt
    #: erlaubt, damit Skripte von vorher nicht mit 422 scheitern.
    benutzername: str = Field(default="", max_length=64)
    #: Freiwillig. Mit Postausgang geht der Link dorthin, sonst kopiert ihn der Betreiber.
    adresse: str = Field(default="", max_length=320)
    anzeigename: str = Field(default="", max_length=200)
    #: Wie lange der Link gilt: 1, 7 oder 30 Tage.
    tage: int = nexkonten.invites.INVITE_DAYS_DEFAULT
    #: „Per Mail senden“ (konten 0.3.9, ``INVITE_DIALOG.sendMail``): ab Werk an wie bisher; aus, nur der Link.
    senden: bool = True


class Umfang(BaseModel):
    postfaecher: int
    nachrichten: int
    kontakte: int
    regeln: int
    signaturen: int


def _zeile(db, person: Benutzer, verknuepft: dict | None = None) -> BenutzerZeile:
    from sqlalchemy import func

    from ..models import Konto, Passkey, Sitzung
    from ..routers.oidc import verknuepfungen_je_konto

    if verknuepft is None:
        verknuepft = verknuepfungen_je_konto(db)

    anzahl = len(db.execute(select(Konto.id).where(Konto.benutzer_id == person.id)).all())
    store = kontenstore.store_fuer(db)
    konto = store.get_account(person.id)
    return BenutzerZeile(
        id=person.id,
        benutzername=person.benutzername,
        anzeigename=person.anzeigename,
        ist_betreiber=person.ist_betreiber,
        zwei_faktor_aktiv=person.totp_bestaetigt,
        angelegt=person.angelegt,
        postfaecher=anzahl,
        ki_erlaubt=person.ki_erlaubt,
        nummer=person.nummer or 0,
        anbieter=verknuepft.get(person.id, []),
        kontaktadresse=person.kontaktadresse or "",
        adresse_doppelt=nexkonten.login.duplicate_email(store, konto) if konto is not None else False,
        hat_kennwort=bool(person.passwort_hash),
        kontaktadresse_zaehlt=bool(person.kontaktadresse_zaehlt) if person.kontaktadresse else True,
        passkeys=int(db.scalar(select(func.count(Passkey.id)).where(Passkey.benutzer_id == person.id)) or 0),
        gesperrt=store.is_locked(person.id),
        zuletzt_gesehen=db.scalar(
            select(func.max(Sitzung.zuletzt_gesehen)).where(
                Sitzung.benutzer_id == person.id, Sitzung.bestaetigt.is_(True)
            )
        ),
        profilbild=person.profilbild_am.isoformat() if person.profilbild_am else None,
        gesperrt_seit=person.gesperrt_seit,
        geloescht_am=person.geloescht_am,
        endgueltig_am=nexkonten.manage.purge_at(person.geloescht_am) if person.geloescht_am else None,
    )


def _einladungszeile(e: Einladung, link: str = "") -> EinladungsZeile:
    abgelaufen = einladungsdienst.abgelaufen(e)
    return EinladungsZeile(
        link=link,
        id=e.id,
        benutzername=e.benutzername,
        anzeigename=e.anzeigename,
        adresse=e.adresse,
        angelegt=e.angelegt,
        laeuft_ab=e.laeuft_ab,
        abgelaufen=abgelaufen,
        expired=abgelaufen,
    )


@router.get("", response_model=Bestand)
def liste(_: Betreiber, db: DbSession) -> Bestand:
    from ..routers.oidc import verknuepfungen_je_konto

    leute = db.execute(select(Benutzer).order_by(Benutzer.angelegt)).scalars().all()
    verknuepft = verknuepfungen_je_konto(db)
    return Bestand(
        benutzer=[_zeile(db, p, verknuepft) for p in leute],
        einladungen=[_einladungszeile(e) for e in einladungsdienst.offene(db)],
        postausgang_da=systempost.lesen(db).eingerichtet,
        adresse_da=bool(kontenpost.oeffentliche_adresse(db)),
    )


@router.post("/einladungen", response_model=EinladungsZeile, status_code=status.HTTP_201_CREATED)
def einladen(eingabe: Einladen, chef: Betreiber, request: Request, db: DbSession) -> EinladungsZeile:
    """Einladen: Adresse und Anzeigename freiwillig, **kein Benutzername** (Kontenmodul), Gueltigkeit 1, 7 oder 30
    Tage.

    ⚠️ **Mit Adresse und Postausgang: anlegen und verschicken sind eins** (``senden``, ab Werk an). Eine Einladung,
    die in der Liste steht, deren Mail aber nie hinausging, ist die schlimmste Sorte. Geht der Versand schief, wird
    die Zeile wieder entfernt und der Grund gemeldet. Die Antwort zeigt den Link einmal (``link``, seit der
    Kontenliste des Moduls immer, ``gemailt`` sagt, ob er auch per Mail ging); der Betreiber kann ihn weitergeben.

    ⚠️ **Ohne oeffentliche Adresse geht es auch** (konten 0.3.5): Der Link nimmt dann die Adresse, unter der der
    Betreiber nexmail gerade geoeffnet hat (``request_base``; hinter einem Proxy mit dessen weitergeleiteten
    Kopfzeilen).
    """
    store = kontenstore.store_fuer(db)
    basis = str(request.base_url)
    try:
        adresse, anzeigename = nexkonten.invites.invite_values(
            store,
            email=eingabe.adresse,
            display_name=eingabe.anzeigename,
            public_url=kontenpost.oeffentliche_adresse(db),
            request_base=basis,
        )
        laeuft_ab = nexkonten.invites.invite_expires_at(eingabe.tage)
    except nexkonten.AccountError as fehler:
        raise kontenstore.http(fehler) from fehler

    einladung, schluessel = einladungsdienst.aussprechen(
        db, adresse=adresse, anzeigename=anzeigename, laeuft_ab=laeuft_ab
    )
    link = nexkonten.invites.invite_link(
        kontenpost.oeffentliche_adresse(db), "/einladung", schluessel, request_base=basis
    )
    einladung.gemailt = False
    db.commit()
    if adresse and eingabe.senden and systempost.lesen(db).eingerichtet:
        try:
            # konten 1.2.0: in der Sprache dessen, der einlaedt (eigene → Seite → Browser → Betreiber).
            kontenpost.einladung_senden(
                db,
                einladung,
                link,
                eingabe.tage,
                einladender=chef,
                seite=request.headers.get("accept-language", ""),
            )
        except systempost.PostFehler as fehler:
            db.delete(einladung)
            db.commit()
            raise MeldungHttp.aus(fehler, status.HTTP_502_BAD_GATEWAY) from fehler
        einladung.gemailt = True
        db.commit()
    zeile = _einladungszeile(einladung, link)
    zeile.gemailt = bool(einladung.gemailt)
    return zeile


@router.delete("/einladungen/{einladung_id}", status_code=status.HTTP_204_NO_CONTENT)
def einladung_zuruecknehmen(einladung_id: str, _: Betreiber, db: DbSession) -> None:
    einladung = db.get(Einladung, einladung_id)
    if einladung is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    db.delete(einladung)
    db.commit()
    logger.info("An invitation was withdrawn.")


@router.get("/{benutzer_id}/umfang", response_model=Umfang)
def umfang(benutzer_id: str, _: Betreiber, db: DbSession) -> Umfang:
    """Was am Benutzer haengt — fuer die Rueckfrage vor dem Entfernen."""
    person = db.get(Benutzer, benutzer_id)
    if person is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return Umfang(**benutzerdienst.umfang(db, person))


class Uebergabe(BaseModel):
    #: ⚠️ Das eigene Passwort. Siehe die Begruendung an der Adresse.
    passwort: str = Field(min_length=1, max_length=200)


@router.post("/{benutzer_id}/betreiber", status_code=status.HTTP_204_NO_CONTENT)
def betreiber_uebergeben(
    benutzer_id: str, eingabe: Uebergabe, ich: Betreiber, sitzung: AktiveSitzung, db: DbSession
) -> None:
    """Den anderen zum Betreiber machen (der alte Weg „Betreiber uebergeben").

    ⚠️ **Seit konten 1.1.0 gibt es mehrere Betreiber**, und „Betreiber uebergeben" faellt weg (Bauplan
    „Einstellungen"). Der Weg bleibt fuer alles, was ihn kennt, und tut jetzt dasselbe wie „Zum Betreiber machen":
    Der andere wird Betreiber, wer ihn ruft, bleibt es (niemand stuft sich selbst zurueck). Mit dem eigenen Passwort,
    gezaehlt an der Bremse des Moduls (``confirm:<Betreiber>``).
    """
    if benutzer_id == ich.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="betreiber_an_sich_selbst")
    try:
        nexkonten.manage.set_role(
            kontenstore.store_fuer(db),
            benutzer_id,
            True,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    logger.warning("Operator role given to another account by=%s", ich.benutzername)


class Rolle(BaseModel):
    betreiber: bool
    passwort: str = Field(default="", max_length=300)


@router.put("/{benutzer_id}/rolle", response_model=BenutzerZeile)
def rolle_setzen(benutzer_id: str, eingabe: Rolle, ich: Betreiber, sitzung: AktiveSitzung, db: DbSession) -> BenutzerZeile:
    """„Zum Betreiber machen" / „Zum Mitglied machen" (konten 1.1.0, ``manage.set_role``): nie am eigenen Konto, nie
    der letzte Betreiber, der sich anmelden kann; mit dem eigenen Passwort."""
    try:
        nexkonten.manage.set_role(
            kontenstore.store_fuer(db),
            benutzer_id,
            eingabe.betreiber,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    return _zeile(db, _person(db, benutzer_id))


class NurPasswort(BaseModel):
    passwort: str = Field(default="", max_length=300)


def _person(db, benutzer_id: str) -> Benutzer:
    db.expire_all()
    person = db.get(Benutzer, benutzer_id)
    if person is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return person


@router.post("/{benutzer_id}/sperren", response_model=BenutzerZeile)
def sperren(benutzer_id: str, eingabe: NurPasswort, ich: Betreiber, sitzung: AktiveSitzung, db: DbSession) -> BenutzerZeile:
    """Sperren (konten 1.1.0, ``manage.block``): kein Weg mehr hinein, alles bleibt. Browser, wartende Anmeldungen und
    gekoppelte iPhones enden; API-Schluessel werden abgewiesen, solange es gesperrt ist."""
    try:
        nexkonten.manage.block(
            kontenstore.store_fuer(db), benutzer_id, actor_id=ich.id, password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    return _zeile(db, _person(db, benutzer_id))


@router.post("/{benutzer_id}/entsperren", response_model=BenutzerZeile)
def entsperren(benutzer_id: str, eingabe: NurPasswort, ich: Betreiber, sitzung: AktiveSitzung, db: DbSession) -> BenutzerZeile:
    """Entsperren: das Konto meldet sich wieder an; Sitzungen von vorher bleiben beendet."""
    try:
        nexkonten.manage.unblock(
            kontenstore.store_fuer(db), benutzer_id, actor_id=ich.id, password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    return _zeile(db, _person(db, benutzer_id))


@router.post("/{benutzer_id}/zurueckholen", response_model=BenutzerZeile)
def zurueckholen(benutzer_id: str, eingabe: NurPasswort, ich: Betreiber, sitzung: AktiveSitzung, db: DbSession) -> BenutzerZeile:
    """Ein geloeschtes Konto zurueckholen, solange seine 30 Tage laufen (``manage.restore``)."""
    try:
        nexkonten.manage.restore(
            kontenstore.store_fuer(db), benutzer_id, actor_id=ich.id, password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    return _zeile(db, _person(db, benutzer_id))


class Entfernen(BaseModel):
    #: ⚠️ Das eigene Passwort des Betreibers (konten 0.3.9: alles, was ein Konto beendet, verlangt es); ein Betreiber
    #: ohne Passwort ist frisch beim Anbieter angemeldet.
    passwort: str = Field(default="", max_length=300)


@router.delete("/{benutzer_id}", status_code=status.HTTP_204_NO_CONTENT)
def entfernen(
    benutzer_id: str,
    ich: Betreiber,
    sitzung: AktiveSitzung,
    db: DbSession,
    eingabe: Entfernen | None = None,
) -> None:
    """Einen Benutzer loeschen: seit konten 1.1.0 30 Tage zurueckholbar, danach mit allem weg, was ihm gehoert. Auf
    dem Mailserver bleibt alles.

    ⚠️ **Mit dem eigenen Passwort des Betreibers** (seit der Kontenliste des Moduls, konten 0.3.9), im Rumpf
    ``{"passwort": …}``; falsch oder fehlend: 401 ``kennwort_falsch``, gezaehlt an der Bremse des Moduls
    (``confirm:<Betreiber>``). Eine geklaute Sitzung soll fuer das Teuerste der Verwaltung nicht reichen.

    ⚠️ **Das eigene Konto geht nicht, und der letzte Betreiber nicht** (``last_operator``): Danach haette nexmail
    niemanden, der die Verwaltung oeffnen kann.
    """
    person = db.get(Benutzer, benutzer_id)
    if person is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    if person.id == ich.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="sich_selbst_entfernen",
        )
    # konten 1.1.0: geloescht heisst 30 Tage zurueckholbar (``manage.remove``), danach geht es endgueltig
    # (``manage.purge_due`` im Aufraeumplan). Ein Betreiber geht, solange ein anderer bleibt, der sich anmelden kann.
    try:
        nexkonten.manage.remove(
            kontenstore.store_fuer(db),
            person.id,
            actor_id=ich.id,
            password=eingabe.passwort if eingabe is not None else "",
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler


class KiErlaubnis(BaseModel):
    erlaubt: bool


@router.put("/{benutzer_id}/ki", response_model=BenutzerZeile)
def ki_erlaubnis(
    benutzer_id: str, eingabe: KiErlaubnis, ich: Betreiber, db: DbSession
) -> BenutzerZeile:
    """Einem einzelnen Konto KI-Dienste erlauben oder verbieten.

    ⚠️ **Kein Passwort davor, anders als beim Uebergeben des Betreibers.** Das
    hier ist umkehrbar mit demselben Klick und kostet niemandem seinen Zugang —
    die Schluessel bleiben stehen. Eine Bremse fuer jede Verwaltungsaenderung
    macht die Verwaltung unbenutzbar, und dann wird sie umgangen.
    """
    person = db.get(Benutzer, benutzer_id)
    if person is None:
        raise MeldungHttp.aus(Meldung("benutzer_nicht_gefunden"), status.HTTP_404_NOT_FOUND)
    # konten 1.1.0: „KI erlaubt" ist ein Recht des Moduls (``manage.set_right``), in nexmails Spalte ``ki_erlaubt``.
    try:
        nexkonten.manage.set_right(kontenstore.store_fuer(db), person.id, "ai", eingabe.erlaubt, actor_id=ich.id)
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    return _zeile(db, _person(db, benutzer_id))


# --- Kontenmodul: was der Betreiber an fremden Konten aendert ------------------------------------------------------- #
#
# ⚠️ **Immer mit dem eigenen Passwort** (ein Betreiber ohne Passwort: frisch beim Anbieter angemeldet). Der Betreiber
# setzt nie ein Passwort und nie eine Adresse, er nimmt eine nur weg: Sonst ginge ein Passwort-Link an eine Adresse
# seiner Wahl.


class MitPasswort(BaseModel):
    passwort: str = Field(default="", max_length=300)


class NeuerBenutzername(MitPasswort):
    benutzername: str = Field(min_length=1, max_length=200)


class NeuerAnzeigename(MitPasswort):
    anzeigename: str = Field(default="", max_length=200)


class LinkWunsch(MitPasswort):
    #: 1, 7 oder 30 Tage; ab Werk einer.
    tage: int = nexkonten.resets.OPERATOR_DAYS_DEFAULT


class Passwortlink(BaseModel):
    #: Der Link zum Weitergeben, einmal; leer, wenn er per Mail ging.
    link: str = ""
    #: Wohin die Mail ging; leer, wenn der Link hier steht.
    an: str = ""
    laeuft_ab: datetime


def _bestaetigt(ich: Benutzer, sitzung) -> bool:
    from .auth import _bestaetigt as bestaetigt

    return bestaetigt(ich, sitzung)


def _abgelehnt(fehler: nexkonten.AccountError) -> MeldungHttp:
    """Seit konten 0.3.4 zaehlt das Modul das Passwort des Betreibers selbst (``confirm:<Betreiber>``)."""
    return kontenstore.http(fehler)


@router.put("/{benutzer_id}/benutzername", response_model=BenutzerZeile)
def benutzername_aendern(
    benutzer_id: str,
    eingabe: NeuerBenutzername,
    ich: Betreiber,
    sitzung: AktiveSitzung,
    request: Request,
    db: DbSession,
) -> BenutzerZeile:
    """Den Benutzernamen eines Kontos aendern. Gilt sofort; Sitzungen und Geraete bleiben."""
    try:
        mail = nexkonten.profiles.change_username(
            kontenstore.store_fuer(db),
            benutzer_id,
            eingabe.benutzername,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    if mail is not None and kontenpost.mail_moeglich(db):
        try:
            kontenpost.senden(db, mail)
        except systempost.PostFehler:
            logger.warning("The mail about a new username could not be sent.")
    person = db.get(Benutzer, benutzer_id)
    db.refresh(person)
    return _zeile(db, person)


@router.put("/{benutzer_id}/anzeigename", response_model=BenutzerZeile)
def anzeigename_aendern(
    benutzer_id: str,
    eingabe: NeuerAnzeigename,
    ich: Betreiber,
    sitzung: AktiveSitzung,
    request: Request,
    db: DbSession,
) -> BenutzerZeile:
    """Den Anzeigenamen eines Kontos aendern (leer: der Benutzername wird gezeigt)."""
    try:
        nexkonten.profiles.change_display_name(
            kontenstore.store_fuer(db),
            benutzer_id,
            eingabe.anzeigename,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    person = db.get(Benutzer, benutzer_id)
    db.refresh(person)
    return _zeile(db, person)


@router.post("/{benutzer_id}/kontaktadresse-entfernen", response_model=BenutzerZeile)
def adresse_entfernen(
    benutzer_id: str,
    eingabe: MitPasswort,
    ich: Betreiber,
    sitzung: AktiveSitzung,
    request: Request,
    db: DbSession,
) -> BenutzerZeile:
    """Die Adresse eines Kontos wegnehmen (nie setzen). Die alte Adresse hoert davon, wenn Post hinaus kann."""
    try:
        ergebnis = nexkonten.profiles.remove_email(
            kontenstore.store_fuer(db),
            benutzer_id,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
            mail=kontenpost.mail_moeglich(db),
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    if ergebnis.notice is not None:
        try:
            kontenpost.senden(db, ergebnis.notice)
        except systempost.PostFehler:
            logger.warning("The notice about a removed address could not be sent.")
    person = db.get(Benutzer, benutzer_id)
    db.refresh(person)
    return _zeile(db, person)


@router.post("/{benutzer_id}/passwort-link", response_model=Passwortlink)
def passwort_link(
    benutzer_id: str,
    eingabe: LinkWunsch,
    ich: Betreiber,
    sitzung: AktiveSitzung,
    request: Request,
    db: DbSession,
) -> Passwortlink:
    """Ein Link fuer ein neues Passwort, vom Betreiber erstellt (Kontenmodul).

    Mit Postausgang und einer Adresse, die zaehlt, geht er per Mail hin (auch an eine, die ein anderes Konto
    ebenfalls hat: die Adresse ist die eigene); sonst steht er einmal in der Antwort. Fuer sich selbst erstellt der
    Betreiber keinen (``use_account_page``). Ein Konto nur ueber Anbieter bekommt so ein erstes Passwort, solange die
    Anmeldung mit Passwort an ist.
    """
    from .oidc import passwort_anmeldung_an

    store = kontenstore.store_fuer(db)
    try:
        ergebnis = nexkonten.resets.reset_link(
            store,
            benutzer_id,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
            mail=kontenpost.mail_moeglich(db),
            password_login=passwort_anmeldung_an(db),
            days=eingabe.tage,
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    if ergebnis.mail is not None:
        try:
            kontenpost.senden(db, ergebnis.mail)
        except systempost.PostFehler as fehler:
            nexkonten.resets.reset_mail_failed(store, benutzer_id)
            raise MeldungHttp.aus(fehler, status.HTTP_502_BAD_GATEWAY) from fehler
        return Passwortlink(an=ergebnis.mail.to, laeuft_ab=ergebnis.expires_at)
    return Passwortlink(link=kontenpost.link(db, f"/kennwort/{ergebnis.token}"), laeuft_ab=ergebnis.expires_at)


class FaktorZuruecksetzen(MitPasswort):
    #: „Gekoppelte Geraete auch trennen“ (konten 0.3.1), ab Werk an: Ein verlorenes Handy ist sonst noch angemeldet.
    geraete_trennen: bool = True
    #: „Passkeys auch entfernen“ (konten 0.3.3), ab Werk an: Ein verlorenes Handy traegt vielleicht einen.
    passkeys_entfernen: bool = True


class FaktorUeberblick(BaseModel):
    """Was ein Zuruecksetzen wegnaehme (``factor.reset_overview``), fuer den Dialog davor."""

    authenticator: bool
    codes: int
    passkeys: list[str]
    geraete: list[str]


@router.get("/{benutzer_id}/zweiter-faktor-ueberblick", response_model=FaktorUeberblick)
def zweiter_faktor_ueberblick(benutzer_id: str, ich: Betreiber, db: DbSession) -> FaktorUeberblick:
    """konten 0.3.3: Authenticator, Codes, Passkeys (mit Namen) und gekoppelte Geraete des Kontos."""
    from ..vendor.nexkonten import factor

    try:
        stand = factor.reset_overview(kontenstore.store_fuer(db), benutzer_id, actor_id=ich.id)
    except nexkonten.AccountError as fehler:
        raise kontenstore.http(fehler) from fehler
    return FaktorUeberblick(
        authenticator=stand.authenticator,
        codes=stand.recovery_codes,
        passkeys=[p.name for p in stand.passkeys],
        geraete=[g.label for g in stand.devices],
    )


@router.post("/{benutzer_id}/zweiter-faktor-zuruecksetzen", response_model=BenutzerZeile)
def zweiten_faktor_zuruecksetzen(
    benutzer_id: str,
    eingabe: FaktorZuruecksetzen,
    ich: Betreiber,
    sitzung: AktiveSitzung,
    request: Request,
    db: DbSession,
) -> BenutzerZeile:
    """„Zweiten Faktor zuruecksetzen“ (Kontenmodul Teil 2): Authenticator-App, Wiederherstellungscodes und (mit
    ``passkeys_entfernen``, ab Werk an) Passkeys des Kontos fallen weg, seine Browser-Anmeldungen enden; mit Adresse
    hoert es davon. Fuer jemanden, dessen Telefon
    weg ist. Mit dem eigenen Passwort des Betreibers; fuer sich selbst nicht (``use_account_page``)."""
    from ..vendor.nexkonten import factor

    try:
        mail = factor.operator_reset(
            kontenstore.store_fuer(db),
            benutzer_id,
            actor_id=ich.id,
            password=eingabe.passwort,
            actor_confirmed=_bestaetigt(ich, sitzung),
            disconnect_devices=eingabe.geraete_trennen,
            remove_passkeys=eingabe.passkeys_entfernen,
        )
    except nexkonten.AccountError as fehler:
        raise _abgelehnt(fehler) from fehler
    if mail is not None and kontenpost.mail_moeglich(db):
        kontenpost.senden(db, mail)
    person = db.get(Benutzer, benutzer_id)
    db.refresh(person)
    return _zeile(db, person)
