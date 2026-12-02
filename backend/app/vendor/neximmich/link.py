"""The connection of one person (decisions 2 and 3): a key of the person's own, made in the Immich the operator named,
checked at once with the rights it lacks named, sealed per account (``Store.seal``), never shown again.

The person never types an address: the connection belongs to the operator's address as it was when it was made. When
the operator names another address, the key is never sent there (it belongs to the old one): the card says the
connection must be made anew (``moved``).

What the card shows (``state``): ``no_address`` (the operator has named none yet), ``off`` (switched off by the
operator, for the server or for this account: ``reason``), ``none``, ``connected`` (as which Immich account, since
when), ``unreachable`` (since when; the last state stays), ``refused`` (the key was deleted or lacks rights, or the
operator named another address: ``problem``)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import IO, Any

import httpx

from . import client
from .config import current
from .errors import ImmichError, fail
from .model import Store, Viewer

#: What every app needs of a key (decisions 3, 4): the photos and their small and whole pictures, the albums, and the
#: own account (the card says as which Immich account one is connected).
NEEDED = ("asset.read", "asset.view", "asset.download", "album.read", "user.read")
#: What the tab "Personen" needs in addition, only where the app has it (decision 10, nexfolk).
PEOPLE = ("person.read", "face.read")
KEY_MAX = 200
_KEY = re.compile(r"^[\x21-\x7e]+$")
#: How often a working connection writes down that it worked (it is sealed anew each time).
OK_EVERY = timedelta(minutes=10)
#: The codes that mean Immich could not be reached (the card: "nicht erreichbar seit …").
UNREACHABLE = ("immich_unreachable", "immich_timeout", "immich_tls", "immich_redirect")


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _moment(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if isinstance(text, str) and text else None
    except ValueError:
        return None


def _logger() -> logging.Logger:
    return logging.getLogger(current().logger)


@dataclass
class Link:
    address: str
    key: str
    rights: list[str] = field(default_factory=list)
    name: str = ""
    email: str = ""
    version: str = ""
    since: str = ""
    ok_at: str = ""
    stale_since: str = ""
    #: ``key_refused``, ``rights_missing`` or "" (the card's state ``refused``).
    problem: str = ""
    missing: list[str] = field(default_factory=list)


def needed() -> tuple[str, ...]:
    return NEEDED


def optional() -> tuple[str, ...]:
    return PEOPLE if current().people else ()


def load(store: Store, account: Any) -> Link | None:
    """The person's link, or None (also one that does not open: a backup of another server)."""
    sealed = store.link(account)
    if not sealed:
        return None
    try:
        data = json.loads(store.unseal(account, sealed) or "null")
        if not isinstance(data, dict):
            return None
        known = {name: data[name] for name in Link.__dataclass_fields__ if name in data}
        return Link(**known)
    except (ValueError, TypeError):
        _logger().warning("A sealed Immich connection did not open")
        return None


def _keep(store: Store, account: Any, link: Link) -> None:
    store.save_link(account, store.seal(account, json.dumps(asdict(link))))
    store.commit()


def clean_key(key: str) -> str:
    key = (key or "").strip()
    if not key or len(key) > KEY_MAX or not _KEY.match(key):
        raise fail("immich_key_invalid")
    return key


# --- Whether it may be used -----------------------------------------------------------------------------------------


def gate(store: Store, viewer: Viewer) -> str:
    """The operator's address, when the account may use Immich; else the refusal."""
    settings = store.settings()
    if not settings.allowed:
        raise fail("immich_off")
    if not settings.address:
        raise fail("immich_no_address")
    if not store.allowed(viewer.id):
        raise fail("immich_not_allowed")
    return settings.address


class Connection:
    """A usable connection: every request goes through ``call``, which writes down how it went (reachable since, not
    reachable since, refused)."""

    def __init__(self, store: Store, viewer: Viewer, link: Link) -> None:
        self.store = store
        self.viewer = viewer
        self.link = link

    @property
    def rights(self) -> set[str]:
        return set(self.link.rights)

    def may(self, *rights: str) -> bool:
        return all(right in self.link.rights for right in rights)

    def call(self, method: str, path: str, what: str, *, seconds: float = client.JSON_SECONDS,
             limit: int = client.MAX_JSON, accept: Any = None, sink: IO[bytes] | None = None,
             **sent: Any) -> httpx.Response:
        try:
            answer = client.exchange(self.viewer.id, self.link.address, self.link.key, method, path, what,
                                     seconds=seconds, limit=limit, accept=accept, sink=sink, **sent)
        except ImmichError as problem:
            self._went_wrong(problem)
            raise
        self._went_well()
        return answer

    def json(self, method: str, path: str, what: str, **sent: Any) -> Any:
        return client.as_json(self.call(method, path, what, accept=client.wants(("application/json",)), **sent))

    def _went_well(self) -> None:
        link = self.link
        last = _moment(link.ok_at)
        if link.stale_since or link.problem or last is None or _now() - last > OK_EVERY:
            link.ok_at, link.stale_since, link.problem, link.missing = _iso(_now()) or "", "", "", []
            _keep(self.store, self.viewer.id, link)

    def _went_wrong(self, problem: ImmichError) -> None:
        link = self.link
        if problem.code in UNREACHABLE:
            if not link.stale_since:
                link.stale_since = _iso(_now()) or ""
                _keep(self.store, self.viewer.id, link)
        elif problem.code == "immich_key_refused":
            link.problem, link.missing = "key_refused", []
            _keep(self.store, self.viewer.id, link)
        elif problem.code == "immich_rights_missing":
            lacking = [right for right in problem.values.get("missing") or [] if right in NEEDED]
            if lacking:
                link.problem, link.missing = "rights_missing", lacking
                link.rights = [right for right in link.rights if right not in lacking]
                _keep(self.store, self.viewer.id, link)


