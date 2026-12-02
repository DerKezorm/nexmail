"""What the module and the app hand each other: who asks (``Viewer``), the operator's settings (``Settings``), a file
fetched from Immich (``Fetched``) with the faces on it (``Face``), and the ``Store`` the app implements over its own
tables. Only the standard library."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import IO, Any, Protocol


@dataclass(frozen=True)
class Viewer:
    """The account that asks: its id, whether it is an operator, its language (``de``, ``en`` …)."""

    id: Any
    operator: bool = False
    language: str = "en"


@dataclass(frozen=True)
class Settings:
    """The operator's settings (decision 2): the one address of the Immich of this server ("" while none is named) and
    whether Immich is allowed at all (off on a new server)."""

    address: str = ""
    allowed: bool = False


@dataclass(frozen=True)
class Face:
    """A face Immich found on a photo: the box relative to the picture (0 to 1 from the top left), and the person it
    belongs to where Immich knows one (decision 10, for the crop of a contact's photo)."""

    x: float
    y: float
    width: float
    height: float
    person_id: str = ""
    name: str = ""

    def json(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height,
                "person_id": self.person_id or None, "name": self.name or None}


@dataclass
class Fetched:
    """A photo or video copied from Immich (decision 5), for the app to keep through its own way of uploading
    (decision 6). ``file`` is open for reading at its start; the module closes it after ``Store.take``.

    ``name`` is the file's own name in Immich (``originalFileName``, ``IMG_1234.HEIC``; since 0.1.1 never Immich's id,
    see ``browse.file_name``), with the ending of the form for ``preview`` and ``mail`` (``IMG_1234.jpg``): the app
    keeps the file under this name, as an upload under its own. ``mime`` what Immich says it is (the app decides by
    the content, as for an upload), ``kind`` ``image`` or ``video``, ``form`` the form chosen, ``taken_at`` when it was
    taken (ISO, or ""), ``faces`` the faces on it where the app has people and the key may read them (else empty)."""

    asset: str
    name: str
    mime: str
    size: int
    kind: str
    form: str
    file: IO[bytes]
    taken_at: str = ""
    faces: list[Face] = field(default_factory=list)

    def chunks(self, size: int = 1024 * 1024) -> Iterator[bytes]:
        """The bytes in pieces, from the start."""
        self.file.seek(0)
        while True:
            piece = self.file.read(size)
            if not piece:
                return
            yield piece

    def read(self) -> bytes:
        """All bytes at once (only for what is small: a contact's photo)."""
        self.file.seek(0)
        return self.file.read()


class Store(Protocol):
    """The app's side, over its own tables and settings, bound to one session of the request."""

    def settings(self) -> Settings:
        """The operator's settings as they stand."""
        ...

    def save_settings(self, settings: Settings) -> None:
        """Keeps the operator's settings (the module checked the address)."""
        ...

    def allowed(self, account: Any) -> bool:
        """The right "Immich erlaubt" of the account (module konten, ``set_right(…, "immich", …)``; on at first)."""
        ...

    def link(self, account: Any) -> str | None:
        """The account's sealed connection, or None."""
        ...

    def save_link(self, account: Any, sealed: str) -> None:
        ...

    def remove_link(self, account: Any) -> None:
        ...

    def links(self) -> int:
        """How many accounts have a connection (the operator's card says it, never whose)."""
        ...

    def seal(self, account: Any, text: str) -> str:
        """Seals the connection of this account (the app's key, bound to the account: a value sealed for one account
        never opens for another)."""
        ...

    def unseal(self, account: Any, sealed: str) -> str:
        """The text, or "" when it does not open (a backup of another server): then there is no connection."""
        ...

    def time_zone(self, account: Any) -> str:
        """The account's time zone (``Europe/Berlin``), "" for the server's: a day or month to jump to in the timeline
        ends at midnight there."""
        ...

    def limit(self, viewer: Viewer) -> int | None:
        """The largest file in bytes the app takes from this account (the operator's limit per file), None for none
        (decision 8: larger ones are greyed out in the dialog with size and limit)."""
        ...

    def admit(self, viewer: Viewer, target: dict[str, Any], name: str, size: int | None) -> None:
        """Optional: refuses before anything is fetched what ``take`` would refuse (no right to write the place, a
        locked note, a full storage), as the app refuses an upload. ``size`` of the original where Immich names it."""
        ...

    def take(self, viewer: Viewer, fetched: Fetched, target: dict[str, Any]) -> dict[str, Any]:
        """Keeps the file as the app keeps an upload (decisions 5, 6): ``target`` is what the app's page sent along
        (nexnotes: the note and the attachment's id). Returns what the page gets (the attachment). Refuses as the app
        refuses an upload (its own ``HTTPException``)."""
        ...

    def commit(self) -> None:
        ...
