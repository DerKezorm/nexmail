"""Wann ein Postfach als „Anmeldung abgewiesen" gilt, und wann wieder versucht wird.

Am 01.12.2026 hatte All-Inkl eine Störung von rund einer halben Stunde. Erst
antwortete der Server nicht, dann lehnte er Verbindungen ab, und zwischendurch
wies er die Anmeldung ab, bei allen Postfächern zugleich und mit richtigen
Passwörtern. nexmail setzte bei der ersten Absage den roten Banner
„Benutzername oder Passwort abgewiesen", und zwar an jedem Postfach auf diesem
Server. Der Betreiber sucht dann bei seinen Passwörtern, die stimmen.

Drei Regeln, nach dem Vorbild von nextime 0.5.3:

* **Erst drei Absagen in Folge setzen die Marke.** Bis dahin versucht es der
  Takt wie gewohnt alle paar Minuten. Eine gelungene Anmeldung fängt die
  Zählung von vorn an. Absagen in kürzerem Abstand als ``MIN_ABSTAND`` zählen
  einmal: Takt, App und ein Klick können in derselben Minute anfragen, und
  das ist eine Runde, nicht drei.
* **Scheitern mehrere Postfächer auf demselben Server, ist es der Server.**
  Eine Absage zählt dann nicht, solange ein ANDERES Postfach auf diesem
  Server zuletzt ebenfalls gescheitert ist (abgewiesen, abgelehnt, keine
  Antwort) und das nicht länger als ``STOERUNG_FENSTER`` her ist. Es bleibt
  bei „gerade nicht erreichbar" und dem nächsten Takt.
  ⚠️ **Die Ausrede gilt nicht ewig.** Zwei Postfächer mit wirklich falschem
  Passwort auf demselben Server sähen füreinander genauso aus. Dauert eine
  Reihe von Absagen länger als ``STOERUNG_HOECHSTENS``, zählt sie trotzdem.
* **Ein gestörter Server bekommt Pausen, für alle seine Postfächer gemeinsam**
  (``SERVER_PAUSEN``: 5, 15, 30, 60 Minuten). Danach fragt genau ein Postfach
  (das erste, das der Takt erreicht); gelingt es, ist die Pause weg, sonst
  wird sie länger. ⚠️ Ein Server, der gerade sperrt, weil er zu viele
  Anmeldungen sah, wird sonst von jedem Postfach alle zwei Minuten weiter
  angestoßen, und die Sperre verlängert sich.
* **Ein markiertes Postfach versucht der Takt nur noch selten**
  (``NEUVERSUCH_MARKIERT``: nach 1, 3, 6, 12 Stunden, danach täglich).
  Gelingt es, verschwindet die Marke von selbst. ⚠️ **Selten, nicht alle zwei
  Minuten:** Ein Server, der ein falsches Passwort im Minutentakt sieht,
  sperrt den Absender (fail2ban und Verwandte). Bis 0.36.2 versuchte es der
  Takt bei jedem Lauf weiter.

⚠️ **Alles hier lebt im Arbeitsspeicher, mit Absicht.** Nach einem Neustart
ist nichts gemerkt, also versucht der erste Takt jedes markierte Postfach
einmal. So erholen sich Postfächer, die vor einem Update markiert wurden, ohne
dass jemand etwas tut. Die Marke selbst (``Konto.stoerung``) steht in der
Datenbank und bleibt, bis eine Anmeldung gelingt.

⚠️ **Eine abgelaufene Zustimmung (OAuth) zählt sofort.** Dort hat der
Anbieter ``invalid_grant`` gesagt, und kein Neuversuch ändert das
(``Verbindungsfehler.endgueltig``).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from sqlalchemy.orm import Session

from ..models import Konto
from . import imap as imapdienst

logger = logging.getLogger("nexmail.abgleich")

#: So viele Absagen in Folge, bis die Marke gesetzt wird.
SCHWELLE = 3
#: Absagen in kürzerem Abstand gehören zu derselben Runde.
MIN_ABSTAND = 60.0
#: Wie lange der Fehlschlag eines anderen Postfachs auf demselben Server als
#: Hinweis auf eine Störung des Servers gilt.
STOERUNG_FENSTER = 15 * 60.0
#: Länger entschuldigt eine Störung des Servers eine Reihe von Absagen nicht.
#: ⚠️ Länger als die längste Pause des Servers: Sonst zählten die Proben
#: nach den Pausen eine Störung doch noch als falsches Passwort.
STOERUNG_HOECHSTENS = 3 * 60 * 60.0
#: Die Pausen eines gestörten Servers, für alle seine Postfächer gemeinsam.
SERVER_PAUSEN = (5 * 60.0, 15 * 60.0, 30 * 60.0, 60 * 60.0)
#: So selten versucht der Takt ein markiertes Postfach, wachsend.
NEUVERSUCH_MARKIERT = (60 * 60.0, 3 * 60 * 60.0, 6 * 60 * 60.0, 12 * 60 * 60.0, 24 * 60 * 60.0)

IMAP = "imap"
SMTP = "smtp"

#: Austauschbar für Tests.
uhr = time.monotonic


@dataclass
class _Reihe:
    anzahl: int = 0
    beginn: float = 0.0
    zuletzt: float = 0.0


_schloss = threading.Lock()
#: (Konto, Weg) -> laufende Reihe von Absagen.
_reihen: dict[tuple[str, str], _Reihe] = {}
#: Server -> {Konto: Zeitpunkt des letzten Fehlschlags}. Ein Erfolg nimmt das
#: Konto wieder heraus.
_server: dict[str, dict[str, float]] = {}
#: Konto -> (wann der Takt ein markiertes Postfach zuletzt versucht hat, Stufe).
_versucht: dict[str, tuple[float, int]] = {}
#: Server -> (Stufe in ``SERVER_PAUSEN``, bis wann pausiert wird).
_pausen: dict[str, tuple[int, float]] = {}


def zuruecksetzen() -> None:
    """Alles vergessen, wie nach einem Neustart."""
    with _schloss:
        _reihen.clear()
        _server.clear()
        _versucht.clear()
        _pausen.clear()


def _servername(konto: Konto, weg: str) -> str:
    return ((konto.smtp_server if weg == SMTP else konto.imap_server) or "").strip().lower()


def _stoerung_des_servers(server: str, konto_id: str, jetzt: float) -> bool:
    """Ist ein ANDERES Postfach auf diesem Server gerade gescheitert, oder pausiert er noch?"""
    if not server:
        return False
    if server in _pausen:
        return True
    return any(
        k != konto_id and jetzt - zeit <= STOERUNG_FENSTER
        for k, zeit in _server.get(server, {}).items()
    )


def melden(db: Session, konto: Konto, art: str, weg: str = IMAP, *, endgueltig: bool = False) -> None:
    """Das Ergebnis einer Anmeldung festhalten.

    ``art`` ist leer bei Erfolg, sonst ``imap.Fehlerart``.
    """
    jetzt = uhr()
    server = _servername(konto, weg)
    schluessel = (konto.id, weg)
    neu: str | None = None  # None: Marke bleibt, wie sie ist

    with _schloss:
        if art == "":
            _reihen.pop(schluessel, None)
            if server:
                _server.get(server, {}).pop(konto.id, None)
                if server in _pausen:
                    _pausen.pop(server)
                    logger.info("The mail server answers again; its pause is over.")
            # ⚠️ **Nur der Posteingang räumt die Marke weg**, wie bis 0.36.2.
            # Ein gelungener Versand beweist das Passwort des Postausgangs,
            # nicht das des Posteingangs.
            if weg == IMAP:
                _versucht.pop(konto.id, None)
                neu = ""
        else:
            stoerung = _stoerung_des_servers(server, konto.id, jetzt)
            if server:
                _server.setdefault(server, {})[konto.id] = jetzt
                # Die erste Pause beginnt mit dem zweiten Postfach, das
                # scheitert. Spätere verlängert die Probe selbst
                # (``von_selbst_faellig``), nicht jeder Fehlschlag.
                if stoerung and server not in _pausen:
                    _pausen[server] = (0, jetzt + SERVER_PAUSEN[0])
                    logger.info(
                        "Several mailboxes on the same server fail; it is left alone for %d minutes.",
                        SERVER_PAUSEN[0] // 60,
                    )
            if art == imapdienst.Fehlerart.ANMELDUNG:
                if endgueltig:
                    neu = "anmeldung"
                else:
                    reihe = _reihen.setdefault(schluessel, _Reihe(beginn=jetzt))
                    if reihe.anzahl == 0 or jetzt - reihe.zuletzt >= MIN_ABSTAND:
                        reihe.anzahl += 1
                        reihe.zuletzt = jetzt
                    entschuldigt = stoerung and jetzt - reihe.beginn < STOERUNG_HOECHSTENS
                    if entschuldigt:
                        logger.info(
                            "Sign-in was rejected while other mailboxes on the same server fail too; "
                            "treated as a disturbance of the server, not as a wrong password."
                        )
                    elif reihe.anzahl >= SCHWELLE:
                        neu = "anmeldung"
                    else:
                        logger.info(
                            "Sign-in was rejected (%s of %s in a row); trying again with the next round.",
                            reihe.anzahl,
                            SCHWELLE,
                        )
            # Unerreichbar, Zeitgrenze, TLS: vorübergehend. Eine bestehende
            # Marke bleibt stehen, bis eine Anmeldung GELINGT; sonst löscht ein
            # kurzer Netzausfall die Meldung, die zum neuen Passwort führen soll.

    if neu is not None and konto.stoerung != neu:
        konto.stoerung = neu
        db.commit()
        if neu:
            logger.warning("Sign-in to the mailbox was rejected; the account is flagged.")
        else:
            logger.info("Sign-in to the mailbox works again; the flag was cleared.")


def fehler_melden(db: Session, konto: Konto, fehler: imapdienst.Verbindungsfehler, weg: str = IMAP) -> None:
    melden(db, konto, fehler.art, weg, endgueltig=fehler.endgueltig)


def von_selbst_faellig(konto: Konto) -> bool:
    """Darf der Takt (oder die IDLE-Wache) dieses Postfach jetzt versuchen?

    Erst die Pause des Servers (für alle seine Postfächer gemeinsam), dann die
    Marke des Postfachs. Ein markiertes nach ``NEUVERSUCH_MARKIERT``; nach
    einem Neustart sofort einmal. Wer selbst auf „Aktualisieren" klickt,
    fragt hier nicht: Das ist eine Entscheidung eines Menschen, kein
    Dauerfeuer.
    """
    jetzt = uhr()
    server = _servername(konto, IMAP)
    with _schloss:
        pause = _pausen.get(server)
        if pause is not None and jetzt < pause[1]:
            return False
        markiert = konto.stoerung == "anmeldung"
        if markiert:
            vorher = _versucht.get(konto.id)
            if vorher is not None:
                zuletzt, stufe = vorher
                if jetzt - zuletzt < NEUVERSUCH_MARKIERT[stufe]:
                    return False
                stufe = min(stufe + 1, len(NEUVERSUCH_MARKIERT) - 1)
            else:
                stufe = 0
            _versucht[konto.id] = (jetzt, stufe)
        if pause is not None:
            # ⚠️ **Genau ein Postfach fragt nach der Pause.** Die nächste Pause
            # steht schon, bevor es fragt; die übrigen Postfächer desselben
            # Servers warten sie ab. Gelingt die Probe, räumt ``melden`` sie weg.
            stufe = min(pause[0] + 1, len(SERVER_PAUSEN) - 1)
            _pausen[server] = (stufe, jetzt + SERVER_PAUSEN[stufe])
            logger.info("Asking the paused mail server again with one mailbox.")
    if not markiert:
        return True
    logger.info("Trying a flagged mailbox again; the next try waits longer.")
    return True


def server_pausiert(konto: Konto) -> bool:
    """Ruht der Server dieses Postfachs gerade? Nur nachsehen, nichts verbrauchen.

    Für die IDLE-Wache: Sie hält sich an die Pause, fragt aber nie selbst als
    Probe; das tut der Takt."""
    with _schloss:
        pause = _pausen.get(_servername(konto, IMAP))
        return pause is not None and uhr() < pause[1]


def wartet_auf_anmeldung(konto: Konto) -> bool:
    """Wartet die Wache bei diesem Postfach auf den Beweis einer Anmeldung? Nichts verbrauchen.

    Wahr, wenn das Postfach markiert ist, eine Reihe von Absagen läuft, es auf
    seinem Server als gescheitert gilt oder für den Server eine Pause steht
    (auch eine abgelaufene, die noch niemand weggeräumt hat). Für den
    Abgleich: Dann darf er keine geparkte Leitung leihen, denn nur eine
    frische Anmeldung räumt das weg (``melden`` mit leerer ``art``).
    """
    server = _servername(konto, IMAP)
    with _schloss:
        return (
            konto.stoerung == "anmeldung"
            or (konto.id, IMAP) in _reihen
            or konto.id in _server.get(server, {})
            or server in _pausen
        )


def vergessen(konto_id: str) -> None:
    """Neue Zugangsdaten: die laufenden Reihen und der Stundenabstand gelten nicht mehr."""
    with _schloss:
        _reihen.pop((konto_id, IMAP), None)
        _reihen.pop((konto_id, SMTP), None)
        _versucht.pop(konto_id, None)
        for konten in _server.values():
            konten.pop(konto_id, None)
