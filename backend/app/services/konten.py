"""Postfächer anlegen, prüfen, pflegen.

⚠️ **Die Passwörter gehen durch ``crypto`` und nirgendwo sonst.** Sie werden
in nexmails eigener Oberfläche eingetippt, landen verschlüsselt in der
Datenbank und verlassen den Server nie. Keine Konfigurationsdatei, keine
Umgebungsvariable — so am 31.08.2026 ausdrücklich festgelegt, und der Grund
ist gut: Ein Zugang in einer compose-Datei steht im Klartext in
``docker inspect`` und irgendwann in einem Repo.
"""

from __future__ import annotations

import contextvars
import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import crypto
from ..models import Benutzer, Konto, Ordner, neue_id, utcnow
from . import aliase as aliasdienst
from .aliase import Alias
from . import anbieter as anbieterdienst
from . import imap as imapdienst
from ..meldung import Meldung

logger = logging.getLogger("nexmail.konten")

#: Sechs geprüfte Töne aus dem Design-System, in Vergabereihenfolge. Sie
#: werden **zugeteilt, nicht gewählt**: Zwei selbstgewählte, kaum
#: unterscheidbare Farben fallen erst auf, wenn man aus dem falschen Postfach
#: geantwortet hat.
FARBEN = (1, 2, 3, 4, 5, 6)


class KontoFehler(Meldung, ValueError):
    pass


def _kontext(konto_id: str, feld: str) -> str:
    return f"konto:{konto_id}:{feld}"


def naechste_farbe(db: Session, benutzer: Benutzer) -> int:
    vergeben = set(
        db.execute(select(Konto.farbe).where(Konto.benutzer_id == benutzer.id)).scalars().all()
    )
    for farbe in FARBEN:
        if farbe not in vergeben:
            return farbe
    # Ab dem siebten faengt die Reihe wieder von vorn an - ehrlicher als ein
    # siebter, ungeprüfter Ton.
    return FARBEN[len(vergeben) % len(FARBEN)]


def meine(db: Session, benutzer: Benutzer) -> list[Konto]:
    """⚠️ Der eine Einschränker. Jede Abfrage auf Postfächer geht hier durch."""
    return list(
        db.execute(
            select(Konto)
            .where(Konto.benutzer_id == benutzer.id)
            .order_by(Konto.reihenfolge, Konto.angelegt)
        )
        .scalars()
        .all()
    )


def eines(db: Session, benutzer: Benutzer, konto_id: str) -> Konto:
    konto = db.get(Konto, konto_id)
    # ⚠️ Erst holen, dann den Besitzer prüfen - und bei fremdem Besitz
    # dasselbe melden wie bei „gibt es nicht". Sonst verrät die Antwort,
    # welche Kennungen existieren.
    if konto is None or konto.benutzer_id != benutzer.id:
        raise KontoFehler("postfach_unbekannt")
    return konto


# --- Anlegen und Ändern -------------------------------------------------- #


@dataclass
class Zugangsdaten:
    anzeigename: str
    adresse: str
    imap_server: str
    imap_port: int
    imap_sicherheit: str
    imap_benutzer: str
    imap_passwort: str
    smtp_server: str
    smtp_port: int
    smtp_sicherheit: str
    smtp_benutzer: str
    smtp_passwort: str
    #: ⚠️ Ans Ende, weil ein Feld mit Vorgabe keinem ohne vorausgehen darf.
    #: Leer heißt: ``anzeigename`` nehmen.
    absendername: str = ""
    #: Freie Schlagworte. ``None`` heißt beim Ändern „unverändert lassen".
    tags: list[str] | None = None
    #: Statt der beiden Passwoerter: eine erteilte Zustimmung.
    #: ⚠️ **Google und Microsoft lassen nichts anderes mehr zu** — Basic Auth
    #: ueber IMAP und SMTP wird dort abgewiesen.
    #: ⚠️ Beim Ändern heißt ``None`` „unverändert", leer „zurück aufs Passwort".
    oauth_zugang_id: str | None = ""
    #: Zusätzliche Absenderadressen. ⚠️ ``None`` heißt „nicht mitgeschickt",
    #: also unverändert — dieselbe Regel wie beim Passwort und bei ``tags``.
    #: Eine leere Liste heißt dagegen ausdrücklich „alle weg".
    aliase: list[Alias] | None = None
    #: Neue Post sofort sehen (``services/postfachwache.py``). ``None`` heißt
    #: beim Ändern „unverändert".
    idle_aktiv: bool | None = None
    #: Farbe und Symbol wie in nextasks. ``None`` heißt beim Ändern
    #: „unverändert“, leer „automatische Farbe“ bzw. „kein Symbol“.
    farbton: str | None = None
    symbol: str | None = None


