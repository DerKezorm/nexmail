"""A stand-in for Immich, as a real HTTP server on 127.0.0.1 (a port of its own), with the routes the module uses as
the real API has them (taken over from nexdiary's tests): ping and version, the key's own permissions, the own
account, the search by metadata and the smart search, an asset with its small and large picture and its original,
albums, people with their faces. Every key is made for the run; each key sees only its own photos, as in Immich. A
test can make it misbehave (``misbehave``) and reads what came (``requests``). Only the standard library: the pictures
are PNGs made here. Copied unchanged into every app."""

from __future__ import annotations

import json
import secrets
import struct
import threading
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

VERSION = {"major": 1, "minor": 140, "patch": 1}
ALL = ("asset.read", "asset.view", "asset.download", "album.read", "user.read", "person.read", "face.read")


def made_key() -> str:
    return secrets.token_urlsafe(32)


def png(width: int, height: int, colour: tuple[int, int, int] = (200, 120, 40)) -> bytes:
    """A real PNG of one colour."""
    row = b"\x00" + bytes(colour) * width
    raw = zlib.compress(row * height)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


@dataclass
class Asset:
    taken: str
    type: str = "IMAGE"
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    trashed: bool = False
    visibility: str = "timeline"
    original: bytes = b""
    #: The size Immich names (``exifInfo.fileSizeInByte``); 0: the original's length.
    size: int = 0
    duration: str = "0:00:00.00000"
    name: str = "IMG_0001.PNG"
    mime: str = "image/png"
    #: When it reached Immich (``createdAt``); empty: when it was taken.
    uploaded: str = ""
    #: What the smart search and the metadata search find it by.
    about: str = ""
    people: tuple[str, ...] = ()

    def json(self) -> dict[str, Any]:
        return {"id": self.id, "type": self.type, "fileCreatedAt": self.taken, "localDateTime": self.taken,
                "createdAt": self.uploaded or self.taken, "isTrashed": self.trashed, "visibility": self.visibility,
                "originalFileName": self.name, "originalMimeType": self.mime, "duration": self.duration,
                "exifInfo": {"fileSizeInByte": self.size or len(self.original)}}


@dataclass
class Seen:
    method: str
    path: str
    query: str
    host: str
    key: str
    body: Any


