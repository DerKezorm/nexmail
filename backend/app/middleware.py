"""Middleware: Unterpfad abstreifen, Oberflaeche packen, Sicherheitskopfzeilen setzen, Rümpfe begrenzen."""

from __future__ import annotations

import functools
import logging
import re
import time
import uuid
from collections.abc import Callable
from typing import Any

from starlette.middleware.gzip import GZipMiddleware

from .config import get_settings

logger = logging.getLogger("nexmail.anfrage")


class OberflaechePackenMiddleware:
    """Packt die gebaute Oberflaeche, aber **nicht** die Schnittstelle.

    ⚠️ **Der ganze Gewinn liegt in den statischen Dateien.** Gemessen am
    03.09.2026: Der Einstieg wiegt 1.134.849 Byte roh und 342.188 gepackt, also
    70 Prozent weniger. Bei einer Erstinstallation ohne Reverse Proxy ging das
    bisher ungepackt hinaus - der Server setzt selbst keine Packung, und die
    ``docker-compose.yml`` stellt keinen Proxy davor.

    ⚠️ **Die API bleibt bewusst ungepackt.** Gepackte Antworten sind die
    Voraussetzung fuer BREACH: Wer eine Eingabe steuert, die zusammen mit einem
    Geheimnis in derselben Antwort landet, kann das Geheimnis an der Laenge
    ablesen. Bei einem Mailclient steuert ein Fremder die Eingabe muehelos, er
    schickt einfach eine Mail mit dem Betreff seiner Wahl. Ein Geheimnis im
    Rumpf gibt es heute nicht (die Sitzung liegt in einem HttpOnly-Cookie),
    aber der Gewinn waere ohnehin klein: Eine Listenantwort sind gemessen
    36 kB. Also die Klasse gar nicht erst aufmachen.

    ⚠️ **Der Pfad ist hier schon ohne Unterpfad.** ``BasisPfadMiddleware``
    haengt weiter aussen und hat ihn abgestreift, bevor diese Middleware ihn
    sieht - sonst traefe ``/api`` unter einem Vorbau nie zu, und die
    Schnittstelle waere doch gepackt.
    """

    def __init__(self, app: Any, mindestgroesse: int = 1000) -> None:
        self._durchreichen = app
        self._packend = GZipMiddleware(app, minimum_size=mindestgroesse)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("path", "").startswith("/api"):
            await self._durchreichen(scope, receive, send)
            return
        await self._packend(scope, receive, send)



class BasisPfadMiddleware:
    """Streift den Unterpfad (``NEXMAIL_URL_BASE``) vom Anfragepfad.

    Damit beantwortet nexmail jede Adresse **doppelt**: mit Vorbau
    (``/nexmail/api/health``) und ohne (``/api/health``). Beides ist noetig:

    * Ein **durchreichender** Proxy schickt die Anfrage mitsamt Vorbau weiter -
      der Normalfall.
    * Ein **abschneidender** Proxy entfernt ihn vorher. Und der
      Docker-Healthcheck ruft ohnehin direkt an der Wurzel an.

    Es wird nur der Pfad umgeschrieben, sonst nichts: Routing, Rechte und
    Protokoll sehen die Anfrage anschliessend so, als waere sie an der Wurzel
    angekommen. Ein Pfad, der den Vorbau nur scheinbar traegt
    (``/nexmailfoo``), bleibt unangetastet.

    Uebernommen aus ``nexview/backend/app/middleware.py``.
    """

    def __init__(self, app: Any, basis: str) -> None:
        self.app = app
        self.basis = basis.rstrip("/")
        self._praefix = self.basis + "/"
        self._basis_roh = self.basis.encode("latin-1")

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] in ("http", "websocket") and self.basis:
            pfad = scope.get("path", "")
            neu = None
            if pfad == self.basis:
                neu = "/"
            elif pfad.startswith(self._praefix):
                neu = pfad[len(self.basis) :]
            if neu is not None:
                scope["path"] = neu
                # ``raw_path`` ist die unentschluesselte Urfassung; wo sie
                # vorliegt, muss sie denselben Schnitt bekommen, sonst zeigen
                # zwei Felder desselben Scopes auf verschiedene Adressen.
                roh = scope.get("raw_path")
                if isinstance(roh, bytes) and roh.startswith(self._basis_roh):
                    scope["raw_path"] = roh[len(self._basis_roh) :] or b"/"
        await self.app(scope, receive, send)


