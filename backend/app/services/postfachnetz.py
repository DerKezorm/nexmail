"""Wohin ein gewöhnlicher Benutzer nexmail zum Prüfen eines Postfachs schicken darf.

⚠️ **Der Verbindungstest war ein Portscanner fürs Netz des Betreibers** (20.12.2026). Jeder angemeldete Benutzer ließ
nexmail mit jedem Host und Port sprechen, den er eintippte, auch ``127.0.0.1`` im Container und jedem Gerät im LAN oder
VPN, und las an der Antwort ab, was dort lauscht: „nimmt keine Verbindung an“ kam sofort, „antwortet nicht“ nach 15 s,
„unerwartete Antwort“ hieß „hier läuft etwas anderes“.

⚠️ **Das eigene Netz einfach zu sperren ginge an den Homelabbern vorbei.** Der Mailserver steht oft im Keller, und die
Familie, die nexmail mitbenutzt, verbindet ihre Postfächer dort. Deshalb drei Stufen, und nur für gewöhnliche Benutzer
(der Betreiber verwaltet das Netz selbst, bei ihm bleibt alles, wie es war, auch ein Mailserver auf demselben Rechner
mit ``network_mode: host``):

* **Nie:** der eigene Rechner (Loopback), ``169.254.…`` (Metadaten-Dienste der Cloud-Anbieter), Multicast, Reserviertes,
  die unbestimmte Adresse und die Adressen des Containers selbst. Dort steht kein Mailserver eines Benutzers.
  Kennung ``postfach_adresse_unerlaubt``.
* **Im eigenen Netz** (LAN, VPN, Tailscale, ``im_heimnetz``): erlaubt, aber ein Fehlschlag sagt nur noch „nicht
  erreichbar oder kein Mailserver“, gleich ob der Port zu ist, schweigt oder etwas anderes spricht, und er kommt immer
  erst nach ``konten.PRUEF_ZEITGRENZE``. Eine Absage der Anmeldung bleibt unterscheidbar: Dann hat ein Mailserver
  geantwortet, und genau das muss der Benutzer wissen.
* **Im Internet:** wie bisher.

Dazu die Bremse (``anmeldebremse``, Tür ``postfach-pruefen``) an Prüfen und Anlegen, für gewöhnliche Benutzer: Jeder
misslungene Versuch zählt.

⚠️ **Bestehende Postfächer bleiben unberührt.** Geprüft wird beim Prüfen, beim Anlegen und beim Ändern, wenn sich die
Serveradresse ändert; der Abgleich eines vorhandenen Postfachs fragt hier nie.

⚠️ **Ein Restrisiko, wie beim Bildvermittler:** Geprüft wird der Name, verbunden wird danach mit einer zweiten
Auflösung (DNS-Rebinding). Ein Name, der sich gar nicht auflösen lässt, geht durch: Er endet ohnehin in
„Server nicht gefunden“, und das braucht, wer sich vertippt hat.
"""

from __future__ import annotations

import ipaddress
import socket
import time
from functools import cache

from ..meldung import Meldung
from . import bildvermittler

DRAUSSEN = "draussen"
HEIMNETZ = "heimnetz"
NIE = "nie"


class ZielFehler(Meldung):
    """Ein Postfach-Server, den ein gewöhnlicher Benutzer nicht ansprechen darf."""


