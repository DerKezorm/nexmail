"""„Aus Immich“ in nexmail über den Vertrag des Moduls hinaus (``tests/neximmich``).

- Der Dialog bietet nur Fotos, „Für Mail (JPEG, verkleinert)“ vorgewählt oder das Original, ohne Personen, bis 25 MB
  je Anhang (``verfassen.MAX_ANHANG``, dieselbe Grenze wie die Büroklammer).
- Übernehmen gibt der Seite die Anlage in der Form der Büroklammer (``dateiname``, ``mime_typ``, ``inhalt_b64``),
  unter Immichs Namen; „Für Mail“ ist ein JPEG, das Original kommt Byte für Byte.
- Nur in den Entwurf eines eigenen Postfachs; ein fremdes oder keines lehnt ab, bevor etwas aus Immich geladen wird.
- Was nach dem Umrechnen größer ist als die Grenze, lehnt nexmail mit seiner Kennung ab (``anhang_zu_gross``).
- ``immich`` steht in den Fähigkeiten der iPhone-App; ein Cookie öffnet ``/api/app/1/immich`` nicht.
- Mit dem Konto geht seine Verbindung.
"""

from __future__ import annotations

import base64
import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.vendor.neximmich import client as immich_client

HIER = Path(__file__).resolve().parent
sys.path.insert(0, str(HIER / "neximmich"))
from fake_immich import Asset, FakeImmich, made_key, png  # noqa: E402

_spec = importlib.util.spec_from_file_location("neximmich_adapter_nexmail", HIER / "neximmich_adapter.py")
assert _spec is not None and _spec.loader is not None
_adapter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_adapter)

BASIS = "/api/immich"
MB = 1024 * 1024


@pytest.fixture
def nexmail() -> Iterator[Any]:
    adapter = _adapter.Adapter()
    adapter.start()
    try:
        yield adapter
    finally:
        adapter.stop()
        immich_client.forget()


@pytest.fixture
def immich() -> Iterator[FakeImmich]:
    fake = FakeImmich()
    try:
        yield fake
    finally:
        fake.close()


def _oeffnen(nexmail: Any, immich: FakeImmich) -> None:
    antwort = nexmail.client("operator").put(f"{BASIS}/admin", json={"allowed": True, "address": immich.address})
    assert antwort.status_code == 200, antwort.text


def _verbinden(nexmail: Any, immich: FakeImmich, *fotos: Asset) -> Any:
    schluessel = made_key()
    immich.library(schluessel, *fotos)
    wer = nexmail.client("member")
    antwort = wer.put(BASIS, json={"key": schluessel})
    assert antwort.status_code == 200 and antwort.json()["state"] == "connected", antwort.text
    return wer


def _foto(name: str = "IMG_1234.PNG") -> Asset:
    return Asset(taken="2026-11-20T10:00:00+00:00", original=png(40, 30), name=name)


def _holen(wer: Any, foto: Asset, form: str, ziel: dict[str, Any], basis: str = BASIS) -> Any:
    return wer.post(f"{basis}/assets/{foto.id}/take", json={"form": form, "target": ziel})


def _geladen(immich: FakeImmich, foto: Asset) -> int:
    return immich.calls(f"/api/assets/{foto.id}/original") + immich.calls(f"/api/assets/{foto.id}/thumbnail")


def test_der_dialog_bietet_nur_fotos_fuer_mail_oder_im_original_bis_25_mb(nexmail: Any, immich: FakeImmich) -> None:
    _oeffnen(nexmail, immich)
    wer = _verbinden(nexmail, immich, _foto())
    dialog = wer.get(BASIS).json()["picker"]
    assert dialog["accepts"] == ["image"]
    assert dialog["forms"] == ["mail", "original"]
    assert dialog["limit"] == 25 * MB
    assert dialog["people"] is False


def test_fuer_mail_kommt_ein_jpeg_unter_immichs_namen_als_anlage(nexmail: Any, immich: FakeImmich) -> None:
    _oeffnen(nexmail, immich)
    foto = _foto()
    wer = _verbinden(nexmail, immich, foto)
    ziel = nexmail.target("member")
    antwort = _holen(wer, foto, "mail", ziel)
    assert antwort.status_code == 201, antwort.text
    anlage = antwort.json()
    assert set(anlage) == {"dateiname", "mime_typ", "inhalt_b64", "groesse"}
    inhalt = base64.b64decode(anlage["inhalt_b64"])
    assert anlage["dateiname"] == "IMG_1234.jpg" and anlage["mime_typ"] == "image/jpeg"
    assert inhalt[:3] == b"\xff\xd8\xff" and anlage["groesse"] == len(inhalt)
    assert nexmail.holds("member", ziel, anlage)