#: Mehr als das braucht niemand, und es hält die Pillenreihe lesbar.
TAGS_HOECHSTENS = 8
TAG_LAENGE = 24


def tags_normieren(roh: list[str] | None) -> str:
    """Aus einer Liste die gespeicherte Form machen.

    ⚠️ **Groß/klein trennt keine Gruppen.** Wer einmal „Privat" und einmal
    „privat" tippt, meint dasselbe und bekäme sonst zwei Pillen nebeneinander,
    die gleich aussehen. Verglichen wird deshalb klein geschrieben; behalten
    wird die **erste** Schreibweise, denn die hat er sich ausgesucht.
    """
    if roh is None:
        return ""
    gesehen: set[str] = set()
    heraus: list[str] = []
    for eintrag in roh:
        # Ein Komma im Schlagwort würde die Spalte zerreißen.
        wort = eintrag.replace(",", " ").strip()[:TAG_LAENGE].strip()
        if not wort or wort.lower() in gesehen:
            continue
        gesehen.add(wort.lower())
        heraus.append(wort)
        if len(heraus) >= TAGS_HOECHSTENS:
            break
    return ",".join(heraus)


def tags_lesen(konto: Konto) -> list[str]:
    """Die gespeicherte Form zurück in eine Liste."""
    return [t for t in (konto.tags or "").split(",") if t]


def _pruefen_regeln(daten: Zugangsdaten, passwort_noetig: bool = True) -> None:
    # ⚠️ Mit Zustimmung gibt es kein Passwort — und es darf auch keines geben.
    if daten.oauth_zugang_id:
        passwort_noetig = False
    if passwort_noetig and not (daten.imap_passwort and daten.smtp_passwort):
        # ⚠️ Beim Ändern ist ein leeres Feld erlaubt und heißt „unverändert" —
        # beim Anlegen wäre es ein Postfach ohne Zugang.
        raise KontoFehler("passwort_fehlt")
    if "@" not in daten.adresse:
        raise KontoFehler("adresse_ungueltig")
    if not daten.imap_server or not daten.smtp_server:
        raise KontoFehler("server_fehlt")
    for sicherheit in (daten.imap_sicherheit, daten.smtp_sicherheit):
        if sicherheit not in ("ssl", "starttls"):
            raise KontoFehler("sicherheit_ungueltig")
    for port in (daten.imap_port, daten.smtp_port):
        if not 1 <= port <= 65535:
            raise KontoFehler("port_ungueltig")


def anlegen(db: Session, benutzer: Benutzer, daten: Zugangsdaten) -> Konto:
    _pruefen_regeln(daten)

    if db.execute(
        select(Konto).where(
            Konto.benutzer_id == benutzer.id,
            func.lower(Konto.adresse) == daten.adresse.strip().lower(),
        )
    ).scalar_one_or_none():
        raise KontoFehler("postfach_schon_da")

    hoechste = db.execute(
        select(func.max(Konto.reihenfolge)).where(Konto.benutzer_id == benutzer.id)
    ).scalar()

    konto = Konto(
        # ⚠️ **Die Kennung wird hier gesetzt, nicht dem Vorgabewert überlassen.**
        # SQLAlchemy vergibt ``default=neue_id`` erst beim Einfügen - bis
        # dahin ist ``konto.id`` schlicht ``None``. Verschlüsselt man vorher,
        # lautet der Kontext ``konto:None:imap_passwort``, nach dem Einfügen
        # aber ``konto:<uuid>:…``, und das Passwort ist nicht mehr lesbar.
        # Genau so ist es beim ersten Lauf passiert.
        id=neue_id(),
        benutzer_id=benutzer.id,
        anzeigename=daten.anzeigename.strip() or daten.adresse.split("@")[0],
        absendername=daten.absendername.strip(),
        adresse=daten.adresse.strip(),
        imap_server=daten.imap_server.strip(),
        imap_port=daten.imap_port,
        imap_sicherheit=daten.imap_sicherheit,
        imap_benutzer=daten.imap_benutzer.strip(),
        oauth_zugang_id=daten.oauth_zugang_id or None,
        smtp_server=daten.smtp_server.strip(),
        smtp_port=daten.smtp_port,
        smtp_sicherheit=daten.smtp_sicherheit,
        smtp_benutzer=daten.smtp_benutzer.strip(),
        tags=tags_normieren(daten.tags),
        idle_aktiv=bool(daten.idle_aktiv),
        farbton=daten.farbton or "",
        symbol=daten.symbol or "",
        farbe=naechste_farbe(db, benutzer),
        reihenfolge=(hoechste or 0) + 1,
    )
    # ⚠️ Erst die Kennung, dann verschlüsseln: Sie fährt als Zusatzdaten mit,
    # und ohne sie ließe sich der Wert an eine andere Stelle kopieren.
    konto.imap_passwort = crypto.verschluesseln(
        daten.imap_passwort, _kontext(konto.id, "imap_passwort")
    )
    konto.smtp_passwort = crypto.verschluesseln(
        daten.smtp_passwort, _kontext(konto.id, "smtp_passwort")
    )
    if daten.aliase:
        aliasdienst.schreiben(konto, daten.aliase)

    db.add(konto)
    db.commit()
    logger.info("A mailbox was added.")
    return konto


