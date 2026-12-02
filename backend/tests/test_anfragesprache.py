"""Woher der Server die Sprache der Oberfläche nimmt (Issue #27)."""

from __future__ import annotations

import pytest

from app import anfragesprache
from app.services import imap as imapdienst


@pytest.mark.parametrize(
    "eigene,accept,erwartet",
    [
        ("en", "de-DE,de;q=0.9", "en"),
        ("de-AT", "", "de"),
        ("", "de-DE,de;q=0.9,en;q=0.8", "de"),
        ("", "fr-FR,fr;q=0.9,de;q=0.5", "de"),
        ("", "fr-FR", "en"),
        ("fr", "de", "de"),
        ("", "", "en"),
        ("EN-us", "de", "en"),
    ],
)
def test_die_erste_sprache_die_der_server_spricht(eigene, accept, erwartet):
    assert anfragesprache.aus_kopfzeilen(eigene, accept) == erwartet


def test_ohne_anfrage_englisch():
    assert anfragesprache.aktuell() == "en"
    assert imapdienst._anmeldefehler("").text == "The user name or password was rejected."  # noqa: SLF001


def test_jeder_satz_steht_in_jeder_sprache_mit_denselben_werten():
    import string

    for kennung, texte in imapdienst.SAETZE.items():
        assert set(texte) == set(anfragesprache.SPRACHEN), kennung
        felder = {
            sprache: {f for _, f, _, _ in string.Formatter().parse(text) if f} for sprache, text in texte.items()
        }
        assert felder["de"] == felder["en"], kennung


def test_ein_fertiger_satz_bleibt_wie_er_ist():
    """Tests und ältere Stellen bauen Fehler mit einem fertigen Satz; der kommt unverändert zurück."""
    fehler = imapdienst.Verbindungsfehler(imapdienst.Fehlerart.UNERWARTET, "Weg.")
    assert fehler.text == "Weg." == str(fehler)


def test_der_app_passwort_hinweis_nennt_den_ort_in_beiden_sprachen():
    fehler = imapdienst._anmeldefehler("account.apple.com")  # noqa: SLF001
    assert "account.apple.com" in fehler.satz("de") and "app-spezifischen" in fehler.satz("de")
    assert "account.apple.com" in fehler.satz("en") and "app-specific" in fehler.satz("en")
