"""The dialog's ways through the person's Immich (decision 4, from nexdiary's ``immich_browse.py``): the timeline
(newest first, a page at a time, a day or a month to jump to), what is new in Immich (uploaded lately: Immich often
gets a phone's photos hours late), the albums, a search (Immich's smart search, else its search by description, place
and file name), and where the app has them the people with their faces (decision 10).

Every entry says what the dialog needs before anything is fetched (decision 8): photo or video, a video's length, the
size of the original as Immich names it (so that what is larger than the app takes is greyed out, nothing loaded in
vain), when it was taken. Only what the app takes is listed (``AppConfig.accepts``); nothing in the bin, nothing hidden
(the motion of a live photo) and nothing locked away. A search word travels in the body of a request, never in an
address or the log."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from datetime import time as daytime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import current
from .errors import ImmichError, fail
from .link import Connection
from .model import Face

PAGE = 60
PAGES_MAX = 2000
ALBUMS_MAX = 500
PEOPLE_MAX = 1000
SEARCH_WORD_MAX = 100
RECENT_HOURS = 48
RECENT_MAX = 60
NAME_MAX = 200
#: Fields of Immich's metadata search that stand in for the smart search where it is not there.
METADATA_FIELDS = ("description", "city", "originalFileName")
ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_DURATION = re.compile(r"^(\d{1,4}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?$")
KINDS = {"IMAGE": "image", "VIDEO": "video"}


def check_id(value: Any) -> str:
    """An id of Immich (an asset, an album, a person); "not found" for anything else."""
    value = value.lower() if isinstance(value, str) else ""
    if not ID.match(value):
        raise fail("immich_not_found")
    return value


def check_page(page: Any) -> int:
    if type(page) is not int or not 1 <= page <= PAGES_MAX:
        raise fail("immich_page_invalid")
    return page


def check_word(value: str) -> str:
    word = " ".join(_CONTROL.sub(" ", value or "").split())
    if not word:
        raise fail("immich_search_empty")
    return word[:SEARCH_WORD_MAX]


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def duration_ms(value: Any) -> int | None:
    """``0:00:12.345000`` (Immich's way) in milliseconds."""
    found = _DURATION.match(value.strip()) if isinstance(value, str) else None
    if not found:
        return None
    hours, minutes, seconds, fraction = found.groups()
    total = (int(hours) * 3600 + int(minutes) * 60 + int(seconds)) * 1000
    return total + int((fraction or "0").ljust(3, "0")[:3])


def _plain(value: Any) -> str:
    name = " ".join(_CONTROL.sub(" ", str(value or "")).split())
    return name.replace("/", "_").replace("\\", "_")


def clean_name(value: Any) -> str:
    return _plain(value)[:NAME_MAX]


#: A name that is no name: Immich's id of an asset or another bare UUID, as some uploaders leave as the "original" name
#: (also the form of an iPhone's own id, ``…/L0/001``, its slashes made ``_`` by ``clean_name``).
_NO_NAME = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}(?:_L0_\d+)?$", re.IGNORECASE)
_ENDING = re.compile(r"\.[A-Za-z0-9]{1,8}$")
#: The ending of an original that has none in its name, by the type Immich names (``originalMimeType``).
TYPE_ENDINGS = {
    "image/jpeg": ".jpg", "image/heic": ".heic", "image/heif": ".heif", "image/png": ".png", "image/webp": ".webp",
    "image/gif": ".gif", "image/avif": ".avif", "image/tiff": ".tif", "image/x-adobe-dng": ".dng",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm", "video/x-matroska": ".mkv",
    "video/3gpp": ".3gp", "video/x-msvideo": ".avi", "video/mpeg": ".mpg",
}


def file_name(item: dict[str, Any], ending: str | None = None) -> str:
    """The name a file taken from Immich keeps in the app (since 0.1.1): Immich's original name (``originalFileName``,
    ``IMG_1234.HEIC``), never Immich's id of it. ``ending`` (``.jpg`` for the forms ``preview`` and ``mail``) takes the
    place of the original's; without it the original keeps its own, or gets the one of its type where the name has none.

    Where Immich knows no name, or only a bare UUID (some uploaders leave the id as the name), the name is made of when
    it was taken, the way cameras name their files: ``IMG_20261120_100000`` for a photo, ``VID_…`` for a video (Immich's
    local time of it where it names one); without a time ``immich-<first eight of the id>``."""
    named = _plain(item.get("originalFileName"))[:1000]
    found = _ENDING.search(named)
    stem = named[: found.start()] if found else named
    own = found.group(0) if found else ""
    if not stem.strip(" .") or _NO_NAME.match(stem):
        moment = _moment(item.get("localDateTime")) or _moment(item.get("fileCreatedAt"))
        prefix = "VID" if KINDS.get(str(item.get("type") or "")) == "video" else "IMG"
        stem = moment.strftime(f"{prefix}_%Y%m%d_%H%M%S") if moment else f"immich-{str(item.get('id') or '')[:8]}"
    if ending is None:
        ending = own or TYPE_ENDINGS.get(str(item.get("originalMimeType") or "").split(";", 1)[0].strip().lower(), "")
    return (stem[: NAME_MAX - len(ending)] + ending) if ending else stem[:NAME_MAX]


