"""Das gemeinsame Modul immich (``vendor/neximmich``) über nexmails eigene Tabellen und Einstellungen: „Aus Immich“
neben „Dateien wählen“ an der Büroklammer des Verfassen-Fensters.

- **Die Einstellungen des Betreibers** sind ``immich_allowed`` (auf einem neuen Server aus) und ``immich_address`` in
  der Tabelle ``einstellung``; das Recht je Konto ist ``Benutzer.immich_erlaubt`` (konten 1.3.0, an, bis der Betreiber
  es nimmt).
- **Die Verbindung einer Person** liegt in ``immich_verbindung``, versiegelt mit dem Schlüssel des Servers im
  Zusammenhang ihres Kontos; sie geht mit dem Konto.
- **Was nexmail nimmt** (Entscheidungen 7 und 8 des Bauplans): nur Fotos, „Für Mail (JPEG, verkleinert)“
  vorgewählt oder das Original, ohne Personen, bis 25 MB je Anhang (``routers.verfassen.MAX_ANHANG``).
- **Übernehmen heißt anhängen, wie die Büroklammer:** Die Büroklammer liest eine Datei im Browser und schickt sie als
  base64 mit ``senden`` oder ``entwurf`` (``Sendewunsch.anlagen``); auf dem Server liegt bis dahin nichts. Darum legt
  ``take`` nichts ab. Es prüft das Postfach des Entwurfs (``target`` ``{"konto_id"}``, nur ein eigenes) und die Grenze
  wie ``_entwurf_bauen`` und gibt der Seite die Anlage in der Form, die sie für eine selbst gewählte Datei baut:
  ``{"dateiname", "mime_typ", "inhalt_b64", "groesse"}``. Mit dem Entwurf geht sie denselben Weg hinaus wie jede
  andere Anlage, samt Prüfung, Grenze und Ablage in „Gesendet“.
- ⚠️ **Keine Datenbankverbindung, während Immich gefragt wird.** nexmail hat einen festen Pool (5 + 10, anders als die
  anderen nex-Apps mit ``NullPool``). Live am 02.12.2026 hielt jede Anfrage des Dialogs die Verbindung ihrer Anmeldung
  und wartete auf eine zweite für den Store; die Vorschaubilder kommen über den Proxy zu Dutzenden gleichzeitig, der
  Pool lief voll, alle warteten 30 s, und so lange stand ganz nexmail. Darum öffnet jede Methode hier eine kurze eigene
  Sitzung und schreibt sofort fest (``commit`` ist leer), und ``routers/immich._wer`` gibt die Sitzung der Anmeldung
  frei, bevor das Modul Immich fragt. ``test_immich`` misst das am Pool.
- **Ort und Kameradaten:** Die Büroklammer schickt Dateien unverändert; ein Foto aus Immich auch (Entscheidung 6). Ob
  nexmail beim Anhängen den Ort aus Fotos nimmt, ist im Bauplan offen und eine eigene Frage, nicht die des Moduls.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..crypto import SchluesselFehler, entschluesseln, verschluesseln
from ..meldung import MeldungHttp
from ..models import Benutzer, Einstellung, ImmichVerbindung, Konto
from ..vendor import neximmich

#: Was nexmail aus Immich nimmt: Fotos, „Für Mail“ vorgewählt, sonst das Original, keine Personen.
CONFIG = neximmich.AppConfig(
    app_name="nexmail", accepts=("image",), forms=("mail", "original"), people=False, logger_name="nexmail.immich"
)

SCHLUESSEL_ADRESSE = "immich_address"
SCHLUESSEL_ERLAUBT = "immich_allowed"


def konfigurieren() -> None:
    neximmich.configure(CONFIG)


def _kontext(konto_id: Any) -> str:
    return f"immich|{konto_id}"


def grenze() -> int:
    """Die Grenze je Anhang, beim Aufruf gelesen (die Tests verschieben sie wie die von ``_entwurf_bauen``)."""
    from ..routers import verfassen

    return int(verfassen.MAX_ANHANG)


class ImmichStore:
    """``neximmich.Store`` mit einer kurzen Sitzung je Aufruf (siehe oben: keine Verbindung über die Wartezeit auf
    Immich)."""

    def __init__(self, fabrik: Callable[[], Session] | None = None) -> None:
        if fabrik is None:
            from ..db import SessionLocal

            fabrik = SessionLocal
        self.fabrik = fabrik

    @contextmanager
    def _sitzung(self) -> Iterator[Session]:
        with self.fabrik() as db:
            yield db

    # --- Der Betreiber --------------------------------------------------------------------------------------------

    @staticmethod
    def _wert(db: Session, schluessel: str) -> str:
        zeile = db.get(Einstellung, schluessel)
        return zeile.wert if zeile is not None else ""

    @staticmethod
    def _setzen(db: Session, schluessel: str, wert: str) -> None:
        zeile = db.get(Einstellung, schluessel)
        if zeile is None:
            db.add(Einstellung(schluessel=schluessel, wert=wert))
        else:
            zeile.wert = wert

    def settings(self) -> neximmich.Settings:
        with self._sitzung() as db:
            return neximmich.Settings(address=self._wert(db, SCHLUESSEL_ADRESSE),
                                      allowed=self._wert(db, SCHLUESSEL_ERLAUBT) == "1")

    def save_settings(self, settings: neximmich.Settings) -> None:
        with self._sitzung() as db:
            self._setzen(db, SCHLUESSEL_ADRESSE, settings.address)
            self._setzen(db, SCHLUESSEL_ERLAUBT, "1" if settings.allowed else "0")
            db.commit()

    def allowed(self, account: Any) -> bool:
        with self._sitzung() as db:
            return bool(db.scalar(select(Benutzer.immich_erlaubt).where(Benutzer.id == str(account))))

    # --- Die Verbindung der Person --------------------------------------------------------------------------------

    def link(self, account: Any) -> str | None:
        with self._sitzung() as db:
            return db.scalar(select(ImmichVerbindung.versiegelt).where(ImmichVerbindung.benutzer_id == str(account)))

    def save_link(self, account: Any, sealed: str) -> None:
        with self._sitzung() as db:
            zeile = db.get(ImmichVerbindung, str(account))
            if zeile is None:
                db.add(ImmichVerbindung(benutzer_id=str(account), versiegelt=sealed))
            else:
                zeile.versiegelt = sealed
            db.commit()

    def remove_link(self, account: Any) -> None:
        with self._sitzung() as db:
            zeile = db.get(ImmichVerbindung, str(account))
            if zeile is not None:
                db.delete(zeile)
                db.commit()

    def links(self) -> int:
        with self._sitzung() as db:
            return int(db.scalar(select(func.count()).select_from(ImmichVerbindung)) or 0)

    def seal(self, account: Any, text: str) -> str:
        return verschluesseln(text, _kontext(account))

    def unseal(self, account: Any, sealed: str) -> str:
        try:
            return entschluesseln(sealed, _kontext(account))
        except (SchluesselFehler, ValueError):
            return ""

    def time_zone(self, account: Any) -> str:
        # nexmail hat keine Zone je Konto: die des Betreibers.
        from .zeit import zonenname_der_anwendung

        with self._sitzung() as db:
            return zonenname_der_anwendung(db)

    # --- Ein Foto anhängen ----------------------------------------------------------------------------------------

    def limit(self, viewer: neximmich.Viewer) -> int | None:
        return grenze()

    def _postfach(self, viewer: neximmich.Viewer, target: dict[str, Any]) -> None:
        """Das Postfach des Entwurfs, nur ein eigenes; ein fremdes heißt wie eines, das es nicht gibt (wie
        ``konten.eines``)."""
        konto_id = str((target or {}).get("konto_id") or "")[:64]
        with self._sitzung() as db:
            konto = db.get(Konto, konto_id) if konto_id else None
            eigenes = konto is not None and konto.benutzer_id == str(viewer.id)
        if not eigenes:
            raise MeldungHttp(status.HTTP_404_NOT_FOUND, "postfach_unbekannt")

    def admit(self, viewer: neximmich.Viewer, target: dict[str, Any], name: str, size: int | None) -> None:
        """Vor dem Holen: nur in den Entwurf eines eigenen Postfachs (B16). Die Grenze prüft das Modul selbst."""
        self._postfach(viewer, target)

    def take(self, viewer: neximmich.Viewer, fetched: neximmich.Fetched, target: dict[str, Any]) -> dict[str, Any]:
        """Die Anlage für den Entwurf, so wie die Büroklammer sie aus einer gewählten Datei baut."""
        self._postfach(viewer, target)
        inhalt = fetched.read()
        if len(inhalt) > grenze():
            raise MeldungHttp(
                status.HTTP_413_CONTENT_TOO_LARGE,
                "anhang_zu_gross",
                {"name": fetched.name, "max_mb": grenze() // (1024 * 1024)},
            )
        return {
            "dateiname": fetched.name,
            "mime_typ": fetched.mime or "application/octet-stream",
            "inhalt_b64": base64.b64encode(inhalt).decode("ascii"),
            "groesse": len(inhalt),
        }

    def commit(self) -> None:
        # Jede Methode schreibt in ihrer eigenen Sitzung schon fest.
        return None


def anfrage_store() -> ImmichStore:
    """Die Abhängigkeit der Wege des Moduls: ein Store, der für jeden Aufruf eine kurze Sitzung öffnet."""
    return ImmichStore()


def betrachter(person: Benutzer) -> neximmich.Viewer:
    return neximmich.Viewer(
        id=person.id, operator=bool(person.ist_betreiber), language=person.sprache or person.browser_sprache or ""
    )
