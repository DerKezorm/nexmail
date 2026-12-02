"""One request to the Immich of this server, the way nexdiary worked it out (``services/immich.py`` there).

* **Only the one address the operator named** (decision 2): the address is checked when the operator keeps it, and
  every request is checked again against the address as it stands now; a person never names an address.
* **The address is a way into the own network** (SSRF): private addresses are fine (Immich lies there mostly), but it
  is resolved once and connected to exactly as checked, never link-local or a metadata service (``outbound``), no
  redirect followed, only http and https, a deadline for every request and its answer, answers read up to a size.
* **The key never goes back to the browser and never into the log**; the log names what was asked and how it ended,
  never the address, the key or a photo's id.
* **Some at a time:** at most ``PER_PERSON`` requests of one person and ``AT_ONCE`` on the server; the small pictures
  of a page wait in a line of their own (``waiting``) without holding a thread.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import IO, Any
from urllib.parse import urlsplit

import httpx

from . import outbound
from .config import current
from .errors import ImmichError, fail

#: For the tests: an ``httpx`` transport that stands in for Immich (the module's tests use a server of their own).
transport: httpx.BaseTransport | None = None
#: The clock of the deadlines; the tests put their own in.
ticks: Callable[[], float] = time.monotonic
#: Resolves a name to its addresses; the tests put their own in.
resolver: Callable[[str, int], list[str]] = outbound.resolve

JSON_SECONDS = 10.0
THUMB_SECONDS = 10.0
CONNECT_SECONDS = 5.0
#: An original: at least a minute, and as long as it takes at 1 MB a second (a video at home), at most an hour.
ORIGINAL_SECONDS = 60.0
ORIGINAL_RATE = 1024 * 1024
ORIGINAL_MAX_SECONDS = 3600.0
MAX_JSON = 8 * 1024 * 1024
MAX_THUMB = 4 * 1024 * 1024
URL_MAX = 255
AT_ONCE = 8
PER_PERSON = 6
WAIT_SECONDS = 10.0
THUMBS_AT_ONCE = 4
THUMBS_WAITING = 140

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_MISSING = re.compile(r"[a-z]+(?:\.[a-z]+)+")


def _logger() -> logging.Logger:
    return logging.getLogger(current().logger)


# --- The address ----------------------------------------------------------------------------------------------------


def normal_host(host: str) -> str:
    """A host as it is compared: an address literal in its one written form, a name in lower case and as ASCII.
    ``ValueError`` for anything that is neither."""
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return str(outbound.ip_of(host))
    except ValueError:
        pass
    try:
        name = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("not a name") from exc
    if not name or len(name) > 253 or not all(_LABEL.match(label) for label in name.split(".")):
        raise ValueError("not a name")
    return name


def check_address(url: str) -> str:
    """The address of an Immich, cleaned: http or https, a host, a port if one is written, no credentials, query or
    fragment, and no path but ``/api`` (dropped: the API lies there anyway). An address that is never reached
    (link-local, a metadata service) is refused here already, and again at every request."""
    url = (url or "").strip()
    if not url or len(url) > URL_MAX:
        raise fail("immich_address_invalid")
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise fail("immich_address_invalid") from exc
    if parts.scheme.lower() not in ("http", "https") or not hostname or parts.username or parts.password:
        raise fail("immich_address_invalid")
    if parts.query or parts.fragment or parts.path.rstrip("/").lower() not in ("", "/api"):
        raise fail("immich_address_invalid")
    try:
        host = normal_host(hostname)
    except ValueError as exc:
        raise fail("immich_address_invalid") from exc
    try:
        literal = outbound.ip_of(host)
    except ValueError:
        literal = None
    if literal is not None and outbound.never(literal):
        raise fail("immich_address_refused")
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme.lower()}://{shown}{f':{port}' if port is not None else ''}"


def keys_page(address: str) -> str:
    """Where a person makes a key in this Immich (its account settings, part "API keys"), or ""."""
    return f"{address}/user-settings?isOpen=api-keys" if address else ""


def _no_rule(_ip: Any) -> None:
    """Private and public alike: what may be reached is the operator's one address."""


def target(address: str, path: str) -> outbound.Target:
    """The address checked again and resolved once (``outbound.pin``)."""
    clean = check_address(address)
    try:
        return outbound.pin(clean + path, resolver, _no_rule)
    except outbound.Refused as exc:
        raise fail("immich_address_refused") from exc
    except outbound.Unreachable as exc:
        raise fail("immich_unreachable") from exc


# --- Places ---------------------------------------------------------------------------------------------------------

_server_slots = threading.BoundedSemaphore(AT_ONCE)
_people: dict[Any, int] = {}
_people_lock = threading.Lock()
_lines: dict[Any, tuple[asyncio.Semaphore, list[int]]] = {}


@contextmanager
def _slot(account: Any) -> Iterator[None]:
    with _people_lock:
        if _people.get(account, 0) >= PER_PERSON:
            raise fail("immich_busy")
        _people[account] = _people.get(account, 0) + 1
    try:
        if not _server_slots.acquire(timeout=WAIT_SECONDS):
            raise fail("immich_busy")
        try:
            yield
        finally:
            _server_slots.release()
    finally:
        with _people_lock:
            _people[account] -= 1
            if _people[account] <= 0:
                del _people[account]


