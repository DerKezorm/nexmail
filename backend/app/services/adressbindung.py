"""Verbinden nur auf Adressen, die die Prüfung gesehen hat (gegen DNS-Rebinding).

Die Türen mit frei gewählter Adresse (Kalender, Adressbücher, ICS-Abos, Webhook, nextasks und nextime von Hand,
Browser-Mitteilungen) prüfen die Adresse mit ``bildvermittler.adresse_pruefen``. Bis zum
20.12.2026 löste httpx den Namen danach beim Verbinden ein zweites Mal auf: Wer den Namensdienst steuert, antwortete
erst mit einer Adresse draußen und dann mit ``127.0.0.1``, und die Anfrage kam trotz Sperre im eigenen Netz an.

⚠️ **Gebunden wird je Verbindung, im Netzteil von httpcore** (``_Netzteil.connect_tcp``). Jede neue Verbindung, auch
die nach einer Weiterleitung auf einen anderen Rechner, löst ihren Namen genau einmal auf, prüft jede Adresse
(``adressen_pruefen``) und verbindet der Reihe nach nur auf die geprüften. Die Adresse in der Anfrage
bleibt der Name: ``Host``-Kopf, SNI und Zertifikatsprüfung gelten dem Namen, und der Verbindungsvorrat von httpcore
führt seine Verbindungen je (Schema, Name, Port). Eine Verbindung für Name A dient nie Name B, auch wenn beide auf
dieselbe Adresse zeigen. Weil nur das Netzteil getauscht wird, bleiben Sitzungen, Digest-Anmeldung, Weiterleitungen
und die Haken der Türen, wie sie waren.

⚠️ **Ein Proxy aus der Umgebung bleibt, wie er war.** httpx nimmt ``HTTP_PROXY``/``HTTPS_PROXY`` nur ohne eigenen
Transport; deshalb baut ``klient`` den gewöhnlichen Klienten und tauscht danach nur das Netzteil seines eigenen
Transports. Geht eine Anfrage über einen Proxy, löst der Proxy auf, und hier wird nichts gebunden (bekannt, offen).

⚠️ **Der Bildvermittler gehört bewusst nicht dazu.** Dort steht die Entscheidung samt Grund an
``bildvermittler.adresse_pruefen`` (ein blindes GET, dessen Antwort niemand sieht); sein Abruf bleibt, wie er ist.

⚠️ **Mehrere Adressen der Reihe nach**, wie ``socket.create_connection`` es auch tat: Jede Adresse bekommt die
Verbindungsfrist der Tür. Ein Container ohne IPv6 scheitert so nicht an einer zuerst gelieferten IPv6-Adresse.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from typing import Any, NoReturn

import httpcore
import httpx

from . import bildvermittler

#: Der echte Klient von httpx, beim Laden gemerkt. Tests ersetzen ``httpx.Client`` gelegentlich durch einen
#: Stellvertreter; der hat kein Netzteil, also gibt es dort nichts zu binden.
_ECHTER_KLIENT = httpx.Client

#: Wann das eigene Netz erlaubt ist (``netzfreigabe.erlaubt_jetzt``), oder ein fester Wert.
Freigabe = bool | Callable[[], bool]
#: Wirft zur Kennung von ``bildvermittler.Abgelehnt`` die Ausnahme der Tür (dieselbe wie bei ihrer Prüfung davor).
Absage = Callable[[str], NoReturn]


def adressen_pruefen(host: str, port: int | None, eigenes_netz: Freigabe) -> list[str]:
    """Den Namen einmal auflösen und jede Adresse prüfen. Rückgabe: die Adressen, in der Reihenfolge des Systems.

    ⚠️ **Dieselbe Regel wie ``bildvermittler.adresse_pruefen`` mit dem zweiten Durchgang der Türen** (``_pruefen``
    in ``caldav``, ``webhook``, ``nextasks``, ``nextime``): Jede Adresse liegt draußen
    (``_ist_erreichbar_von_aussen``) oder, wenn der Betreiber es freigibt, im LAN oder VPN (``im_heimnetz``); eine
    einzige andere Adresse lehnt den ganzen Namen ab. Nach der Freigabe wird erst gefragt, wenn eine Adresse im
    Heimnetz liegt, und dann einmal. Wirft ``bildvermittler.Abgelehnt`` mit denselben Kennungen.
    """
    frage = eigenes_netz if callable(eigenes_netz) else (lambda: eigenes_netz)
    antwort: list[bool] = []

    def zulaessig(roh: str) -> bool:
        if bildvermittler._ist_erreichbar_von_aussen(roh):  # noqa: SLF001 - derselbe Riegel wie dort
            return True
        if not bildvermittler.im_heimnetz(roh):
            return False
        if not antwort:
            antwort.append(bool(frage()))
        return antwort[0]

    roh = host.strip("[]")
    try:
        ipaddress.ip_address(roh)
    except ValueError:
        pass
    else:
        if not zulaessig(roh):
            raise bildvermittler.Abgelehnt("bild_adresse_im_eigenen_netz")
        return [roh]

    try:
        aufloesung = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise bildvermittler.Abgelehnt("bild_nicht_erreichbar") from None
    adressen = list(dict.fromkeys(str(eintrag[4][0]) for eintrag in aufloesung))
    if not adressen:
        raise bildvermittler.Abgelehnt("bild_nicht_erreichbar")
    # ⚠️ Alle Antworten, nicht die erste: Eine zweite Adresse im Heimnetz darf nicht durchrutschen.
    for adresse in adressen:
        if not zulaessig(adresse):
            raise bildvermittler.Abgelehnt("bild_adresse_im_eigenen_netz")
    return adressen


class _Netzteil(httpcore.NetworkBackend):
    """Das Netzteil des Verbindungsvorrats: auflösen, prüfen, nur auf Geprüftes verbinden."""

    def __init__(self, inneres: httpcore.NetworkBackend, eigenes_netz: Freigabe, absage: Absage) -> None:
        self._inneres = inneres
        self._eigenes_netz = eigenes_netz
        self._absage = absage

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        # ⚠️ Eine Auflösung für Prüfung und Verbindung; das Innere bekommt nur noch Adressen, keinen Namen.
        try:
            adressen = adressen_pruefen(host, port, self._eigenes_netz)
        except bildvermittler.Abgelehnt as grund:
            self._absage(grund.kennung)
            raise  # eine Absage, die nichts wirft, laesst die Ablehnung selbst stehen
        letzter: Exception | None = None
        for adresse in adressen:
            try:
                return self._inneres.connect_tcp(adresse, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as fehler:
                letzter = fehler
        assert letzter is not None
        raise letzter

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("no unix sockets here")

    def sleep(self, seconds: float) -> None:
        self._inneres.sleep(seconds)


def binden(klient: httpx.Client, eigenes_netz: Freigabe, absage: Absage) -> httpx.Client:
    """Das Netzteil im eigenen Transport des Klienten tauschen. Ein Stellvertreter aus Tests bleibt, wie er ist."""
    if not isinstance(klient, _ECHTER_KLIENT):
        return klient
    transport = klient._transport  # noqa: SLF001 - das Netzteil sitzt nur dort
    if not isinstance(transport, httpx.HTTPTransport):
        return klient
    vorrat = getattr(transport, "_pool", None)
    if vorrat is None or not hasattr(vorrat, "_network_backend"):
        raise RuntimeError("httpcore changed: connections cannot be bound to the checked addresses")
    vorrat._network_backend = _Netzteil(vorrat._network_backend, eigenes_netz, absage)  # noqa: SLF001
    return klient


def klient(*, eigenes_netz: Freigabe, absage: Absage, **optionen: Any) -> httpx.Client:
    """Ein ``httpx.Client`` mit genau den Optionen der Tür, dessen Verbindungen nur auf geprüfte Adressen gehen.

    Ein eigener ``transport`` (nur aus Tests, siehe ``caldav._klient``) bleibt ungebunden: Dort gibt es kein Netz."""
    gebaut = httpx.Client(**optionen)
    if optionen.get("transport") is not None:
        return gebaut
    return binden(gebaut, eigenes_netz, absage)
