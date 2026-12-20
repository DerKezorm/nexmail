"""Der Auffangweg der Oberfläche und die Schnittstelle.

⚠️ **Unter ``/api/`` gibt es keine Oberfläche.** Ein ``GET`` auf eine Adresse, die es dort nicht oder nur mit einer
anderen Methode gibt, lieferte mit 200 die Startseite: Ein Programm, das sich in der Methode vertan hatte, hielt das
für einen Erfolg und las HTML als Antwort. Seit dem 20.12.2026 antwortet dort JSON mit 404 bzw. 405, wie ohne gebaute
Oberfläche.

⚠️ **Die Anwendung wird dafür neu geladen**, wie in ``test_oberflaeche_cache.py``: Den Auffangweg gibt es nur mit einem
``NEXMAIL_STATIC_DIR``.
"""

from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient

VORBAU = "/nexmail"


@pytest.fixture(params=["", VORBAU])
def mit_oberflaeche(request, tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/assets/x.js"></script></head><body></body></html>',
        encoding="utf-8",
    )
    (tmp_path / "assets" / "x.js").write_text("console.log(1)", encoding="utf-8")

    import app.config
    import app.main
    from app.middleware import BasisPfadMiddleware

    monkeypatch.setenv("NEXMAIL_STATIC_DIR", str(tmp_path))
    if request.param:
        monkeypatch.setenv("NEXMAIL_URL_BASE", request.param)
    app.config.get_settings.cache_clear()
    neu = importlib.reload(app.main)
    anwendung = BasisPfadMiddleware(neu.app, request.param) if request.param else neu.app
    try:
        yield TestClient(anwendung), request.param
    finally:
        monkeypatch.undo()
        app.config.get_settings.cache_clear()
        importlib.reload(app.main)


@pytest.mark.parametrize("pfad", ["/api/gibt-es-nicht", "/api", "/api/", "/api/v1/gibt-es-nicht", "/api/app/1/nichts"])
def test_unbekanntes_unter_api_ist_ein_json_404(mit_oberflaeche, pfad):
    klient, vorbau = mit_oberflaeche
    for adresse in {pfad, vorbau + pfad}:
        antwort = klient.get(adresse)
        assert antwort.status_code == 404, adresse
        assert antwort.headers["content-type"].startswith("application/json"), adresse
        assert "<html" not in antwort.text


def test_die_falsche_methode_ist_ein_json_405(mit_oberflaeche):
    klient, vorbau = mit_oberflaeche
    for adresse in ("/api/v1/tasks/1/complete", "/api/auth/anmelden"):
        antwort = klient.get(vorbau + adresse)
        assert antwort.status_code == 405, adresse
        assert antwort.headers["content-type"].startswith("application/json")
        assert "POST" in antwort.headers.get("allow", "")


def test_die_oberflaeche_und_die_schnittstelle_bleiben(mit_oberflaeche):
    """Gegenprobe: Adressen der Oberfläche (auch eine, die mit ``api`` beginnt, ohne ``/`` dahinter) bekommen die
    Seite, die Schnittstelle antwortet wie immer."""
    klient, vorbau = mit_oberflaeche
    for adresse in ("/", "/einstellungen", "/posteingang/3", "/apis", "/api-hilfe"):
        antwort = klient.get(vorbau + adresse)
        assert antwort.status_code == 200, adresse
        assert "<html" in antwort.text
    assert klient.get(vorbau + "/api/health").status_code == 200
    assert klient.get(vorbau + "/assets/x.js").status_code == 200
    # Ohne Anmeldung: die gewohnte Absage, nicht 404 oder 405.
    assert klient.get(vorbau + "/api/app/1/me").status_code == 401