def aendern(db: Session, benutzer: Benutzer, konto_id: str, daten: Zugangsdaten) -> Konto:
    """Ein bestehendes Postfach ändern.

    ⚠️ **Ein leeres Passwortfeld heißt „unverändert", nicht „leer".** Die
    Oberfläche zeigt ein gespeichertes Passwort nie an — sie kann es gar
    nicht. Würde ein leeres Feld übernommen, verlöre jeder, der nur den
    Anzeigenamen ändert, seinen Zugang. Genau daran scheitern reihenweise
    Anwendungen mit Zugangsdaten-Formularen.

    ⚠️ **Die Adresse darf nicht mit einem anderen Postfach kollidieren** —
    sonst stünde dasselbe Konto zweimal da, und der Abgleich liefe zweimal.
    """
    konto = eines(db, benutzer, konto_id)
    _pruefen_regeln(daten, passwort_noetig=False)

    neue_adresse = daten.adresse.strip()
    doppelt = db.execute(
        select(Konto).where(
            Konto.benutzer_id == benutzer.id,
            func.lower(Konto.adresse) == neue_adresse.lower(),
            Konto.id != konto.id,
        )
    ).scalar_one_or_none()
    if doppelt is not None:
        raise KontoFehler("adresse_schon_vergeben")

    konto.anzeigename = daten.anzeigename.strip() or neue_adresse.split("@")[0]
    konto.absendername = daten.absendername.strip()
    konto.adresse = neue_adresse
    konto.imap_server = daten.imap_server.strip()
    konto.imap_port = daten.imap_port
    konto.imap_sicherheit = daten.imap_sicherheit
    konto.imap_benutzer = daten.imap_benutzer.strip()
    konto.smtp_server = daten.smtp_server.strip()
    konto.smtp_port = daten.smtp_port
    konto.smtp_sicherheit = daten.smtp_sicherheit
    konto.smtp_benutzer = daten.smtp_benutzer.strip()
    # ⚠️ ``None`` heißt „nicht mitgeschickt" — wie beim Passwort. Eine leere
    # Liste heißt dagegen ausdrücklich „alle Schlagworte weg".
    if daten.tags is not None:
        konto.tags = tags_normieren(daten.tags)
    if daten.aliase is not None:
        aliasdienst.schreiben(konto, daten.aliase)
    if daten.idle_aktiv is not None:
        konto.idle_aktiv = daten.idle_aktiv
    if daten.farbton is not None:
        konto.farbton = daten.farbton
    if daten.symbol is not None:
        konto.symbol = daten.symbol

    _anmeldeweg_wechseln(db, benutzer, konto, daten)

    if daten.imap_passwort:
        konto.imap_passwort = crypto.verschluesseln(
            daten.imap_passwort, _kontext(konto.id, "imap_passwort")
        )
    if daten.smtp_passwort:
        konto.smtp_passwort = crypto.verschluesseln(
            daten.smtp_passwort, _kontext(konto.id, "smtp_passwort")
        )

    db.commit()
    # ⚠️ **Eine warme Verbindung mit den alten Zugangsdaten fliegt sofort hinaus**
    # (20.12.2026); ``imap.zugangsmerkmal`` fängt es zusätzlich beim nächsten Leihen.
    from .abgleich import HALTER

    HALTER.verwerfen(konto.id)
    logger.info("A mailbox was changed.")
    return konto


