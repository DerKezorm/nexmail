"""The card "Immich" under Server › Verbindungen (decision 2): whether Immich is allowed on this server (off on a new
one), the one address of the Immich every person connects to, checked as the cards of the other nex apps check theirs
(reachable, its version, a certificate the server trusts), and how many people connected (never who). Which accounts
may use it is the right "Immich erlaubt" of each account (module konten, Server › Konten).

The address is kept even where the check finds something wrong (Immich may be down while the operator sets it up);
only an address that is no address of an Immich, or one that is never reached, is refused."""

from __future__ import annotations

import logging
from typing import Any

from . import client, link
from .config import current
from .errors import ImmichError, fail
from .model import Settings, Store, Viewer


def _logger() -> logging.Logger:
    return logging.getLogger(current().logger)


def _operator(viewer: Viewer) -> None:
    if not viewer.operator:
        raise fail("immich_not_operator")


def check_address(viewer: Viewer, address: str) -> dict[str, Any]:
    """What answers at the address: ``found`` (an Immich, with its version where it says it), ``unreachable``,
    ``timeout``, ``tls`` (a certificate the server does not trust), ``redirect``, ``not_immich``. ``secure``: https."""
    secure = address.startswith("https://")
    base: dict[str, Any] = {"ok": False, "code": "unreachable", "version": None, "secure": secure}
    try:
        answer = client.exchange(("operator", viewer.id), address, None, "GET", "/api/server/ping", "ping",
                                 seconds=client.JSON_SECONDS, limit=client.MAX_JSON, judged=False)
    except ImmichError as problem:
        code = {"immich_timeout": "timeout", "immich_tls": "tls", "immich_address_refused": "refused"}.get(
            problem.code, "unreachable" if problem.code in link.UNREACHABLE else "not_immich")
        return {**base, "code": code}
    if 300 <= answer.status_code < 400:
        return {**base, "code": "redirect"}
    try:
        pong = answer.json()
    except ValueError:
        pong = None
    if answer.status_code != 200 or not isinstance(pong, dict) or pong.get("res") != "pong":
        return {**base, "code": "not_immich"}
    try:
        version = link.server_version(("operator", viewer.id), address, None)
    except ImmichError:
        version = ""
    return {**base, "ok": True, "code": "found", "version": version or None}


def view(store: Store, viewer: Viewer, checked: dict[str, Any] | None = None) -> dict[str, Any]:
    _operator(viewer)
    settings = store.settings()
    return {
        "allowed": settings.allowed,
        "address": settings.address,
        "connected": int(store.links()),
        "keys_page": client.keys_page(settings.address),
        "check": checked,
    }


def save(store: Store, viewer: Viewer, *, address: str | None, allowed: bool | None) -> dict[str, Any]:
    """Keeps what was sent; what is left out stays. A new address is checked (and kept whatever answers there)."""
    _operator(viewer)
    settings = store.settings()
    clean = settings.address
    if address is not None:
        clean = client.check_address(address) if address.strip() else ""
    changed = Settings(address=clean, allowed=settings.allowed if allowed is None else bool(allowed))
    store.save_settings(changed)
    store.commit()
    _logger().info("The operator changed Immich fields=%s", ",".join(
        name for name, value in (("address", address), ("allowed", allowed)) if value is not None) or "nothing")
    checked = check_address(viewer, clean) if clean and address is not None else None
    return view(store, viewer, checked)


def recheck(store: Store, viewer: Viewer) -> dict[str, Any]:
    _operator(viewer)
    address = store.settings().address
    if not address:
        raise fail("immich_no_address")
    return view(store, viewer, check_address(viewer, address))
