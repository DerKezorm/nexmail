"""Die Sprache der Oberfläche, die gerade fragt.

⚠️ **Für Sätze, die der Server selbst bauen muss** (Issue #27, 02.12.2026):
die Fehler des Verbindungstests und der Zitatkopf über einer Antwort oder
Weiterleitung. Bis 0.37.2 standen beide fest auf Deutsch, auch wer die
Oberfläche auf Englisch hatte; der Zitatkopf ging so sogar an Fremde hinaus.

Woher die Sprache kommt:

1. ``X-Nex-Sprache``: Die Web-Oberfläche schickt bei jeder Anfrage die
   Sprache, in der sie gerade spricht (``api/client.ts``). Nur so gilt auch
   eine im Konto eingestellte Sprache, die vom Browser abweicht.
2. ``Accept-Language``: für alle anderen, etwa die iPhone-App, deren
   ``URLSession`` die Sprache des Geräts mitschickt.
3. Englisch („nach außen ist alles Englisch“), auch ohne Anfrage (Takt).

⚠️ **Eine ASGI-Schicht setzt den Wert, keine Abhängigkeit** — aus demselben
Grund wie bei ``middleware.AppFristMiddleware``: Was eine Abhängigkeit in ihre
``ContextVar`` schreibt, sähe der Handler im Thread-Pool nie.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Callable

#: Die Sprachen, die der Server selbst spricht. Eine dritte braucht hier einen
#: Eintrag und in jeder Satztabelle (``imap.SAETZE``, ``verfassen._KOEPFE``)
#: ihre Sätze; bis dahin bekommt sie Englisch.
SPRACHEN = ("de", "en")
STANDARD = "en"

_SPRACHE: ContextVar[str] = ContextVar("anfragesprache", default=STANDARD)


def aktuell() -> str:
    """``de`` oder ``en``: die Sprache der laufenden Anfrage, ohne Anfrage Englisch."""
    return _SPRACHE.get()


def aus_kopfzeilen(eigene: str, accept_language: str) -> str:
    """Die erste Sprache, die der Server spricht: erst die der Oberfläche, dann die Liste des Browsers."""
    for wert in (eigene, accept_language):
        for teil in (wert or "").split(","):
            kurz = teil.split(";", 1)[0].strip().partition("-")[0].lower()
            if kurz in SPRACHEN:
                return kurz
    return STANDARD


class SprachMiddleware:
    """Setzt ``aktuell()`` für die Dauer einer Anfrage."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        koepfe = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        marke = _SPRACHE.set(aus_kopfzeilen(koepfe.get("x-nex-sprache", ""), koepfe.get("accept-language", "")))
        try:
            await self.app(scope, receive, send)
        finally:
            _SPRACHE.reset(marke)