def _anmeldeweg_wechseln(db: Session, benutzer: Benutzer, konto: Konto, daten: Zugangsdaten) -> None:
    """Zwischen Passwort und Zustimmung umstellen, wie in Outlook oder Thunderbird.

    ⚠️ **Bis 0.23.2 übernahm das Ändern die Auswahl gar nicht** (Issue #8):
    Das Formular bot die Umstellung an, der Server ließ ``oauth_zugang_id``
    liegen, und nach dem Neuladen stand wieder „Mit Passwort" da.

    ``None`` heißt nicht mitgeschickt, also unverändert.
    """
    gewuenscht = daten.oauth_zugang_id
    if gewuenscht is None or gewuenscht == (konto.oauth_zugang_id or ""):
        return
    if gewuenscht:
        from ..models import OauthZugang

        # ⚠️ Die Kennung kommt aus dem Browser: nur eine eigene Zustimmung.
        zugang = db.get(OauthZugang, gewuenscht)
        if zugang is None or zugang.benutzer_id != benutzer.id:
            raise KontoFehler("oauth_zugang_unbekannt")
        konto.oauth_zugang_id = zugang.id
        # ⚠️ **Die alten Passwörter gehen weg.** Mit Zustimmung braucht sie
        # niemand mehr, und ein Geheimnis, das keiner benutzt, liegt nur noch
        # in jeder Sicherung herum.
        konto.imap_passwort = crypto.verschluesseln("", _kontext(konto.id, "imap_passwort"))
        konto.smtp_passwort = crypto.verschluesseln("", _kontext(konto.id, "smtp_passwort"))
        return
    # ⚠️ **Zurück aufs Passwort nur mit einem neuen.** Die alten sind beim
    # Wechsel zur Zustimmung gelöscht worden; ohne neues hätte das Postfach
    # gar keinen Zugang mehr.
    if not (daten.imap_passwort and daten.smtp_passwort):
        raise KontoFehler("passwort_fehlt")
    konto.oauth_zugang_id = None


def absendername(konto: Konto) -> str:
    """Was im ``From`` einer ausgehenden Mail steht.

    ⚠️ **Nicht der Name aus der Ordnerspalte.** Wer sein Postfach dort
    „Arbeit" nennt, verschickte sonst Post von einem Absender namens
    „Arbeit". Leer heißt: den Anzeigenamen nehmen — so bleibt es für alle,
    die vor dieser Trennung eingerichtet haben, wie es war.
    """
    return (konto.absendername or "").strip() or konto.anzeigename


def passwoerter_lesen(konto: Konto) -> tuple[str, str]:
    return (
        crypto.entschluesseln(konto.imap_passwort, _kontext(konto.id, "imap_passwort")),
        crypto.entschluesseln(konto.smtp_passwort, _kontext(konto.id, "smtp_passwort")),
    )


def umfang(db: Session, benutzer: Benutzer, konto_id: str) -> dict[str, int]:
    """Was beim Entfernen eines Postfachs aus nexmail verschwindet oder ins Leere zeigt.

    ⚠️ **Die Zahlen stehen vor der Rückfrage** (20.12.2026): Bis dahin fragte
    „Postfach entfernen“ ohne eine einzige. ``nachrichten``, ``ordner`` und
    ``entwuerfe`` sind nexmails Kopien (beim Mailserver bleibt alles);
    ``ausgang`` geht mit und wird nicht mehr gesendet; ``regeln`` und
    ``signaturen`` bleiben stehen, wirken aber nicht mehr.
    """
    from ..models import Ausgang, Nachricht, Regel, Signatur

    konto = eines(db, benutzer, konto_id)

    def zahl(abfrage) -> int:
        return int(db.scalar(abfrage) or 0)

    entwuerfe = select(Ordner.id).where(Ordner.konto_id == konto.id, Ordner.rolle == "entwuerfe")
    return {
        "nachrichten": zahl(select(func.count(Nachricht.id)).where(Nachricht.konto_id == konto.id)),
        "ordner": zahl(select(func.count(Ordner.id)).where(Ordner.konto_id == konto.id)),
        "entwuerfe": zahl(select(func.count(Nachricht.id)).where(Nachricht.ordner_id.in_(entwuerfe))),
        "ausgang": zahl(
            select(func.count(Ausgang.id)).where(Ausgang.konto_id == konto.id, Ausgang.stand != "gesendet")
        ),
        "regeln": zahl(
            select(func.count(Regel.id)).where(Regel.benutzer_id == benutzer.id, Regel.konto_id == konto.id)
        ),
        "signaturen": zahl(
            select(func.count(Signatur.id)).where(Signatur.benutzer_id == benutzer.id, Signatur.konto_id == konto.id)
        ),
    }


