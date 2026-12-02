"""What comes from Immich as bytes: the small pictures of the dialog (through the app, never from Immich into the
browser; checked to be pictures, kept by nobody), and the photo or video taken (decisions 5 to 8).

Taking copies: the module fetches the file once, in the form the app chose (``original``, ``preview``, ``mail``),
into a file of its own (never a whole video in memory), and hands it to the app (``Store.take``), which keeps it the
way it keeps an upload, with its handling of place and camera data. After that the file belongs to the app: it stays
when it is deleted in Immich or Immich is down. Before anything is fetched the size Immich names is held against the
app's limit (decision 8); a file without a size is held against it while it comes."""

from __future__ import annotations

import io
import logging
import tempfile
from typing import Any

from . import browse, client, pictures
from .config import current
from .errors import ImmichError, fail
from .link import Connection
from .model import Fetched, Store, Viewer

#: The large picture Immich makes (1440 pixels by default) is never larger.
MAX_PREVIEW = 32 * 1024 * 1024
#: An original without a limit of the app is read up to this (a long video at home).
MAX_ORIGINAL = 64 * 1024 * 1024 * 1024
#: Kept in memory up to this, beyond in a file of its own.
IN_MEMORY = 8 * 1024 * 1024
#: The form "mail": a JPEG of this quality where Immich made its large picture in another format.
MAIL_QUALITY = 85
ENDINGS = {"image/jpeg": ".jpg", "image/webp": ".webp", "image/png": ".png"}


def _logger() -> logging.Logger:
    return logging.getLogger(current().logger)


def thumbnail(connection: Connection, asset: str) -> tuple[bytes, str]:
    """The small picture of a photo or video, passed on and never kept."""
    answer = connection.call("GET", f"/api/assets/{browse.check_id(asset)}/thumbnail", "thumbnail",
                             seconds=client.THUMB_SECONDS, limit=client.MAX_THUMB, accept=client.wants(("image/",)),
                             params={"size": "thumbnail"})
    kind = pictures.checked(answer.content)
    if kind is None:
        raise fail("immich_unreadable")
    return answer.content, kind


def person_thumbnail(connection: Connection, person: str) -> tuple[bytes, str]:
    """The face of a person of Immich (the tab "Personen")."""
    if not current().people or not connection.may("person.read", "face.read"):
        raise fail("immich_no_people")
    answer = connection.call("GET", f"/api/people/{browse.check_id(person)}/thumbnail", "face",
                             seconds=client.THUMB_SECONDS, limit=client.MAX_THUMB, accept=client.wants(("image/",)))
    kind = pictures.checked(answer.content)
    if kind is None:
        raise fail("immich_unreadable")
    return answer.content, kind


def faces(connection: Connection, asset: str) -> dict[str, Any]:
    """The faces on a photo, for the crop of a contact's photo (decision 10)."""
    if not current().people or not connection.may("person.read", "face.read"):
        raise fail("immich_no_people")
    return {"faces": [face.json() for face in browse.faces(connection, asset)]}


def _as_jpeg(file: Any) -> Any:
    """The large picture as a JPEG (the form ``mail``: HEIC or WebP do not arrive everywhere). Needs Pillow, which
    every app with mail has; without it the picture stays as it came."""
    file.seek(0)
    head = file.read(16)
    if pictures.sniff(head) == "jpeg":
        return file
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - every app has Pillow
        return file
    file.seek(0)
    try:
        with Image.open(file) as image:
            if image.width * image.height > pictures.MAX_PIXELS:
                raise fail("immich_unreadable")
            drawn = image.convert("RGB")
            out = tempfile.SpooledTemporaryFile(max_size=IN_MEMORY)  # noqa: SIM115 (closed by the caller)
            drawn.save(out, "JPEG", quality=MAIL_QUALITY)
    except ImmichError:
        raise
    except Exception as exc:  # a broken picture fails in the decoder's own way
        raise fail("immich_unreadable") from exc
    file.close()
    return out


def take(store: Store, viewer: Viewer, connection: Connection, asset: str, form: str,
         target: dict[str, Any]) -> dict[str, Any]:
    """Copies one photo or video into the app: checked to be one the app takes, in a form it offers, not larger than
    its limit, fetched, and kept by the app (``Store.take``)."""
    config = current()
    asset = browse.check_id(asset)
    if form not in config.forms:
        raise fail("immich_form_invalid")
    info = connection.json("GET", f"/api/assets/{asset}", "asset")
    if not isinstance(info, dict) or str(info.get("id") or "").lower() != asset:
        raise fail("immich_unreadable")
    shown = browse.entry(info)
    if shown is None:
        if browse.KINDS.get(str(info.get("type") or "")) not in (None, *config.accepts):
            raise fail("immich_kind_refused")
        raise fail("immich_not_found")
    limit = store.limit(viewer)
    original = form == "original"
    if not original and shown["kind"] != "image":
        raise fail("immich_kind_refused")
    size = shown["size"]
    if original and limit is not None and size is not None and size > limit:
        raise fail("immich_over_limit", size=size, limit=limit)
    # The app says before anything is loaded whether it would keep it there (its right to write, a locked place, its
    # storage): nothing is fetched in vain.
    admit = getattr(store, "admit", None)
    if admit is not None:
        admit(viewer, target, shown["name"] if original else browse.file_name(info, ".jpg"), size if original else None)
    path = f"/api/assets/{asset}/original" if original else f"/api/assets/{asset}/thumbnail"
    most = (limit if limit is not None else MAX_ORIGINAL) if original else MAX_PREVIEW
    sink: Any = tempfile.SpooledTemporaryFile(max_size=IN_MEMORY)  # noqa: SIM115 (closed below)
    try:
        try:
            answer = connection.call("GET", path, "original" if original else form,
                                     seconds=client.original_seconds(size) if original else client.JSON_SECONDS,
                                     limit=most, sink=sink, **({} if original else {"params": {"size": "preview"}}))
        except ImmichError as problem:
            if problem.code == "immich_too_large" and original and limit is not None:
                raise fail("immich_over_limit", size=size, limit=limit) from problem
            raise
        mime = answer.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if original:
            mime = str(info.get("originalMimeType") or mime or "application/octet-stream")[:100]
            name = shown["name"]
        else:
            if form == "mail":
                sink = _as_jpeg(sink)
                mime = "image/jpeg"
            else:
                sink.seek(0)
                mime = pictures.KINDS.get(pictures.sniff(sink.read(16)) or "", mime)
            name = browse.file_name(info, ENDINGS.get(mime, ""))
        sink.seek(0, io.SEEK_END)
        length = sink.tell()
        sink.seek(0)
        if length == 0:
            raise fail("immich_unreadable")
        try:
            found_faces = browse.faces(connection, asset) if shown["kind"] == "image" else []
        except ImmichError:
            found_faces = []
        fetched = Fetched(asset=asset, name=name, mime=mime, size=length, kind=shown["kind"], form=form, file=sink,
                          taken_at=shown["taken_at"], faces=found_faces)
        kept = store.take(viewer, fetched, target)
        store.commit()
        _logger().info("A file was taken from Immich kind=%s form=%s size=%s", shown["kind"], form, length)
        return kept
    finally:
        sink.close()
