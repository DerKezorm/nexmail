"""Issue #24, 30.11.2026: Ein Bild in der Signatur verschwand.

Ursache: Beim Speichern ging die Signatur durch ``bereinigen.fuer_versand``, und ``data:`` ist mit Absicht kein
erlaubtes Schema. Übrig blieb ``<p></p>``, und genau dieser leere Absatz setzte beim Wechsel des Absenders immer
neue Leerzeilen ein. Jetzt behält die Signatur eingebettete Bilder (``bereinigen.fuer_signatur``), und beim Senden
macht ``verfassen.bauen`` daraus Teile der Mail mit ``cid:``.
"""

from __future__ import annotations

import base64
from email import message_from_bytes

from app.services import bereinigen, signaturen, verfassen
from test_regeln import person, postfach  # noqa: F401 - Fixtures

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
LOGO = f'<p><img src="data:image/png;base64,{base64.b64encode(PNG).decode()}" alt="Logo"></p>'


def test_ein_logo_bleibt_beim_speichern_der_signatur(db, postfach):  # noqa: F811
    person, _konto, _, _ = postfach
    eintrag = signaturen.anlegen(db, person, "Mit Logo", f"{LOGO}<p>Viele Grüße</p>", "")
    assert f"data:image/png;base64,{base64.b64encode(PNG).decode()}" in eintrag.html
    assert "Viele Grüße" in eintrag.html
    geaendert = signaturen.aendern(db, person, eintrag.id, html=LOGO)
    assert "data:image/png;base64," in geaendert.html


def test_was_kein_erlaubtes_bild_ist_faellt_weiter_weg():
    gross = base64.b64encode(b"x" * (bereinigen.EINGEBETTET_KB * 1024 + 1)).decode()
    for quelle in (
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",  # SVG kann Skripte tragen
        "data:text/html;base64,PGI+PC9iPg==",
        f"data:image/png;base64,{gross}",
        "data:image/png;base64,kein base64!",
        "javascript:alert(1)",
    ):
        sauber = bereinigen.fuer_signatur(f'<p><img src="{quelle}"></p>')
        assert "src" not in sauber and "data:" not in sauber, quelle


def test_skripte_bleiben_auch_neben_einem_logo_draussen():
    sauber = bereinigen.fuer_signatur(f'{LOGO}<p onclick="x()">Hallo<script>alert(1)</script></p>')
    assert "script" not in sauber and "onclick" not in sauber
    assert "data:image/png" in sauber


def test_beim_senden_wird_das_logo_ein_teil_der_mail():
    roh, _ = verfassen.bauen(
        verfassen.Entwurf(
            von_name="Anna", von_adresse="anna@example.org", an=["kim@example.org"], betreff="Hallo",
            html=f"<p>Hallo Kim</p>{LOGO}<p>Viele Grüße</p>",
        )
    )
    mail = message_from_bytes(roh)
    html = next(t for t in mail.walk() if t.get_content_type() == "text/html").get_payload(decode=True).decode()
    bilder = [t for t in mail.walk() if t.get("Content-ID")]
    assert len(bilder) == 1
    assert bilder[0].get_content_type() == "image/png"
    assert bilder[0].get_payload(decode=True) == PNG
    assert f'src="cid:{bilder[0]["Content-ID"].strip("<>")}"' in html
    assert "data:" not in html


def test_mehrere_logos_bekommen_je_eine_eigene_kennung():
    zweites = LOGO.replace("Logo", "Zwei")
    roh, _ = verfassen.bauen(
        verfassen.Entwurf(von_name="", von_adresse="anna@example.org", an=["kim@example.org"], html=LOGO + zweites)
    )
    kennungen = [t["Content-ID"] for t in message_from_bytes(roh).walk() if t.get("Content-ID")]
    assert len(kennungen) == len(set(kennungen)) == 2