def entfernen(
    db: Session, benutzer: Benutzer, konto_id: str, *, kalender_mit: bool = False
) -> None:
    """⚠️ **Die Kalender haengen an der Zustimmung, nicht am Postfach.**

    Sie hier immer mitzunehmen waere falsch — dieselbe Zustimmung kann ein
    zweites Postfach tragen, und ein Kalender mit eigenen Terminen ist nichts,
    was nebenbei verschwindet. Sie immer stehen zu lassen ist aber auch falsch:
    Wer beides in einem Zug angelegt hat, haelt den Kalender danach fuer ein
    Waisenkind — genau so am 03.09.2026 gemeldet. Also entscheidet es der
    Mensch beim Entfernen, und die Vorgabe ist **stehen lassen**.
    """
    konto = eines(db, benutzer, konto_id)
    wie_viele = 0
    if kalender_mit and konto.oauth_zugang_id:
        from ..models import Kalender

        for kalender in db.scalars(
            select(Kalender).where(Kalender.oauth_zugang_id == konto.oauth_zugang_id)
        ):
            db.delete(kalender)
            wie_viele += 1
    kennung = konto.id
    db.delete(konto)
    db.commit()
    from .abgleich import HALTER

    HALTER.verwerfen(kennung)
    logger.info("A mailbox was removed, along with %d calendar(s).", wie_viele)


# --- Verbindung prüfen --------------------------------------------------- #


@dataclass
class Teilbefund:
    ok: bool
    art: str = ""
    text: str = ""


@dataclass
class Befund:
    imap: Teilbefund
    smtp: Teilbefund
    ordner: list[imapdienst.Ordnerangabe]
    faehigkeiten: list[str]

    @property
    def ok(self) -> bool:
        return self.imap.ok and self.smtp.ok


#: So lange darf ein Teil des Verbindungstests höchstens dauern, alles
#: zusammen (Verbinden, Anmelden, Ordner lesen). Die Zeitgrenze des Sockets
#: (``imap.ZEITGRENZE``) gilt je Schritt; bei einem Server, der Pakete
#: verschluckt, und mehreren Adressen hintereinander summierte sich das auf
#: über eine Minute, und so lange wartet kein Browser und kein Proxy.
PRUEF_ZEITGRENZE = 15.0


def _imap_teil(daten: Zugangsdaten, app_passwort_wo: str, token: str):
    ordner: list[imapdienst.Ordnerangabe] = []
    koennen: list[str] = []
    try:
        # ⚠️ Hier gibt es noch kein Postfach — der Verbindungstest laeuft
        # vor dem Anlegen, mit den Daten aus dem Formular.
        klient = imapdienst.verbinden(
            daten.imap_server, daten.imap_port, daten.imap_sicherheit,
            daten.imap_benutzer, daten.imap_passwort, app_passwort_wo, token=token,
        )
        try:
            koennen = imapdienst.faehigkeiten(klient)
            ordner = imapdienst.ordner_lesen(klient)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass
    except imapdienst.Verbindungsfehler as fehler:
        return Teilbefund(ok=False, art=fehler.art, text=fehler.text), [], []
    except Exception as fehler:  # noqa: BLE001 - nach der Anmeldung: Leitung weg, Antwort kaputt
        f = imapdienst._deuten(fehler, daten.imap_server, daten.imap_port)  # noqa: SLF001
        return Teilbefund(ok=False, art=f.art, text=f.text), [], []
    return Teilbefund(ok=True), ordner, koennen


def _smtp_teil(daten: Zugangsdaten, app_passwort_wo: str, token: str) -> Teilbefund:
    try:
        imapdienst.smtp_pruefen(
            daten.smtp_server,
            daten.smtp_port,
            daten.smtp_sicherheit,
            daten.smtp_benutzer,
            daten.smtp_passwort,
            app_passwort_wo,
            token=token,
        )
    except imapdienst.Verbindungsfehler as fehler:
        return Teilbefund(ok=False, art=fehler.art, text=fehler.text)
    except Exception as fehler:  # noqa: BLE001
        f = imapdienst._deuten(fehler, daten.smtp_server, daten.smtp_port)  # noqa: SLF001
        return Teilbefund(ok=False, art=f.art, text=f.text)
    return Teilbefund(ok=True)