class SicherheitskopfMiddleware:
    """Kopfzeilen, die an jede Antwort gehoeren.

    ⚠️ **Die Inhaltsregeln sind streng, und das ist bei einem Mail-Client
    keine Kuer.** Der Lesebereich zeigt fremdes HTML; alles, was dort trotz
    Bereinigung durchkaeme, soll wenigstens hier auflaufen. ``frame-src``
    bleibt offen fuer den eigenen abgeschotteten Rahmen (``srcdoc``), der
    zaehlt als ``'self'``.
    """

    def __init__(self, app: Any) -> None:
        self.app = app
        self.regeln = "; ".join(
            [
                "default-src 'self'",
                "base-uri 'self'",
                "object-src 'none'",
                # ⚠️ **'self', nicht 'none'.** Die Druckseite laeuft in einem
                # unsichtbaren Rahmen der App selbst - mit 'none' blockierte
                # der Browser genau diesen Rahmen, und gedruckt wurde eine
                # leere Seite (02.09.2026). Gegen Clickjacking zaehlt, dass
                # FREMDE Seiten nexmail nicht einbetten koennen - und das
                # verhindert 'self' genauso.
                "frame-ancestors 'self'",
                "form-action 'self'",
                # Vite baut die Stile in eine Datei; 'unsafe-inline' braucht es
                # nur fuer die wenigen gesetzten style-Attribute der Oberflaeche.
                "style-src 'self' 'unsafe-inline'",
                "script-src 'self'",
                # data: fuer die QR-Codes und Inline-Bilder aus Nachrichten.
                "img-src 'self' data: blob:",
                # ⚠️ **``data:`` gehoert dazu.** Der Schriftsatz kommt als npm-Paket
                # mit und bringt einzelne Schnitte als eingebettete ``data:``-URI
                # mit. Ohne diese Erlaubnis verwirft der Browser sie stumm, und die
                # Oberflaeche faellt bei einzelnen Schnitten auf Systemschriften
                # zurueck — sichtbar nur, wenn man genau hinsieht. Am 01.09.2026 vom
                # Pruefstand gefunden, nicht von Hand.
                #
                # Eine Schrift ist kein Code: ``data:`` ist hier ungefaehrlich,
                # anders als bei ``script-src``.
                "font-src 'self' data:",
                "connect-src 'self'",
            ]
        )

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def senden(nachricht: dict) -> None:
            if nachricht["type"] == "http.response.start":
                kopf = nachricht.setdefault("headers", [])
                kopf.append((b"content-security-policy", self.regeln.encode("latin-1")))
                # ⚠️ **Nur, wenn der Weg ihn nicht selbst setzt** (Vorschaubilder aus Immich, Absenderbilder): sonst
                # stünde ``nosniff, nosniff`` da, und der Vertrag des Moduls immich liest den Kopf wörtlich.
                if not any(name.lower() == b"x-content-type-options" for name, _wert in kopf):
                    kopf.append((b"x-content-type-options", b"nosniff"))
                kopf.append((b"referrer-policy", b"no-referrer"))
                kopf.append((b"cross-origin-opener-policy", b"same-origin"))
            await send(nachricht)

        await self.app(scope, receive, senden)


#: Wie lange die App auf das Schloss eines Postfachs wartet.
APP_SCHLOSS_SEKUNDEN = 15.0
#: Wie lange sie auf den ersten Abruf einer Mail wartet.
APP_KOERPER_SEKUNDEN = 20.0


