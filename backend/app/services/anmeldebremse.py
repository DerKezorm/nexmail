"""Die Bremse an jeder Tuer, hinter der ein Geheimnis geprueft wird.

Ohne sie kann eine Maschine Passwoerter durchprobieren, so schnell die
Verbindung hergibt. Seit konten 0.3.4 zaehlt das Kontenmodul an seinen Tueren selbst (Anmeldung, Bestaetigen mit
Passwort, Code des zweiten Faktors, Links per Mail, „Passwort vergessen?“); hier bleiben nexmails uebrige Tueren
(Links mit Schluessel, Einrichtung, Kopplung …) und ``ModulTuer`` fuer eigene Routen an einer Tuer des Moduls.
Urspruenglich waren es drei Tueren:

1. ``/api/auth/anmelden`` - das nexmail-Passwort.
2. ``/api/auth/code`` - der sechsstellige TOTP-Code. **Die wichtigste von
   allen**: Sechs Stellen sind eine Million Moeglichkeiten, und ohne Bremse
   ist das in Minuten durchprobiert.
3. ``/api/auth/wiederherstellung`` - die Wiederherstellungscodes.

⚠️ **Hier wird nicht geschlafen.** Der naheliegende Bau waere, die Antwort um
ein paar Sekunden zu verzoegern. Das waere ein neues Loch: nexmail faehrt mit
einem Arbeitsprozess, und vierzig gleichzeitige Anfragen, die alle acht
Sekunden schlafen, legen den Dienst lahm - ohne ein einziges Passwort zu
raten. Stattdessen sofort 429 mit ``Retry-After``. Fuer den Menschen davor ist
das dasselbe ("warte kurz"), fuer die Maschine auch - nur kostet es nichts.

⚠️ **Der Merkposten liegt im Arbeitsspeicher.** In der Datenbank waere er
schlimmer, nicht besser: Jeder Fehlversuch loeste dann einen Schreibzugriff
aus, den **jeder ohne Anmeldung** ausloesen kann - also genau der Hebel, den
die Bremse verhindern soll. Der Preis ist, dass ein Neustart die Zaehler
vergisst; Neustarts sind selten und liegen nicht in der Hand des Angreifers.

Uebernommen aus ``nexview/backend/app/services/anmeldebremse.py`` samt
Begruendungen - dort hat sich der Aufbau bewaehrt.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import time
from collections import deque
from dataclasses import dataclass, field

from fastapi import HTTPException, Request, status

from ..config import get_settings

logger = logging.getLogger("nexmail.anmeldebremse")

#: Die ersten Versuche kosten nichts - ein Mensch vertippt sich.
FREI_VERSUCHE = 3

#: Ab dem vierten Fehlversuch verdoppelt sich die Wartezeit: 1, 2, 4, 8 …
WARTE_BASIS_SEKUNDEN = 1.0
WARTE_MAX_SEKUNDEN = 60.0

#: Ab hier ist Schluss, und zwar fuer eine Viertelstunde. Sie geht **von
#: selbst** wieder auf: Eine Sperre, die den Betreiber braucht, sperrt in der
#: Praxis den Betreiber aus.
SPERRE_AB_VERSUCH = 10
SPERRE_SEKUNDEN = 900.0

#: Wer eine Stunde nichts falsch macht, faengt bei null an. Sonst summieren
#: sich Vertipper ueber Wochen zu einer Sperre.
GEDAECHTNIS_SEKUNDEN = 3600.0


@dataclass
class _Zaehler:
    versuche: int = 0
    zuletzt: float = 0.0
    frei_ab: float = 0.0


_zaehler: dict[str, _Zaehler] = {}


def _jetzt() -> float:
    return time.monotonic()


def _aufraeumen(jetzt: float) -> None:
    """Vergessene Zaehler wegwerfen, damit die Ablage nicht endlos waechst."""
    if len(_zaehler) < 512:
        return
    alt = [k for k, z in _zaehler.items() if jetzt - z.zuletzt > GEDAECHTNIS_SEKUNDEN]
    for k in alt:
        _zaehler.pop(k, None)


def adresse_von(request: Request) -> str:
    """Die Adresse des Anfragenden - oder nichts.

    ⚠️ **Es wird nicht geraten.** Ohne ``NEXMAIL_CLIENT_IP`` gibt diese
    Funktion einen leeren Wert zurueck, und dann zaehlt die Bremse nur nach
    Konto. Der Grund: Hinter einem Proxy sehen alle Anfragen aus wie dieselbe
    Adresse. Eine Sperre nach Adresse wuerde dort beim ersten Vertipper den
    ganzen Haushalt aussperren.
    """
    einstellungen = get_settings()
    if not einstellungen.client_ip:
        return ""

    if einstellungen.client_ip == "direct":
        return request.client.host if request.client else ""

    kette = request.headers.get("x-forwarded-for", "")
    if not kette:
        return request.client.host if request.client else ""

    # Von rechts zaehlen: Das rechteste Glied hat der naechste Proxy
    # angehaengt, dem wir vertrauen. Wie viele davon uns gehoeren, sagt die
    # Einstellung - alles links davon kann der Anfragende selbst erfunden haben.
    glieder = [t.strip() for t in kette.split(",") if t.strip()]
    tiefe = einstellungen.anzahl_proxys()
    if len(glieder) < tiefe:
        return ""
    kandidat = glieder[-tiefe] if tiefe <= len(glieder) else glieder[0]
    try:
        return str(ipaddress.ip_address(kandidat))
    except ValueError:
        return ""


@dataclass
class Torwaechter:
    """Ein Vorgang an einer Tuer. ``fehlgeschlagen()`` bei falschem Geheimnis."""

    schluessel: list[str] = field(default_factory=list)

    def fehlgeschlagen(self) -> None:
        jetzt = _jetzt()
        for k in self.schluessel:
            z = _zaehler.setdefault(k, _Zaehler())
            if jetzt - z.zuletzt > GEDAECHTNIS_SEKUNDEN:
                z.versuche = 0
            z.versuche += 1
            z.zuletzt = jetzt
            if z.versuche >= SPERRE_AB_VERSUCH:
                z.frei_ab = jetzt + SPERRE_SEKUNDEN
            elif z.versuche > FREI_VERSUCHE:
                warte = min(
                    WARTE_MAX_SEKUNDEN,
                    WARTE_BASIS_SEKUNDEN * (2 ** (z.versuche - FREI_VERSUCHE - 1)),
                )
                z.frei_ab = jetzt + warte

    def geschafft(self) -> None:
        for k in self.schluessel:
            _zaehler.pop(k, None)


def torwaechter(request: Request, tuer: str, kennung: str) -> Torwaechter:
    """Pruefen, ob gerade angeklopft werden darf - sonst 429.

    Gezaehlt wird nach Konto **und**, sofern bekannt, nach Adresse. Beide
    Zaehler sperren unabhaengig voneinander.
    """
    jetzt = _jetzt()
    _aufraeumen(jetzt)

    schluessel = [f"{tuer}:konto:{kennung.lower()}"]
    adresse = adresse_von(request)
    if adresse:
        schluessel.append(f"{tuer}:adresse:{adresse}")

    for k in schluessel:
        z = _zaehler.get(k)
        if z is not None and z.frei_ab > jetzt:
            rest = math.ceil(z.frei_ab - jetzt)
            logger.info("Rate limit hit at %s (%s attempts, %s s left).", tuer, z.versuche, rest)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="zu_viele_versuche",
                headers={"Retry-After": str(rest)},
            )

    return Torwaechter(schluessel=schluessel)


class ModulTuer:
    """Eine Tuer des Kontenmoduls (konten 0.3.4: ``confirm``, ``code``, ``mail``, ``forgot``), die eine eigene Route
    nexmails prueft (eigenes Passwort beim Betreiber-Uebergeben, beim neuen Passwort, beim Verknuepfen). Zaehlt an
    denselben Schluesseln wie das Modul (``brake.door_key``), damit nichts doppelt und nichts an zwei Stellen zaehlt.
    Wie ``torwaechter``: 429 ``zu_viele_versuche`` mit ``Retry-After``; der Versuch zaehlt schon beim Anlegen,
    ``geschafft`` nimmt ihn zurueck."""

    def __init__(self, tuer: str, was: object) -> None:
        from ..vendor.nexkonten import brake

        self.schluessel = (brake.door_key(tuer, was),)
        warten = brake.BRAKE.claim(self.schluessel)
        if warten > 0:
            rest = math.ceil(warten)
            logger.info("Rate limit hit at %s (%s s left).", tuer, rest)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="zu_viele_versuche",
                headers={"Retry-After": str(rest)},
            )

    def fehlgeschlagen(self) -> None:
        """Schon beim Anlegen gezaehlt."""

    def geschafft(self) -> None:
        from ..vendor.nexkonten import brake

        brake.BRAKE.succeeded(self.schluessel)


def bestaetigen(konto_id: object) -> ModulTuer:
    """Ein Passwort, das eine Aenderung bestaetigt (``confirm:<Konto>``), in einer Route, die es selbst prueft."""
    return ModulTuer("confirm", konto_id)


# --- Aufrufe nach draussen: je Stunde ----------------------------------------- #
#
# ⚠️ **Eine eigene Grenze, nicht die der Anmeldung** (20.12.2026). Die KI-Aufrufe, der Webhook, nextasks, nextime und
# das Abmelden mit einem Klick zaehlten an ``torwaechter`` wie falsche Passwoerter: drei frei, dann Wartezeit, nach
# zehn eine Viertelstunde Sperre. Gezaehlt werden soll dort jeder Aufruf, auch der gelungene (er ist der, der
# hinausgeht und kostet), aber nicht mit den Zahlen fuer das Raten eines Geheimnisses: Wer fuenfmal hintereinander
# umformulierte, stand vor „zu viele Versuche“. Hier zaehlt ein gleitendes Fenster je Benutzer und Stunde, die Grenze
# steht in ``config.py`` (``NEXMAIL_KI_JE_STUNDE``, ``NEXMAIL_FREMDAUFRUFE_JE_STUNDE``).

_STUNDE = 3600.0
_aufrufe: dict[str, deque[float]] = {}


def je_stunde(tuer: str, kennung: str, grenze: int) -> None:
    """Einen Aufruf zaehlen, oder 429 ``zu_oft_in_der_stunde`` mit ``Retry-After`` und den Minuten bis zum naechsten.

    Gezaehlt wird schon beim Anklopfen: Auch ein gescheiterter Aufruf ist hinausgegangen."""
    jetzt = _jetzt()
    if len(_aufrufe) >= 512:
        for k in [k for k, z in _aufrufe.items() if not z or jetzt - z[-1] > _STUNDE]:
            _aufrufe.pop(k, None)
    zeiten = _aufrufe.setdefault(f"{tuer}:konto:{kennung.lower()}", deque())
    while zeiten and jetzt - zeiten[0] >= _STUNDE:
        zeiten.popleft()
    if len(zeiten) >= grenze:
        rest = max(1, math.ceil(_STUNDE - (jetzt - zeiten[0])))
        logger.info("Hourly limit hit at %s (%s calls, %s s left).", tuer, len(zeiten), rest)
        from ..meldung import MeldungHttp

        raise MeldungHttp(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "zu_oft_in_der_stunde",
            werte={"minuten": math.ceil(rest / 60)},
            headers={"Retry-After": str(rest)},
        )
    zeiten.append(jetzt)


def ki_aufruf(tuer: str, kennung: str) -> None:
    """Ein Aufruf eines KI-Dienstes (``NEXMAIL_KI_JE_STUNDE``)."""
    je_stunde(tuer, kennung, get_settings().ki_je_stunde)


def fremdaufruf(tuer: str, kennung: str) -> None:
    """Ein anderer Aufruf an eine fremde Adresse (``NEXMAIL_FREMDAUFRUFE_JE_STUNDE``)."""
    je_stunde(tuer, kennung, get_settings().fremdaufrufe_je_stunde)


def zuruecksetzen() -> None:
    """Nur fuer Tests - der Merkposten ist prozessweit (auch der des Kontenmoduls an der Anmeldung)."""
    from ..vendor.nexkonten import brake

    _zaehler.clear()
    _aufrufe.clear()
    brake.BRAKE.forget()


# --- Anmeldung ueber einen Anbieter ------------------------------------------ #
#
# ⚠️ **Je Absender, wie bei der Passwort-Anmeldung**:
# gezaehlt nach der Adresse aus ``adresse_von``. Ohne ``NEXMAIL_CLIENT_IP``
# kennt nexmail keinen Absender, und dann zaehlt hier nichts: Eine Zaehlung
# ohne Absender hielte jeden auf, und genau damit liesse sich jeder aussperren.
# Ein Konto gibt es an dieser Tuer noch nicht.
#
# ⚠️ **Gefuettert wird die Bremse nur von Rueckkehrern mit gueltigem
# Anlauf-Cookie** (``routers/oidc``). Sonst sperrte jeder mit ``?error=``,
# einem erfundenen Kurznamen oder Muell die anderen hinter demselben Proxy aus.


def _oidc_schluessel(request: Request) -> str:
    adresse = adresse_von(request)
    return f"oidc:adresse:{adresse}" if adresse else ""


def oidc_wartet(request: Request) -> bool:
    """Ob dieser Absender gerade an Start und Rueckkehr aufgehalten wird."""
    schluessel = _oidc_schluessel(request)
    if not schluessel:
        return False
    jetzt = _jetzt()
    _aufraeumen(jetzt)
    z = _zaehler.get(schluessel)
    return z is not None and z.frei_ab > jetzt


def oidc_fehlschlag(request: Request) -> None:
    """Ein gescheiterter Rueckweg dieses Absenders (mit gueltigem Anlauf)."""
    schluessel = _oidc_schluessel(request)
    if schluessel:
        Torwaechter(schluessel=[schluessel]).fehlgeschlagen()