def _zu_langsam(server: str, port: int) -> Teilbefund:
    return Teilbefund(
        ok=False,
        art=imapdienst.Fehlerart.KEINE_ANTWORT,
        # Der Satz aus ``imap.SAETZE`` in der Sprache der Anfrage; bis zum
        # 20.12.2026 stand er hier fest auf Deutsch (wie Issue #27).
        text=imapdienst.satz("keine_antwort", server=server, port=port),
    )


def pruefen(daten: Zugangsdaten, app_passwort_wo: str = "", token: str = "") -> Befund:
    """Beide Wege prüfen — **und beide melden**, nicht nur den ersten Fehler.

    ⚠️ Wer beim ersten Fehler abbricht, schickt den Betreiber durch zwei
    Runden: erst IMAP reparieren, dann erfahren, dass SMTP auch nicht ging.
    Bei iCloud ist genau das der Normalfall, weil dort die Benutzernamen
    verschieden sind.

    ⚠️ **Beide Teile laufen nebeneinander, jeder mit ``PRUEF_ZEITGRENZE``,
    und jeder endet in einem Satz.** Am 01.12.2026, während der Störung bei
    All-Inkl, drehte der Test lange und endete in „Das hat nicht geklappt.":
    Ein ``OSError`` aus ``shutdown`` oder ``capabilities`` flog ungedeutet
    hinaus und wurde ein 500. Ein Teil, der die Frist reißt, heißt „antwortet
    nicht“; sein Faden läuft im Hintergrund bis zur Zeitgrenze des Sockets aus.
    """
    import concurrent.futures as cf
    import time

    pool = cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="nexmail-pruefen")
    ende = time.monotonic() + PRUEF_ZEITGRENZE
    try:
        # ⚠️ **Je Teil eine Kopie des Kontexts:** Ein Faden des Pools erbt ihn
        # nicht, und ohne ihn sprächen die Sätze Englisch statt der Sprache der
        # Oberfläche (``anfragesprache``, Issue #27).
        imap_zukunft = pool.submit(contextvars.copy_context().run, _imap_teil, daten, app_passwort_wo, token)
        smtp_zukunft = pool.submit(contextvars.copy_context().run, _smtp_teil, daten, app_passwort_wo, token)
        try:
            imap_befund, ordner, koennen = imap_zukunft.result(timeout=max(0.0, ende - time.monotonic()))
        except cf.TimeoutError:
            imap_befund, ordner, koennen = _zu_langsam(daten.imap_server, daten.imap_port), [], []
        try:
            # Die Frist läuft für beide ab demselben Anfang; was der Posteingang
            # schon verbraucht hat, braucht der Postausgang nicht noch einmal.
            smtp_befund = smtp_zukunft.result(timeout=max(0.0, ende - time.monotonic()))
        except cf.TimeoutError:
            smtp_befund = _zu_langsam(daten.smtp_server, daten.smtp_port)
    finally:
        pool.shutdown(wait=False)

    return Befund(imap=imap_befund, smtp=smtp_befund, ordner=ordner, faehigkeiten=koennen)


#: Was sich einem Ordner von Hand zuweisen laesst. ⚠️ **Der Posteingang
#: nicht:** ``INBOX`` legt das Protokoll fest, nicht der Anbieter und nicht der
#: Mensch davor.
ZUWEISBARE_ROLLEN = ("gesendet", "entwuerfe", "archiv", "junk", "papierkorb", "eigen")