class AppFristMiddleware:
    """Fristen für ``/api/app/1``: ein Telefon wartet nicht stundenlang.

    ⚠️ **Hier und nicht in einer Abhängigkeit.** Der Wert steckt in einer
    ``ContextVar``, und eine gewöhnliche Abhängigkeit läuft in einem eigenen
    Kontext im Thread-Pool: Was sie setzt, sähe der Handler nie. Eine
    ASGI-Schicht setzt ihn in der Aufgabe der Anfrage, und von dort erbt ihn
    jeder Handler. Außerhalb der Fläche ändert sich nichts.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/app/"):
            await self.app(scope, receive, send)
            return
        from .services import abgleich

        schloss = abgleich.SCHLOSS_FRIST.set(APP_SCHLOSS_SEKUNDEN)
        koerper = abgleich.KOERPER_FRIST.set(APP_KOERPER_SEKUNDEN)
        try:
            await self.app(scope, receive, send)
        finally:
            abgleich.KOERPER_FRIST.reset(koerper)
            abgleich.SCHLOSS_FRIST.reset(schloss)


class WarmMiddleware:
    """Eine Anfrage ist ein Mensch (oder ein Gerät): Ihre IMAP-Verbindung bleibt danach warm.

    ⚠️ **Hier und nicht in einer Abhängigkeit**, aus demselben Grund wie bei
    ``AppFristMiddleware``. Fäden im Hintergrund haben den Wert nicht und
    verlängern deshalb keine warme Verbindung (``imap.WARM_HALTEN``).
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from .services import imap

        marke = imap.WARM_HALTEN.set(True)
        try:
            await self.app(scope, receive, send)
        finally:
            imap.WARM_HALTEN.reset(marke)


class VorgangMiddleware:
    """Jede Anfrage bekommt eine Nummer — und die steht in jeder Log-Zeile.

    ⚠️ **Das ist der Unterschied zwischen „irgendwann heute" und „bei diesem
    Klick".** Wer einen Fehler meldet, kennt die Uhrzeit selten genau; die
    Vorgangsnummer stand aber in der Meldung, die er gesehen hat. Ein einziges
    Suchen danach beantwortet, was bei diesem einen Klick passiert ist.

    Die Nummer geht auch als ``x-nexmail-vorgang`` zurück, damit die
    Oberfläche sie bei einem Fehler anzeigen kann.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        from .services import protokoll

        nummer = uuid.uuid4().hex[:8]
        marke = protokoll.vorgang_beginnen(nummer)
        beginn = time.monotonic()
        pfad = scope.get("path", "")
        methode = scope.get("method", "")
        stand = {"code": 0}

        async def mitschreiben(nachricht) -> None:
            if nachricht["type"] == "http.response.start":
                stand["code"] = nachricht["status"]
                kopf = list(nachricht.get("headers", []))
                kopf.append((b"x-nexmail-vorgang", nummer.encode("ascii")))
                nachricht = {**nachricht, "headers": kopf}
            await send(nachricht)

        try:
            await self.app(scope, receive, mitschreiben)
        except Exception:
            # ⚠️ Mit Vorgangsnummer, Pfad und Dauer - das sagt mehr als
            # uvicorns „Exception in ASGI application", der deshalb
            # unterdrückt wird (siehe protokoll.py).
            dauer = (time.monotonic() - beginn) * 1000
            logger.exception("Unhandled error on %s %s after %.0f ms.", methode, pfad, dauer)
            raise
        finally:
            dauer = (time.monotonic() - beginn) * 1000
            # ⚠️ **Nur der Pfad, nie die Abfrage.** In einer Suchanfrage steht,
            # wonach jemand in seiner Post sucht - das gehört nicht in eine
            # Datei, die weitergegeben wird.
            if stand["code"] >= 500:
                logger.warning("%s %s -> %s in %.0f ms.", methode, pfad, stand["code"], dauer)
            else:
                logger.debug("%s %s -> %s in %.0f ms.", methode, pfad, stand["code"], dauer)
            protokoll.vorgang_beenden(marke)


class SchemaVomProxyMiddleware:
    """Das Schema, mit dem der Browser nexmail erreicht, hinter einem Proxy, dem nexmail traut.

    Ein Proxy beendet TLS und reicht die Anfrage als ``http`` weiter; ``X-Forwarded-Proto`` sagt, wie sie ankam.
    Daran haengen die Rueckleitadresse fuer einen Anmeldeanbieter (solange keine oeffentliche Adresse gesetzt ist),
    die Warnung der authentik-Karte und ``Secure`` am Sitzungs-Cookie (``NEXMAIL_COOKIE_SECURE=auto``).

    ⚠️ **Nur, wenn ``NEXMAIL_CLIENT_IP`` einen Proxy nennt** (``proxy`` oder ``proxy:<Zahl>``): dieselbe Einstellung,
    mit der nexmail dem Proxy schon den Absender glaubt. Ab Werk (leer oder ``direct``) zaehlt die Kopfzeile nicht,
    wie bisher: Ohne Proxy davor kann jeder sie schicken.

    ⚠️ **Der rechteste Wert**, ohne Gross und Klein, nur ``http`` oder ``https``: Den rechten haengt der naechste
    Proxy an, alles links davon kann der Anfragende selbst geschrieben haben. Bei einem WebSocket wird daraus
    ``ws`` oder ``wss``.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] in ("http", "websocket") and get_settings().anzahl_proxys() > 0:
            schema = _weitergereichtes_schema(scope.get("headers") or [])
            if schema:
                if scope["type"] == "websocket":
                    schema = "wss" if schema == "https" else "ws"
                scope = dict(scope)
                scope["scheme"] = schema
        await self.app(scope, receive, send)


