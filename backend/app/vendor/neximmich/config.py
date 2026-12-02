"""What an app tells the module at its start: its name, what it takes from Immich and in which form.

``accepts`` (decision 8): ``image``, ``video`` or both; the dialog offers only those, a video for an app of photos is
refused. ``forms`` (decision 7): the forms the dialog offers, the first chosen at the start:

- ``original``: the file as it lies in Immich (nexnotes, nexlore, nextasks; the app makes its own view of it);
- ``preview``: the large picture Immich made of it (nexfolk, which makes 512 px of it anyway);
- ``mail``: the large picture as JPEG, for a mail ("Für Mail (JPEG, verkleinert)"), with ``original`` as the second
  choice (nexmail: ``forms=("mail", "original")``).

``people`` (decision 10): the tab "Personen" with the named people of Immich and their faces (nexfolk). It shows only
where the person's key may read people and faces (``person.read``, ``face.read``)."""

from __future__ import annotations

from dataclasses import dataclass

KINDS = ("image", "video")
FORMS = ("original", "preview", "mail")


@dataclass(frozen=True)
class AppConfig:
    app_name: str
    accepts: tuple[str, ...] = ("image", "video")
    forms: tuple[str, ...] = ("original",)
    people: bool = False
    #: The logger the module writes to; default ``<app>.immich``.
    logger_name: str = ""

    def __post_init__(self) -> None:
        if not self.accepts or any(kind not in KINDS for kind in self.accepts):
            raise ValueError(f"accepts: one or both of {KINDS}")
        if not self.forms or any(form not in FORMS for form in self.forms) or len(set(self.forms)) != len(self.forms):
            raise ValueError(f"forms: one or more of {FORMS}, each once")
        if "mail" in self.forms and "video" in self.accepts:
            raise ValueError("the form mail is for photos only")

    @property
    def logger(self) -> str:
        return self.logger_name or f"{self.app_name}.immich"


_current: AppConfig | None = None


def configure(config: AppConfig) -> None:
    global _current
    _current = config


def current() -> AppConfig:
    if _current is None:
        raise RuntimeError("neximmich is not configured: call neximmich.configure(AppConfig(...)) at the start")
    return _current
