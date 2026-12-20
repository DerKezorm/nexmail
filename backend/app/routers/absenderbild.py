"""Das Bild vor einer Zeile der Liste — siehe ``services/absenderbild.py``."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response

from ..deps import AngemeldeterBenutzer, DbSession
from ..services import absenderbild

router = APIRouter(prefix="/api/absenderbild", tags=["absenderbild"])

#: ⚠️ **Die Kopfzeilen sind der halbe Schutz.** Ein Markenlogo ist ein SVG von
#: fremder Hand und wird unter nexmails Adresse ausgeliefert. ``nosniff`` setzt
#: die Middleware fuer alles; diese Inhaltsregel kommt **zusaetzlich** zu ihrer
#: (der Browser setzt beide durch, die engere gewinnt) und nimmt einer direkt
#: geoeffneten Adresse mit ``sandbox`` jede Moeglichkeit, als Seite von nexmail
#: etwas auszufuehren. Die andere Haelfte ist ``svg_pruefen``: SVG Tiny PS,
#: ohne Skript und ohne Verweis nach draussen.
_SCHUTZ = {"content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"}


@router.get("")
def bild(
    request: Request,
    person: AngemeldeterBenutzer,
    db: DbSession,
    adresse: str = Query(min_length=3, max_length=320),
    logo: bool = False,
) -> Response:
    """Kontaktfoto oder Markenlogo; 204 heisst: Initialen (unter ``/api/app/1/sender-image``: 404).

    ``logo`` setzt die Oberflaeche nur an Mails mit bestandener
    Absenderpruefung. ⚠️ **„Kein Bild“ ist hier der Normalfall** und wird deshalb
    auch kurz gemerkt; sonst fragte jede Liste bei jedem Neuzeichnen wieder.

    ⚠️ **204 statt 404 fuer die eigene Oberflaeche** (20.12.2026): Der Browser schreibt jedes 404 eines ``<img>`` als
    Fehler in die Konsole, bei einer Liste voller Absender ohne Bild Dutzende; wer dort einen echten Fehler sucht,
    findet ihn nicht. Ein 204 laesst das Bild genauso scheitern (``onError``, die Initialen bleiben), ohne Meldung.
    Die iPhone-App liest dieselbe Stelle als ``/api/app/1/sender-image`` und kennt 404; die Zusage bleibt.
    """
    gefunden = absenderbild.bild(db, person, adresse, mit_logo=logo)
    if gefunden is None:
        fuer_die_app = getattr(request.scope.get("route"), "path", "").startswith("/api/app/1/")
        return Response(
            status_code=404 if fuer_die_app else 204,
            headers={"cache-control": "private, max-age=300", **_SCHUTZ},
        )
    daten, art = gefunden
    return Response(
        content=daten,
        media_type=art,
        headers={"cache-control": "private, max-age=86400", **_SCHUTZ},
    )