def _weitergereichtes_schema(kopfzeilen: list) -> str:
    """Der rechteste Wert aus allen ``X-Forwarded-Proto``-Zeilen, sofern er ``http`` oder ``https`` ist."""
    werte: list[str] = []
    for name, wert in kopfzeilen:
        if bytes(name).lower() == b"x-forwarded-proto":
            werte.extend(teil.strip() for teil in bytes(wert).decode("latin-1").split(","))
    werte = [w for w in werte if w]
    if not werte:
        return ""
    letzter = werte[-1].lower()
    return letzter if letzter in ("http", "https") else ""


# --- Wie groß eine Anfrage sein darf --------------------------------------- #

MB = 1024 * 1024

#: Ohne gültige Anmeldung: Anmelden, Einrichten, Koppeln, OIDC. Nichts davon
#: braucht annähernd so viel.
GRENZE_ABGEMELDET = 1 * MB
#: Angemeldet, für jeden Weg ohne eigenen Eintrag in ``_grenzen``.
GRENZE_ANGEMELDET = 32 * MB
#: Für den Rahmen eines multipart um die Datei (Felder, Grenzen, Kopfzeilen).
RAHMEN = 1 * MB
#: Verfassen und Entwürfe: jede Anlage bis ``verfassen.MAX_ANHANG`` (25 MB),
#: als Base64 im JSON ein Drittel mehr, und eine Mail kann mehrere tragen.
GRENZE_VERFASSEN = 256 * MB

#: Wege, die ihren Rumpf selbst blockweise lesen und mit eigener Grenze und
#: eigener Antwortform ablehnen (gemeinsame Bausteine). Hier mischt sich die
#: Grenze nicht ein, sonst käme dort eine fremde Antwort an.
SELBST_BEGRENZT = (
    "/api/mcp",  # nexmcp: ``max_body`` (1 MB), Antwort als JSON-RPC
    "/api/oauth/",  # nexmcp: Formulare bis 16 KB
    "/api/server/storage",  # nexsicherung: prüft erst das Passwort, dann ``upload_max``
)

#: Die zwei Wege, die vor der Einrichtung ohne Konto offen sind.
VOR_EINRICHTUNG = re.compile(r"^/api/sicherung/(einspielen|pruefen)-vor-einrichtung$")


@functools.cache
def _grenzen() -> list[tuple[re.Pattern[str], int]]:
    """Die Wege mit großen Rümpfen, je mit der Grenze, die sie selbst ziehen.

    ⚠️ **Aus den Konstanten der Wege, nicht abgeschrieben.** Hebt ein Weg seine
    Grenze, zieht diese mit; sonst lehnte die Middleware ab, was der Weg nähme.
    """
    from .routers import austausch, kontakte, sicherung
    from .services import kalenderaustausch, profilbild

    return [
        (re.compile(r"^/api/austausch/import$"), austausch.MAX_BYTES + RAHMEN),
        (re.compile(r"^/api/sicherung/(einspielen|pruefen)(-vor-einrichtung)?$"), sicherung.MAX_BYTES + RAHMEN),
        (re.compile(r"^/api/kalender/[^/]+/ics$"), kalenderaustausch.MAX_BYTES + RAHMEN),
        (re.compile(r"^/api/kontakte/vcard$"), kontakte.MAX_VCARD + RAHMEN),
        (re.compile(r"^/api/auth/ich/profilbild$"), profilbild.MAX_BYTES + RAHMEN),
        (re.compile(r"^/api/verfassen/(senden|entwurf)$"), GRENZE_VERFASSEN),
        (re.compile(r"^/api/app/1/(compose/send|drafts)$"), GRENZE_VERFASSEN),
    ]


