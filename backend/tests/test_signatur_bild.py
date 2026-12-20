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


# --- Ablehnen statt stumm entfernen (20.12.2026) --- #
#
# Bis dahin nahm das Speichern ein Bild über 512 KB still heraus (201, danach ``<p></p>``), und eine Textdatei, die
# sich ``image/png`` nannte, blieb als kaputtes Bild stehen. Jetzt lehnt der Server mit einer Kennung ab.


def _bild(inhalt: bytes, art: str = "png") -> str:
    return f'<p><img src="data:image/{art};base64,{base64.b64encode(inhalt).decode()}"></p><p>Gruß</p>'


def test_ein_zu_grosses_bild_wird_abgelehnt_nicht_entfernt(klient):
    from conftest import einrichten

    einrichten(klient)
    gross = PNG + b"\x00" * (700 * 1024)

    antwort = klient.post("/api/signaturen", json={"name": "Groß", "html": _bild(gross)})

    assert antwort.status_code == 400, antwort.text
    assert antwort.json()["detail"] == "signatur_bild_zu_gross"
    assert antwort.json()["werte"] == {"kb": bereinigen.EINGEBETTET_KB}
    assert klient.get("/api/signaturen").json() == []


def test_was_kein_bild_ist_wird_abgelehnt(klient):
    from conftest import einrichten

    einrichten(klient)
    for html in (_bild(b"das ist kein bild"), _bild(b"<svg></svg>", "svg+xml"), _bild(b"RIFF1234WAVE", "webp")):
        antwort = klient.post("/api/signaturen", json={"name": "Kein Bild", "html": html})
        assert antwort.status_code == 400, html
        assert antwort.json()["detail"] == "signatur_bild_keine_bilddatei"


def test_beim_aendern_bleibt_die_alte_fassung_und_es_ist_400(klient):
    from conftest import einrichten

    einrichten(klient)
    alt = klient.post("/api/signaturen", json={"name": "Mit Logo", "html": LOGO}).json()

    antwort = klient.put(
        f"/api/signaturen/{alt['id']}", json={"name": "Neu", "html": _bild(PNG + b"\x00" * (700 * 1024))}
    )

    assert antwort.status_code == 400, antwort.text
    assert antwort.json()["detail"] == "signatur_bild_zu_gross"
    (jetzt,) = klient.get("/api/signaturen").json()
    assert jetzt["name"] == "Mit Logo" and "data:image/png" in jetzt["html"]


def test_echte_bilder_aller_vier_arten_gehen_durch(klient):
    from conftest import einrichten

    einrichten(klient)
    for inhalt, art in ((PNG, "png"), (b"\xff\xd8\xff\xe0" + b"\x00" * 20, "jpeg"), (b"GIF89a" + b"\x00" * 20, "gif"),
                        (b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 20, "webp")):
        antwort = klient.post("/api/signaturen", json={"name": art, "html": _bild(inhalt, art)})
        assert antwort.status_code == 201, art
        assert f"data:image/{art};base64," in antwort.json()["html"]


def test_zu_viele_bilder_werden_abgelehnt(klient):
    from conftest import einrichten

    einrichten(klient)
    html = LOGO * (bereinigen.EINGEBETTET_HOECHSTENS + 1)
    antwort = klient.post("/api/signaturen", json={"name": "Viele", "html": html})
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "signatur_bild_zu_viele"
    assert klient.post("/api/signaturen", json={"name": "Genug", "html": LOGO * 2}).status_code == 201
