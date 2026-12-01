"""HTML aus fremden Mails entschärfen.

⚠️ **Dieser Block ist nicht optional.** Eine Mail ist fremder Code von einem
Unbekannten. Jeder Test hier steht für einen Weg, auf dem dieser Code sonst
etwas anrichten könnte — und jeder wird in beide Richtungen geprüft: beim
Anzeigen fremder Mails und beim Senden eigener.
"""

from __future__ import annotations

import re

import pytest

from app.services import bereinigen

BOESE = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "<a href=\"javascript:alert(1)\">klick</a>",
    "<iframe src=\"https://boese.example\"></iframe>",
    "<object data=\"boese.swf\"></object>",
    "<embed src=\"boese.swf\">",
    "<form action=\"https://boese.example\"><input name=p></form>",
    "<div onmouseover=\"alert(1)\">text</div>",
    "<svg onload=alert(1)>",
    "<a href=\"data:text/html,<script>alert(1)</script>\">klick</a>",
    "<style>body{background:url('https://boese.example/z.png')}</style>",
    "<base href=\"https://boese.example/\">",
    "<meta http-equiv=refresh content=\"0;url=https://boese.example\">",
    "<link rel=stylesheet href=\"https://boese.example/x.css\">",
]


@pytest.mark.parametrize("roh", BOESE)
def test_nichts_davon_bleibt_uebrig(roh):
    sauber = bereinigen.saeubern(roh)
    tief = sauber.lower()

    assert "<script" not in tief
    assert "<iframe" not in tief
    assert "<object" not in tief
    assert "<embed" not in tief
    assert "<form" not in tief
    assert "<style" not in tief
    assert "<base" not in tief
    assert "<meta" not in tief
    assert "<link" not in tief
    assert "onerror" not in tief
    assert "onload" not in tief
    assert "onmouseover" not in tief
    assert "javascript:" not in tief
    assert "data:text/html" not in tief


@pytest.mark.parametrize("roh", BOESE)
def test_dasselbe_gilt_beim_senden(roh):
    """⚠️ In beide Richtungen.

    Ein weitergeleiteter Newsletter trägt fremdes HTML in den eigenen
    Entwurf — dass es aus dem eigenen Fenster kommt, macht es nicht harmlos.
    """
    sauber = bereinigen.fuer_versand(roh).lower()
    assert "<script" not in sauber
    assert "onerror" not in sauber
    assert "javascript:" not in sauber


def test_gewoehnliche_mail_bleibt_lesbar():
    """Entschärfen heißt nicht kaputtmachen."""
    roh = (
        '<p>Guten Tag <b>Frau Beispiel</b>,</p>'
        '<p>wir kündigen die <i>Wartung</i> an. Mehr unter '
        '<a href="https://example.org/info">example.org</a>.</p>'
        '<table><tr><td>Termin</td><td>12. September</td></tr></table>'
        '<ul><li>Eins</li><li>Zwei</li></ul>'
    )
    sauber = bereinigen.saeubern(roh)
    assert "<b>Frau Beispiel</b>" in sauber
    assert "<table>" in sauber
    assert "<li>Eins</li>" in sauber
    assert "https://example.org/info" in sauber


def test_verweise_bekommen_noopener():
    """Ohne rel kann die geöffnete Seite auf das Fenster zurückgreifen."""
    sauber = bereinigen.saeubern('<a href="https://example.org">x</a>')
    assert "noopener" in sauber


# --- Bilder -------------------------------------------------------------- #


def test_zaehlpixel_wird_ausgeklinkt():
    """⚠️ Der eigentliche Zweck.

    Ein Zählpixel meldet dem Absender, dass und wann seine Mail geöffnet
    wurde. Der Browser darf die Adresse nicht einmal sehen.
    """
    roh = (
        '<p>Werbung</p>'
        '<img src="https://absender.example/bild.jpg" alt="Ware">'
        '<img src="https://absender.example/zaehl/8f3a.gif" width="1" height="1" alt="">'
    )
    html, anzahl = bereinigen.fuer_anzeige(roh)

    assert anzahl == 2
    assert "src=" not in html.replace(bereinigen.BILD_MERKMAL + "=", "")
    assert html.count(bereinigen.BILD_MERKMAL) == 2
    # Die Adresse steht noch da - aber als Wert eines Attributs, das der
    # Browser nicht anfasst.
    assert "absender.example" in html