def _grenze_fuer(pfad: str) -> int:
    for muster, grenze in _grenzen():
        if muster.match(pfad):
            return grenze
    return GRENZE_ANGEMELDET


def _darf_mehr(scope: dict) -> bool:
    """Ist der Absender angemeldet (Browser oder Gerät), oder ist es ein Weg vor der Einrichtung?

    Gefragt wird erst, wenn der Rumpf über ``GRENZE_ABGEMELDET`` geht; eine
    gewöhnliche Anfrage kostet damit keine Abfrage mehr.
    """
    from fastapi import HTTPException
    from starlette.requests import Request

    from .db import SessionLocal, hat_benutzer
    from .deps import angemeldete_sitzung

    with SessionLocal() as db:
        if VOR_EINRICHTUNG.match(scope.get("path", "")):
            return not hat_benutzer(db)
        try:
            angemeldete_sitzung(Request(scope), db)
        except HTTPException:
            return False
        return True


class _ZuGross(Exception):
    """Der Rumpf ging über die Grenze; die Antwort ist schon unterwegs."""


class RumpfgrenzeMiddleware:
    """Eine Obergrenze für den Rumpf jeder Anfrage, bevor er gelesen wird.

    ⚠️ **Vor dem Lesen, nicht danach.** FastAPI liest einen JSON- oder
    Formular-Rumpf ganz, bevor eine Abhängigkeit die Anmeldung prüft. Bis zum
    20.12.2026 nahm der Server deshalb auch abgemeldet beliebig viel an
    (300 MB JSON ließen den Container um 800 MB wachsen, erst dann kam 401),
    und das Profilbild las 400 MB, bevor es 20 MB ablehnte.

    Jetzt gilt: ohne Anmeldung ``GRENZE_ABGEMELDET``, angemeldet die Grenze des
    Wegs (``_grenzen``) oder ``GRENZE_ANGEMELDET``. ``Content-Length`` wird
    vorab verglichen, und weil ein Rumpf auch ohne die Angabe kommen kann
    (chunked), wird beim Lesen mitgezählt. Die Antwort ist
    ``413 anfrage_zu_gross`` mit ``max_mb``.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        pfad = scope.get("path", "") if scope["type"] == "http" else ""
        if scope["type"] != "http" or pfad.startswith(SELBST_BEGRENZT):
            await self.app(scope, receive, send)
            return

        import anyio

        stand = {"grenze": GRENZE_ABGEMELDET, "gefragt": False, "gelesen": 0, "geantwortet": False}

        async def grenze_heben() -> None:
            if not stand["gefragt"]:
                stand["gefragt"] = True
                if await anyio.to_thread.run_sync(_darf_mehr, scope):
                    stand["grenze"] = _grenze_fuer(pfad)

        async def ablehnen() -> None:
            stand["geantwortet"] = True
            from starlette.responses import JSONResponse

            antwort = JSONResponse(
                status_code=413,
                content=_meldung(detail="anfrage_zu_gross", max_mb=stand["grenze"] // MB),
                headers={"Connection": "close"},
            )
            await antwort(scope, _leer, send)

        angegeben = _laenge(scope)
        if angegeben is not None and angegeben > stand["grenze"]:
            await grenze_heben()
            if angegeben > stand["grenze"]:
                logger.info("Request body of %s bytes to %s refused (limit %s).", angegeben, pfad, stand["grenze"])
                await ablehnen()
                return

        async def zaehlen() -> dict:
            nachricht = await receive()
            if nachricht["type"] == "http.request":
                stand["gelesen"] += len(nachricht.get("body", b""))
                if stand["gelesen"] > stand["grenze"]:
                    await grenze_heben()
                    if stand["gelesen"] > stand["grenze"]:
                        logger.info(
                            "Request body to %s refused after %s bytes (limit %s).",
                            pfad, stand["gelesen"], stand["grenze"],
                        )
                        # ⚠️ **Erst antworten, dann abbrechen.** FastAPI macht
                        # aus jedem Fehler beim Lesen ein 400; das ginge sonst
                        # vor dem 413 hinaus.
                        await ablehnen()
                        raise _ZuGross
            return nachricht

        async def nur_unsere(nachricht: dict) -> None:
            # Nach der Ablehnung ist die Antwort gesendet; was der Weg danach
            # noch schicken will, fällt weg.
            if not stand["geantwortet"]:
                await send(nachricht)

        try:
            await self.app(scope, zaehlen, nur_unsere)
        except Exception:
            # Was nach der Ablehnung im Weg noch schiefgeht, ist deren Folge.
            if not stand["geantwortet"]:
                raise


def _meldung(*, detail: str, **werte: Any) -> dict:
    """Die Form jeder Ablehnung (``detail`` und ``werte``), wie ``MeldungHttp`` sie baut."""
    return {"detail": detail, "werte": werte}


async def _leer() -> dict:
    return {"type": "http.request", "body": b"", "more_body": False}


def _laenge(scope: dict) -> int | None:
    for name, wert in scope.get("headers", []):
        if name == b"content-length":
            try:
                return int(wert)
            except ValueError:
                return None
    return None


# --- Woher eine ändernde Anfrage kommt -------------------------------------- #

#: Methoden, die nichts ändern; sie prüft ``HerkunftMiddleware`` nicht.
_LESEND = {"GET", "HEAD", "OPTIONS"}

#: Hier zählt nie ein Cookie (``deps._sitzung``, ``deps.api_zugriff``, nexmcp);
#: diese Wege bleiben, wie sie sind.
_OHNE_COOKIE = ("/api/app/", "/api/v1/", "/api/mcp")


def _kopf(scope: dict, name: bytes) -> str:
    for n, wert in scope.get("headers", []):
        if n == name:
            return wert.decode("latin-1")
    return ""


def _mit_sitzung(scope: dict) -> bool:
    from .services.sitzung import COOKIE_NAME

    marke = f"{COOKIE_NAME}="
    return any(
        n == b"cookie" and any(teil.strip().startswith(marke) for teil in wert.decode("latin-1").split(";"))
        for n, wert in scope.get("headers", [])
    )


def _stelle(adresse: str) -> str:
    """``host[:port]`` einer Adresse, klein geschrieben; Schema und Pfad zählen nicht."""
    from urllib.parse import urlsplit

    try:
        teile = urlsplit(adresse.strip())
        return (teile.netloc or "").lower()
    except ValueError:
        return ""


def _ohne_port(stelle: str) -> str:
    if stelle.startswith("["):
        return stelle.split("]", 1)[0] + "]"
    return stelle.rsplit(":", 1)[0] if stelle.count(":") == 1 else stelle


def _nachbarn(a: str, b: str) -> bool:
    """Liegen zwei Namen unter derselben Domain (``wiki.example.lan`` und ``mail.example.lan``)?

    Genähert über die letzten zwei Teile, ohne Liste der öffentlichen Endungen: Gefragt wird nur, wenn das Cookie
    mitkam, wenn der Browser beide also schon für dieselbe Site hält. IP-Adressen und Namen ohne Punkt sind nie
    Nachbarn.
    """
    a, b = _ohne_port(a), _ohne_port(b)
    if "." not in a or "." not in b or a.replace(".", "").isdigit() or b.replace(".", "").isdigit():
        return False
    return a.split(".")[-2:] == b.split(".")[-2:]


def _eigene_stellen(scope: dict) -> set[str]:
    """Unter welchem Namen nexmail gerade erreicht wird: ``Host``, ``X-Forwarded-Host``, die gespeicherte
    öffentliche Adresse und die Herkünfte der Entwicklung (``NEXMAIL_CORS_ORIGINS``).

    ⚠️ ``X-Forwarded-Host`` ungeprüft zu nehmen ist hier in Ordnung: Eine fremde Seite kann im Browser keine
    Kopfzeile dieses Namens setzen, und um mehr als den Browser geht es nicht.
    """
    from .db import SessionLocal, einstellung_lesen

    stellen = {_kopf(scope, b"host").lower()}
    stellen |= {s.strip().lower() for s in _kopf(scope, b"x-forwarded-host").split(",")}
    stellen |= {_stelle(o) for o in get_settings().cors_origins}
    with SessionLocal() as db:
        stellen.add(_stelle(einstellung_lesen(db, "oeffentliche_adresse") or ""))
    return stellen - {""}


def _fremde_herkunft(scope: dict, herkunft: str) -> bool:
    """Ohne ``Sec-Fetch-Site`` (über ``http`` schicken Browser es nicht): Nennt ``Origin`` einen Nachbarn?

    ⚠️ **Nur abweisen, was sicher ein Nachbar ist.** Ein Proxy, der ``Host`` umschreibt (nginx ohne
    ``proxy_set_header Host``), liefert hier ``nexmail:8000``; der Name im Browser steht dann nirgends, außer in der
    gespeicherten öffentlichen Adresse. Abgewiesen wird deshalb nur, wenn ``Origin`` keiner der eigenen Namen ist und
    neben einem davon liegt (``_nachbarn``). Was sich nicht entscheiden lässt, geht durch wie vor dem 20.12.2026.
    """
    stelle = _stelle(herkunft)
    eigene = _eigene_stellen(scope)
    return stelle not in eigene and any(_nachbarn(stelle, e) for e in eigene)


class HerkunftMiddleware:
    """Eine ändernde Anfrage mit Sitzungs-Cookie muss von nexmails eigener Seite kommen.

    ⚠️ **``SameSite=Strict`` schützt nur vor fremden Sites, nicht vor Nachbarn.**
    Eine Seite auf einer anderen Subdomain derselben Domain (im Homelab üblich,
    ``wiki.example.lan`` neben ``mail.example.lan``) zählt als dieselbe Site,
    und das Cookie fährt mit. Bis zum 20.12.2026 konnte eine solche Seite mit
    ``fetch(…, {mode: "no-cors", credentials: "include"})`` als der Angemeldete
    handeln, bis hin zum Senden einer Mail.

    Jetzt gilt für ``POST``, ``PUT``, ``PATCH`` und ``DELETE`` mit
    Sitzungs-Cookie: Sagt der Browser ``Sec-Fetch-Site``, muss es
    ``same-origin`` (oder ``none``, vom Menschen selbst ausgelöst) sein. Sagt
    er es nicht (über ``http`` schicken Browser es nie), darf ``Origin`` nicht
    auf einen Nachbarn zeigen (``_fremde_herkunft``). Ohne beide Köpfe (curl,
    Skripte) geht die Anfrage wie bisher durch: Ein Browser schickt bei einer
    ändernden Anfrage immer wenigstens ``Origin``.

    Was ohne Cookie kommt (App, API-Schlüssel, MCP, die Rückkehr von einem
    Anmeldeanbieter), sieht diese Schicht nicht. Die Prüfung geht auf den
    Namen, nicht auf das Schema, damit ein Proxy, der TLS beendet, nichts
    aussperrt.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method", "GET") in _LESEND
            or scope.get("path", "").startswith(_OHNE_COOKIE)
            or not _mit_sitzung(scope)
        ):
            await self.app(scope, receive, send)
            return

        seite = _kopf(scope, b"sec-fetch-site").strip().lower()
        herkunft = _kopf(scope, b"origin").strip()
        if seite:
            erlaubt = seite in ("same-origin", "none")
        elif herkunft:
            import anyio

            erlaubt = not await anyio.to_thread.run_sync(_fremde_herkunft, scope, herkunft)
        else:
            erlaubt = True
        if erlaubt:
            await self.app(scope, receive, send)
            return

        logger.info(
            "Refused %s %s from another site (Sec-Fetch-Site %s).",
            scope.get("method"), scope.get("path"), seite or "missing",
        )
        from starlette.responses import JSONResponse

        await JSONResponse(status_code=403, content=_meldung(detail="herkunft_fremd"))(scope, receive, send)
