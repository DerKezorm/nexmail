"""Entwürfe — im Postfach, nicht nur im Browser.

⚠️ **Ein Entwurf, der nur im Browser lebt, ist kein Entwurf.** Er überlebt kein
geschlossenes Fenster, keinen Neustart und ist auf dem Telefon nie zu sehen.
Wer eine halbe Mail zurücklässt und sie abends auf dem Sofa weiterschreiben
will, findet nichts. Deshalb geht jeder Entwurf denselben Weg wie eine
gesendete Mail: ``APPEND`` in den Entwurfsordner des Anbieters, danach
Abgleich in die eigene Datenbank.

Die Reihenfolge beim Ersetzen ist absichtlich so:

    1. neue Fassung **anlegen**
    2. alte Fassung wegwerfen
    3. Ordner abgleichen

⚠️ **Erst anlegen, dann wegwerfen.** Umgekehrt kostet ein Absturz dazwischen
den ganzen Text. So ist der schlimmste Fall eine Fassung zu viel — ärgerlich,
aber nichts ist weg.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Konto, Nachricht, Ordner
from . import abgleich, imap as imapdienst, konten as kontendienst
from .verfassen import Entwurf, bauen
from ..meldung import Meldung

logger = logging.getLogger("nexmail.entwuerfe")


class EntwurfFehler(Meldung, RuntimeError):
    """Etwas, das der Betreiber lesen soll — kein Programmfehler."""


class Fassung(NamedTuple):
    """Die abgelegte Fassung: ihre UID und die UIDVALIDITY, unter der sie gilt.

    ⚠️ Die Oberfläche gibt beides beim nächsten Speichern, Senden oder
    Verwerfen wieder mit (20.12.2026). Die UID allein meint nach einer neuen
    Nummerierung des Ordners eine andere Mail.
    """

    uid: int
    uidvalidity: int


def _neueste(db: Session, ordner: Ordner) -> Fassung:
    """Die höchste UID im Ordner samt dessen UIDVALIDITY, in einer Abfrage.

    Eine Abfrage, damit beides zur selben Nummerierung gehört, auch wenn der
    Takt den Ordner gleich danach neu aufbaut.
    """
    zeile = db.execute(
        select(func.max(Nachricht.uid), Ordner.uidvalidity)
        .select_from(Ordner)
        .outerjoin(Nachricht, Nachricht.ordner_id == Ordner.id)
        .where(Ordner.id == ordner.id)
        .group_by(Ordner.id)
    ).one_or_none()
    if zeile is None:
        return Fassung(0, 0)
    return Fassung(int(zeile[0] or 0), int(zeile[1] or 0))


def _ordner(konto: Konto) -> Ordner:
    ordner = next((o for o in konto.ordner if o.rolle == "entwuerfe"), None)
    if ordner is None:
        raise EntwurfFehler(
            "kein_entwurfsordner"
        )
    return ordner


def ablegen(
    db: Session, konto: Konto, entwurf: Entwurf, ersetzt_uid: int | None = None
) -> int:
    """Einen Entwurf im Postfach ablegen und die alte Fassung wegräumen.

    Gibt die UID der neuen Fassung zurück — die Oberfläche gibt sie beim
    nächsten Speichern als ``ersetzt_uid`` wieder mit, sonst sammeln sich
    Fassungen an.
    """
    return fassung_ablegen(db, konto, entwurf, ersetzt_uid).uid


def fassung_ablegen(
    db: Session,
    konto: Konto,
    entwurf: Entwurf,
    ersetzt_uid: int | None = None,
    ersetzt_uidvalidity: int = 0,
) -> Fassung:
    """Wie ``ablegen``, mit der UIDVALIDITY der neuen Fassung.

    ``ersetzt_uidvalidity`` ist die UIDVALIDITY, unter der die Oberfläche
    ``ersetzt_uid`` bekommen hat; 0 heißt unbekannt (ältere Oberfläche,
    iPhone-App).
    """
    ordner = _ordner(konto)
    roh, _ = bauen(entwurf)

    imap_pw, _ = kontendienst.passwoerter_lesen(konto)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            # ⚠️ ``\Draft`` ist das, woran jeder andere Client erkennt, dass
            # das kein fertiger Brief ist. Ohne die Kennzeichnung zeigt
            # Thunderbird einen Entwurf als gewoehnliche Nachricht und bietet
            # kein Weiterschreiben an.
            klient.append(ordner.pfad, roh, [rb"\Draft", rb"\Seen"], datetime.now(timezone.utc))

            if ersetzt_uid:
                _alte_fassung_wegwerfen(klient, db, ordner, ersetzt_uid, ersetzt_uidvalidity)

            abgleich.ordner_abgleichen(klient, db, konto, ordner)
            db.commit()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass

    # Die neue UID steht jetzt in der Datenbank - der Abgleich hat sie geholt.
    # Sie aus der APPEND-Antwort zu lesen waere schoener, aber laengst nicht
    # jeder Server schickt eine (das braucht UIDPLUS).
    neue = _neueste(db, ordner)
    logger.info("A draft was stored in the mailbox.")
    return neue


def _alte_fassung_wegwerfen(
    klient, db: Session, ordner: Ordner, uid: int, uidvalidity: int = 0
) -> None:
    """Die vorige Fassung entfernen — und scheitern, ohne alles mitzureißen.

    ⚠️ **Ein Fehler hier darf den Entwurf nicht kosten.** Die neue Fassung
    liegt zu diesem Zeitpunkt schon auf dem Server. Bleibt die alte stehen,
    sieht der Betreiber eine Fassung zu viel; wer hier abbricht, nimmt ihm
    stattdessen den gerade geschriebenen Text.

    ⚠️ **Die UID kommt aus dem Browser und gilt nur unter der UIDVALIDITY,
    unter der sie vergeben wurde** (20.12.2026). Hat der Server den
    Entwurfsordner inzwischen neu nummeriert (Ordner neu angelegt, Umzug beim
    Anbieter), meint dieselbe UID eine andere Mail, und das ``EXPUNGE``
    löschte sie endgültig. Deshalb wird nur weggeworfen, wenn die UIDVALIDITY
    des Servers die der Datenbank ist, die Datenbank die UID in diesem Ordner
    kennt und, sofern die Oberfläche sie mitgibt, die UIDVALIDITY, unter der
    sie die UID bekam, noch gilt. Das Letzte fängt den Fall, dass der Takt den
    Ordner schon neu aufgebaut hat, während das Fenster offen stand. Sonst
    bleibt die alte Fassung liegen: eine zu viel, aber nichts Fremdes weg.
    """
    try:
        zustand = klient.select_folder(ordner.pfad)
        gueltigkeit = int((zustand or {}).get(b"UIDVALIDITY", 0) or 0)
        if (
            not ordner.uidvalidity
            or gueltigkeit != ordner.uidvalidity
            or (uidvalidity and uidvalidity != ordner.uidvalidity)
        ):
            logger.info("The drafts folder was renumbered; the previous draft version stays.")
            return
        bekannt = db.scalar(
            select(Nachricht.id).where(Nachricht.ordner_id == ordner.id, Nachricht.uid == uid)
        )
        if bekannt is None:
            logger.info("The previous draft version is unknown here; it stays.")
            return
        klient.add_flags([uid], [rb"\Deleted"])
        try:
            klient.uid_expunge([uid])
        except Exception:  # noqa: BLE001
            logger.info("Server has no UID EXPUNGE; the old draft stays flagged as deleted.")
    except Exception as fehler:  # noqa: BLE001
        logger.warning("The previous draft version could not be removed: %s", fehler)


def roh_ablegen(db: Session, konto: Konto, roh: bytes) -> Fassung:
    """Eine fertig gebaute Mail als Entwurf ablegen.

    Der Weg fuer den abgebrochenen geplanten Versand: Die Bytes liegen schon
    fertig im Ausgang. Sie zu zerlegen und neu zu bauen koennte nur verlieren
    (Anhaenge, Kodierungen, Kette) — nie gewinnen.

    Gibt wie ``fassung_ablegen`` die abgelegte Fassung zurueck — der Abbruch
    reicht sie an die Oberflaeche weiter, damit das wieder geoeffnete Fenster
    an dieser Fassung haengt und sie beim Senden oder Speichern ersetzt wird,
    statt fuer immer liegen zu bleiben.
    """
    ordner = _ordner(konto)
    imap_pw, _ = kontendienst.passwoerter_lesen(konto)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            # ⚠️ ``\Draft`` wie beim gewoehnlichen Ablegen - siehe oben: Ohne
            # die Kennzeichnung bietet kein anderer Client Weiterschreiben an.
            klient.append(ordner.pfad, roh, [rb"\Draft", rb"\Seen"], datetime.now(timezone.utc))
            abgleich.ordner_abgleichen(klient, db, konto, ordner)
            db.commit()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass
    # Wie in ``ablegen``: Die UID steht nach dem Abgleich in der Datenbank —
    # die APPEND-Antwort traegt sie nur bei Servern mit UIDPLUS.
    neue = _neueste(db, ordner)
    logger.info("A cancelled outgoing message was stored as a draft.")
    return neue


def wegwerfen(db: Session, konto: Konto, uid: int, uidvalidity: int = 0) -> None:
    """Einen Entwurf endgültig entfernen — beim Senden oder beim Verwerfen.

    ⚠️ **Das gehört ans Ende eines erfolgreichen Versands.** Sonst steht die
    Mail zweimal im Postfach: einmal in „Gesendet" und einmal als Entwurf, den
    niemand mehr braucht.
    """
    ordner = _ordner(konto)
    imap_pw, _ = kontendienst.passwoerter_lesen(konto)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            _alte_fassung_wegwerfen(klient, db, ordner, uid, uidvalidity)
            abgleich.ordner_abgleichen(klient, db, konto, ordner)
            db.commit()
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass


__all__ = ["EntwurfFehler", "Fassung", "ablegen", "fassung_ablegen", "roh_ablegen", "wegwerfen"]
