"""Ordner anlegen — auf dem Server, nicht nur in nexmail.

⚠️ **Ein Ordner, den nur nexmail kennt, ist kein Ordner.** Er wäre auf dem
Telefon nicht da, und beim nächsten Abgleich verschwände er wieder, weil die
Ordnerliste vom Server die Wahrheit ist. Deshalb geht der Weg immer über
``CREATE`` beim Anbieter.

⚠️ **``SUBSCRIBE`` gehört dazu.** nexmail zeigt nur abonnierte Ordner — ein
frisch angelegter wäre sonst sofort wieder unsichtbar, und der Betreiber legt
ihn ein zweites Mal an.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from ..models import Konto, Nachricht, Ordner
from . import imap as imapdienst, konten as kontendienst
from .abgleich import HALTER
from ..meldung import Meldung

logger = logging.getLogger("nexmail.ordner")

#: Genug für jede Ablage und kurz genug, dass die Ordnerspalte lesbar bleibt.
MAX_NAME = 100


class OrdnerFehler(Meldung, RuntimeError):
    """Etwas, das der Betreiber lesen soll."""


def name_pruefen(name: str, trenner: str) -> str:
    """Was ein Ordnername nicht sein darf.

    ⚠️ **Der Trenner ist verboten.** Wer „Haus/Rechnungen" als *einen* Namen
    eingibt, bekommt beim Server zwei Ebenen — oder eine Fehlermeldung, je
    nach Anbieter. Unterordner entstehen über die Auswahl des Elternordners,
    nicht durch Tippen eines Pfads.
    """
    sauber = name.strip()
    if not sauber:
        raise OrdnerFehler("ordner_name_fehlt")
    if len(sauber) > MAX_NAME:
        raise OrdnerFehler("ordner_name_zu_lang", max=MAX_NAME)
    for zeichen in (trenner, "/", "\\"):
        if zeichen and zeichen in sauber:
            raise OrdnerFehler(
                "ordner_name_trenner", zeichen=zeichen
            )
    return sauber


def anlegen(db: Session, konto: Konto, name: str, eltern: Ordner | None = None) -> Ordner:
    """Einen Ordner beim Anbieter anlegen und übernehmen."""

    with HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            trenner = _trenner(klient)
            sauber = name_pruefen(name, trenner)
            # ⚠️ **Oben heißt bei manchen Servern ``INBOX.``** (Dovecot bei
            # Hetzner Webhosting; All-Inkl hat keinen). Ohne den Präfix weist der Server das
            # Anlegen ab: „Client tried to access nonexistent namespace“
            # (Issue #12). Gefragt wird hier und nicht aus dem Gemerkten
            # gelesen: Ein frisch angelegtes Postfach kennt ihn noch nicht.
            praefix = kontendienst.namensraum_merken(konto, klient)
            pfad = f"{eltern.pfad}{trenner}{sauber}" if eltern is not None else f"{praefix}{sauber}"

            if any(o.pfad == pfad for o in konto.ordner):
                raise OrdnerFehler("ordner_gibt_es_schon", name=sauber)

            try:
                klient.create_folder(pfad)
            except Exception as fehler:  # noqa: BLE001
                # ⚠️ Die Meldung des Servers weiterreichen, nicht ersetzen.
                # „Ging nicht" hilft niemandem; „Mailbox already exists" schon.
                raise OrdnerFehler(
                    "ordner_anlegen_abgewiesen", grund=str(fehler)[:200]
                ) from fehler

            try:
                klient.subscribe_folder(pfad)
            except Exception as fehler:  # noqa: BLE001
                # Kein Abbruch: Der Ordner ist da. Manche Server kennen
                # Abonnements gar nicht und melden hier trotzdem einen Fehler.
                logger.info("The new folder could not be subscribed: %s", fehler)

            # Die ganze Liste neu lesen statt eine Zeile zu erfinden - so
            # stimmen Rolle, Name und Waehlbarkeit mit dem Server ueberein.
            kontendienst.ordner_uebernehmen(db, konto, imapdienst.ordner_lesen(klient))
            db.commit()
            # ⚠️ **Ohne das sieht ``konto.ordner`` den neuen Ordner nicht.**
            # Die Sitzung läuft mit ``expire_on_commit=False``; die geladene
            # Sammlung bleibt also stehen, wie sie war. ``ordner_uebernehmen``
            # legt die Zeile über ``db.add`` an, nicht über die Beziehung -
            # der Unterschied fällt genau hier auf die Füße.
            db.refresh(konto)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    neuer = next((o for o in konto.ordner if o.pfad == pfad), None)
    if neuer is None:
        raise OrdnerFehler("ordner_angelegt_aber_unsichtbar")
    logger.info("A folder was created.")
    return neuer


def _trenner(klient) -> str:
    """Womit dieser Server Ebenen trennt — meist ``/``, bei manchen ``.``.

    ⚠️ **Nicht raten.** All-Inkl trennt mit ``.``, Gmail mit ``/``; wer den
    falschen nimmt, legt einen Ordner an, der wörtlich „Haus/Rechnungen"
    heißt, statt einen Unterordner.
    """
    try:
        for _kennzeichen, trenner, _pfad in klient.list_folders():
            if trenner:
                return trenner.decode() if isinstance(trenner, bytes) else str(trenner)
    except Exception:  # noqa: BLE001
        pass
    return "/"


#: Ordner, die nexmail braucht. ⚠️ Wer seinen Papierkorb löscht, hat danach
#: keinen — und jedes Löschen einer Mail scheitert mit einer Meldung, die
#: niemand mit dieser Handlung in Verbindung bringt.
GESCHUETZTE_ROLLEN = ("posteingang", "gesendet", "entwuerfe", "papierkorb", "junk", "archiv")


def entfernen(db: Session, konto: Konto, ordner: Ordner) -> int:
    """Einen Ordner beim Anbieter löschen — mit allem, was darin liegt.

    ⚠️ **Ohne Rückweg.** Anders als beim Verschieben gibt es hier keine
    Wiederherstellung: Der Server wirft den Ordner samt Inhalt weg. Die
    Oberfläche fragt deshalb nach und nennt die Zahl der Nachrichten.

    Gibt zurück, wie viele Nachrichten mitgegangen sind.
    """
    if ordner.rolle in GESCHUETZTE_ROLLEN:
        raise OrdnerFehler("ordner_geschuetzt_entfernen", name=ordner.name)

    unterordner = [o for o in konto.ordner if o.pfad.startswith(ordner.pfad) and o.id != ordner.id]
    if unterordner:
        raise OrdnerFehler("ordner_hat_unterordner", name=ordner.name)

    anzahl = db.query(Nachricht).filter(Nachricht.ordner_id == ordner.id).count()
    pfad = ordner.pfad

    with HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            try:
                klient.unsubscribe_folder(pfad)
            except Exception as fehler:  # noqa: BLE001
                logger.info("The folder could not be unsubscribed: %s", fehler)
            try:
                klient.delete_folder(pfad)
            except imapdienst.Verbindungsfehler:
                # Eine geparkte Leitung war tot und der Neuaufbau scheiterte:
                # dieselbe Meldung wie bei einer frischen Verbindung, kein Grund
                # vom Server.
                raise
            except Exception as fehler:  # noqa: BLE001
                raise OrdnerFehler(
                    "ordner_entfernen_abgewiesen", grund=str(fehler)[:200]
                ) from fehler

            kontendienst.ordner_uebernehmen(db, konto, imapdienst.ordner_lesen(klient))
            db.commit()
            db.refresh(konto)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    logger.warning("Folder %s was deleted with %s message(s).", pfad, anzahl)
    return anzahl


def umbenennen(db: Session, konto: Konto, ordner: Ordner, name: str) -> Ordner:
    """Einen Ordner beim Anbieter umbenennen.

    ⚠️ **``RENAME`` nimmt die Unterordner mit.** Das ist im IMAP-Protokoll so
    vorgesehen und richtig — aber es heißt, dass sich hier mehr ändert als die
    eine Zeile. Deshalb wird danach die ganze Ordnerliste neu gelesen statt
    ein Feld überschrieben.

    ⚠️ **Sonderordner nicht.** Ihre Rolle hängt bei manchen Servern am Namen;
    ein umbenannter „Papierkorb" wäre danach ein gewöhnlicher Ordner, und das
    Löschen einer Mail fände sein Ziel nicht mehr.
    """
    if ordner.rolle in GESCHUETZTE_ROLLEN:
        raise OrdnerFehler("ordner_geschuetzt_umbenennen", name=ordner.name)

    with HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            trenner = _trenner(klient)
            sauber = name_pruefen(name, trenner)
            if sauber == ordner.name:
                return ordner

            # Der Ordner bleibt, wo er ist - nur der letzte Teil des Pfades
            # wechselt. Verschieben ist eine andere Handlung.
            teile = ordner.pfad.split(trenner)
            neuer_pfad = trenner.join([*teile[:-1], sauber]) if len(teile) > 1 else sauber

            if any(o.pfad == neuer_pfad for o in konto.ordner):
                raise OrdnerFehler("ordner_gibt_es_hier_schon", name=sauber)

            try:
                klient.rename_folder(ordner.pfad, neuer_pfad)
            except Exception as fehler:  # noqa: BLE001
                raise OrdnerFehler(
                    "ordner_umbenennen_abgewiesen", grund=str(fehler)[:200]
                ) from fehler

            # ⚠️ **Die Unterordner ziehen mit, ihre Abonnements nicht**
            # (20.12.2026). ``RENAME`` nimmt bei Dovecot die Kinder mit, das
            # Abonnement bleibt am alten Pfad. Bis dahin abonnierte nexmail nur
            # den Ordner selbst; seine Unterordner fielen aus der Seitenleiste.
            # Umgezogen wird, was vorher abonniert war; die alten Einträge gehen.
            unter = ordner.pfad + trenner
            umzug = [(ordner.pfad, neuer_pfad)] + [
                (o.pfad, neuer_pfad + o.pfad[len(ordner.pfad):])
                for o in konto.ordner
                if o.pfad.startswith(unter) and o.abonniert
            ]
            for alt, neu in umzug:
                try:
                    klient.subscribe_folder(neu)
                except Exception as fehler:  # noqa: BLE001
                    logger.info("The renamed folder could not be subscribed: %s", fehler)
                try:
                    klient.unsubscribe_folder(alt)
                except Exception as fehler:  # noqa: BLE001
                    # Kein Abbruch: Ein Eintrag zu viel schadet nicht, der Pfad gibt es nicht mehr.
                    logger.info("The old folder name could not be unsubscribed: %s", fehler)

            kontendienst.ordner_uebernehmen(db, konto, imapdienst.ordner_lesen(klient))
            db.commit()
            db.refresh(konto)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    neuer = next((o for o in konto.ordner if o.pfad == neuer_pfad), None)
    if neuer is None:
        raise OrdnerFehler("ordner_umbenannt_aber_unsichtbar")
    logger.info("A folder was renamed.")
    return neuer


def rolle_zuweisen(db: Session, konto: Konto, ordner: Ordner, rolle: str) -> Ordner:
    """Einem Ordner von Hand sagen, was er ist.

    ``rolle`` ist eine aus ``ZUWEISBARE_ROLLEN``, oder leer fuer „wieder selbst
    erkennen". ``eigen`` ist eine echte Zuweisung: „das ist KEIN Papierkorb",
    auch wenn der Ordner so heisst.

    ⚠️ **Nichts davon geht zum Server.** IMAP kennt keinen Befehl, mit dem ein
    Client ein SPECIAL-USE-Kennzeichen setzt (``CREATE … USE`` gilt nur beim
    Anlegen, und kaum ein Server nimmt es an). Die Zuweisung lebt in nexmail,
    wie in jedem anderen Mailprogramm auch.

    ⚠️ **Je Rolle hoechstens EINE Zuweisung von Hand.** Wer einen zweiten
    Ordner zum Papierkorb macht, meint „der statt dem", nicht „beide"; der
    erste faellt auf die Erkennung zurueck.
    """
    if rolle and rolle not in kontendienst.ZUWEISBARE_ROLLEN:
        raise OrdnerFehler("ordner_rolle_unbekannt")
    if "posteingang" in (ordner.rolle, ordner.rolle_erkannt):
        raise OrdnerFehler("ordner_rolle_posteingang")

    besonders = rolle not in ("", "eigen")
    if besonders and not ordner.waehlbar:
        # Ein reiner Zwischenknoten nimmt keine Nachrichten auf; als
        # Papierkorb waere er ein Ziel, an dem jedes Loeschen scheitert.
        raise OrdnerFehler("ordner_rolle_nicht_waehlbar", name=ordner.name)

    from .wiedervorlage import ist_ordner as ist_wiedervorlage  # kreisfrei erst hier

    if besonders and ist_wiedervorlage(ordner.pfad, konto):
        # ⚠️ Was dort liegt, hat ein Mensch bewusst weggelegt. Als Papierkorb
        # oder Junk leerte das Aufraeumen es endgueltig.
        raise OrdnerFehler("ordner_rolle_wiedervorlage")

    alle = list(konto.ordner)
    if besonders:
        for anderer in alle:
            if anderer is not ordner and anderer.rolle_von_hand == rolle:
                anderer.rolle_von_hand = ""
    ordner.rolle_von_hand = rolle
    kontendienst.rollen_setzen(alle)
    db.commit()
    logger.info("A folder role was %s.", "assigned by hand" if rolle else "reset to detection")
    return ordner


__all__ = [
    "GESCHUETZTE_ROLLEN",
    "MAX_NAME",
    "OrdnerFehler",
    "anlegen",
    "entfernen",
    "name_pruefen",
    "rolle_zuweisen",
    "umbenennen",
]