def test_verstecktes_bild_wird_genauso_ausgeklinkt():
    """⚠️ „display:none" hilft nicht — geladen wird es trotzdem."""
    roh = '<img src="https://absender.example/z.gif" style="display:none">'
    html, anzahl = bereinigen.fuer_anzeige(roh)
    assert anzahl == 1
    assert " src=" not in html


def test_bilder_kommen_auf_wunsch_zurueck():
    """Und zwar über den Vermittler, nicht als fremde Adresse.

    ⚠️ **Genau das war der Fehler von 0.1.0 bis 0.3.0.** Die echte Adresse
    wieder einzuhängen sieht richtig aus und ist es nicht: Der Lesebereich
    erbt ``img-src 'self' data: blob:``, und der Browser verwirft ``https``
    stumm.
    """
    roh = '<img src="https://absender.example/bild.jpg">'
    html, _ = bereinigen.fuer_anzeige(roh)
    assert " src=" not in html

    wieder = bereinigen.bilder_vermitteln(html, lambda _: "/api/bilder/MARKE")
    assert 'src="/api/bilder/MARKE"' in wieder
    assert bereinigen.BILD_MERKMAL not in wieder
    # ⚠️ Die fremde Adresse steht danach nirgends mehr im Dokument — sonst
    # hätte der Browser sie wieder in der Hand.
    assert "absender.example" not in wieder


def test_der_vermittler_bekommt_die_unmaskierte_adresse():
    """⚠️ nh3 macht aus ``&`` im Attribut ein ``&amp;``.

    Wer das nicht zurücknimmt, signiert und holt eine Adresse, die es nie
    gab — und Zähl-Adressen mit mehreren Parametern sind der Normalfall.
    """
    roh = '<img src="https://absender.example/p.gif?a=1&b=2&c=3">'
    html, _ = bereinigen.fuer_anzeige(roh)
    gesehen: list[str] = []
    bereinigen.bilder_vermitteln(html, lambda u: gesehen.append(u) or "/x")
    assert gesehen == ["https://absender.example/p.gif?a=1&b=2&c=3"]


def test_grossgeschriebenes_img_wird_auch_erwischt():
    """Mail-HTML ist selten sauber geschrieben."""
    html, anzahl = bereinigen.fuer_anzeige('<IMG SRC="https://x.example/z.gif">')
    assert anzahl == 1
    assert " src=" not in html.lower().replace(bereinigen.BILD_MERKMAL.lower() + "=", "")


def test_reihenfolge_saeubern_dann_ausklinken():
    """⚠️ Erst säubern, dann ausklinken.

    Umgekehrt wäre ein ``<img onerror=…>`` schon entschärft worden, aber ein
    ``<script>``, das ein Bild nachlädt, hätte die Umschreibung überlebt.
    """
    html, anzahl = bereinigen.fuer_anzeige(
        '<script>document.write(\'<img src="https://boese.example/z.gif">\')</script>'
        '<img src="https://echt.example/b.jpg">'
    )
    assert "<script" not in html.lower()
    assert anzahl == 1
    assert "boese.example" not in html


# --- Anreißer ------------------------------------------------------------ #


def test_anreisser_ohne_zitat():
    """Zitatzeilen sagen nichts Neues und fressen die Vorschau auf."""
    text = "Passt bei mir.\n\n> Am 1.9. schrieb Anja:\n> Wollen wir um elf?"
    assert bereinigen.anreisser(text).startswith("Passt bei mir.")
    assert "Wollen wir um elf" not in bereinigen.anreisser(text)


def test_anreisser_aus_html():
    roh = "<p>Guten Tag,</p><p>die <b>Rechnung</b> liegt bei.</p>"
    assert bereinigen.text_aus_html(roh) == "Guten Tag, die Rechnung liegt bei."


def test_anreisser_loest_entitaeten_auf():
    assert "&" in bereinigen.text_aus_html("<p>Meier &amp; S&ouml;hne</p>".replace("&ouml;", "ö"))
    assert "&amp;" not in bereinigen.text_aus_html("<p>Meier &amp; Söhne</p>")