def _aufloesen(host: str) -> list[str]:
    try:
        return list(dict.fromkeys(str(e[4][0]) for e in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        return []


@cache
def _eigene() -> frozenset[str]:
    """Die Adressen des Containers selbst (Docker trägt den Rechnernamen mit seiner Adresse ein)."""
    try:
        return frozenset(_aufloesen(socket.gethostname()))
    except OSError:  # pragma: no cover
        return frozenset()


def _art(roh: str) -> str:
    roh = roh.split("%", 1)[0]
    if roh in _eigene():
        return NIE
    if bildvermittler._ist_erreichbar_von_aussen(roh):  # noqa: SLF001 - derselbe Riegel wie dort
        return DRAUSSEN
    if bildvermittler.im_heimnetz(roh):
        return HEIMNETZ
    return NIE


def einordnen(host: str) -> str:
    """Wohin ``host`` zeigt: die strengste Stufe aller seiner Adressen. Unauflösbar zählt als draußen (siehe oben)."""
    host = host.strip().strip("[]")
    try:
        adressen = [str(ipaddress.ip_address(host))]
    except ValueError:
        adressen = _aufloesen(host)
    arten = {_art(a) for a in adressen}
    if NIE in arten:
        return NIE
    if HEIMNETZ in arten:
        return HEIMNETZ
    return DRAUSSEN


def pruefen(*hosts: str) -> str:
    """Die strengste Stufe der Server eines Postfachs; wirft ``ZielFehler`` bei „nie“."""
    arten = {einordnen(h) for h in hosts if h and h.strip()}
    if NIE in arten:
        raise ZielFehler("postfach_adresse_unerlaubt")
    return HEIMNETZ if HEIMNETZ in arten else DRAUSSEN


def nicht_im_internet(host: str) -> bool:
    """Liegt ``host`` im eigenen Netz oder dort, wo nie ein Postfach eines Benutzers steht?

    Für die Fehler eines bestehenden Postfachs (20.12.2026): Wer die Serveradresse ändert, durchläuft keinen
    Verbindungstest; danach verbindet der Abgleich, und sein Fehler darf so wenig verraten wie der des Tests. „Nie“
    zählt mit, für Postfächer von vor dem Riegel, die dort weiterlaufen.
    """
    return bool(host and host.strip()) and einordnen(host) != DRAUSSEN


# --- Was ein gewöhnlicher Benutzer über einen Fehlschlag im eigenen Netz erfährt ------------------------------------ #
#
# ⚠️ **Eine Stelle für jede Tür** (20.12.2026). Der Verbindungstest und der manuelle Abgleich sagten im eigenen Netz
# schon nur „nicht erreichbar oder kein Mailserver“, nach der vollen Frist; jede andere Handlung am Postfach (Ordner
# anlegen, markieren, verschieben, öffnen, die App, der Postausgang) gab den genauen Grund weiter. Wer die Serveradresse
# auf ein Gerät im LAN stellte, tastete damit über jede dieser Türen das Netz ab. Jetzt entscheidet ``verbergen``:
# Besitzer ist nicht der Betreiber, das Ziel liegt nicht im Internet, und es ist keine abgewiesene Anmeldung (dann hat ein
# Mailserver geantwortet). Der Schalter für das eigene Netz ändert daran nichts, wie an den zwei Türen davor. Der genaue
# Fehler bleibt in ``roh`` und damit im Protokoll, das nur der Betreiber liest.

#: Der Satz für jeden verborgenen Fehlschlag (``imap.SAETZE``).
EINHEITSSATZ = "im_eigenen_netz_nicht_erreichbar"


def verbergen(ist_betreiber: bool, art: str, server: str) -> bool:
    """Muss der Grund eines Fehlschlags an ``server`` vor dem Besitzer verborgen bleiben?"""
    from . import imap as imapdienst

    return not ist_betreiber and art != imapdienst.Fehlerart.ANMELDUNG and nicht_im_internet(server)


def einheitsfehler(fehler, server: str, port: int, beginn: float):
    """Der Verbindungsfehler, den der Besitzer statt ``fehler`` sieht; ``roh`` bleibt fürs Protokoll."""
    from . import imap as imapdienst

    return imapdienst.Verbindungsfehler(
        imapdienst.Fehlerart.NICHT_ERREICHBAR,
        EINHEITSSATZ,
        getattr(fehler, "roh", "") or f"{type(fehler).__name__}: {fehler}",
        werte={"server": server, "port": port},
        verborgen_seit=beginn,
    )


def rest_der_frist(beginn: float | None) -> float:
    """Wie lange noch, bis die volle Frist des Verbindungstests um ist (``konten.PRUEF_ZEITGRENZE``)."""
    if beginn is None:
        return 0.0
    from .konten import PRUEF_ZEITGRENZE

    return max(0.0, beginn + PRUEF_ZEITGRENZE - time.monotonic())


def nachfrist(fehler, warten=time.sleep) -> None:
    """Wo jemand auf die Antwort wartet: Ein verborgener Fehlschlag kommt erst nach der vollen Frist, damit auch die
    Dauer nicht verrät, ob dort ein Port offen ist. ``warten`` ist die Wartestelle der Route (Tests sehen die Zeit)."""
    rest = rest_der_frist(getattr(fehler, "verborgen_seit", None))
    if rest > 0:
        warten(rest)
