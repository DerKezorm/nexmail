"""Wie groß eine Anfrage sein darf, und dass das vor dem Lesen entschieden wird (20.12.2026).

Anlass: FastAPI liest einen JSON- oder Formular-Rumpf ganz, bevor die
Anmeldung geprüft wird. 300 MB JSON abgemeldet an ``/api/schlagworte`` ließen
den Container um 800 MB wachsen, erst danach kam 401; das Profilbild las
400 MB, bevor es 20 MB ablehnte.

⚠️ **Gezählt wird, was der Weg wirklich gelesen hat.** Der ``TestClient``
reicht einen Rumpf immer in einem Stück durch; die Fälle hier rufen die
Anwendung deshalb direkt über ASGI und liefern den Rumpf in Blöcken, sodass
sich zählen lässt, wie viele davon abgeholt wurden.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.main import app
from app.middleware import GRENZE_ABGEMELDET, GRENZE_ANGEMELDET, GRENZE_VERFASSEN, MB
from app.routers import austausch, sicherung
from app.services import profilbild
from app.services.sitzung import COOKIE_NAME
from conftest import einrichten
from test_app_flaeche import PFAD, abholen, koppeln

BLOCK = 64 * 1024


class Lauf:
    """Eine Anfrage direkt an die ASGI-Anwendung, mit gezähltem Rumpf."""

    def __init__(self, status: int, rumpf: bytes, abgeholt: int):
        self.status = status
        self.rumpf = rumpf
        self.abgeholt = abgeholt

    def json(self):
        return json.loads(self.rumpf)


def anfrage(
    pfad: str,
    groesse: int,
    *,
    methode: str = "POST",
    kopf: dict[str, str] | None = None,
    laenge_angeben: bool = True,
    inhalt: bytes = b"",
    typ: str = "application/json",
) -> Lauf:
    """``groesse`` Bytes in Blöcken; ``inhalt`` steht vorn, der Rest sind Leerzeichen."""
    kopfzeilen = [(b"host", b"testserver"), (b"content-type", typ.encode())]
    if laenge_angeben:
        kopfzeilen.append((b"content-length", str(groesse).encode()))
    for name, wert in (kopf or {}).items():
        kopfzeilen.append((name.lower().encode(), wert.encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": methode,
        "scheme": "http",
        "path": pfad,
        "raw_path": pfad.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": kopfzeilen,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    stand = {"abgeholt": 0, "status": 0, "fertig": False}
    teile: list[bytes] = []

    async def receive():
        if stand["abgeholt"] >= groesse:
            while not stand["fertig"]:
                await asyncio.sleep(0.01)
            return {"type": "http.disconnect"}
        if stand["abgeholt"] == 0 and inhalt:
            block = inhalt[:groesse]
        else:
            block = b" " * min(BLOCK, groesse - stand["abgeholt"])
        stand["abgeholt"] += len(block)
        return {"type": "http.request", "body": block, "more_body": stand["abgeholt"] < groesse}

    async def send(nachricht):
        if nachricht["type"] == "http.response.start":
            stand["status"] = nachricht["status"]
        elif nachricht["type"] == "http.response.body":
            teile.append(nachricht.get("body", b""))
            if not nachricht.get("more_body"):
                stand["fertig"] = True

    asyncio.run(app(scope, receive, send))
    return Lauf(stand["status"], b"".join(teile), stand["abgeholt"])


def _keks(klient) -> dict[str, str]:
    return {"cookie": f"{COOKIE_NAME}={klient.cookies.get(COOKIE_NAME)}"}


@pytest.fixture
def angemeldet(klient):
    einrichten(klient)
    return _keks(klient)


# --- Abgemeldet ----------------------------------------------------------- #


def test_abgemeldet_wird_ein_grosser_rumpf_vor_dem_lesen_abgelehnt(klient):
    lauf = anfrage("/api/schlagworte", 300 * MB)

    assert lauf.status == 413
    assert lauf.json() == {"detail": "anfrage_zu_gross", "werte": {"max_mb": GRENZE_ABGEMELDET // MB}}
    assert lauf.abgeholt == 0


def test_abgemeldet_ohne_laengenangabe_wird_beim_lesen_abgebrochen(klient):
    lauf = anfrage("/api/schlagworte", 300 * MB, laenge_angeben=False)

    assert lauf.status == 413
    assert lauf.abgeholt <= GRENZE_ABGEMELDET + BLOCK


def test_eine_falsche_sitzung_hebt_die_grenze_nicht(klient):
    lauf = anfrage("/api/schlagworte", 5 * MB, kopf={"cookie": f"{COOKIE_NAME}=geraten"})

    assert lauf.status == 413
    assert lauf.abgeholt == 0


def test_eine_kleine_anfrage_abgemeldet_geht_wie_bisher(klient):
    lauf = anfrage("/api/schlagworte", 2, inhalt=b"{}")

    assert lauf.status == 401


# --- Angemeldet ------------------------------------------------------------ #


def test_angemeldet_gilt_die_grosse_grenze(angemeldet):
    """2 MB an einen gewöhnlichen Weg: gelesen und vom Weg beurteilt, kein 413."""
    lauf = anfrage("/api/schlagworte", 2 * MB, kopf=angemeldet, inhalt=b'{"name": "x"}')

    assert lauf.status not in (413, 401), lauf.rumpf
    assert lauf.abgeholt == 2 * MB


def test_angemeldet_hat_auch_ein_gewoehnlicher_weg_eine_grenze(angemeldet):
    lauf = anfrage("/api/schlagworte", GRENZE_ANGEMELDET + MB, kopf=angemeldet, laenge_angeben=False)

    assert lauf.status == 413
    assert lauf.json()["werte"] == {"max_mb": GRENZE_ANGEMELDET // MB}
    assert lauf.abgeholt <= GRENZE_ANGEMELDET + BLOCK


def test_das_profilbild_liest_nicht_mehr_als_seine_grenze(angemeldet):
    lauf = anfrage(
        "/api/auth/ich/profilbild", 400 * MB, methode="PUT", kopf=angemeldet, laenge_angeben=False, typ="image/png"
    )

    assert lauf.status == 413
    assert lauf.abgeholt <= profilbild.MAX_BYTES + 2 * MB


def test_ein_profilbild_unter_der_grenze_erreicht_den_weg(angemeldet):
    lauf = anfrage("/api/auth/ich/profilbild", 2 * MB, methode="PUT", kopf=angemeldet, typ="image/png")

    assert lauf.status != 413
    assert lauf.json()["detail"] != "anfrage_zu_gross"


def test_eine_sicherung_ueber_der_gewoehnlichen_grenze_erreicht_ihren_weg(angemeldet):
    """Der Weg zieht seine Grenze selbst (512 MB); die Middleware nimmt seine."""
    grenze = "abc123"
    vorn = (
        f"--{grenze}\r\nContent-Disposition: form-data; name=\"passwort\"\r\n\r\nx\r\n"
        f"--{grenze}\r\nContent-Disposition: form-data; name=\"datei\"; filename=\"a.zip\"\r\n"
        "Content-Type: application/zip\r\n\r\n"
    ).encode()
    groesse = GRENZE_ANGEMELDET + 4 * MB
    lauf = anfrage(
        "/api/sicherung/pruefen", groesse, kopf=angemeldet, inhalt=vorn,
        typ=f"multipart/form-data; boundary={grenze}",
    )

    assert lauf.status != 413, lauf.rumpf
    assert lauf.abgeholt == groesse


def test_die_grossen_wege_behalten_ihre_eigenen_grenzen():
    from app.middleware import _grenze_fuer

    assert _grenze_fuer("/api/austausch/import") > austausch.MAX_BYTES
    assert _grenze_fuer("/api/sicherung/einspielen") > sicherung.MAX_BYTES
    assert _grenze_fuer("/api/sicherung/einspielen-vor-einrichtung") > sicherung.MAX_BYTES
    assert _grenze_fuer("/api/verfassen/senden") == GRENZE_VERFASSEN
    assert _grenze_fuer(f"{PFAD}/compose/send") == GRENZE_VERFASSEN
    assert _grenze_fuer(f"{PFAD}/drafts") == GRENZE_VERFASSEN


# --- Die App --------------------------------------------------------------- #


def test_die_app_schickt_eine_mail_mit_grossen_anlagen(klient, kein_cookie):
    einrichten(klient)
    schluessel = abholen(kein_cookie, koppeln(klient)).json()["key"]
    groesse = GRENZE_ANGEMELDET + 8 * MB

    lauf = anfrage(
        f"{PFAD}/compose/send", groesse, kopf={"authorization": f"Bearer {schluessel}"}, inhalt=b'{"an": []'
    )

    assert lauf.status != 413, lauf.rumpf
    assert lauf.abgeholt == groesse


def test_ohne_geraet_gilt_die_kleine_grenze_auch_unter_der_app(klient):
    lauf = anfrage(f"{PFAD}/compose/send", 5 * MB, kopf={"authorization": "Bearer nxa_geraten"})

    assert lauf.status == 413


@pytest.fixture
def kein_cookie():
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://testserver") as c:
        yield c


# --- Vor der Einrichtung --------------------------------------------------- #


def test_vor_der_einrichtung_nimmt_der_weg_eine_sicherung_an(klient):
    lauf = anfrage("/api/sicherung/pruefen-vor-einrichtung", 5 * MB, typ="multipart/form-data; boundary=x")

    assert lauf.status != 413


def test_nach_der_einrichtung_ist_auch_dieser_weg_klein(klient):
    einrichten(klient)
    lauf = anfrage("/api/sicherung/pruefen-vor-einrichtung", 5 * MB, typ="multipart/form-data; boundary=x")

    assert lauf.status == 413
    assert lauf.abgeholt == 0


# --- Was sich selbst begrenzt ---------------------------------------------- #


def test_mcp_antwortet_selbst_in_seiner_form(klient):
    lauf = anfrage("/api/mcp", 5 * MB)

    assert lauf.rumpf and b"anfrage_zu_gross" not in lauf.rumpf