class FakeImmich:
    def __init__(self) -> None:
        #: Assets per key: a key sees only its own.
        self.libraries: dict[str, list[Asset]] = {}
        self.permissions: dict[str, tuple[str, ...]] = {}
        self.accounts: dict[str, tuple[str, str]] = {}
        #: Albums per key: ``(album id, name, [asset ids])``.
        self.albums: dict[str, list[tuple[str, str, list[str]]]] = {}
        #: People per key: ``(person id, name)``; their faces on assets by ``Asset.people``.
        self.people: dict[str, list[tuple[str, str]]] = {}
        #: Whether this Immich names a key's permissions (``GET /api/api-keys/me``, newer Immich).
        self.says_permissions = True
        self.smart = True
        self.requests: list[Seen] = []
        #: ``(handler, path)``: True when it answered itself.
        self.misbehave: Callable[[BaseHTTPRequestHandler, str], bool] | None = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.address = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def library(self, key: str, *assets: Asset, permissions: tuple[str, ...] = ALL, name: str = "Kim Example",
                email: str = "kim@example.com") -> None:
        self.libraries.setdefault(key, []).extend(assets)
        self.permissions[key] = permissions
        self.accounts[key] = (name, email)

    def calls(self, part: str) -> int:
        return sum(1 for seen in self.requests if part in seen.path)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def send_json(self, status: int, data: Any) -> None:
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def send_bytes(self, status: int, body: bytes, kind: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def missing(self, right: str) -> None:
                self.send_json(403, {"message": f"Missing required permission: {right}", "statusCode": 403})

            def _serve(self, method: str) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                key = self.headers.get("x-api-key") or ""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                path = parts.path
                fake.requests.append(Seen(method, path, parts.query, self.headers.get("Host") or "", key, body))
                if fake.misbehave is not None and fake.misbehave(self, path):
                    return
                query = parse_qs(parts.query)
                if path == "/api/server/ping":
                    return self.send_json(200, {"res": "pong"})
                if path == "/api/server/version":
                    return self.send_json(200, VERSION)
                if key not in fake.libraries:
                    return self.send_json(401, {"message": "Invalid API key", "statusCode": 401})
                allowed = fake.permissions[key]
                own = {asset.id: asset for asset in fake.libraries[key]}
                if path == "/api/api-keys/me":
                    if not fake.says_permissions:
                        return self.send_json(404, {"message": "Cannot GET /api/api-keys/me"})
                    return self.send_json(200, {"id": "k1", "name": "nex", "permissions": list(allowed)})
                if path == "/api/users/me":
                    if "user.read" not in allowed:
                        return self.missing("user.read")
                    name, email = fake.accounts[key]
                    return self.send_json(200, {"id": "u1", "name": name, "email": email})
                if path == "/api/albums":
                    if "album.read" not in allowed:
                        return self.missing("album.read")
                    return self.send_json(200, [{"id": aid, "albumName": name, "assetCount": len(ids),
                                                 "albumThumbnailAssetId": ids[0] if ids else None}
                                                for aid, name, ids in fake.albums.get(key, [])])
                if path == "/api/people":
                    if "person.read" not in allowed:
                        return self.missing("person.read")
                    return self.send_json(200, {"total": 1, "hidden": 0, "people": [
                        {"id": pid, "name": name, "isHidden": False} for pid, name in fake.people.get(key, [])]})
                if path.startswith("/api/people/") and path.endswith("/thumbnail"):
                    if "person.read" not in allowed:
                        return self.missing("person.read")
                    return self.send_bytes(200, png(16, 16, (40, 40, 200)), "image/png")
                if path == "/api/faces":
                    if "face.read" not in allowed:
                        return self.missing("face.read")
                    asset = own.get((query.get("id") or [""])[0])
                    if asset is None:
                        return self.send_json(400, {"message": "Not found"})
                    names = dict(fake.people.get(key, []))
                    return self.send_json(200, [{"id": f"f{index}", "imageWidth": 100, "imageHeight": 80,
                                                 "boundingBoxX1": 20, "boundingBoxY1": 10, "boundingBoxX2": 60,
                                                 "boundingBoxY2": 50, "person": {"id": pid, "name": names.get(pid, "")}}
                                                for index, pid in enumerate(asset.people)])
                if path in ("/api/search/metadata", "/api/search/smart") and method == "POST":
                    if "asset.read" not in allowed:
                        return self.missing("asset.read")
                    if path.endswith("smart") and not fake.smart:
                        return self.send_json(500, {"message": "Smart search is not enabled"})
                    body = body or {}
                    found = [asset for asset in fake.libraries[key]
                             if (not body.get("type") or asset.type == body["type"])
                             and (body.get("withDeleted") or not asset.trashed)]
                    for name, test in (("takenAfter", lambda a, v: datetime.fromisoformat(a.taken) >= v),
                                       ("takenBefore", lambda a, v: datetime.fromisoformat(a.taken) < v),
                                       ("createdAfter",
                                        lambda a, v: datetime.fromisoformat(a.uploaded or a.taken) >= v)):
                        if body.get(name):
                            moment = datetime.fromisoformat(body[name])
                            found = [asset for asset in found if test(asset, moment)]
                    if body.get("albumIds"):
                        inside = {i for aid, _n, ids in fake.albums.get(key, []) if aid in body["albumIds"]
                                  for i in ids}
                        found = [asset for asset in found if asset.id in inside]
                    if body.get("personIds"):
                        found = [asset for asset in found if set(asset.people) & set(body["personIds"])]
                    if body.get("query"):
                        found = [asset for asset in found if body["query"].lower() in asset.about.lower()]
                    for name in ("description", "city", "originalFileName"):
                        if body.get(name):
                            found = [asset for asset in found if body[name].lower() in asset.about.lower()]
                    found.sort(key=lambda asset: asset.taken, reverse=body.get("order") == "desc")
                    size = int(body.get("size") or 250)
                    number = int(body.get("page") or 1)
                    page = found[(number - 1) * size: number * size]
                    more = len(found) > number * size
                    return self.send_json(200, {"assets": {"total": len(found), "count": len(page),
                                                           "items": [asset.json() for asset in page],
                                                           "nextPage": str(number + 1) if more else None},
                                                "albums": {"total": 0, "count": 0, "items": []}})
                if path.startswith("/api/assets/"):
                    rest = path[len("/api/assets/"):].split("/")
                    asset = own.get(rest[0])
                    if asset is None:
                        return self.send_json(400, {"message": "Not found or no asset.read access"})
                    if len(rest) == 1:
                        if "asset.read" not in allowed:
                            return self.missing("asset.read")
                        return self.send_json(200, asset.json())
                    if rest[1] == "thumbnail":
                        if "asset.view" not in allowed:
                            return self.missing("asset.view")
                        size = (query.get("size") or ["thumbnail"])[0]
                        return self.send_bytes(200, png(64 if size == "preview" else 16, 48 if size == "preview"
                                                        else 12), "image/png")
                    if rest[1] == "original":
                        if "asset.download" not in allowed:
                            return self.missing("asset.download")
                        return self.send_bytes(200, asset.original, asset.mime)
                return self.send_json(404, {"message": f"Cannot {method} {path}"})

            def do_GET(self) -> None:
                self._serve("GET")

            def do_POST(self) -> None:
                self._serve("POST")

        return Handler