def test_leeres_bleibt_leer():
    assert bereinigen.saeubern("") == ""
    assert bereinigen.text_aus_html("") == ""
    assert bereinigen.anreisser("") == ""


# --- Eingebettete Bilder --------------------------------------------------- #


def test_ein_cid_bild_wird_nicht_ausgeklinkt():
    """⚠️ **Aus Schaden entstanden, 31.08.2026.**

    Ein ``cid:``-Bild zeigt auf einen Teil **derselben Mail**. Es kann
    niemanden anfunken, weil es gar nicht ins Netz geht — anders als ein
    Zählpixel. Ausgeklinkt sah jede Mail mit eingebettetem Logo kaputt aus,
    und zwar dauerhaft: Auch nach „Bilder anzeigen" löst kein Browser ``cid:``
    auf.
    """
    html = '<img src="cid:logo123"><img src="https://spion.example/p.gif">'

    aus, anzahl = bereinigen.bilder_ausklinken(html)

    assert anzahl == 1, "Nur das Fremdbild darf ausgeklinkt werden."
    assert 'src="cid:logo123"' in aus
    assert "data-nexmail-src=\"https://spion.example/p.gif\"" in aus


def test_cid_wird_durch_eine_anzeigbare_adresse_ersetzt():
    aus = bereinigen.cid_einsetzen(
        '<img src="cid:logo123">', {"logo123": "data:image/png;base64,AAAA"}
    )
    assert aus == '<img src="data:image/png;base64,AAAA">'


def test_ein_unbekanntes_cid_bleibt_nicht_stehen():
    """Ein ``cid:``, das im Browser ankommt, ist ein kaputtes Bildsymbol."""
    aus = bereinigen.cid_einsetzen('<img src="cid:gibtesnicht">', {})
    assert "cid:" not in aus


def test_einfache_anfuehrungszeichen_und_ohne():
    quellen = {"a": "data:image/png;base64,X"}
    assert "cid:" not in bereinigen.cid_einsetzen("<img src='cid:a'>", quellen)
    assert "cid:" not in bereinigen.cid_einsetzen("<img src=cid:a>", quellen)


def test_ein_zaehlpixel_bleibt_ausgeklinkt_auch_neben_einem_cid_bild():
    """Die Ausnahme für ``cid:`` darf nicht auf den Nachbarn abfärben."""
    html = '<img src="cid:logo"><img src="http://spion.example/1px.gif" width="1">'

    aus, anzahl = bereinigen.bilder_ausklinken(html)

    assert anzahl == 1
    assert 'src="cid:logo"' in aus
    assert 'data-nexmail-src="http://spion.example/1px.gif"' in aus
    # Kein echtes ``src=`` mehr, das ins Netz zeigt. Das führende Leerzeichen
    # ist nötig: ``data-nexmail-src="http…`` endet selbst auf ``src="http``.
    assert ' src="http' not in aus


def test_ein_unbekanntes_cid_verliert_sein_src_ganz():
    """⚠️ **Nicht ``src=""``, sondern gar kein ``src``.**

    Ein leeres ``src`` ist für den Browser kein fehlendes Bild, sondern ein
    kaputtes: Er malt das Bruchsymbol samt Alt-Text. Am 02.09.2026 an zwei
    echten Mails gemeldet, die dadurch aussahen, als sei das Laden
    gescheitert — dabei lag das Bild schlicht nicht bei.
    """
    sauber, _ = bereinigen.fuer_anzeige(
        '<img src="cid:da" alt="Logo"><img src="cid:fehlt" alt="Fehlt">'
    )
    fertig = bereinigen.cid_einsetzen(sauber, {"da": "data:image/png;base64,AAA"})

    assert 'src="data:image/png;base64,AAA"' in fertig
    assert 'src=""' not in fertig
    # Das Bild selbst bleibt stehen, nur ohne Adresse — der Lesebereich blendet
    # es dann über ``img:not([src])`` aus.
    assert fertig.count("<img") == 2
    assert 'alt="Fehlt"' in fertig


# --- Newsletter: was durchkommen muss und was nicht ----------------------- #


