"""Nachrichten verschieben, archivieren, löschen.

⚠️ **Alles hier verändert etwas auf dem Server.** Eine Anwendung, die eine
Mail nur lokal wegräumt, macht ihrem Besitzer etwas vor: Auf dem Telefon liegt
sie weiter im Posteingang, und beim nächsten Abgleich springt sie hier zurück.
Deshalb gilt durchgehend: **erst der Server, dann die eigene Datenbank.**

⚠️ **``MOVE`` ist nicht überall da.** Der Befehl stammt aus RFC 6851 und fehlt
in älteren Servern. Ohne Rückfallebene funktioniert das Verschieben dann bei
manchen Postfächern und bei anderen nicht — deshalb wird die Fähigkeitenliste
gefragt und sonst der alte Weg gegangen: kopieren, das Original als gelöscht
markieren, aufräumen.

⚠️ **IMAP verschiebt nur innerhalb eines Postfachs.** Über die Grenze geht
es seit dem 02.09.2026 trotzdem, aber auf einem eigenen Weg: ``ueber_konten``
holt, hängt beim Ziel an, sieht nach und löscht erst dann bei der Quelle.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

from sqlalchemy import func, inspect
from sqlalchemy.orm import Session

from ..models import Konto, Nachricht, Ordner, utcnow
from . import abgleich, aufgaben, ereignisse, imap as imapdienst
from ..meldung import Meldung

logger = logging.getLogger("nexmail.handeln")


class HandelnFehler(Meldung, RuntimeError):
    pass


class OrdnerVeraltetFehler(HandelnFehler):
    """Der Server hat den Ordner neu nummeriert, nexmail ihn noch nicht abgeglichen.

    ⚠️ **409, nicht 400** (20.12.2026): Die Anfrage war richtig, nur der Stand
    ist überholt; nach dem Neuladen geht sie. Bis dahin hieß das hier
    ``schlagwort_ordner_veraltet``, die Kennung der Schlagwörter, und die
    Oberfläche sagte beim Verschieben etwas über Schlagwörter.
    """

    status = 409


@dataclass
class Rueckweg:
    """Was nötig ist, um einen Zug zurückzunehmen.

    ⚠️ **Gemerkt wird die ``Message-ID``, nicht die UID.** Beim Verschieben
    vergibt der Zielordner eine neue Nummer, und die alte gilt dort nicht.
    Über die ``Message-ID`` findet sich die Nachricht auch dann wieder, wenn
    der Server kein UIDPLUS spricht und uns die neue Nummer nie genannt hat.
    """

    konto_id: str
    quelle_pfad: str
    ziel_pfad: str
    message_ids: list[str] = field(default_factory=list)
    text: str = ""
    #: Nur gesetzt, wenn der Zug ueber eine Kontogrenze ging. Leer heisst:
    #: dasselbe Postfach, und der Rueckweg ist der einfache.
    ziel_konto_id: str = ""
    #: Nur bei einer Auswahl aus mehreren Ordnern: je Ordner ein Rückweg, und die
    #: Felder oben bleiben leer. Siehe ``_je_ordner``.
    teile: list[Rueckweg] = field(default_factory=list)
    #: Mails einer solchen Auswahl, die liegenblieben, weil ihr Teil scheiterte.
    nicht_bewegt: int = 0


def _kann_move(klient) -> bool:
    return any(k.upper() == "MOVE" for k in imapdienst.faehigkeiten(klient))


def _verschieben_auf_dem_server(klient, uids: list[int], ziel_pfad: str) -> None:
    """Der eigentliche Zug — mit Rückfall für Server ohne ``MOVE``."""
    if _kann_move(klient):
        klient.move(uids, ziel_pfad)
        return

    # Der alte Weg. ⚠️ ``UID EXPUNGE`` statt ``EXPUNGE``: Ein blankes EXPUNGE
    # räumt **alle** als gelöscht markierten Nachrichten des Ordners ab, auch
    # solche, die jemand anders gerade markiert hat.
    klient.copy(uids, ziel_pfad)
    klient.add_flags(uids, [rb"\Deleted"])
    try:
        klient.uid_expunge(uids)
    except Exception:  # noqa: BLE001
        # Kein UIDPLUS. Dann bleibt die Nachricht als gelöscht markiert
        # liegen, bis der Server aufräumt - das ist unschön, aber besser als
        # ein EXPUNGE, das fremde Nachrichten mitnimmt.
        logger.info("Server has no UID EXPUNGE; the copies stay flagged as deleted.")


def _ziel_finden(db: Session, konto: Konto, rolle: str) -> Ordner:
    ordner = next((o for o in konto.ordner if o.rolle == rolle), None)
    if ordner is None:
        raise HandelnFehler(
            "rolle_ohne_ordner", rolle=rolle
        )
    return ordner


def _noch_da(db: Session, nachrichten: list[Nachricht]) -> list[Nachricht]:
    """``abgleich.noch_vorhanden``; ist keine mehr da, gibt es die Auswahl nicht mehr (404)."""
    bleiben = abgleich.noch_vorhanden(db, nachrichten)
    if not bleiben:
        raise abgleich.NachrichtWeg(inspect(nachrichten[0]).identity[0])
    return bleiben


def _uidvaliditaet_pruefen(zustand, ordner: Ordner) -> None:
    """Die UIDs der Datenbank gelten nur unter der UIDVALIDITY, unter der sie kamen.

    ⚠️ **Nach dem SELECT rufen, vor dem ersten Befehl mit UIDs** (20.12.2026).
    Hat der Server den Ordner neu nummeriert und nexmail ihn noch nicht wieder
    abgeglichen, meinen die gespeicherten UIDs andere Mails: Ein ``MOVE``
    verschöbe, ein ``EXPUNGE`` löschte eine fremde. Der nächste Abgleich baut
    den Ordner neu auf; bis dahin wird abgelehnt. Dieselbe Prüfung wie
    ``schlagworte._uidvaliditaet_pruefen``, aber eine eigene Kennung.
    """
    gueltigkeit = int((zustand or {}).get(b"UIDVALIDITY", 0) or 0)
    if ordner.uidvalidity and gueltigkeit and gueltigkeit != ordner.uidvalidity:
        logger.info("Folder %s was renumbered on the server; nothing was changed.", ordner.pfad)
        raise OrdnerVeraltetFehler("ordner_veraltet")


def _je_ordner(db: Session, nachrichten: list[Nachricht], ziel_von, text: str) -> Rueckweg:
    """Eine Auswahl Ordner für Ordner erledigen.

    ⚠️ **Mehrere Ordner sind der Normalfall**, nicht die Ausnahme: „Alle
    Posteingänge", „Markiert" und jede Suche mischen Postfächer und Ordner. Ein
    IMAP-Befehl kennt aber nur einen Ordner, also ist es je Ordner ein Zug, und
    jede Mail landet im Ziel ihres eigenen Postfachs.

    ⚠️ **Ein Teil, der scheitert, hält die anderen nicht auf.** Wer auf den
    ersten Fehler hin abbricht, lässt die übrigen Postfächer stehen und verliert
    den Rückweg dessen, was schon erledigt ist. Scheitert alles, kommt der erste
    Fehler heraus, wie beim einzelnen Zug.
    """
    gruppen: dict[tuple[str, int], list[Nachricht]] = {}
    for nachricht in nachrichten:
        gruppen.setdefault((nachricht.konto_id, nachricht.ordner_id), []).append(nachricht)

    if len(gruppen) == 1:
        return _ein_ordner(db, nachrichten, ziel_von(nachrichten[0]), text)

    teile: list[Rueckweg] = []
    nicht_bewegt = 0
    erster = None
    for (konto_id, ordner_id), gruppe in gruppen.items():
        try:
            ziel = ziel_von(gruppe[0])
            # Was schon dort liegt, ist erledigt, nicht gescheitert.
            if ordner_id != ziel.id:
                teile.append(_ein_ordner(db, gruppe, ziel, text))
        except Exception as fehler:  # noqa: BLE001
            db.rollback()
            nicht_bewegt += len(gruppe)
            erster = erster or fehler
            logger.warning("Mailbox %s kept %s message(s): %s", konto_id, len(gruppe), fehler)

    if not teile:
        raise erster or HandelnFehler("liegt_schon_dort")
    return Rueckweg(
        konto_id="",
        quelle_pfad="",
        ziel_pfad="",
        message_ids=[kennung for teil in teile for kennung in teil.message_ids],
        text=text,
        teile=teile,
        nicht_bewegt=nicht_bewegt,
    )


def verschieben(
    db: Session, nachrichten: list[Nachricht], ziel: Ordner, text: str = ""
) -> Rueckweg:
    """Nachrichten in einen Ordner schieben, von wo auch immer sie kommen."""
    if not nachrichten:
        raise HandelnFehler("nichts_ausgewaehlt")
    return _je_ordner(db, nachrichten, lambda _: ziel, text)


def _ein_ordner(
    db: Session, nachrichten: list[Nachricht], ziel: Ordner, text: str = ""
) -> Rueckweg:
    """Nachrichten aus genau einem Ordner schieben."""
    if ziel.konto_id != nachrichten[0].konto_id:
        # Über die Kontogrenze ist ein anderer Vorgang: Der Server kann nicht
        # kopieren, was er nicht hat. Siehe ``ueber_konten``.
        return ueber_konten(db, nachrichten, ziel, text)

    if nachrichten[0].ordner_id == ziel.id:
        raise HandelnFehler("liegt_schon_dort")

    konto = db.get(Konto, nachrichten[0].konto_id)
    quelle = nachrichten[0].ordner

    with abgleich.HALTER.schloss(konto.id):
        nachrichten = _noch_da(db, nachrichten)
        uids = [n.uid for n in nachrichten]
        message_ids = [n.message_id for n in nachrichten if n.message_id]
        klient = imapdienst.fuer_konto(db, konto)
        try:
            _uidvaliditaet_pruefen(klient.select_folder(quelle.pfad, readonly=False), quelle)
            _verschieben_auf_dem_server(klient, uids, ziel.pfad)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    # ⚠️ Erst jetzt lokal. Die Zeilen werden **entfernt**, nicht umgehängt:
    # Im Zielordner hat die Nachricht eine neue Nummer, und die kennen wir
    # nicht. Der nächste Abgleich holt sie dort als neu.
    # Die Aufgaben dieser Mails warten auf das Nachziehen, statt „Mail nicht mehr da“ zu sagen.
    aufgaben.unterwegs(konto.benutzer_id, message_ids)
    for nachricht in nachrichten:
        db.delete(nachricht)

    # ⚠️ **Ausspülen, bevor gezählt wird.** Die Sitzung läuft mit
    # ``autoflush=False`` - ohne dieses ``flush`` sieht die Zählung unten die
    # gerade entfernten Zeilen noch und meldet einen Ungelesen-Stand, der eine
    # Nachricht zu hoch ist. Genau so ist der erste Testlauf gescheitert.
    db.flush()

    quelle.anzahl = max(0, quelle.anzahl - len(nachrichten))
    quelle.ungelesen = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == quelle.id, Nachricht.gelesen.is_(False))
        .count()
    )
    konto.zuletzt_geprueft = utcnow()
    db.commit()

    logger.info("%s message(s) moved from %s to %s.", len(uids), quelle.pfad, ziel.pfad)

    # ⚠️ **Den Zielordner nachziehen, aber danach und ohne darauf zu warten.**
    # Ohne Abgleich taucht die Mail im Papierkorb erst beim nächsten Takt auf,
    # und wer eine gelöschte Mail nirgends wiederfindet, hält das für
    # Datenverlust. Bis zum 22.11.2026 lief er hier mitten in der Anfrage: Von
    # gemessenen 1,4 s für ein Löschen waren 0,8 s dieser Abgleich, bei einem
    # vollen Papierkorb mehr (gemeldet: „Löschen dauert relativ lange"). Jetzt
    # antwortet die Anfrage nach dem MOVE; der Abgleich holt sich das Schloss
    # selbst (Apple erlaubt nur eine Verbindung je Postfach) und meldet der
    # Oberfläche über `ereignisse`, wenn er fertig ist. „Rückgängig" hängt nicht
    # daran: Es sucht im Ziel über die Message-ID beim Server.
    ziel_nachziehen(
        konto.id, ziel.id, db=None if NACHZIEHEN_IM_FADEN else db,
        benutzer_id=konto.benutzer_id, message_ids=message_ids,
    )

    return Rueckweg(
        konto_id=konto.id,
        quelle_pfad=quelle.pfad,
        ziel_pfad=ziel.pfad,
        message_ids=message_ids,
        text=text,
    )


#: Ob `ziel_nachziehen` im eigenen Faden läuft. Die Tests stellen es ab
#: (`conftest.py`), damit der Zielordner danach feststeht.
NACHZIEHEN_IM_FADEN = True


def ziel_nachziehen(
    konto_id: str,
    ordner_id: int,
    db: Session | None = None,
    *,
    benutzer_id: str = "",
    message_ids: list[str] | None = None,
) -> None:
    """Einen Ordner nach einem Zug auf Stand bringen, ohne dass jemand wartet.

    Scheitert es (Netz, Server), bleibt es dem nächsten Takt: Die Mail liegt
    auf dem Server, sie fehlt nur ein paar Minuten in nexmails Ansicht des
    Zielordners. Deshalb INFO, kein Fehler.
    """

    def lauf(sitzung: Session) -> None:
        konto = sitzung.get(Konto, konto_id)
        ordner = sitzung.get(Ordner, ordner_id)
        if konto is None or ordner is None:
            return
        with abgleich.HALTER.schloss(konto.id):
            # Beim Warten entfernt: nichts mehr nachzuziehen (20.12.2026).
            if not abgleich.ordner_noch_da(sitzung, ordner):
                return
            klient = imapdienst.fuer_konto(sitzung, konto)
            try:
                abgleich.ordner_abgleichen(klient, sitzung, konto, ordner)
            finally:
                try:
                    klient.logout()
                except Exception:  # noqa: BLE001
                    pass
        sitzung.commit()
        ereignisse.melden(konto.benutzer_id)

    def im_faden() -> None:
        from ..db import SessionLocal

        # ⚠️ Zurücksetzen, nicht nur setzen: Läuft das nicht im eigenen Faden
        # (Tests rufen `target` direkt), erbte sonst alles danach die Frist.
        token = abgleich.SCHLOSS_FRIST.set(abgleich.HINTERGRUND_FRIST)
        try:
            with SessionLocal() as sitzung:
                lauf(sitzung)
        except Exception as fehler:  # noqa: BLE001 - niemand wartet darauf
            logger.info(
                "The target folder was not refreshed right away (%s); the next sync does it.",
                type(fehler).__name__,
            )
        finally:
            abgleich.SCHLOSS_FRIST.reset(token)
            aufgaben.angekommen(benutzer_id, message_ids or [])

    if db is not None:
        try:
            lauf(db)
        finally:
            aufgaben.angekommen(benutzer_id, message_ids or [])
        return
    threading.Thread(target=im_faden, name="nexmail-ziel-nachziehen", daemon=True).start()


def ueber_konten(
    db: Session, nachrichten: list[Nachricht], ziel: Ordner, text: str = ""
) -> Rueckweg:
    """Nachrichten in ein **anderes** Postfach schieben.

    ⚠️ **Zwei Server, und keiner von beiden kennt den anderen.** Ein
    ``MOVE`` oder ``COPY`` geht nur innerhalb einer Verbindung. Über die Grenze
    heisst: holen, beim Ziel anhaengen, nachsehen ob es ankam, dann bei der
    Quelle loeschen.

    ⚠️ **Die Reihenfolge ist die ganze Sicherheit.** Wer zuerst loescht und
    dann anhaengt, verliert die Mail, sobald der zweite Schritt scheitert — und
    er scheitert irgendwann, weil zwei Server beteiligt sind. Andersherum ist
    der schlimmste Fall eine Mail, die zweimal da ist. Das sieht man und kann
    es aufraeumen; das andere sieht man nicht.

    ⚠️ **Nachgesehen wird wirklich.** Ein ``APPEND`` ohne Fehler heisst nicht,
    dass die Mail im Ordner liegt: Quotenüberschreitung, ein Filter auf dem
    Zielserver, ein stiller Ablagekorb — es gibt genug Wege, auf denen sie
    unterwegs verschwindet. Gesucht wird nach der ``Message-ID``.

    ⚠️ **Flags und Datum wandern mit.** Ohne sie ist jede verschobene Mail
    plötzlich ungelesen und von heute; nach einem Umzug von tausend Mails ist
    das Postfach unbrauchbar.
    """
    if not nachrichten:
        raise HandelnFehler("nichts_ausgewaehlt")

    quelle = nachrichten[0].ordner
    quell_konto = db.get(Konto, nachrichten[0].konto_id)
    ziel_konto = db.get(Konto, ziel.konto_id)
    if quell_konto is None or ziel_konto is None:
        raise HandelnFehler("postfach_weg")

    # ⚠️ **Beide Schloesser, und immer in derselben Reihenfolge.** Zwei Zuege
    # in entgegengesetzter Richtung wuerden sich sonst gegenseitig aussperren.
    erst, dann = sorted((quell_konto.id, ziel_konto.id))
    with abgleich.HALTER.schloss(erst), abgleich.HALTER.schloss(dann):
        # ⚠️ **Die UIDs erst unter den Schlössern bilden** (20.12.2026). Vorher
        # entstanden sie vor dem Warten: Baute der Abgleich die Quelle derweil
        # neu auf, meinten sie andere Mails, und die würden kopiert und an der
        # Quelle gelöscht. Das Nachsehen über die Message-ID hält das nicht
        # auf, wenn die gemeinte Mail schon von einem früheren Versuch im Ziel
        # liegt.
        nachrichten = _noch_da(db, nachrichten)
        uids = [n.uid for n in nachrichten]
        message_ids = [n.message_id for n in nachrichten if n.message_id]
        quell_klient = imapdienst.fuer_konto(db, quell_konto)
        ziel_klient = None
        try:
            _uidvaliditaet_pruefen(quell_klient.select_folder(quelle.pfad, readonly=True), quelle)
            geholt = quell_klient.fetch(
                uids, [abgleich.GANZE_MAIL, "FLAGS", "INTERNALDATE"]
            )

            ziel_klient = imapdienst.fuer_konto(db, ziel_konto)

            angekommen: list[int] = []
            for uid in uids:
                felder = geholt.get(uid) or {}
                roh = felder.get(abgleich.GANZE_MAIL_SCHLUESSEL)
                if not roh:
                    logger.warning("Message %s is gone from %s; skipped.", uid, quelle.pfad)
                    continue
                # ⚠️ ``\Recent`` gehoert dem Server, nicht der Nachricht — es
                # anzuhaengen weisen manche Server mit einem Fehler ab.
                flags = [
                    f for f in (felder.get(b"FLAGS") or ())
                    if f.lower() not in (b"\\recent",)
                ]
                ziel_klient.append(ziel.pfad, roh, flags, felder.get(b"INTERNALDATE"))
                angekommen.append(uid)

            if not angekommen:
                raise HandelnFehler("nichts_zu_holen")

            # Nachsehen, bevor geloescht wird.
            ziel_klient.select_folder(ziel.pfad, readonly=True)
            gefunden = 0
            for kennung in message_ids:
                gefunden += len(ziel_klient.search(["HEADER", "Message-ID", kennung]))
            if message_ids and gefunden < len(message_ids):
                raise HandelnFehler(
                    "ziel_unvollstaendig"
                )

            # Erst jetzt bei der Quelle weg.
            _uidvaliditaet_pruefen(quell_klient.select_folder(quelle.pfad, readonly=False), quelle)
            quell_klient.add_flags(angekommen, [rb"\Deleted"])
            try:
                quell_klient.uid_expunge(angekommen)
            except Exception:  # noqa: BLE001
                logger.info("Source server has no UID EXPUNGE; the copies stay flagged.")

            abgleich.ordner_abgleichen(ziel_klient, db, ziel_konto, ziel)
        finally:
            for k in (ziel_klient, quell_klient):
                if k is None:
                    continue
                try:
                    k.logout()
                except Exception:  # noqa: BLE001
                    pass

    for nachricht in nachrichten:
        if nachricht.uid in angekommen:
            db.delete(nachricht)
    db.flush()

    quelle.anzahl = max(0, quelle.anzahl - len(angekommen))
    db.commit()

    logger.info(
        "%s message(s) moved to another mailbox (%s -> %s).",
        len(angekommen), quelle.pfad, ziel.pfad,
    )
    return Rueckweg(
        konto_id=quell_konto.id,
        quelle_pfad=quelle.pfad,
        ziel_pfad=ziel.pfad,
        message_ids=message_ids,
        text=text,
        ziel_konto_id=ziel_konto.id,
    )


def in_rolle(db: Session, nachrichten: list[Nachricht], rolle: str, text: str = "") -> Rueckweg:
    """In den Papierkorb, ins Archiv oder in den Junk-Ordner.

    ⚠️ **Jede Mail in den ihres eigenen Postfachs.** Das Ziel hängt deshalb an
    der Mail, nicht an der Auswahl.
    """
    if not nachrichten:
        raise HandelnFehler("nichts_ausgewaehlt")

    def ziel_von(nachricht: Nachricht) -> Ordner:
        return _ziel_finden(db, db.get(Konto, nachricht.konto_id), rolle)

    return _je_ordner(db, nachrichten, ziel_von, text)


def _zurueck_in_teilen(db: Session, weg: Rueckweg) -> int:
    """Eine gemischte Auswahl zurücknehmen, Teil für Teil.

    ⚠️ Auch hier hält ein Teil, der scheitert, die anderen nicht auf. Gemeldet
    wird er trotzdem: Rückgängig soll nicht „erledigt" sagen, solange Post fehlt.
    """
    zurueckgeholt = 0
    erster = None
    for teil in weg.teile:
        try:
            zurueckgeholt += zurueck(db, teil)
        except Exception as fehler:  # noqa: BLE001
            db.rollback()
            erster = erster or fehler
            logger.warning("Mailbox %s kept its messages: %s", teil.konto_id, fehler)
    if erster is not None:
        raise erster
    return zurueckgeholt


def zurueck(db: Session, weg: Rueckweg) -> int:
    """Einen Zug zurücknehmen.

    Gesucht wird im Zielordner nach der ``Message-ID`` — die überlebt das
    Verschieben, die Nummer nicht.
    """
    if weg.teile:
        return _zurueck_in_teilen(db, weg)
    if not weg.message_ids:
        raise HandelnFehler("kein_rueckweg")

    konto = db.get(Konto, weg.konto_id)
    if konto is None:
        raise HandelnFehler("postfach_weg")
    if weg.ziel_konto_id and weg.ziel_konto_id != weg.konto_id:
        return _zurueck_ueber_konten(db, konto, weg)

    zurueckgeholt = 0

    # Die Pfade kommen aus dem Browser; nachgezogen wird nur, was es in diesem
    # Postfach wirklich gibt.
    betroffen = [
        o for pfad in (weg.quelle_pfad, weg.ziel_pfad)
        if (o := next((o for o in konto.ordner if o.pfad == pfad), None)) is not None
    ]

    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder(weg.ziel_pfad, readonly=False)
            gefunden: list[int] = []
            for kennung in weg.message_ids:
                gefunden.extend(klient.search(["HEADER", "Message-ID", kennung]))
            if gefunden:
                _verschieben_auf_dem_server(klient, gefunden, weg.quelle_pfad)
                zurueckgeholt = len(gefunden)

                # ⚠️ **Beide Ordner nachziehen**, wie beim Verschieben. Bis
                # zum 27.09.2026 fehlte das: Die Mail war auf dem Server
                # zurück, in der Liste fehlte sie bis zum nächsten Takt, und
                # im Archiv stand ein Geist. Der Quellordner holt sie unter
                # ihrer neuen Nummer, der Zielordner wirft die alte Zeile weg.
                for ordner in betroffen:
                    abgleich.ordner_abgleichen(klient, db, konto, ordner)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    logger.info("%s message(s) moved back to %s.", zurueckgeholt, weg.quelle_pfad)
    return zurueckgeholt


def _zurueck_ueber_konten(db: Session, konto: Konto, weg: Rueckweg) -> int:
    """Einen Zug über die Kontogrenze zurücknehmen.

    ⚠️ **Bis zum 27.09.2026 ging das ins Leere.** ``zurueck`` suchte im
    Quellpostfach unter dem Pfad des Ziels, fand nichts und meldete 0; die
    Mail blieb im anderen Postfach.

    ⚠️ **Derselbe Weg wie hin, nur umgekehrt**, also über ``ueber_konten``:
    holen, anhängen, nachsehen, erst dann löschen. Ein eigener, kürzerer Weg
    zurück wäre genau die Stelle, an der Post verlorengeht. ``ueber_konten``
    zieht dabei beide Ordner nach.

    Gefunden werden die Mails an den Zeilen des Zielordners, die
    ``ueber_konten`` beim Hinweg angelegt hat, über die ``Message-ID``.
    """
    ziel_konto = db.get(Konto, weg.ziel_konto_id)
    if ziel_konto is None:
        raise HandelnFehler("postfach_weg")
    abgelegt = next((o for o in ziel_konto.ordner if o.pfad == weg.ziel_pfad), None)
    ursprung = next((o for o in konto.ordner if o.pfad == weg.quelle_pfad), None)
    if abgelegt is None or ursprung is None:
        return 0

    nachrichten = (
        db.query(Nachricht)
        .filter(
            Nachricht.ordner_id == abgelegt.id,
            Nachricht.message_id.in_(weg.message_ids),
        )
        .all()
    )
    if not nachrichten:
        return 0

    zurueck_weg = ueber_konten(db, nachrichten, ursprung)
    logger.info(
        "%s message(s) moved back to another mailbox (%s).",
        len(zurueck_weg.message_ids), weg.quelle_pfad,
    )
    return len(zurueck_weg.message_ids)


def ordner_als_gelesen(db: Session, konto: Konto, ordner: Ordner) -> int:
    """Alles Ungelesene in einem Ordner als gelesen markieren.

    ⚠️ **Ein IMAP-Befehl für alle, nicht einer je Nachricht.** Bei einem
    Posteingang mit dreihundert Ungelesenen wären das dreihundert Umläufe —
    der Betreiber sitzt derweil vor einer Anwendung, die nichts tut.

    ⚠️ **Erst der Server, dann hier.** Andersherum stünde die Zahl auf null,
    während das Telefon weiter dreihundert zeigt.
    """
    offen = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == ordner.id, Nachricht.gelesen.is_(False))
        .all()
    )
    if not offen:
        return 0

    with abgleich.HALTER.schloss(konto.id):
        # ⚠️ Was beim Warten auf das Schloss verschwand, bleibt draußen (20.12.2026).
        offen = abgleich.noch_vorhanden(db, offen)
        if not offen:
            return 0
        uids = [n.uid for n in offen]
        klient = imapdienst.fuer_konto(db, konto)
        try:
            # ⚠️ Neu nummeriert und noch nicht abgeglichen: Die UIDs meinten
            # fremde Mails (bis 20.12.2026 bekamen die still ``\Seen``).
            _uidvaliditaet_pruefen(klient.select_folder(ordner.pfad, readonly=False), ordner)
            # In Blöcken: Ein einzelner Befehl mit zehntausend Nummern
            # sprengt bei manchen Servern die Zeilenlänge.
            for i in range(0, len(uids), 500):
                klient.add_flags(uids[i : i + 500], [rb"\Seen"])
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    for nachricht in offen:
        nachricht.gelesen = True
    ordner.ungelesen = 0
    db.commit()
    logger.info("%s message(s) marked as read in %s.", len(uids), ordner.pfad)
    return len(uids)


@dataclass
class Flagergebnis:
    """Was ``flags_setzen`` erreicht hat, Kennung für Kennung.

    ⚠️ **Ehrlich, nicht gerundet.** Eine Auswahl aus mehreren Postfächern kann
    zur Hälfte gelingen; wer dann „erledigt“ meldet, zeigt Mails als gelesen,
    die beim Server ungelesen sind.
    """

    #: Kennungen, die jetzt so stehen wie gewünscht (auch die, die es schon taten).
    gesetzt: list[int] = field(default_factory=list)
    #: Kennungen, deren Postfach nicht mitmachte oder deren Zeile inzwischen fort ist.
    nicht_gesetzt: list[int] = field(default_factory=list)
    #: Ordner-Kennung zu ihrer Zahl der Ungelesenen, gezählt nach dem Festschreiben.
    ungelesen: dict[int, int] = field(default_factory=dict)
    erster_fehler: Exception | None = None


def _flaggen(klient, uids: list[int], flag: bytes, setzen: bool) -> None:
    # In Blöcken wie ``ordner_als_gelesen``: Zehntausend Nummern in einer
    # Zeile sprengen bei manchen Servern die Zeilenlänge.
    for i in range(0, len(uids), 500):
        if setzen:
            klient.add_flags(uids[i : i + 500], [flag])
        else:
            klient.remove_flags(uids[i : i + 500], [flag])


def flags_setzen(
    db: Session,
    nachrichten: list[Nachricht],
    gelesen: bool | None = None,
    markiert: bool | None = None,
) -> Flagergebnis:
    """Gelesen und markiert für eine ganze Auswahl setzen, auf dem Server zuerst.

    ⚠️ **Eine Verbindung je Postfach, ein Befehl je Ordner** (20.12.2026). Bis
    dahin schickte die Oberfläche je Mail ein eigenes ``/flags``, und jedes
    baute eine eigene IMAP-Verbindung samt Anmeldung auf: 50 Mails markieren
    dauerte 3 bis 22 s, 50 löschen unter 1 s. Jetzt geht es wie beim
    Verschieben: je Postfach einmal das Schloss und eine Anmeldung, je Ordner
    ein ``STORE`` mit der ganzen UID-Menge.

    ⚠️ **Ein Postfach, das scheitert, hält die anderen nicht auf** (wie
    ``_je_ordner``). Scheitert alles, kommt der erste Fehler heraus, wie beim
    einzelnen ``/flags``.
    """
    if not nachrichten:
        raise HandelnFehler("nichts_ausgewaehlt")
    ergebnis = Flagergebnis()
    je_konto: dict[str, dict[int, list[Nachricht]]] = {}
    for nachricht in dict.fromkeys(nachrichten):
        je_konto.setdefault(nachricht.konto_id, {}).setdefault(nachricht.ordner_id, []).append(nachricht)

    for konto_id, je_ordner in je_konto.items():
        _flags_ein_konto(db, konto_id, je_ordner, gelesen, markiert, ergebnis)

    if not ergebnis.gesetzt:
        if ergebnis.erster_fehler is not None:
            raise ergebnis.erster_fehler
        # Keine einzige Zeile mehr da: für den, der fragt, gibt es sie nicht (404).
        raise abgleich.NachrichtWeg(ergebnis.nicht_gesetzt[0])
    return ergebnis


def _flags_ein_konto(
    db: Session,
    konto_id: str,
    je_ordner: dict[int, list[Nachricht]],
    gelesen: bool | None,
    markiert: bool | None,
    ergebnis: Flagergebnis,
) -> None:
    def kennung(n: Nachricht) -> int:
        # Aus der Sitzung, nicht vom Attribut (siehe ``abgleich.noch_vorhanden``).
        return inspect(n).identity[0]

    def anders(n: Nachricht, feld: str, wert: bool | None) -> bool:
        return wert is not None and bool(getattr(n, feld)) != wert

    def braucht(n: Nachricht) -> bool:
        return anders(n, "gelesen", gelesen) or anders(n, "markiert", markiert)

    alle = [kennung(n) for liste in je_ordner.values() for n in liste]
    # Steht schon alles so da, braucht es weder Schloss noch Anmeldung.
    if not any(braucht(n) for liste in je_ordner.values() for n in liste):
        ergebnis.gesetzt.extend(alle)
        return

    konto = db.get(Konto, konto_id)
    erledigt: set[int] = set()
    klient = None
    try:
        with abgleich.HALTER.schloss(konto_id):
            try:
                for ordner_id, liste in je_ordner.items():
                    vorher = [kennung(n) for n in liste]
                    # ⚠️ Was beim Warten auf das Schloss verschwand, bekommt keinen
                    # Befehl: Seine alte UID meint vielleicht schon eine andere Mail.
                    bleiben = abgleich.noch_vorhanden(db, liste)
                    da = {kennung(n) for n in bleiben}
                    ergebnis.nicht_gesetzt.extend(k for k in vorher if k not in da)
                    erledigt.update(k for k in vorher if k not in da)
                    zu_tun = [n for n in bleiben if braucht(n)]
                    if not zu_tun:
                        ergebnis.gesetzt.extend(da)
                        erledigt.update(da)
                        continue
                    ordner = zu_tun[0].ordner
                    if klient is None:
                        klient = imapdienst.fuer_konto(db, konto)
                    try:
                        _uidvaliditaet_pruefen(klient.select_folder(ordner.pfad, readonly=False), ordner)
                    except HandelnFehler as fehler:
                        # Nur dieser Ordner ist überholt; die anderen gehen weiter.
                        ergebnis.nicht_gesetzt.extend(da)
                        erledigt.update(da)
                        ergebnis.erster_fehler = ergebnis.erster_fehler or fehler
                        continue
                    werte: dict = {}
                    if gelesen is not None:
                        uids = [n.uid for n in zu_tun if anders(n, "gelesen", gelesen)]
                        if uids:
                            _flaggen(klient, uids, rb"\Seen", gelesen)
                        werte[Nachricht.gelesen] = gelesen
                    if markiert is not None:
                        uids = [n.uid for n in zu_tun if anders(n, "markiert", markiert)]
                        if uids:
                            _flaggen(klient, uids, rb"\Flagged", markiert)
                        werte[Nachricht.markiert] = markiert
                    # ⚠️ **Erst jetzt hier, und noch unter dem Schloss.** Ein
                    # ``UPDATE`` statt Attribute: Verschwindet eine Zeile doch noch,
                    # trifft es nichts, statt beim Festschreiben zu werfen.
                    db.query(Nachricht).filter(Nachricht.id.in_(list(da))).update(
                        werte, synchronize_session="evaluate"
                    )
                    db.flush()
                    zahl = (
                        db.query(Nachricht)
                        .filter(Nachricht.ordner_id == ordner_id, Nachricht.gelesen.is_(False))
                        .count()
                    )
                    db.query(Ordner).filter(Ordner.id == ordner_id).update(
                        {Ordner.ungelesen: zahl}, synchronize_session="evaluate"
                    )
                    db.commit()
                    ergebnis.ungelesen[ordner_id] = zahl
                    ergebnis.gesetzt.extend(da)
                    erledigt.update(da)
                    logger.info("Flags set on %s message(s) in %s.", len(zu_tun), ordner.pfad)
            finally:
                # Noch unter dem Schloss abmelden: Manche Anbieter erlauben nur
                # eine Verbindung je Postfach.
                if klient is not None:
                    try:
                        klient.logout()
                    except Exception:  # noqa: BLE001
                        pass
    except Exception as fehler:  # noqa: BLE001
        # Das Postfach antwortet nicht (mehr): Was davor fertig wurde, bleibt
        # gesetzt, der Rest dieses Postfachs liegt.
        db.rollback()
        ergebnis.nicht_gesetzt.extend(k for k in alle if k not in erledigt)
        ergebnis.erster_fehler = ergebnis.erster_fehler or fehler
        logger.warning("Mailbox %s kept the flags of %s message(s): %s",
                       konto_id, len(alle) - len(erledigt), fehler)


def ordner_leeren(db: Session, ordner: Ordner) -> int:
    """Papierkorb oder Junk-Ordner endgültig leeren.

    ⚠️ **Das ist der einzige Vorgang ohne Rückweg.** Deshalb nur für genau
    diese beiden Ordner, und die Oberfläche fragt vorher.
    """
    if ordner.rolle not in ("papierkorb", "junk"):
        raise HandelnFehler("nur_papierkorb_und_junk")

    konto = db.get(Konto, ordner.konto_id)
    ordner_id = inspect(ordner).identity[0]

    with abgleich.HALTER.schloss(konto.id):
        # ⚠️ Beim Warten entfernt (Abgleich der Ordnerliste, „Ordner
        # entfernen“): 404 statt ``StaleDataError`` beim Festschreiben, und
        # der Server bekommt keinen Befehl (20.12.2026).
        if not abgleich.ordner_noch_da(db, ordner):
            raise abgleich.OrdnerWeg(ordner_id)
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder(ordner.pfad, readonly=False)
            uids = klient.search(["ALL"])
            if uids:
                klient.add_flags(uids, [rb"\Deleted"])
                try:
                    klient.uid_expunge(uids)
                except Exception:  # noqa: BLE001
                    klient.expunge()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    anzahl = db.query(Nachricht).filter(Nachricht.ordner_id == ordner.id).delete()
    ordner.anzahl = 0
    ordner.ungelesen = 0
    db.commit()
    logger.warning("Folder %s was emptied (%s messages).", ordner.pfad, anzahl)
    return anzahl


#: Wo endgültig gelöscht werden darf. Dieselben beiden wie beim Leeren.
ENDGUELTIG_ROLLEN = ("papierkorb", "junk")


def endgueltig_loeschen(db: Session, nachrichten: list[Nachricht]) -> tuple[int, int]:
    """Ausgewählte Mails endgültig löschen. Gibt (gelöscht, liegengeblieben).

    ⚠️ **Liegt auch nur eine woanders, geschieht gar nichts.** Nie still ins Ziel
    umdeuten: Wer in einer anderen Liste tippt, meinte „in den Papierkorb", und
    Post ohne Rückweg zu verlieren ist schlimmer als eine Absage.

    ⚠️ **Je Ordner ein Zug, wie bei ``_je_ordner``.** Ein Teil, der scheitert,
    hält die anderen nicht auf; scheitert alles, kommt der erste Fehler heraus.
    """
    if not nachrichten:
        raise HandelnFehler("nichts_ausgewaehlt")
    if any(n.ordner.rolle not in ENDGUELTIG_ROLLEN for n in nachrichten):
        raise HandelnFehler("nur_papierkorb_und_junk")

    # ⚠️ **Das Postfach steht im Schlüssel, nicht erst an der Zeile.** Nach dem
    # ``rollback`` unten wird jede Zeile neu geladen, und eine, die inzwischen
    # fort ist, wirft dann selbst (20.12.2026).
    gruppen: dict[tuple[str, int], list[Nachricht]] = {}
    for nachricht in {n.id: n for n in nachrichten}.values():
        gruppen.setdefault((nachricht.konto_id, nachricht.ordner_id), []).append(nachricht)

    geloescht = 0
    liegen = 0
    erster = None
    fort = None
    for (konto_id, ordner_id), gruppe in gruppen.items():
        try:
            geloescht += _endgueltig_ein_ordner(db, konto_id, ordner_id, gruppe)
        except abgleich.NachrichtWeg as fehler:
            # Schon fort, also nicht liegengeblieben.
            fort = fort or fehler
        except Exception as fehler:  # noqa: BLE001
            db.rollback()
            liegen += len(gruppe)
            erster = erster or fehler
            logger.warning(
                "Mailbox %s kept %s message(s) it should delete: %s",
                konto_id, len(gruppe), fehler,
            )

    if not geloescht and (erster or fort) is not None:
        raise erster or fort
    return geloescht, liegen


def _endgueltig_ein_ordner(
    db: Session, konto_id: str, ordner_id: int, nachrichten: list[Nachricht]
) -> int:
    konto = db.get(Konto, konto_id)
    ordner = db.get(Ordner, ordner_id)

    with abgleich.HALTER.schloss(konto.id):
        # ⚠️ Ohne Rückweg: eine UID, die inzwischen eine andere Mail meint, wäre verloren.
        nachrichten = _noch_da(db, nachrichten)
        uids = [n.uid for n in nachrichten]
        bloecke = [uids[i : i + 500] for i in range(0, len(uids), 500)]
        klient = imapdienst.fuer_konto(db, konto)
        try:
            _uidvaliditaet_pruefen(klient.select_folder(ordner.pfad, readonly=False), ordner)
            uidplus = any(k.upper() == "UIDPLUS" for k in imapdienst.faehigkeiten(klient))
            for block in bloecke:
                klient.add_flags(block, [rb"\Deleted"])
            if uidplus:
                for block in bloecke:
                    klient.uid_expunge(block)
            else:
                # ⚠️ **Ein blankes EXPUNGE nimmt alles mit ``\Deleted``**, auch was
                # ein anderes Programm gerade markiert hat. Nur wenn der Server
                # sagt, dass es allein die gewählten sind.
                if not set(klient.search(["DELETED"])) <= set(uids):
                    for block in bloecke:
                        klient.remove_flags(block, [rb"\Deleted"])
                    raise HandelnFehler("endgueltig_nicht_allein")
                klient.expunge()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    for nachricht in nachrichten:
        db.delete(nachricht)
    # ⚠️ Ausspülen, bevor gezählt wird, dieselbe autoflush-Falle wie beim Verschieben.
    db.flush()
    ordner.anzahl = db.query(Nachricht).filter(Nachricht.ordner_id == ordner.id).count()
    ordner.ungelesen = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == ordner.id, Nachricht.gelesen.is_(False))
        .count()
    )
    db.commit()
    logger.warning("%s message(s) deleted for good from %s.", len(uids), ordner.pfad)
    return len(uids)


def alte_entfernen(db: Session, ordner: Ordner, stichtag) -> int:
    """Nachrichten, die aelter als der Stichtag sind, endgueltig loeschen.

    Derselbe Weg wie ``ordner_leeren`` — erst der Server, dann die eigene
    Datenbank —, nur mit Datumsgrenze statt Kahlschlag. Benutzt vom
    Aufraeumdienst (``services/aufraeumen.py``), der Papierkorb und Junk nach
    der eingestellten Aufbewahrung leert.

    ⚠️ **Der Rollenfilter sitzt beim Aufrufer, und zwar genau einmal.** Diese
    Funktion loescht in jedem Ordner, den man ihr gibt — sie haengt an keiner
    Route, und ein zweiter Filter hier wuerde die Mutationsprobe des Aufrufers
    hohl machen: Wer dort den Filter entfernt, muss rot sehen, nicht gruen.

    ⚠️ **Erst abgleichen, dann messen.** Der Takt holt nur den Posteingang;
    was ein Telefon in den Papierkorb gelegt hat, kennt die Datenbank sonst
    nicht — und bliebe beim Aufraeumen ewig liegen. Der Abgleich laeuft auf
    derselben Verbindung und unter demselben Schloss, wie bei ``verschieben``.

    ⚠️ **Der Papierkorb misst die Verweildauer, nicht das Absendedatum.**
    ``datum`` ist die ``Date``-Kopfzeile des Absenders — daran gemessen waere
    eine heute geloeschte Januar-Mail sofort und endgueltig weg, mit null
    Rueckholfrist. Gemessen wird deshalb an ``angekommen``: Verschieben legt
    beim naechsten Abgleich eine neue Zeile an, die Uhr beginnt also mit dem
    Eintreffen im Papierkorb. So misst es jeder andere Client auch. Fuer Junk
    bleibt das Absendedatum: Dort trifft die Post direkt ein, und „aelter
    als n Tage" meint genau das.
    """
    konto = db.get(Konto, ordner.konto_id)

    with abgleich.HALTER.schloss(konto.id):
        # Beim Warten entfernt: nichts mehr aufzuräumen (20.12.2026).
        if not abgleich.ordner_noch_da(db, ordner):
            return 0
        klient = imapdienst.fuer_konto(db, konto)
        try:
            abgleich.ordner_abgleichen(klient, db, konto, ordner)
            # ⚠️ **Nach dem Abgleich neu und schreibend wählen** (20.12.2026).
            # ``ordner_abgleichen`` wählt nur lesend (``EXAMINE``); Dovecot
            # nimmt ``STORE`` und ``EXPUNGE`` dort mit OK an und tut nichts.
            # Die Mail fehlte dann nur in nexmail, der nächste Abgleich holte
            # sie mit frischer Verweildauer zurück, und sie blieb für immer
            # im Papierkorb. Die Nummern gelten nur unter der UIDVALIDITY, die
            # der Abgleich eben gesehen hat.
            zustand = klient.select_folder(ordner.pfad, readonly=False)
            _uidvaliditaet_pruefen(zustand, ordner)

            # ``coalesce``: Zeilen von vor der ``angekommen``-Spalte fuellt
            # der Start auf „jetzt" (main.lebenslauf) — der Rueckfall auf
            # ``datum`` faengt nur den Lauf ab, der genau dazwischen kommt.
            alter = (
                func.coalesce(Nachricht.angekommen, Nachricht.datum)
                if ordner.rolle == "papierkorb"
                else Nachricht.datum
            )
            alte = (
                db.query(Nachricht)
                .filter(Nachricht.ordner_id == ordner.id, alter < stichtag)
                .all()
            )
            if not alte:
                return 0

            uids = [n.uid for n in alte]
            # In Bloecken, wie bei ``ordner_als_gelesen``: Ein Befehl mit
            # zehntausend Nummern sprengt bei manchen Servern die Zeilenlaenge.
            for i in range(0, len(uids), 500):
                block = uids[i : i + 500]
                klient.add_flags(block, [rb"\Deleted"])
                try:
                    klient.uid_expunge(block)
                except Exception:  # noqa: BLE001
                    # Kein UIDPLUS. Das blanke EXPUNGE ist hier vertretbar:
                    # Der Ordner ist Papierkorb oder Junk, und alles darin,
                    # was als geloescht markiert ist, soll ohnehin weg.
                    klient.expunge()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    for nachricht in alte:
        db.delete(nachricht)
    # ⚠️ Ausspuelen, bevor gezaehlt wird — dieselbe autoflush-Falle wie bei
    # ``verschieben``: Ohne flush zaehlt die Abfrage die geloeschten Zeilen mit.
    db.flush()

    ordner.anzahl = db.query(Nachricht).filter(Nachricht.ordner_id == ordner.id).count()
    ordner.ungelesen = (
        db.query(Nachricht)
        .filter(Nachricht.ordner_id == ordner.id, Nachricht.gelesen.is_(False))
        .count()
    )
    db.commit()
    logger.info(
        "%s message(s) past the retention limit were removed from %s.", len(alte), ordner.pfad
    )
    return len(alte)
