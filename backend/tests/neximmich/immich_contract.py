"""What every app's adapter offers the contract tests of Immich.

Copied unchanged into every app (``backend/tests/neximmich/``). The app's adapter
(``backend/tests/neximmich_adapter.py``) derives from ``StandardAdapter`` and fills in what is marked there.

Roles: ``operator`` (an operator of the server), ``member`` (an account without operator's rights, the one that
connects in most tests), ``other`` (one more account), ``anonymous`` (nobody signed in)."""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any


class StandardAdapter:
    #: Where the vendored package lives.
    package = "app.vendor.neximmich"
    #: Where the app mounted ``neximmich.api.router`` for the page (with ``setup``), and for the iPhone apps.
    prefix = "/api/immich"
    app_prefix: str | None = "/api/app/1/immich"
    #: The app's start question of the iPhone apps (``hello.features`` names ``immich``).
    hello: str | None = "/api/app/1/hello"

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        pass

    def client(self, role: str) -> Any:
        """A test client signed in as ``operator``, ``member`` or ``other`` in the browser, or ``anonymous``."""
        raise NotImplementedError

    def device(self, role: str) -> Any:
        """A test client with a paired device of the role (its token in the headers), for ``app_prefix``."""
        raise NotImplementedError

    def set_right(self, role: str, allowed: bool) -> None:
        """The operator gives or takes the right "Immich erlaubt" of the role's account (module konten)."""
        raise NotImplementedError

    def set_limit_mb(self, megabytes: int) -> None:
        """The app's limit per file, as the operator sets it (nexnotes ``upload_max_mb``)."""
        raise NotImplementedError

    def target(self, role: str) -> dict[str, Any]:
        """What the app's page sends along with "take" for the role: a fresh place of the role to keep a file in
        (nexnotes: a new note of the role and a new attachment id)."""
        raise NotImplementedError

    def holds(self, role: str, target: dict[str, Any], answer: dict[str, Any]) -> bool:
        """Whether the app keeps the file taken into ``target`` as it keeps an upload of the role (its own route: the
        role reads it back)."""
        raise NotImplementedError

    def stored_link(self, role: str) -> str:
        """What the app's table holds of the role's connection (sealed), or ""."""
        raise NotImplementedError

    def kept_name(self, role: str, target: dict[str, Any], answer: dict[str, Any]) -> str | None:
        """Since 0.1.1: the name the app keeps the file taken into ``target`` under, as its page shows it (nexnotes:
        the attachment's name), or None where the app keeps no name (a contact's photo)."""
        raise NotImplementedError


def package(app: StandardAdapter) -> ModuleType:
    return importlib.import_module(app.package)


def code(response: Any) -> str:
    """The module's code of a refusal, in the module's form (``detail.code``) or an app's own."""
    try:
        body = response.json()
    except ValueError:
        return ""
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict) and isinstance(detail.get("code"), str):
        return detail["code"]
    if isinstance(body, dict) and isinstance(body.get("code"), str):
        return body["code"]
    return ""


def value(response: Any, key: str) -> Any:
    """A value of a refusal (``missing``, ``size``, ``limit``)."""
    body = response.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict) and key in detail:
        return detail[key]
    return body.get(key) if isinstance(body, dict) else None