def test_newsletter_gestaltung_bleibt_stehen():
    """⚠️ Newsletter werden fuer Outlook gebaut, und Outlook rendert mit Word.

    Die Gestaltung steht deshalb bis heute an den Elementen statt im CSS. Wer
    diese Attribute wegwirft, laesst genau die Mails zerfallen, um die es geht.
    """
    roh = (
        '<table bgcolor="#f5f5f5" width="600" cellpadding="0" role="presentation">'
        '<tr height="40" valign="top"><td width="300" bgcolor="#ffffff" nowrap>'
        '<font color="#333333" face="Arial" size="3">Angebot</font></td></tr></table>'
        '<center>Abmelden</center>'
    )
    sauber = bereinigen.saeubern(roh)
    for stueck in (
        'bgcolor="#f5f5f5"', 'width="600"', 'role="presentation"',
        'height="40"', 'valign="top"', 'width="300"', 'bgcolor="#ffffff"',
        'color="#333333"', 'face="Arial"', "<center>",
    ):
        assert stueck in sauber, stueck


def test_background_kommt_nicht_durch():
    """⚠️ **Das eine Attribut, das draussen bleiben muss.**

    ``background`` traegt eine ADRESSE, kein Farbwort. Ein Hintergrundbild
    waere damit ein Zaehlpixel, das an der Bilder-Ausklinkung vorbeigeht — die
    ganze Uebung mit ``data-nexmail-src`` waere umgangen.
    """
    sauber = bereinigen.saeubern(
        '<table background="https://absender.example/zaehl.gif"><tr><td '
        'background="https://absender.example/z2.gif">x</td></tr></table>'
    )
    assert "background=" not in sauber
    assert "absender.example" not in sauber


def test_style_bloecke_bleiben_draussen():
    """Attribute ja, Bloecke nein."""
    sauber = bereinigen.saeubern("<style>body{color:red}</style><p>Text</p>")
    assert "<style" not in sauber.lower()
    assert "<p>Text</p>" in sauber


def test_outlooks_absatzklassen_kommen_durch():
    """⚠️ Issue #11: Ohne die Klasse stand nach jeder Outlook-Zeile eine Luecke.

    Den Abstand null setzt Outlook im ``<style>``-Block, und der bleibt
    draussen. Der Leserahmen setzt ihn an der Klasse wieder; dafuer muss sie
    ankommen, an ``p``, ``div`` und ``li``.
    """
    sauber = bereinigen.saeubern(
        '<p class="MsoNormal">Hallo,</p><div class="MsoNormal">zweite Zeile</div>'
        '<ul><li class="MsoListParagraphCxSpFirst">Punkt</li></ul>'
    )
    assert '<p class="MsoNormal">' in sauber
    assert '<div class="MsoNormal">' in sauber
    assert '<li class="MsoListParagraphCxSpFirst">' in sauber


def test_andere_klassen_bleiben_draussen():
    """Nur Outlooks Namen. Eine fremde Klasse traefe im Rahmen nichts, und
    ``class`` an anderen Elementen braucht niemand."""
    sauber = bereinigen.saeubern(
        '<p class="MsoNormal fremd">a</p><p class="hero">b</p>'
        '<span class="MsoNormal">c</span><table class="MsoNormal"><tr><td>d</td></tr></table>'
    )
    assert '<p class="MsoNormal">a</p>' in sauber
    assert "fremd" not in sauber
    assert "hero" not in sauber
    assert "<span>c</span>" in sauber
    assert "<table>" in sauber


# --- Faerbt die Mail sich selbst? ---------------------------------------- #


@pytest.mark.parametrize(
    "html,erwartet",
    [
        ("<p>schlicht</p>", False),
        ("", False),
        ('<div style="color:#333">x</div>', True),
        ('<table bgcolor="#fff"><tr><td>x</td></tr></table>', True),
        ('<p style="background-color:#eee">x</p>', True),
        ('<font color="red">x</font>', True),
        # ⚠️ Randfarben sagen nichts darueber, mit welchem Grund die Mail
        # rechnet — sonst bekaeme jede Mail mit einer Trennlinie hellen Grund.
        ('<div style="border-color:#333">x</div>', False),
        ('<div style="outline-color:#333">x</div>', False),
    ],
)
def test_faerbt_sich_selbst(html, erwartet):
    """⚠️ **Die Frage entscheidet ueber lesbar oder nicht.**

    Am 02.09.2026 gemessen: Eine Mail mit ``color:#333`` und ohne eigenen
    Grund stand im Dunkelmodus mit Kontrast **1,53:1** da; lesbar waere ab
    4,5. Auf hellem Grund sind es 12,63:1.
    """
    assert bereinigen.faerbt_sich_selbst(html) is erwartet