def usable(store: Store, viewer: Viewer) -> Connection:
    address = gate(store, viewer)
    link = load(store, viewer.id)
    if link is None or not link.key or link.address != address:
        raise fail("immich_not_connected")
    return Connection(store, viewer, link)


# --- The key and its rights -----------------------------------------------------------------------------------------


def _probe(account: Any, address: str, key: str, method: str, path: str, what: str,
           **sent: Any) -> httpx.Response | None:
    """One request whose answer tells a right: the answer, or None when it was larger than asked for (the right is
    there, Immich began to send)."""
    try:
        return client.exchange(account, address, key, method, path, what, seconds=client.JSON_SECONDS,
                               limit=client.MAX_JSON if method != "GET" or "/api/assets/" not in path else 4096,
                               judged=False, **sent)
    except ImmichError as problem:
        if problem.code == "immich_too_large":
            return None
        raise


def _status(answer: httpx.Response | None) -> int:
    return 200 if answer is None else answer.status_code


def rights_of(account: Any, address: str, key: str) -> set[str]:
    """The rights of a key: what Immich says of it (``GET /api/api-keys/me``, newer Immich), else what it lets the key
    do. 401 anywhere: the key is refused."""
    wanted = set(NEEDED) | set(optional())
    answer = _probe(account, address, key, "GET", "/api/api-keys/me", "key")
    if _status(answer) == 401:
        raise fail("immich_key_refused")
    if answer is not None and answer.status_code == 200:
        data = client.as_json(answer)
        granted = data.get("permissions") if isinstance(data, dict) else None
        if isinstance(granted, list) and all(isinstance(one, str) for one in granted):
            return wanted if "all" in granted else {one for one in granted if one in wanted}
    # An Immich that does not say it: what the key may do, asked one by one.
    found: set[str] = set()
    listed = _probe(account, address, key, "POST", "/api/search/metadata", "probe",
                    json={"size": 1, "page": 1, "withExif": False, "withDeleted": False})
    if _status(listed) == 401:
        raise fail("immich_key_refused")
    asset = ""
    if listed is not None and listed.status_code == 200:
        found.add("asset.read")
        try:
            items = client.as_json(listed)["assets"]["items"]
            asset = str(items[0]["id"]) if items else ""
        except (KeyError, IndexError, TypeError, ImmichError):
            asset = ""
    if asset:
        if _status(_probe(account, address, key, "GET", f"/api/assets/{asset}/thumbnail", "probe")) in (200, 206):
            found.add("asset.view")
        if _status(_probe(account, address, key, "GET", f"/api/assets/{asset}/original", "probe",
                          extra_headers={"range": "bytes=0-0"})) in (200, 206):
            found.add("asset.download")
    else:
        # Nothing in Immich yet: what cannot be asked counts as there.
        found |= {"asset.view", "asset.download"}
    for right, path in (("album.read", "/api/albums"), ("user.read", "/api/users/me")):
        if _status(_probe(account, address, key, "GET", path, "probe")) == 200:
            found.add(right)
    if current().people:
        if _status(_probe(account, address, key, "GET", "/api/people", "probe", params={"size": 1})) == 200:
            found.add("person.read")
        if not asset or _status(_probe(account, address, key, "GET", "/api/faces", "probe",
                                       params={"id": asset})) == 200:
            found.add("face.read")
    return found


def _about(account: Any, address: str, key: str) -> tuple[str, str, str]:
    """The Immich account's name and address, and the version of Immich."""
    name = email = version = ""
    try:
        me = client.as_json(client.exchange(account, address, key, "GET", "/api/users/me", "me",
                                            seconds=client.JSON_SECONDS, limit=client.MAX_JSON))
        if isinstance(me, dict):
            name = " ".join(str(me.get("name") or "").split())[:120]
            email = str(me.get("email") or "")[:255]
            email = email if email.isprintable() else ""
    except ImmichError as problem:
        if problem.code not in ("immich_rights_missing", "immich_not_found"):
            raise
    version = server_version(account, address, key)
    return name, email, version