def test_das_original_kommt_byte_fuer_byte(nexmail: Any, immich: FakeImmich) -> None:
    _oeffnen(nexmail, immich)
    foto = _foto()
    wer = _verbinden(nexmail, immich, foto)
    antwort = _holen(wer, foto, "original", nexmail.target("member"))
    assert antwort.status_code == 201, antwort.text
    anlage = antwort.json()
    assert anlage["dateiname"] == "IMG_1234.PNG" and anlage["mime_typ"] == "image/png"
    assert base64.b64decode(anlage["inhalt_b64"]) == foto.original


@pytest.mark.parametrize("ziel", [{"konto_id": "fremd"}, {}, {"konto_id": ""}])
def test_nur_in_ein_eigenes_postfach_und_vorher_wird_nichts_geladen(nexmail: Any, immich: FakeImmich,
                                                                   ziel: dict[str, Any]) -> None:
    _oeffnen(nexmail, immich)
    foto = _foto()
    wer = _verbinden(nexmail, immich, foto)
    if ziel.get("konto_id") == "fremd":
        ziel = nexmail.target("other")
    antwort = _holen(wer, foto, "mail", ziel)
    assert antwort.status_code == 404 and antwort.json()["detail"] == "postfach_unbekannt"
    assert _geladen(immich, foto) == 0


def test_groesser_als_die_grenze_nach_dem_umrechnen_lehnt_nexmail_ab(nexmail: Any, immich: FakeImmich) -> None:
    """Die Vorschau prüft das Modul nicht gegen die Grenze (sie ist immer klein); nexmail prüft die fertige Anlage
    trotzdem, wie ``_entwurf_bauen`` es beim Senden täte."""
    _oeffnen(nexmail, immich)
    foto = _foto()
    wer = _verbinden(nexmail, immich, foto)
    from app.routers import verfassen

    verfassen.MAX_ANHANG = 64
    antwort = _holen(wer, foto, "mail", nexmail.target("member"))
    assert antwort.status_code == 413 and antwort.json()["detail"] == "anhang_zu_gross"
    assert antwort.json()["werte"]["name"] == "IMG_1234.jpg"


def test_die_iphone_app_kennt_immich_und_ein_cookie_oeffnet_ihre_wege_nicht(nexmail: Any, immich: FakeImmich) -> None:
    _oeffnen(nexmail, immich)
    foto = _foto()
    _verbinden(nexmail, immich, foto)
    geraet = nexmail.device("member")
    assert "immich" in geraet.get("/api/app/1/me").json()["faehigkeiten"]
    assert "immich" in nexmail.client("anonymous").get("/api/app/1/hello").json()["features"]
    antwort = _holen(geraet, foto, "mail", nexmail.target("member"), basis="/api/app/1/immich")
    assert antwort.status_code == 201, antwort.text
    assert nexmail.client("member").get("/api/app/1/immich").status_code == 401


def test_mit_dem_konto_geht_seine_verbindung(nexmail: Any, immich: FakeImmich) -> None:
    _oeffnen(nexmail, immich)
    _verbinden(nexmail, immich, _foto())
    assert nexmail.stored_link("member")
    from app.db import SessionLocal
    from app.models import Benutzer
    from app.services import benutzer as benutzerdienst

    with SessionLocal() as db:
        person = db.get(Benutzer, nexmail.ids["member"])
        assert person is not None
        benutzerdienst.entfernen(db, person)
    assert nexmail.stored_link("member") == ""
    assert nexmail.client("operator").get(f"{BASIS}/admin").json()["connected"] == 0


def test_waehrend_immich_gefragt_wird_haelt_nexmail_keine_datenbankverbindung(nexmail: Any, immich: FakeImmich) -> None:
    """Live am 02.12.2026: Jede Anfrage hielt die Verbindung ihrer Anmeldung und wartete auf eine zweite für den Store.
    Über den Proxy kommen die Vorschaubilder des Dialogs zu Dutzenden gleichzeitig; nexmails Pool (5 + 10) war voll,
    alle warteten 30 s und scheiterten, und so lange stand der Rest von nexmail mit. Darum gilt: Während nexmail
    Immich fragt (Vorschau, Liste, Übernehmen), ist keine Verbindung ausgeliehen."""
    from app.db import engine

    _oeffnen(nexmail, immich)
    foto = _foto()
    wer = _verbinden(nexmail, immich, foto)
    gesehen: list[tuple[str, int]] = []

    def messen(_handler: Any, pfad: str) -> bool:
        if pfad.startswith("/api/assets/") or pfad.startswith("/api/timeline") or pfad.startswith("/api/search"):
            gesehen.append((pfad, engine.pool.checkedout()))
        return False

    immich.misbehave = messen
    assert wer.get(f"{BASIS}/assets/{foto.id}/thumbnail").status_code == 200
    assert wer.get(f"{BASIS}/timeline").status_code == 200
    assert _holen(wer, foto, "original", nexmail.target("member")).status_code == 201
    assert gesehen, "Immich wurde nicht gefragt"
    assert [pfad for pfad, ausgeliehen in gesehen if ausgeliehen] == [], gesehen