#: Was der Knopf „Markieren" im Editor erzeugt, wörtlich.
HERVORGEHOBEN = (
    '<p><span style="font-size: 14pt"><mark data-color="#fff3a3" '
    'style="background-color: rgb(255, 243, 163); color: inherit;">'
    "bis Freitag</mark></span></p>"
)


@pytest.mark.parametrize("weg", [bereinigen.saeubern, bereinigen.fuer_versand])
def test_die_hervorhebung_aus_dem_editor_bleibt_stehen(weg):
    """⚠️ **``mark`` fehlte in der Liste.** Der Knopf im Editor erzeugt es, und auf
    dem Weg hinaus fiel es lautlos weg: Der Text kam an, die Hervorhebung nicht,
    auch nicht im gespeicherten Entwurf."""
    sauber = weg(HERVORGEHOBEN)
    assert "<mark" in sauber
    assert "background-color: rgb(255, 243, 163)" in sauber
    assert "font-size: 14pt" in sauber
    assert "bis Freitag" in sauber


def test_mark_bringt_keine_handlung_mit():
    sauber = bereinigen.saeubern('<mark onclick="alert(1)">Text</mark>')
    assert sauber == "<mark>Text</mark>"


# --- Hintergrundbilder im style (Issue #25) -------------------------------- #

#: So baut Zillow seine Hausfotos: kein <img>, sondern ein Hintergrund an der Zelle.
ZILLOW = (
    '<table><tr>'
    '<td bgcolor="#e0e0e0" style="background-image:url(https://photos.example.com/haus.jpg?w=600&h=400);'
    'background-size:cover;width:300px;height:200px">Haus</td>'
    "<th style=\"background:#eee url('https://photos.example.com/b.jpg') no-repeat center / cover\">B</th>"
    '</tr></table>'
)


def test_hintergrundbild_wird_ausgeklinkt():
    """⚠️ **nh3 lässt ``url()`` im ``style`` durch.**

    Bis Issue #25 stand die fremde Adresse deshalb im gespeicherten Text; nur
    die Inhaltsregel des Lesebereichs hielt den Browser davon ab. Jetzt geht sie
    denselben Weg wie ein ``<img>``.
    """
    html, anzahl = bereinigen.fuer_anzeige(ZILLOW)
    assert anzahl == 2
    assert "url(" not in html
    assert html.count(bereinigen.HINTERGRUND_MERKMAL) == 2
    # Farbe, Größe und Lage bleiben stehen.
    assert "background-size:cover" in html
    assert "#eee none no-repeat center / cover" in html
    assert 'bgcolor="#e0e0e0"' in html


def test_hintergrund_kommt_ueber_den_vermittler_zurueck():
    html, _ = bereinigen.fuer_anzeige(ZILLOW)
    gesehen: list[str] = []

    def adresse(u: str) -> str:
        gesehen.append(u)
        return "/api/bilder/MARKE"

    wieder = bereinigen.hintergruende_vermitteln(html, adresse)
    # ⚠️ Unmaskiert, wie beim <img>: ``&amp;`` aus dem Attribut gäbe eine
    # Adresse, die es nie gab.
    assert gesehen == [
        "https://photos.example.com/haus.jpg?w=600&h=400",
        "https://photos.example.com/b.jpg",
    ]
    assert wieder.count('background-image:url(&quot;/api/bilder/MARKE&quot;)') == 2
    assert "photos.example.com" not in wieder
    assert bereinigen.HINTERGRUND_MERKMAL not in wieder