def server_version(account: Any, address: str, key: str | None) -> str:
    try:
        data = client.as_json(client.exchange(account, address, key, "GET", "/api/server/version", "version",
                                              seconds=client.JSON_SECONDS, limit=client.MAX_JSON))
    except ImmichError as problem:
        if problem.code in UNREACHABLE:
            raise
        return ""
    if isinstance(data, dict):
        parts = [data.get(name) for name in ("major", "minor", "patch")]
        if all(type(part) is int and 0 <= part < 100_000 for part in parts):
            return ".".join(str(part) for part in parts)
    return ""


def connect(store: Store, viewer: Viewer, key: str) -> dict[str, Any]:
    """Checks the key at once: refused, or lacking rights (``missing`` names them, nothing is kept); else it is kept
    sealed, with the Immich account it belongs to."""
    address = gate(store, viewer)
    key = clean_key(key)
    rights = rights_of(viewer.id, address, key)
    lacking = [right for right in NEEDED if right not in rights]
    if lacking:
        _logger().info("An Immich key lacks rights count=%s", len(lacking))
        raise fail("immich_rights_missing", missing=lacking)
    name, email, version = _about(viewer.id, address, key)
    now = _iso(_now()) or ""
    link = Link(address=address, key=key, rights=sorted(rights), name=name, email=email, version=version, since=now,
                ok_at=now)
    _keep(store, viewer.id, link)
    _logger().info("A person connected Immich")
    return state(store, viewer)


def check(store: Store, viewer: Viewer) -> dict[str, Any]:
    """Asks Immich again with the kept key (the card's "Prüfen"): reachable, still the key, which rights."""
    connection = usable(store, viewer)
    link = connection.link
    try:
        rights = rights_of(viewer.id, link.address, link.key)
        name, email, version = _about(viewer.id, link.address, link.key)
    except ImmichError as problem:
        connection._went_wrong(problem)
        return state(store, viewer)
    lacking = [right for right in NEEDED if right not in rights]
    link.rights = sorted(rights)
    link.name, link.email, link.version = name or link.name, email or link.email, version or link.version
    link.problem, link.missing = ("rights_missing", lacking) if lacking else ("", [])
    link.stale_since = ""
    link.ok_at = _iso(_now()) or ""
    _keep(store, viewer.id, link)
    return state(store, viewer)


def disconnect(store: Store, viewer: Viewer) -> dict[str, Any]:
    """Forgets the key (whatever the operator allows now); what was copied from Immich stays."""
    store.remove_link(viewer.id)
    store.commit()
    _logger().info("A person disconnected Immich")
    return state(store, viewer)


# --- What the card shows --------------------------------------------------------------------------------------------


def picker(store: Store, viewer: Viewer, link: Link | None) -> dict[str, Any]:
    """What the app takes, for the dialog (decisions 7, 8, 10)."""
    config = current()
    rights = set(link.rights) if link else set()
    return {
        "accepts": list(config.accepts),
        "limit": store.limit(viewer),
        "forms": list(config.forms),
        "albums": "album.read" in rights,
        "people": config.people and {"person.read", "face.read"} <= rights,
    }


def state(store: Store, viewer: Viewer) -> dict[str, Any]:
    settings = store.settings()
    link = load(store, viewer.id)
    base: dict[str, Any] = {
        "state": "none",
        "reason": None,
        "problem": None,
        "missing": [],
        "address": settings.address,
        "keys_page": client.keys_page(settings.address),
        "needed": list(NEEDED),
        "optional": list(optional()),
        "account": None,
        "version": None,
        "since": None,
        "ok_at": None,
        "stale_since": None,
        "picker": picker(store, viewer, None),
    }
    if not settings.allowed:
        return {**base, "state": "off", "reason": "server"}
    if not settings.address:
        return {**base, "state": "no_address"}
    if not store.allowed(viewer.id):
        return {**base, "state": "off", "reason": "account"}
    if link is None or not link.key:
        return base
    shown = {
        "account": {"name": link.name, "email": link.email} if (link.name or link.email) else None,
        "version": link.version or None,
        "since": link.since or None,
        "ok_at": link.ok_at or None,
        "picker": picker(store, viewer, link),
    }
    if link.address != settings.address:
        return {**base, **shown, "state": "refused", "problem": "moved", "picker": base["picker"]}
    if link.problem:
        return {**base, **shown, "state": "refused", "problem": link.problem, "missing": list(link.missing)}
    if link.stale_since:
        return {**base, **shown, "state": "unreachable", "stale_since": link.stale_since}
    return {**base, **shown, "state": "connected"}