def entry(item: Any) -> dict[str, Any] | None:
    """An asset of Immich as the dialog shows it, or None where it is not offered (a kind the app does not take, in
    the bin, hidden or locked, no time)."""
    if not isinstance(item, dict):
        return None
    asset = str(item.get("id") or "").lower()
    kind = KINDS.get(str(item.get("type") or ""))
    if not ID.match(asset) or kind is None or kind not in current().accepts or item.get("isTrashed"):
        return None
    if item.get("visibility") in ("hidden", "locked"):
        return None
    taken = _moment(item.get("fileCreatedAt")) or _moment(item.get("localDateTime"))
    if taken is None:
        return None
    exif = item.get("exifInfo") if isinstance(item.get("exifInfo"), dict) else {}
    size = exif.get("fileSizeInByte")
    return {
        "id": asset,
        "kind": kind,
        "taken_at": taken.isoformat(),
        "duration_ms": duration_ms(item.get("duration")) if kind == "video" else None,
        "size": size if type(size) is int and size >= 0 else None,
        "name": file_name(item),
    }


def _type() -> dict[str, str]:
    accepts = current().accepts
    return {"type": "IMAGE"} if accepts == ("image",) else {"type": "VIDEO"} if accepts == ("video",) else {}


def _body(**more: Any) -> dict[str, Any]:
    return {"size": PAGE, "withExif": True, "withDeleted": False, **_type(), **more}


def _page_of(data: Any) -> tuple[list[tuple[dict[str, Any], Any]], int | None]:
    assets = data.get("assets") if isinstance(data, dict) else None
    items = assets.get("items") if isinstance(assets, dict) else None
    if not isinstance(items, list):
        raise fail("immich_unreadable")
    found: list[tuple[dict[str, Any], Any]] = []
    seen: set[str] = set()
    for item in items[: PAGE * 2]:
        shown = entry(item)
        if shown is not None and shown["id"] not in seen:
            seen.add(shown["id"])
            found.append((shown, item))
    following = assets.get("nextPage")
    try:
        number = int(following) if following not in (None, "") else None
    except (TypeError, ValueError):
        number = None
    return found, number


def _listing(connection: Connection, body: dict[str, Any], what: str,
             path: str = "metadata") -> tuple[list[tuple[dict[str, Any], Any]], int | None]:
    return _page_of(connection.json("POST", f"/api/search/{path}", what, json=body))