def rollen_setzen(ordner: list[Ordner]) -> None:
    """Aus Erkennung und Zuweisung von Hand die geltende Rolle machen.

    Die Erkennung kennt SPECIAL-USE und eine kurze Namensliste. Ein Server
    ohne das eine, mit Ordnern ausserhalb des anderen („Deleted", „Gelöschte
    Elemente"), hatte bis zum 18.09.2026 weder Papierkorb noch Archiv, und
    „Löschen" wie „Archivieren" endeten in einer Absage.

    ⚠️ **Von Hand schlaegt erkannt, und zwar fuer das ganze Postfach.** Wer
    „Ablage" zum Archiv macht, waehrend der Server daneben ein ``\\Archive``
    fuehrt, haette sonst zwei Ordner mit derselben Rolle, und welcher gilt,
    entschiede die Reihenfolge in der Datenbank. Der erkannte tritt deshalb
    zurueck, solange die Zuweisung steht, und kommt von selbst wieder, wenn
    sie faellt. Das zaehlt doppelt bei Papierkorb und Junk: Das Aufraeumen
    leert **alle** Ordner der Rolle endgueltig.
    """
    for o in ordner:
        if not o.rolle_erkannt:
            # Eine Zeile von vor der Spalte: Was dasteht, hat die Erkennung
            # gesetzt, denn eine Zuweisung von Hand gab es noch nicht.
            o.rolle_erkannt = o.rolle or "eigen"

    vergeben = {o.rolle_von_hand for o in ordner if o.rolle_von_hand not in ("", None, "eigen")}
    for o in ordner:
        if o.rolle_von_hand:
            o.rolle = o.rolle_von_hand
        elif o.rolle_erkannt in vergeben:
            o.rolle = "eigen"
        else:
            o.rolle = o.rolle_erkannt


def namensraum_merken(konto: Konto, klient) -> str:
    """Den Präfix des persönlichen Namensraums nachfragen und am Postfach merken.

    Gibt den geltenden Präfix zurück. Festgeschrieben wird mit dem nächsten
    ``commit`` des Aufrufers.
    """
    wert = imapdienst.namensraum_lesen(klient)
    if wert is not None and wert != (konto.namensraum or ""):
        konto.namensraum = wert
    return konto.namensraum or ""


def ordner_uebernehmen(db: Session, konto: Konto, angaben: list[imapdienst.Ordnerangabe]) -> None:
    """Die gelesene Ordnerliste in die Datenbank spiegeln.

    Vorhandene Zeilen werden aktualisiert, verschwundene entfernt. ``uidvalidity``
    und die Zähler bleiben unangetastet - die holt erst der Abgleich.
    """
    vorhanden = {o.pfad: o for o in konto.ordner}
    gesehen = set()
    bleiben: list[Ordner] = []

    for angabe in angaben:
        gesehen.add(angabe.pfad)
        zeile = vorhanden.get(angabe.pfad)
        if zeile is None:
            zeile = Ordner(konto_id=konto.id, pfad=angabe.pfad, rolle_von_hand="")
            db.add(zeile)
        zeile.name = angabe.name
        # ⚠️ Nur die ERKANNTE Rolle. Die geltende macht ``rollen_setzen``
        # daraus; bis zum 18.09.2026 stand hier ``zeile.rolle = …``, und eine
        # Zuweisung von Hand haette das naechste Ordnerlesen nicht ueberlebt.
        zeile.rolle_erkannt = angabe.rolle
        zeile.waehlbar = angabe.waehlbar
        zeile.abonniert = "abonniert" in angabe.kennzeichen
        bleiben.append(zeile)

    for pfad, zeile in vorhanden.items():
        if pfad not in gesehen:
            db.delete(zeile)

    rollen_setzen(bleiben)

    konto.zuletzt_geprueft = utcnow()
    konto.letzter_fehler = ""
    konto.letzter_fehler_art = ""
    db.commit()


def vorschlag_fuer(adresse: str, eigenes_netz: bool = False) -> anbieterdienst.Vorschlag | None:
    """``eigenes_netz``: Sucht der Betreiber? Dann darf die Suche ins LAN und ins VPN, sonst nur mit dem Schalter ``netzfreigabe``."""
    return anbieterdienst.vorschlagen(adresse, eigenes_netz)


def app_passwort_wo(adresse: str) -> str:
    """Wo ein app-spezifisches Passwort entsteht, allein aus der eingebauten Tabelle.

    ⚠️ **Ohne Netzsuche.** Prüfen und Anlegen brauchen nur diesen Hinweis; die
    Serverdaten bringt das Formular mit. Bis 20.12.2026 lief dafür jedes Mal
    ``vorschlagen`` und schickte die Mailadresse an den Webserver ihrer Domäne
    und die Domäne an Mozilla. Den Hinweis liefert ohnehin nur die Tabelle.
    """
    eintrag = anbieterdienst.aus_tabelle(adresse)
    return eintrag.app_passwort_wo if eintrag else ""
