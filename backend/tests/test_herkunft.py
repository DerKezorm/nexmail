"""Ändernde Anfragen mit Sitzungs-Cookie kommen nur von nexmails eigener Seite (20.12.2026).

Anlass: Das Cookie steht auf ``SameSite=Strict``, fährt aber bei derselben
Site mit, also auch von einer Nachbar-Subdomain. Eine Seite dort konnte mit
``fetch(…, {mode: "no-cors", credentials: "include"})`` als der Angemeldete
handeln: Schlagworte anlegen, Regeln setzen, Mail senden.
"""

from __future__ import annotations

import pytest

from app.db import SessionLocal, einstellung_schreiben
from conftest import einrichten
from test_app_flaeche import PFAD, abholen, koppeln

NEU = {"name": "Von nebenan"}


@pytest.fixture
def angemeldet(klient):
    einrichten(klient)
    return klient


@pytest.mark.parametrize("seite", ["same-site", "cross-site"])
def test_eine_nachbarseite_wird_abgewiesen(angemeldet, seite):
    antwort = angemeldet.post("/api/schlagworte", json=NEU, headers={"Sec-Fetch-Site": seite})

    assert antwort.status_code == 403
    assert antwort.json() == {"detail": "herkunft_fremd", "werte": {}}
    assert all(z["name"] != NEU["name"] for z in angemeldet.get("/api/schlagworte").json())


def test_auch_senden_ist_abgewiesen(angemeldet):
    antwort = angemeldet.post(
        "/api/verfassen/senden", json={}, headers={"Sec-Fetch-Site": "same-site", "Origin": "http://wiki.testserver"}
    )
    assert antwort.status_code == 403


def test_die_eigene_seite_geht_durch(angemeldet):
    antwort = angemeldet.post(
        "/api/schlagworte", json=NEU, headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"}
    )
    assert antwort.status_code == 201, antwort.text


def test_ohne_sec_fetch_site_wird_ein_nachbar_abgewiesen(angemeldet):
    """Über ``http`` schicken Browser kein ``Sec-Fetch-Site``; dann entscheidet ``Origin``."""
    kopf = {"Host": "mail.example.org"}
    fremd = angemeldet.post("/api/schlagworte", json=NEU, headers={**kopf, "Origin": "http://wiki.example.org"})
    eigen = angemeldet.post("/api/schlagworte", json=NEU, headers={**kopf, "Origin": "http://mail.example.org"})

    assert fremd.status_code == 403
    assert eigen.status_code == 201, eigen.text


def test_hinter_einem_proxy_der_host_umschreibt(angemeldet):
    """Der Proxy reicht ``Host: nexmail:8000`` weiter; der Name im Browser steht nirgends. Nicht aussperren."""
    ohne = angemeldet.post(
        "/api/schlagworte", json=NEU, headers={"Host": "nexmail:8000", "Origin": "http://mail.example.org"}
    )
    mit = angemeldet.post(
        "/api/schlagworte",
        json={"name": "Zweites"},
        headers={"Host": "nexmail:8000", "Origin": "https://mail.example.com", "X-Forwarded-Host": "mail.example.com"},
    )
    assert ohne.status_code == 201, ohne.text
    assert mit.status_code == 201, mit.text


def test_die_oeffentliche_adresse_entscheidet_wenn_sie_gesetzt_ist(angemeldet):
    with SessionLocal() as db:
        einstellung_schreiben(db, "oeffentliche_adresse", "https://post.example.org")
        db.commit()
    kopf = {"Host": "nexmail:8000"}
    eigen = angemeldet.post("/api/schlagworte", json=NEU, headers={**kopf, "Origin": "https://post.example.org"})
    fremd = angemeldet.post(
        "/api/schlagworte", json={"name": "Zweites"}, headers={**kopf, "Origin": "https://wiki.example.org"}
    )
    assert eigen.status_code == 201, eigen.text
    assert fremd.status_code == 403


def test_nachbarn():
    from app.middleware import _nachbarn

    assert _nachbarn("wiki.example.lan", "mail.example.lan:5174")
    assert not _nachbarn("localhost:5173", "localhost:8399")
    assert not _nachbarn("10.0.0.5:5174", "10.0.0.6")
    assert not _nachbarn("mail.example.org", "nexmail:8000")


def test_ohne_beide_koepfe_geht_es_wie_bisher(angemeldet):
    """curl und Skripte schicken keinen der beiden Köpfe."""
    assert angemeldet.post("/api/schlagworte", json=NEU).status_code == 201


def test_lesen_ist_nicht_betroffen(angemeldet):
    antwort = angemeldet.get("/api/schlagworte", headers={"Sec-Fetch-Site": "same-site"})
    assert antwort.status_code == 200


def test_ohne_cookie_bleibt_es_bei_401(klient):
    from fastapi.testclient import TestClient

    from app.main import app

    einrichten(klient)
    with TestClient(app) as fremd:
        antwort = fremd.post("/api/schlagworte", json=NEU, headers={"Sec-Fetch-Site": "same-site"})
    assert antwort.status_code == 401


def test_die_app_ist_nicht_betroffen(klient):
    from fastapi.testclient import TestClient

    from app.main import app

    einrichten(klient)
    with TestClient(app, base_url="http://testserver") as c:
        schluessel = abholen(c, koppeln(klient)).json()["key"]
        antwort = c.post(
            f"{PFAD}/labels",
            json=NEU,
            headers={
                "Authorization": f"Bearer {schluessel}",
                "Sec-Fetch-Site": "cross-site",
                "Origin": "http://boese.example.com",
                "Cookie": "nexmail_sitzung=irgendwas",
            },
        )
    assert antwort.status_code == 201, antwort.text
