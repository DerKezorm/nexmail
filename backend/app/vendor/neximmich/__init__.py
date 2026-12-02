"""neximmich: "Aus Immich", the same in every nex app that takes photos (server, page, later the iPhone apps).

Vendored unchanged into ``backend/app/vendor/neximmich/``; a test in the app compares the files with the checksums in
``MANIFEST.json``, so a change is made in the module's source, never in the copy. Needs FastAPI and httpx; Pillow
only for the form ``mail`` (a JPEG made of a large picture in another format).

- ``config``: what the app takes (photos, videos), in which forms (original, preview, mail), whether it has people;
- ``model``: ``Viewer``, ``Settings``, ``Fetched``, ``Face`` and the ``Store`` the app implements over its own tables;
- ``client`` and ``outbound``: one request to the Immich the operator named, checked against SSRF;
- ``link``: the connection of a person with a key of its own, its rights, the states of the card;
- ``admin``: the operator's card (allowed, the one address, its check);
- ``browse``: timeline, new in Immich, albums, search, people;
- ``fetch``: the small pictures, the faces, and taking a photo or video into the app;
- ``api``: the routes (``from app.vendor.neximmich import api``).
"""

from __future__ import annotations

from . import admin, browse, client, fetch, link, outbound, pictures
from .config import FORMS, KINDS, AppConfig, configure, current
from .errors import CODES, MESSAGES, ImmichError
from .link import NEEDED, PEOPLE
from .model import Face, Fetched, Settings, Store, Viewer

__version__ = "0.1.2"

__all__ = [
    "CODES",
    "FORMS",
    "KINDS",
    "MESSAGES",
    "NEEDED",
    "PEOPLE",
    "AppConfig",
    "Face",
    "Fetched",
    "ImmichError",
    "Settings",
    "Store",
    "Viewer",
    "__version__",
    "admin",
    "browse",
    "client",
    "configure",
    "current",
    "fetch",
    "link",
    "outbound",
    "pictures",
]
