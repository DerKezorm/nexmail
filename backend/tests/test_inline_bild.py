"""Inline-Bilder einer Mail direkt abrufen: nur Rasterbilder zur Anzeige (20.12.2026).

Anlass: ``GET /api/nachrichten/{id}/inline/{a}`` lieferte jeden Teil mit
``image/…`` so aus, wie die Mail ihn nannte, auch ``image/svg+xml`` mit
``<script>``. Direkt geöffnet war das ein Dokument unter nexmails Herkunft;
davor stand allein die Inhaltsregel.
"""

from __future__ import annotations

from app.config import get_settings
from app.db import SessionLocal
from app.models import Anhang
from conftest import einrichten
from test_druck import _mail_anlegen, ohne_netz  # noqa: F401 - Fixture

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(2)</script></svg>'


def _mit_bild(klient, mime: str, inhalt: bytes, name: str) -> tuple[int, int]:
    einrichten(klient)
    kennung = _mail_anlegen(klient, html='<p><img src="cid:bild"></p>')
    blobs = get_settings().blob_dir
    blobs.mkdir(parents=True, exist_ok=True)
    (blobs / ("cd" * 32)).write_bytes(inhalt)
    with SessionLocal() as db:
        anhang = Anhang(
            nachricht_id=kennung, dateiname=name, mime=mime, groesse=len(inhalt), cid="bild", blob_hash="cd" * 32
        )
        db.add(anhang)
        db.commit()
        return kennung, anhang.id


def test_ein_svg_geht_nicht_zur_anzeige_hinaus(klient, ohne_netz):
    kennung, anhang = _mit_bild(klient, "image/svg+xml", SVG, "bild.svg")

    antwort = klient.get(f"/api/nachrichten/{kennung}/inline/{anhang}")

    assert antwort.status_code == 200
    assert not antwort.headers["content-type"].startswith("image/svg")
    assert antwort.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in antwort.headers["content-security-policy"]


def test_ein_png_bleibt_anzeigbar(klient, ohne_netz):
    kennung, anhang = _mit_bild(klient, "image/png", b"\x89PNG\r\n\x1a\nrest", "bild.png")

    antwort = klient.get(f"/api/nachrichten/{kennung}/inline/{anhang}")

    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "image/png"
    assert antwort.content.startswith(b"\x89PNG")


def test_ein_verlogener_typ_geht_mit_dem_sauberen_typ_hinaus(klient, ohne_netz):
    """Der Typ aus der Mail wird nicht wörtlich durchgereicht; die Endung entscheidet."""
    kennung, anhang = _mit_bild(klient, 'image/svg+xml; x="', SVG, "bild.svg")

    antwort = klient.get(f"/api/nachrichten/{kennung}/inline/{anhang}")

    assert antwort.status_code == 200
    assert antwort.headers["content-disposition"].startswith("attachment")
