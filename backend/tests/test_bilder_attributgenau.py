"""Bilder werden Attribut für Attribut umgebaut, nicht über den rohen Text (20.12.2026).

Anlass: Nach nh3 liefen Muster wie ``<img\\b[^>]*?\\ssrc=`` über das fertige
HTML und hielten ein ``src=`` in einem alt-Text für das Attribut:

1. ``cid_einsetzen``: ``<img alt="x src=cid:a onerror=…" src="cid:a">`` mit
   einem echten Inline-Bild ``a``: Das eingesetzte ``"`` beendete den alt-Text,
   ``onerror`` stand als echtes Attribut im HTML (Lesebereich, App, Druck).
2. ``bilder_ausklinken``: Bei ``<img alt="a src=b" src="https://…">`` wurde
   nur das im alt-Text ersetzt, die fremde Adresse blieb im echten ``src``:
   ein Zählpixel ohne Zustimmung.

Dazu ``position:fixed`` im ``style``: eine Mail legte damit eine Fläche über
alles im selben Dokument, in der Druckansicht auch über Absender und Betreff.

⚠️ **Gelesen wird mit einem HTML-Parser**, nicht mit den eigenen Mustern
(„Die erzeugte Ausgabe prüfen, nicht über den eigenen Leser").
"""

from __future__ import annotations

from html.parser import HTMLParser

from app.services import bereinigen
from conftest import einrichten
from test_druck import _mail_anlegen, ohne_netz  # noqa: F401 - Fixture


class _Bilder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.bilder: list[dict[str, str | None]] = []
        self.attribute: list[str] = []
        self.stile: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.attribute += [n for n, _ in attrs]
        self.stile += [w or "" for n, w in attrs if n == "style"]
        if tag == "img":
            self.bilder.append(dict(attrs))


def lesen(html: str) -> _Bilder:
    leser = _Bilder()
    leser.feed(html)
    return leser


QUELLEN = {"a": "data:image/png;base64,AA=="}
GIFT_CID = '<p><img alt="x src=cid:a onerror=alert(1) data-x=y" src="cid:a"></p>'
GIFT_PIXEL = '<p><img alt="a src=b" src="https://example.com/p.gif"></p>'


def _kein_ereignis(html: str) -> None:
    gelesen = lesen(html)
    assert not [n for n in gelesen.attribute if n.startswith("on")], html


def test_ein_src_im_alt_text_laesst_das_fremde_bild_nicht_stehen():
    html, geblockt = bereinigen.fuer_anzeige(GIFT_PIXEL)

    bild = lesen(html).bilder[0]
    assert "src" not in bild, html
    assert bild[bereinigen.BILD_MERKMAL] == "https://example.com/p.gif"
    assert bild["alt"] == "a src=b"
    assert geblockt == 1


def test_cid_einsetzen_bricht_nicht_aus_dem_alt_text_aus():
    html, _ = bereinigen.fuer_anzeige(GIFT_CID)
    aus = bereinigen.cid_einsetzen(html, QUELLEN)

    _kein_ereignis(aus)
    bild = lesen(aus).bilder[0]
    assert bild["alt"] == "x src=cid:a onerror=alert(1) data-x=y"
    assert bild["src"] == QUELLEN["a"]


def test_vermitteln_bricht_nicht_aus_dem_alt_text_aus():
    gift = '<p><img alt="x data-nexmail-src=y onerror=alert(1)" src="https://example.com/p.gif"></p>'
    html, _ = bereinigen.fuer_anzeige(gift)
    aus = bereinigen.bilder_vermitteln(html, lambda adresse: "/api/bilder/sig?u=" + adresse)

    _kein_ereignis(aus)
    bild = lesen(aus).bilder[0]
    assert bild["alt"] == "x data-nexmail-src=y onerror=alert(1)"
    assert bild["src"] == "/api/bilder/sig?u=https://example.com/p.gif"


def test_ein_alter_bestand_mit_fremdem_src_geht_beim_einsetzen_nicht_durch():
    """Mails, die vor der Behebung geholt wurden, liegen so in der Datenbank."""
    alt = '<p><img alt="a src=b" src="https://example.com/p.gif"></p>'
    aus = bereinigen.cid_einsetzen(alt, {})

    bild = lesen(aus).bilder[0]
    assert "src" not in bild
    assert bild[bereinigen.BILD_MERKMAL] == "https://example.com/p.gif"


def test_ein_gewoehnliches_bild_bleibt_wie_es_war():
    """Kontrollfall: Ohne Gift ändert sich nichts an der Form."""
    html, geblockt = bereinigen.fuer_anzeige(
        '<p><img src="https://example.com/a.png?x=1&amp;y=2" alt="Logo"><img src="cid:a"></p>'
    )
    assert geblockt == 1
    assert html == (
        '<p><img alt="Logo" data-nexmail-src="https://example.com/a.png?x=1&amp;y=2">'
        '<img src="cid:a"></p>'
    ) or html == (
        '<p><img data-nexmail-src="https://example.com/a.png?x=1&amp;y=2" alt="Logo">'
        '<img src="cid:a"></p>'
    )


# --- position --------------------------------------------------------------- #


def test_position_fixed_faellt_weg_farbe_und_hintergrund_bleiben():
    html, geblockt = bereinigen.fuer_anzeige(
        '<div style="position:fixed;top:0;left:0;width:100%;height:100%;background:red url(https://example.com/b.png)">'
        "Überdeckt</div>"
    )

    stil = lesen(html).stile[0]
    assert "position" not in stil
    assert "background:red none" in stil
    assert geblockt == 1


def test_auch_maskiert_und_mit_important():
    for stil in ("posit\\69 on: absolute", "position: sticky !important", "POSITION:FIXED"):
        html, _ = bereinigen.fuer_anzeige(f'<p style="{stil};color:#333">x</p>')
        assert "position" not in html.lower() and "69" not in html, html
        assert "color:#333" in html


def test_position_relative_bleibt():
    html, _ = bereinigen.fuer_anzeige('<p style="position: relative;top:2px">x</p>')
    assert "position: relative" in lesen(html).stile[0]


# --- Der Weg: Druckansicht unter eigener Herkunft --------------------------- #


def test_die_druckansicht_traegt_kein_ereignis_und_keine_fixe_flaeche(klient, ohne_netz):
    einrichten(klient)
    kennung = _mail_anlegen(
        klient,
        html=GIFT_PIXEL + '<div style="position:fixed;top:0">Gefälscht</div>',
    )

    rumpf = klient.get(f"/api/nachrichten/{kennung}/druck").text

    _kein_ereignis(rumpf)
    assert "example.com/p.gif" not in rumpf
    assert "position:fixed" not in rumpf.replace(" ", "")