def _zone(name: str) -> Any:
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def until_of(value: str, zone_name: str) -> datetime | None:
    """The end of a day (``YYYY-MM-DD``) or of a month (``YYYY-MM``) in the person's zone: the timeline starts with
    the photos taken before it. Empty: from the newest on."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}", value):
            first = date.fromisoformat(value + "-01")
            following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            following = date.fromisoformat(value) + timedelta(days=1)
        else:
            raise ValueError(value)
        if not 1900 <= following.year <= 2200:
            raise ValueError(value)
    except ValueError as exc:
        raise fail("immich_until_invalid") from exc
    return datetime.combine(following, daytime.min, tzinfo=_zone(zone_name)).astimezone(UTC)


def _z(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def timeline(connection: Connection, *, until: str, page: int, zone: str) -> dict[str, Any]:
    page = check_page(page)
    ended = until_of(until, zone)
    body = _body(page=page, order="desc")
    if ended is not None:
        body["takenBefore"] = _z(ended)
    found, following = _listing(connection, body, "timeline")
    return {"assets": [shown for shown, _ in found[:PAGE]], "next": following}


def recent(connection: Connection, *, now: datetime | None = None) -> dict[str, Any]:
    """What was uploaded lately (``RECENT_HOURS``), newest upload first, at most ``RECENT_MAX``."""
    since = (now or datetime.now(UTC)) - timedelta(hours=RECENT_HOURS)
    body = _body(page=1, order="desc", createdAfter=_z(since))
    body["size"] = RECENT_MAX * 2
    found, following = _listing(connection, body, "recent")

    def uploaded(pair: tuple[dict[str, Any], Any]) -> datetime:
        item = pair[1] if isinstance(pair[1], dict) else {}
        return _moment(item.get("createdAt")) or datetime.fromisoformat(pair[0]["taken_at"])

    found.sort(key=uploaded, reverse=True)
    shown = [{**pair[0], "uploaded_at": uploaded(pair).isoformat()} for pair in found[:RECENT_MAX]]
    return {"assets": shown, "next": None, "more": bool(following) or len(found) > RECENT_MAX}


def albums(connection: Connection) -> dict[str, Any]:
    data = connection.json("GET", "/api/albums", "albums")
    if not isinstance(data, list):
        raise fail("immich_unreadable")
    out: list[dict[str, Any]] = []
    for item in data[:ALBUMS_MAX]:
        if not isinstance(item, dict):
            continue
        album = str(item.get("id") or "").lower()
        if not ID.match(album):
            continue
        count = item.get("assetCount")
        cover = str(item.get("albumThumbnailAssetId") or "").lower()
        out.append({"id": album, "name": clean_name(item.get("albumName"))[:120],
                    "count": count if type(count) is int and count >= 0 else 0,
                    "cover": cover if ID.match(cover) else None})
    out.sort(key=lambda album: album["name"].casefold())
    return {"albums": out}


def album_assets(connection: Connection, album: str, *, page: int) -> dict[str, Any]:
    wanted = check_id(album)
    found, following = _listing(connection, _body(page=check_page(page), order="desc", albumIds=[wanted]), "album")
    return {"assets": [shown for shown, _ in found[:PAGE]], "next": following}


def search(connection: Connection, word: str, *, page: int) -> dict[str, Any]:
    """Immich's smart search (by what a photo shows), and where it is not there its search by description, place and
    file name (one page)."""
    word = check_word(word)
    page = check_page(page)
    try:
        found, following = _listing(connection, _body(page=page, query=word), "search", "smart")
        mode = "smart"
    except ImmichError as problem:
        if problem.code not in ("immich_not_found", "immich_failed"):
            raise
        mode, found, following = "metadata", [], None
        if page == 1:
            seen: set[str] = set()
            for name in METADATA_FIELDS:
                part, _more = _listing(connection, _body(page=1, order="desc", **{name: word}), "search")
                for pair in part:
                    if pair[0]["id"] not in seen:
                        seen.add(pair[0]["id"])
                        found.append(pair)
            found.sort(key=lambda pair: pair[0]["taken_at"], reverse=True)
    return {"assets": [shown for shown, _ in found[:PAGE]], "next": following, "mode": mode}


# --- People (decision 10) -------------------------------------------------------------------------------------------


def _people_allowed(connection: Connection) -> None:
    if not current().people or not connection.may("person.read", "face.read"):
        raise fail("immich_no_people")


def people(connection: Connection) -> dict[str, Any]:
    """The named people of Immich that are not hidden, by name."""
    _people_allowed(connection)
    data = connection.json("GET", "/api/people", "people", params={"withHidden": "false", "size": PEOPLE_MAX})
    items = data.get("people") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise fail("immich_unreadable")
    out = []
    for item in items[:PEOPLE_MAX]:
        if not isinstance(item, dict) or item.get("isHidden"):
            continue
        person = str(item.get("id") or "").lower()
        name = clean_name(item.get("name"))[:120]
        if ID.match(person) and name:
            out.append({"id": person, "name": name})
    out.sort(key=lambda person: person["name"].casefold())
    return {"people": out}


def person_assets(connection: Connection, person: str, *, page: int) -> dict[str, Any]:
    _people_allowed(connection)
    wanted = check_id(person)
    found, following = _listing(connection, _body(page=check_page(page), order="desc", personIds=[wanted]), "person")
    return {"assets": [shown for shown, _ in found[:PAGE]], "next": following}


def _ratio(value: Any, whole: Any) -> float | None:
    if type(value) not in (int, float) or type(whole) not in (int, float) or whole <= 0:
        return None
    return min(1.0, max(0.0, float(value) / float(whole)))


def faces(connection: Connection, asset: str) -> list[Face]:
    """The faces Immich found on a photo, with the person where it knows one; empty where the app has no people or the
    key may not read them."""
    if not current().people or not connection.may("person.read", "face.read"):
        return []
    data = connection.json("GET", "/api/faces", "faces", params={"id": check_id(asset)})
    if not isinstance(data, list):
        raise fail("immich_unreadable")
    out: list[Face] = []
    for item in data[:50]:
        if not isinstance(item, dict):
            continue
        width, height = item.get("imageWidth"), item.get("imageHeight")
        left, top = _ratio(item.get("boundingBoxX1"), width), _ratio(item.get("boundingBoxY1"), height)
        right, bottom = _ratio(item.get("boundingBoxX2"), width), _ratio(item.get("boundingBoxY2"), height)
        if None in (left, top, right, bottom) or right <= left or bottom <= top:  # type: ignore[operator]
            continue
        person = item.get("person") if isinstance(item.get("person"), dict) else {}
        person_id = str(person.get("id") or "").lower()
        out.append(Face(x=round(left, 4), y=round(top, 4), width=round(right - left, 4),  # type: ignore[operator]
                        height=round(bottom - top, 4),  # type: ignore[operator]
                        person_id=person_id if ID.match(person_id) else "",
                        name=clean_name(person.get("name"))[:120]))
    return out