@pytest.mark.parametrize(
    "stil",
    [
        "cursor:url(https://zaehl.example/c.cur),auto",
        "list-style-image:url('https://zaehl.example/l.png')",
        "border-image:url(https://zaehl.example/r.png) 30",
        "mask-image:url(https://zaehl.example/m.svg)",
        'background-image:-webkit-image-set("https://zaehl.example/i.png" 1x)',
        "background-image:image-set('https://zaehl.example/i.png' 1x)",
        r"background:\75 rl(https://zaehl.example/e.png)",
        r"background:u\72 l(https://zaehl.example/e.png)",
        "BACKGROUND-IMAGE:URL( https://zaehl.example/g.png )",
        "background-image:url(\"https://zaehl.example/a.png\"), url(https://zaehl.example/b.png)",
    ],
)
def test_kein_weg_ins_netz_bleibt_im_stil(stil):
    """Jedes ``url()`` und jeder andere Weg, über den CSS etwas holen könnte."""
    html, _ = bereinigen.fuer_anzeige(f"<div style='{stil}'>x</div>")
    sichtbar = html.replace(bereinigen.HINTERGRUND_MERKMAL, "")
    stile = " ".join(re.findall(r'style="([^"]*)"', sichtbar))
    assert "zaehl.example" not in stile, html
    assert "url(" not in stile.lower(), html


def test_daten_adresse_im_stil_bleibt():
    """``data:`` geht nicht ins Netz — und Verläufe sind kein Bild von draußen."""
    roh = (
        '<div style="background:url(data:image/png;base64,AAAA) no-repeat">a</div>'
        '<div style="background-image:linear-gradient(#fff, #000)">b</div>'
    )
    html, anzahl = bereinigen.fuer_anzeige(roh)
    assert anzahl == 0
    assert "url(data:image/png;base64,AAAA)" in html
    assert "linear-gradient(#fff, #000)" in html


def test_stil_mit_semikolon_in_zeichenkette_bleibt_ganz():
    html, _ = bereinigen.fuer_anzeige(
        '<p style=\'font-family:"A;B", Arial; background:url(https://x.example/a.png)\'>t</p>'
    )
    assert "font-family:&quot;A;B&quot;, Arial" in html


def test_ohne_hintergrund_bleibt_das_tag_unberuehrt():
    roh = '<p title="a&gt;b" style="color:blue">t</p>'
    assert bereinigen.hintergruende_ausklinken(roh) == (roh, 0)


def test_zweimal_ausklinken_aendert_nichts():
    """Der Bestand von vor Issue #25 wird beim Öffnen nachgezogen — ohne Doppel."""
    html, _ = bereinigen.fuer_anzeige(ZILLOW)
    assert bereinigen.hintergruende_ausklinken(html) == (html, 0)


def test_relative_und_fremde_schemata_werden_nicht_vermittelt():
    roh = (
        '<div style="background:url(/bild.png)">a</div>'
        '<div style="background:url(cid:logo)">b</div>'
        '<div style="background:url(//cdn.example/c.png)">c</div>'
    )
    html, anzahl = bereinigen.fuer_anzeige(roh)
    assert anzahl == 1
    assert 'data-nexmail-bg="https://cdn.example/c.png"' in html
    assert "bild.png" not in html
    assert "cid:logo" not in html


def test_eine_boese_adresse_bricht_nicht_aus_dem_stil():
    """⚠️ Was ins ``style`` zurückgeschrieben wird, prüft niemand mehr."""
    html, _ = bereinigen.fuer_anzeige('<div style="background:url(https://x.example/a.png)">x</div>')
    wieder = bereinigen.hintergruende_vermitteln(html, lambda _: '/b") ; color:red; x:url("y\\')
    stil = re.search(r'style="([^"]*)"', wieder).group(1)
    from html import unescape

    assert unescape(stil).count('url("') == 1
    assert "color:red" not in unescape(stil).split('url("')[0]
    assert '"' not in unescape(stil).split('url("')[1][:-2]


def test_druck_traegt_keine_hintergrund_adresse():
    assert "photos.example.com" not in bereinigen.fuer_druck(ZILLOW)


def test_ein_anderes_url_nimmt_seine_angabe_mit():
    """Aus ``cursor:url(…),auto`` wird nicht ``cursor:none,auto`` — die Angabe fällt weg."""
    html, anzahl = bereinigen.fuer_anzeige(
        '<div style="color:red;cursor:url(https://z.example/c.cur),auto">x</div>'
    )
    assert anzahl == 0
    assert 'style="color:red"' in html