@asynccontextmanager
async def waiting(account: Any) -> AsyncIterator[None]:
    """A place in the line of one person's small pictures: a page asks for sixty at once."""
    line = _lines.get(account)
    if line is None:
        line = _lines[account] = (asyncio.Semaphore(THUMBS_AT_ONCE), [0])
    if line[1][0] >= THUMBS_WAITING:
        raise fail("immich_busy")
    line[1][0] += 1
    try:
        async with line[0]:
            yield
    finally:
        line[1][0] -= 1
        if line[1][0] == 0 and _lines.get(account) is line:
            del _lines[account]


def forget() -> None:
    """For the tests."""
    with _people_lock:
        _people.clear()
    _lines.clear()


# --- One request ----------------------------------------------------------------------------------------------------


def missing_of(answer: httpx.Response) -> list[str]:
    """The rights Immich names in a refusal of 403 ("Missing required permission: asset.read")."""
    try:
        text = str(answer.json().get("message") or "")
    except (ValueError, AttributeError):
        return []
    return [found for found in _MISSING.findall(text.lower()) if "." in found][:10]


def judge(answer: httpx.Response) -> None:
    status = answer.status_code
    if status in (200, 206):
        return
    if 300 <= status < 400:
        raise fail("immich_redirect")
    if status == 401:
        raise fail("immich_key_refused")
    if status == 403:
        raise fail("immich_rights_missing", missing=missing_of(answer))
    if status in (400, 404):
        # Immich answers 400 for a photo that is not the key's to read, 404 for an address that is not its API.
        raise fail("immich_not_found")
    raise fail("immich_failed", answered=status)


def wants(kinds: tuple[str, ...]) -> Callable[[httpx.Response], None]:
    """Refuses an answer of 200 whose type is not one of ``kinds`` before its body is read."""

    def accept(answer: httpx.Response) -> None:
        if answer.status_code not in (200, 206):
            return
        kind = answer.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if not any(kind == wanted or (wanted.endswith("/") and kind.startswith(wanted)) for wanted in kinds):
            raise fail("immich_unreadable")

    return accept


def certificate_refused(exc: BaseException) -> bool:
    """Whether a failed connection failed on the certificate, however deep in the chain of causes."""
    seen: BaseException | None = exc
    for _ in range(10):
        if seen is None:
            return False
        if isinstance(seen, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(seen):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _log(what: str, status: str, started: float) -> None:
    _logger().info("Immich %s status=%s seconds=%.1f", what, status, ticks() - started)


def exchange(account: Any, address: str, key: str | None, method: str, path: str, what: str, *, seconds: float,
             limit: int, accept: Callable[[httpx.Response], None] | None = None, sink: IO[bytes] | None = None,
             judged: bool = True, extra_headers: dict[str, str] | None = None, **sent: Any) -> httpx.Response:
    """One request to the Immich at ``address``, with the person's key (None: without one, the operator's check).
    Every way it ends is logged without anything of the person."""
    place = target(address, path)
    headers = {"accept": "application/json" if limit == MAX_JSON else "*/*"}
    if key:
        headers["x-api-key"] = key
    headers.update(extra_headers or {})
    with _slot(account):
        started = ticks()
        try:
            with outbound.client(transport) as session:
                answer = outbound.send(session, method, place, headers, deadline=started + seconds, ticks=ticks,
                                       limit=limit, connect_seconds=CONNECT_SECONDS, accept=accept, sink=sink, **sent)
        except (outbound.Late, httpx.TimeoutException) as exc:
            _log(what, "timeout", started)
            raise fail("immich_timeout") from exc
        except outbound.TooLarge as exc:
            _log(what, "too-large", started)
            raise fail("immich_too_large") from exc
        except outbound.Refused as exc:
            _log(what, "unreadable", started)
            raise fail("immich_unreadable") from exc
        except httpx.HTTPError as exc:
            if certificate_refused(exc):
                # Checked, never switched off: a certificate the server does not trust (made by oneself) is said
                # as such, with the way out (http in the home network, or a certificate the server trusts).
                _log(what, "tls", started)
                raise fail("immich_tls") from exc
            _log(what, "unreachable", started)
            raise fail("immich_unreachable") from exc
        except ImmichError as exc:
            _log(what, exc.code, started)
            raise
    if judged:
        try:
            judge(answer)
        except ImmichError:
            _log(what, f"http-{answer.status_code}", started)
            raise
    _log(what, "ok" if answer.status_code in (200, 206) else f"http-{answer.status_code}", started)
    return answer


def as_json(answer: httpx.Response) -> Any:
    try:
        return answer.json()
    except ValueError as exc:
        raise fail("immich_unreadable") from exc


def original_seconds(size: int | None) -> float:
    """The deadline of an original of ``size`` bytes."""
    if not size or size <= 0:
        return ORIGINAL_SECONDS
    return min(ORIGINAL_MAX_SECONDS, max(ORIGINAL_SECONDS, size / ORIGINAL_RATE))
