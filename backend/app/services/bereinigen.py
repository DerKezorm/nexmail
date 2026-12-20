"""HTML aus fremden Mails entschärfen.

⚠️ **Eine Mail ist fremder Code, den ein Unbekannter geschickt hat.** Das ist
die gefährlichste Fläche der ganzen Anwendung, und sie wird an drei Stellen
verteidigt — hier ist die erste:

1. **Hier**, im Server: ``nh3`` mit Positivliste. Weg sind ``script``,
   ``style``, ``iframe``, ``object``, ``form``, alle ``on*``-Attribute und
   ``javascript:``-Verweise.
2. **Bilder**: Jedes ``src`` wird zu ``data-nexmail-src``. Der Browser darf die
   Adresse gar nicht erst anfassen — sonst hat der Absender seine Bestätigung
   schon, dass und wann gelesen wurde. Hintergrundbilder im ``style`` gehen
   denselben Weg über ``data-nexmail-bg`` (Issue #25).
3. **Im Browser**: Anzeige in ``<iframe sandbox>`` ohne ``allow-scripts``.

⚠️ **Bereinigt wird in beide Richtungen.** Beim Anzeigen fremder Mails *und*
beim Senden eigener. Der Editor erzeugt HTML, und was von dort kommt, ist
nicht deshalb harmlos, weil es aus dem eigenen Haus stammt — eine
weitergeleitete Mail trägt fremdes HTML in den eigenen Entwurf.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Callable
from html import unescape

import nh3

logger = logging.getLogger("nexmail.bereinigen")

#: Was eine Mail an Struktur haben darf. Bewusst knapp: Alles, was hier fehlt,
#: kann eine Mail nicht kaputt machen, und was fehlt, sieht man sofort.
#: ⚠️ **``center`` und ``font`` sind veraltet und stehen mit Absicht hier.**
#: Newsletter werden fuer Outlook gebaut, und Outlook rendert mit Word — die
#: Gestaltung steht deshalb bis heute an den Elementen statt im CSS. Wer die
#: beiden weglaesst, laesst genau die Mails zerfallen, um die es geht.
#:
#: ⚠️ **``style`` als ELEMENT fehlt weiterhin.** Attribute ja, Bloecke nein. Ein ``<style>``-Block braucht einen eigenen
#: CSS-Filter (``url()``, ``@import``, ``expression``, ``behavior``) und eine
#: Begrenzung auf den Rahmen. Fremdes CSS ist die Flaeche, auf der bisher
#: nichts durchkam, und sie wird nicht nebenbei geoeffnet.
ERLAUBTE_ELEMENTE = {
    "a", "abbr", "b", "blockquote", "br", "caption", "center", "code", "col",
    "colgroup", "dd", "div", "dl", "dt", "em", "figcaption", "figure", "font",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "mark", "ol",
    "p", "pre", "q", "s", "small", "span", "strike", "strong", "sub", "sup",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "u", "ul",
}

#: ⚠️ **Keine ``on*``-Attribute, kein ``style`` mit Ausbruch.** ``style`` bleibt
#: erlaubt, weil Mails ohne Inline-Stile unlesbar aussehen.
#: ⚠️ **nh3 filtert im ``style`` NICHTS** — auch ``url()`` kommt durch
#: (gemessen am 01.12.2026, Issue #25; bis dahin stand hier das Gegenteil).
#: Die Adressen darin löst ``hintergruende_ausklinken`` heraus.
#: ⚠️ **``background`` fehlt ueberall, und das ist kein Versehen.** Es traegt
#: eine ADRESSE, kein Farbwort — ein Hintergrundbild waere damit ein Zaehlpixel,
#: das an der Bilder-Ausklinkung vorbeigeht. ``bgcolor`` ist harmlos, es kann
#: nur eine Farbe sein.
ERLAUBTE_ATTRIBUTE: dict[str, set[str]] = {
    "*": {"style", "title", "dir", "lang", "align", "bgcolor"},
    # ⚠️ Kein "rel" hier: nh3 setzt es selbst (siehe link_rel unten) und
    # lehnt es auf der Liste mit einem ValueError ab.
    "a": {"href", "name", "target"},
    "img": {"src", "alt", "width", "height", "border", "hspace", "vspace"},
    "td": {"colspan", "rowspan", "align", "valign", "width", "height", "nowrap"},
    "th": {"colspan", "rowspan", "align", "valign", "width", "height", "nowrap"},
    "tr": {"align", "valign", "height"},
    "table": {
        "width", "height", "border", "cellpadding", "cellspacing", "align",
        "role",
    },
    "font": {"color", "face", "size"},
    "col": {"span", "width"},
    "colgroup": {"span", "width"},
    "ol": {"start", "type"},
}

#: Die Absatzklassen, mit denen Outlook seine Mails baut.
#:
#: ⚠️ **Ohne sie steht nach jeder Zeile eine Lücke.** Outlook macht aus jedem
#: Enter ein ``<p class=MsoNormal>`` und setzt dessen Abstand in einem
#: ``<style>``-Block auf null. Den Block lassen wir weg (siehe oben), also galt
#: für jede Zeile der Absatzabstand des Leserahmens. Gemeldet in Issue #11.
#: Durch kommen nur diese Namen, kein ``class`` sonst: Der Leserahmen
#: (``leserahmen.ts``) setzt für sie die Abstände, die im Block standen, und
#: eine fremde Klasse träfe dort nichts.
OUTLOOK_KLASSEN = {
    "MsoNormal", "MsoPlainText", "MsoNoSpacing", "MsoListParagraph",
    "MsoListParagraphCxSpFirst", "MsoListParagraphCxSpMiddle",
    "MsoListParagraphCxSpLast",
}

#: Nur diese Schemata. ``javascript:`` und ``data:`` fehlen mit Absicht -
#: ``data:`` waere ein Weg, ein ganzes Dokument in einen Verweis zu packen.
ERLAUBTE_SCHEMATA = {"http", "https", "mailto", "tel", "cid"}

#: Womit ein ausgeklinktes Bild wiederkommt.
BILD_MERKMAL = "data-nexmail-src"

_TAGS = re.compile(r"<[^>]+>")
_LEERRAUM = re.compile(r"\s+")
_KOMMENTARE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_UNSICHTBAR = re.compile(
    r"<(style|script|title|head)\b[^>]*>.*?(?:</\1\s*>|\Z)", re.DOTALL | re.IGNORECASE
)
_ANGEFANGEN = re.compile(r"<[^>]*\Z")


def saeubern(roh: str) -> str:
    """Fremdes HTML auf das Erlaubte zurückschneiden."""
    if not roh:
        return ""
    return nh3.clean(
        roh,
        tags=ERLAUBTE_ELEMENTE,
        attributes={schluessel: set(werte) for schluessel, werte in ERLAUBTE_ATTRIBUTE.items()},
        allowed_classes={tag: OUTLOOK_KLASSEN for tag in ("p", "div", "li")},
        url_schemes=ERLAUBTE_SCHEMATA,
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    )


def bilder_ausklinken(html: str) -> tuple[str, int]:
    """Jedes ``src`` durch ``data-nexmail-src`` ersetzen.

    ⚠️ **Nicht verstecken, ausklinken.** Ein Bild mit ``display:none`` wird
    trotzdem geladen - und genau darum geht es: Ein Zählpixel meldet dem
    Absender, dass und wann seine Mail geöffnet wurde. Der Browser darf die
    Adresse nicht sehen.

    ⚠️ **``cid:`` bleibt hängen.** Ein solches Bild zeigt auf einen Teil
    **derselben Mail** - es kann niemanden anfunken, weil es gar nicht ins
    Netz geht. Wer es trotzdem ausklinkt, lässt jede Mail mit eingebettetem
    Logo oder Bildschirmfoto kaputt aussehen, bis jemand „Bilder anzeigen"
    drückt - und danach immer noch, weil ein Browser ``cid:`` nicht auflöst.
    Genau so war es bis zum 31.08.2026.

    Rückgabe: bereinigtes HTML und die Anzahl der ausgeklinkten Bilder.
    """
    anzahl = 0

    def tauschen(attribute: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        nonlocal anzahl
        neu = []
        for name, wert in attribute:
            if name == "src" and not (wert or "").strip().lower().startswith("cid:"):
                anzahl += 1
                name = BILD_MERKMAL
            neu.append((name, wert))
        return neu

    return _bilder_umbauen(html, tauschen), anzahl


def cid_einsetzen(html: str, quellen: dict[str, str]) -> str:
    """``cid:xyz`` durch eine anzeigbare Adresse ersetzen.

    ⚠️ **Das muss ohne Netzzugriff gehen.** Der Lesebereich läuft in einem
    ``<iframe sandbox>`` ohne ``allow-same-origin`` - der Rahmen hat also eine
    fremde Herkunft, und eine Adresse wie ``/api/…`` bekäme von dort weder
    Sitzungskeks noch Antwort. Deshalb wird der Inhalt direkt beigelegt.

    ``quellen`` bildet die Kennung (ohne ``cid:``) auf die fertige Adresse ab.
    Was nicht darin steht, wird entfernt statt stehengelassen: Ein ``cid:``,
    das im Browser ankommt, ist ein kaputtes Bildsymbol.

    ⚠️ **Die Adresse wird maskiert, obwohl sie aus dem eigenen Haus kommt.**
    Dieser Tausch läuft **nach** der nh3-Bereinigung — was hier ins Attribut
    gelangt, prüft niemand mehr. Ein ``"`` in der Adresse bräche sonst aus dem
    ``src`` aus, und die zweite Verteidigungslinie wäre genau an der Stelle
    umgangen, für die sie gedacht ist.
    """

    def tauschen(attribute: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        neu = []
        for name, wert in attribute:
            if name == "src":
                quelle = (wert or "").strip()
                if quelle.lower().startswith("cid:"):
                    adresse = quellen.get(quelle[4:].strip())
                    if adresse is None:
                        # ⚠️ **Das Attribut ganz weg, nicht leer.** Bis zum 02.09.2026
                        # stand hier ``src=""`` — und ein leeres ``src`` ist für den
                        # Browser kein fehlendes Bild, sondern ein **kaputtes**: Er malt
                        # das Bruchsymbol samt Alt-Text. Ohne ``src`` greift
                        # ``img:not([src]) { display: none }`` im Lesebereich, und die
                        # Lücke bleibt still.
                        continue
                    wert = adresse
                elif not quelle.lower().startswith("data:"):
                    # ⚠️ **Eine fremde Adresse im ``src`` geht hier nicht durch.**
                    # Neuer Bestand hat keine; Mails, die vor dem 20.12.2026
                    # geholt wurden, konnten eine tragen (die Regex-Ausklinkung
                    # hielt ein ``src=`` im alt-Text für das Attribut).
                    name = BILD_MERKMAL
            neu.append((name, wert))
        return neu

    return _bilder_umbauen(html, tauschen)


def bilder_vermitteln(html: str, adresse: Callable[[str], str]) -> str:
    """Die Umkehrung — erst wenn jemand „Bilder anzeigen" gedrückt hat.

    ⚠️ **Die fremde Adresse kommt nicht zurück ins ``src``.** Bis zum
    02.09.2026 stand hier ein schlichtes Zurücktauschen, und genau das war der
    Grund, warum der Knopf sichtbar nichts tat: Der Lesebereich läuft in einem
    ``<iframe sandbox>``, der die Inhaltsregel der Anwendung erbt, und dort
    steht ``img-src 'self' data: blob:``. Der Browser verwarf jede
    ``https``-Adresse — stumm, weil aus einem abgeschotteten Rahmen keine
    Verstossmeldung herauskommt.

    Stattdessen steht dort jetzt eine Adresse **dieser** Anwendung, hinter der
    der Bild-Vermittler sitzt. ``adresse`` baut sie aus der echten Adresse.

    ⚠️ **Die gespeicherte Adresse ist HTML-maskiert.** nh3 macht aus einem
    ``&`` im Attribut ein ``&amp;`` — wer das nicht zurücknimmt, signiert und
    holt eine Adresse, die es so nie gab. Bei Zähl-Adressen mit einem halben
    Dutzend Parametern ist das der Normalfall, nicht die Ausnahme.
    """

    def tauschen(attribute: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        neu = []
        for name, wert in attribute:
            if name == BILD_MERKMAL:
                roh = (wert or "").strip()
                name, wert = "src", adresse(roh) if roh else ""
            neu.append((name, wert))
        return neu

    return _bilder_umbauen(html, tauschen)


#: Womit ein ausgeklinktes Hintergrundbild wiederkommt (Issue #25).
HINTERGRUND_MERKMAL = "data-nexmail-bg"

#: Ein Starttag, wie nh3 ihn schreibt.
#:
#: ⚠️ **Nur nach dem Säubern verlässlich.** nh3 setzt jeden Wert in doppelte
#: Anführungszeichen und maskiert darin ``"`` und ``>`` — erst dadurch lässt
#: sich ein Tag ohne HTML-Parser genau abgrenzen. Auf rohem Mail-HTML wäre das
#: Muster löchrig.
_STARTTAG = re.compile(r"""<([a-zA-Z][a-zA-Z0-9]*)((?:\s+[^\s"'>/=]+(?:="[^"]*")?)*)(\s*/?)>""")
_ATTRIBUT = re.compile(r"""\s+([^\s"'>/=]+)(?:="([^"]*)")?""")
#: Dasselbe, aber auch mit einfachen oder ohne Anführungszeichen (Wert in
#: Gruppe 2, 3 oder 4). Für die Bilder: ``cid_einsetzen`` nimmt seit jeher
#: auch HTML, das nicht aus nh3 kommt.
_STARTTAG_LOSE = re.compile(
    r"""<([a-zA-Z][a-zA-Z0-9]*)((?:\s+[^\s"'>/=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*)(\s*/?)>"""
)
_ATTRIBUT_LOSE = re.compile(r"""\s+([^\s"'>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")
#: ``url(…)`` in CSS — in doppelten, einfachen oder ohne Anführungszeichen.
_CSS_URL = re.compile(
    r"""url\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|([^"'()\s]*))\s*\)""",
    re.IGNORECASE | re.DOTALL,
)
_CSS_FLUCHT = re.compile(r"\\(?:([0-9a-fA-F]{1,6})\s?|\n|(.))", re.DOTALL)
#: Woran CSS sonst noch etwas aus dem Netz holen könnte.
#: ⚠️ ``image-set()`` nimmt eine blosse Zeichenkette als Adresse, ganz ohne
#: ``url(``. Ein ``\`` zusammen mit ``(`` kann ein maskiertes ``url(`` sein
#: (``\75 rl(``) — beides fliegt als ganze Angabe hinaus.
_LAEDT_NACH = re.compile(r"url\(|image-set\(|image\(|cross-fade\(|element\(|src\(", re.IGNORECASE)
#: Nur hier wird ein Bild gemerkt und später vermittelt; jedes andere ``url()``
#: (``cursor``, ``mask``, ``list-style``, ``border-image``) verliert seine Angabe.
_HINTERGRUND_EIGENSCHAFTEN = {"background", "background-image"}
#: Was von ``position`` bleibt (20.12.2026). ⚠️ **``fixed``, ``absolute`` und
#: ``sticky`` fallen weg**: Damit legt eine Mail Flächen über alles, was im
#: selben Dokument steht, in der Druckansicht (eigene Herkunft, ohne Rahmen)
#: auch über Absender und Betreff, die nexmail darüberschreibt. Gmail nimmt
#: ``position`` ganz heraus; Mails, die das voraussetzen, gibt es deshalb kaum.
_ORTSFEST = re.compile(r"(static|relative)\s*(!\s*important)?")


def _css_entmaskieren(text: str) -> str:
    def ersetzen(t: re.Match[str]) -> str:
        if t.group(1):
            punkt = int(t.group(1), 16)
            return chr(punkt) if 0 < punkt <= 0x10FFFF else "\ufffd"
        return t.group(2) or ""

    return _CSS_FLUCHT.sub(ersetzen, text)


def _fremde_bildadresse(roh: str) -> str | None:
    """``http``/``https`` (auch ``//…``) oder nichts — anderes holt der Vermittler nicht."""
    adresse = roh.strip()
    if adresse.startswith("//"):
        adresse = "https:" + adresse
    if re.match(r"https?://", adresse, re.IGNORECASE):
        return adresse
    return None


def _stil_ausklinken(stil: str) -> tuple[str, list[str]]:
    """Aus einem ``style``-Wert jedes ``url()`` holen, und ``position`` außer ``static``/``relative`` streichen.

    Rückgabe: der Stil ohne fremde Adressen und die gefundenen Bildadressen
    für ``background``/``background-image`` (vermittelt wird die erste).
    Jedes andere ``url()`` nimmt seine ganze Angabe mit. An die Stelle des ``url()`` tritt
    ``none`` — so bleibt eine Kurzschreibweise wie ``background: #eee url(…)
    no-repeat center / cover`` gültig und behält Farbe, Größe und Lage.
    ``data:`` bleibt stehen: Es geht nicht ins Netz.
    """
    adressen: list[str] = []
    urls: list[tuple[str, str]] = []

    def url_merken(t: re.Match[str]) -> str:
        roh = t.group(1) if t.group(1) is not None else t.group(2) if t.group(2) is not None else t.group(3)
        urls.append((t.group(0), _css_entmaskieren(roh or "").strip()))
        return f"\x00{len(urls) - 1}\x00"

    # ⚠️ Erst die url() heraus, dann an ``;`` teilen: Ein ``;`` in der Adresse
    # zerrisse sonst die Angabe. Ein ``;`` in einer anderen Zeichenkette
    # schadet nicht, die Teile kommen mit ``;`` wieder zusammen.
    maskiert = _CSS_URL.sub(url_merken, stil)
    platz = re.compile("\x00(\\d+)\x00")

    behalten: list[str] = []
    for angabe in maskiert.split(";"):
        if not angabe.strip():
            continue
        name = angabe.split(":", 1)[0].strip().lower()
        if _css_entmaskieren(name).strip() == "position" and not _ORTSFEST.fullmatch(
            _css_entmaskieren(angabe.split(":", 1)[1] if ":" in angabe else "").strip().lower()
        ):
            continue
        ist_hintergrund = ":" in angabe and name in _HINTERGRUND_EIGENSCHAFTEN
        verworfen = False

        def url_ersetzen(t: re.Match[str]) -> str:
            nonlocal verworfen
            original, adresse = urls[int(t.group(1))]
            if adresse.lower().startswith("data:"):
                return original
            fremd = _fremde_bildadresse(adresse)
            if ist_hintergrund:
                if fremd:
                    adressen.append(fremd)
                return "none"
            verworfen = True
            return "none"

        neu = platz.sub(url_ersetzen, angabe)
        if verworfen:
            continue
        # Was nach dem Herauslösen noch nachladen könnte, kommt nicht durch.
        ohne_daten = _CSS_URL.sub(
            lambda t: "none" if (t.group(1) or t.group(2) or t.group(3) or "").strip().lower().startswith("data:") else t.group(0),
            neu,
        )
        if _LAEDT_NACH.search(ohne_daten) or ("\\" in ohne_daten and "(" in ohne_daten):
            continue
        behalten.append(neu)
    return ";".join(behalten), adressen


def _attributwert(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _bilder_umbauen(
    html: str, aendern: Callable[[list[tuple[str, str | None]]], list[tuple[str, str | None]]]
) -> str:
    """Jedes ``<img>`` Attribut für Attribut umbauen, nie über den rohen Text.

    ⚠️ **Bis zum 20.12.2026 liefen hier Muster wie ``<img\\b[^>]*?\\ssrc=``
    über das fertige HTML.** Die wussten nicht, ob sie gerade in einem
    Attributwert stehen: Ein ``alt="x src=cid:a onerror=…"`` wurde für das
    ``src`` gehalten, das eingesetzte ``"`` beendete den alt-Text, und
    ``onerror`` stand als echtes Attribut im HTML; ein ``src=`` im alt-Text
    ließ das echte ``src`` mit fremder Adresse stehen (ein Zählpixel ohne
    Zustimmung). Jetzt wird der Starttag zerlegt wie in
    ``hintergruende_ausklinken``; ``aendern`` bekommt die Attribute
    entmaskiert und gibt sie zurück, maskiert wird beim Zusammensetzen.
    """

    def tauschen(t: re.Match[str]) -> str:
        if t.group(1).lower() != "img":
            return t.group(0)
        vorher = []
        for a in _ATTRIBUT_LOSE.finditer(t.group(2)):
            wert = next((w for w in a.groups()[1:] if w is not None), None)
            vorher.append((a.group(1).lower(), unescape(wert) if wert is not None else None))
        nachher = aendern(vorher)
        if nachher == vorher:
            return t.group(0)
        teile = "".join(f' {n}="{_attributwert(w)}"' if w is not None else f" {n}" for n, w in nachher)
        return f"<{t.group(1)}{teile}{t.group(3)}>"

    return _STARTTAG_LOSE.sub(tauschen, html)


def hintergruende_ausklinken(html: str) -> tuple[str, int]:
    """Hintergrundbilder aus ``style`` lösen — dasselbe wie ``bilder_ausklinken``.

    ⚠️ **nh3 lässt ``url()`` im ``style`` durch** (gemessen am 01.12.2026, Issue
    #25). Bis dahin stand im Kopf dieser Datei das Gegenteil, und die fremden
    Adressen lagen in der Datenbank; abgehalten hat sie nur die Inhaltsregel
    des Lesebereichs. Für den Browser blieb das ein grauer Kasten, auch bei
    freigegebenem Absender — „Bilder anzeigen" kannte nur ``<img>``.

    Die Adresse wandert nach ``data-nexmail-bg``; je Element zählt ein Bild.
    Schon Ausgeklinktes bleibt, wie es ist — die Funktion lässt sich deshalb
    auch auf den Bestand aus der Zeit davor anwenden.
    """
    anzahl = 0

    def tauschen(t: re.Match[str]) -> str:
        nonlocal anzahl
        attribute = t.group(2)
        if "style=" not in attribute.lower():
            return t.group(0)
        geaendert = False
        teile: list[str] = []
        gefunden: list[str] = []
        for a in _ATTRIBUT.finditer(attribute):
            if a.group(1).lower() == "style" and a.group(2) is not None:
                alt = unescape(a.group(2))
                neu, adressen = _stil_ausklinken(alt)
                if neu != alt or adressen:
                    geaendert = True
                    gefunden += adressen
                    if neu.strip():
                        teile.append(f' style="{_attributwert(neu)}"')
                    continue
            teile.append(a.group(0))
        if not geaendert:
            return t.group(0)
        if gefunden:
            anzahl += 1
            teile.append(f' {HINTERGRUND_MERKMAL}="{_attributwert(gefunden[0])}"')
        return f"<{t.group(1)}{''.join(teile)}{t.group(3)}>"

    return _STARTTAG.sub(tauschen, html), anzahl


def _css_adresse(adresse: str) -> str:
    """Eine Adresse für ``url("…")`` — ohne Ausbruch aus der Zeichenkette."""
    return "".join(
        f"\\{ord(z):x} " if z in '"\\\n\r\f' or ord(z) < 0x20 else z for z in adresse
    )


def hintergruende_vermitteln(html: str, adresse: Callable[[str], str]) -> str:
    """Die Umkehr von ``hintergruende_ausklinken`` — über den Vermittler.

    ⚠️ **Angehängt, nicht eingesetzt.** ``background-image`` kommt ans Ende
    des Stils und schlägt damit das ``none`` aus der Kurzschreibweise; Farbe,
    Größe und Lage davor bleiben stehen.
    """

    def tauschen(t: re.Match[str]) -> str:
        attribute = t.group(2)
        if HINTERGRUND_MERKMAL not in attribute:
            return t.group(0)
        bild = ""
        stil = ""
        teile: list[str] = []
        for a in _ATTRIBUT.finditer(attribute):
            name = a.group(1).lower()
            if name == HINTERGRUND_MERKMAL:
                bild = unescape(a.group(2) or "").strip()
            elif name == "style" and a.group(2) is not None:
                stil = unescape(a.group(2))
            else:
                teile.append(a.group(0))
        if bild:
            ziel = _css_adresse(adresse(bild))
            stil = f'{stil.rstrip().rstrip(";")};background-image:url("{ziel}")'.lstrip(";")
        if stil:
            teile.append(f' style="{_attributwert(stil)}"')
        return f"<{t.group(1)}{''.join(teile)}{t.group(3)}>"

    return _STARTTAG.sub(tauschen, html)


def fuer_anzeige(roh_html: str) -> tuple[str, int]:
    """Der ganze Weg für den Lesebereich: säubern, dann Bilder ausklinken.

    Hintergrundbilder zählen mit (Issue #25): Eine Mail, die nur solche trägt,
    braucht den Knopf „Bilder anzeigen" genauso.
    """
    sauber = saeubern(roh_html)
    html, bilder = bilder_ausklinken(sauber)
    html, hintergruende = hintergruende_ausklinken(html)
    return html, bilder + hintergruende


def fuer_druck(roh_html: str) -> str:
    """Für die Druckseite: säubern, Bilder ausklinken — und die ausgeklinkten
    Adressen ganz entfernen.

    ⚠️ **Anders als im Lesebereich gibt es hier kein „Bilder anzeigen".** Die
    ausgeklinkte Adresse hätte im Dokument keinen Zweck mehr, würde aber mit
    jeder abgelegten oder weitergereichten Kopie mitwandern. ``cid:``-Bilder
    bleiben — sie zeigen auf Teile derselben Mail und funken niemanden an.

    ⚠️ **Und es wird gesäubert, obwohl der Bestand bereinigt gespeichert
    ist.** Die Druckseite rendert unter nexmails eigener Herkunft, nicht im
    abgeschotteten Rahmen: Ein vergifteter Bestand — ältere Fassung, fremde
    Sicherung — darf hier nicht zu ausführbarem Code werden.
    """
    sauber, _ = fuer_anzeige(roh_html)
    # nh3 setzt Attribute stets in doppelte Anführungszeichen — der Rohfall
    # ohne Anführungszeichen kann nach dem Säubern nicht mehr vorkommen.
    return re.sub(rf'\s(?:{BILD_MERKMAL}|{HINTERGRUND_MERKMAL})="[^"]*"', "", sauber)


#: Bilder, die eine Signatur in sich trägt (Issue #24, 30.11.2026): ein Logo als
#: ``data:``-Adresse. Nur diese Arten, je Bild höchstens ``EINGEBETTET_KB``.
EINGEBETTETE_ARTEN = {"png", "jpeg", "gif", "webp"}
EINGEBETTET_KB = 512
#: Höchstens so viele eingebettete Bilder je Text; mehr fällt weg.
EINGEBETTET_HOECHSTENS = 20
_DATEN_BILD = re.compile(
    r"""(<img\b[^>]*?\ssrc\s*=\s*)(["'])data:image/([a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]*)\2([^>]*>)""",
    re.IGNORECASE,
)


def daten_bilder(html: str, kennung: Callable[[int], str]) -> tuple[str, list[tuple[str, bytes]]]:
    """Eingebettete Bilder (``data:image/…;base64,…``) aus dem HTML lösen.

    Jedes gültige Bild bekommt ``cid:<kennung(n)>`` als Quelle und steht mit
    Medientyp und Inhalt in der Liste (Reihenfolge = ``n``). ⚠️ **Was nicht
    passt, verliert seine Quelle** (falsche Art, kaputtes Base64, zu groß, zu
    viele): Das Säubern nimmt dann das leere Bild heraus, nichts Fremdes geht
    durch.
    """
    bilder: list[tuple[str, bytes]] = []

    def loesen(treffer: re.Match[str]) -> str:
        art = treffer.group(3).lower()
        try:
            inhalt = base64.b64decode(re.sub(r"\s+", "", treffer.group(4)), validate=True)
        except (ValueError, binascii.Error):
            inhalt = b""
        if (
            art not in EINGEBETTETE_ARTEN
            or not inhalt
            or len(inhalt) > EINGEBETTET_KB * 1024
            or len(bilder) >= EINGEBETTET_HOECHSTENS
        ):
            return ""
        bilder.append((f"image/{art}", inhalt))
        return f"{treffer.group(1)}{treffer.group(2)}cid:{kennung(len(bilder) - 1)}{treffer.group(2)}{treffer.group(5)}"

    return _DATEN_BILD.sub(loesen, html), bilder


def _ist_bild(inhalt: bytes) -> bool:
    """Ist der Inhalt eine der erlaubten Arten? Am Anfang erkannt; die Angabe in der Adresse ist nur eine Behauptung."""
    if inhalt.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8")):
        return True
    return inhalt[:4] == b"RIFF" and inhalt[8:12] == b"WEBP"


def eingebettete_bilder_pruefen(html: str) -> str:
    """Was an den eingebetteten Bildern nicht geht (``keine_bilddatei``, ``zu_gross``, ``zu_viele``); leer, wenn alles passt.

    ⚠️ **Ablehnen statt stumm entfernen** (20.12.2026). ``daten_bilder`` nimmt
    einem unpassenden Bild die Quelle, und das Säubern wirft es weg: Ein Logo
    über 512 KB verschwand beim Speichern einer Signatur ohne ein Wort, eine
    Textdatei, die sich ``image/png`` nannte, blieb als kaputtes Bild stehen.
    Wer speichert, soll vorher erfahren, was nicht geht und warum.
    """
    zahl = 0
    for treffer in _DATEN_BILD.finditer(html or ""):
        zahl += 1
        art = treffer.group(3).lower()
        try:
            inhalt = base64.b64decode(re.sub(r"\s+", "", treffer.group(4)), validate=True)
        except (ValueError, binascii.Error):
            inhalt = b""
        if art not in EINGEBETTETE_ARTEN or not inhalt or not _ist_bild(inhalt):
            return "keine_bilddatei"
        if len(inhalt) > EINGEBETTET_KB * 1024:
            return "zu_gross"
    if zahl > EINGEBETTET_HOECHSTENS:
        return "zu_viele"
    return ""


_PLATZHALTER = "nexmail-eingebettet-{}.platzhalter"


def fuer_signatur(roh_html: str) -> str:
    """Wie ``fuer_versand``, aber eingebettete Bilder bleiben (Issue #24).

    ⚠️ **Vorher fiel jedes Bild einer Signatur weg**: ``data:`` ist mit Absicht
    kein erlaubtes Schema, und übrig blieb ein leerer Absatz. Jetzt gehen die
    Bilder als Platzhalter durchs Säubern und kommen danach unverändert zurück;
    beim Senden macht ``verfassen.bauen`` Teile der Mail daraus.
    """
    mit_platzhaltern, bilder = daten_bilder(roh_html, _PLATZHALTER.format)
    sauber = saeubern(mit_platzhaltern)
    for n, (art, inhalt) in enumerate(bilder):
        sauber = sauber.replace(
            f"cid:{_PLATZHALTER.format(n)}", f"data:{art};base64,{base64.b64encode(inhalt).decode()}"
        )
    return sauber


def fuer_versand(roh_html: str) -> str:
    """Was der Editor erzeugt hat, bevor es hinausgeht.

    ⚠️ Dieselbe Bereinigung. Ein weitergeleiteter Newsletter trägt fremdes
    HTML in den eigenen Entwurf - dass es aus dem eigenen Fenster kommt, macht
    es nicht harmlos.
    """
    return saeubern(roh_html)


#: Woran man erkennt, dass eine Mail ihre Farben selbst bestimmt.
#:
#: ⚠️ **Absichtlich grob.** Es geht nicht darum, CSS zu verstehen, sondern um
#: eine Ja-oder-Nein-Frage: Rechnet diese Mail mit einem hellen Grund? Wer hier
#: fein unterscheidet, faerbt am Ende halb um — und genau das war der Fehler.
#: ⚠️ **``border-color`` und Verwandte zaehlen nicht.** Sie sagen nichts
#: darueber, mit welchem Grund die Mail rechnet; der Blick davor haelt sie
#: draussen.
_FARBIG = re.compile(
    r"\bbgcolor\s*=|\bbackground-color\s*:|(?<![-\w])color\s*:|<font\b",
    re.IGNORECASE,
)


def faerbt_sich_selbst(html: str) -> bool:
    """Legt diese Mail eigene Farben fest?

    ⚠️ **Die Frage entscheidet ueber lesbar oder nicht.** Am 02.09.2026
    gemessen: Eine Mail mit ``color:#333`` und ohne eigenen Grund stand im
    Dunkelmodus als Dunkelgrau auf Fast-Schwarz da — Kontrast 1,53:1, ab
    4,5 waere sie lesbar. Es sind ausgerechnet die schlichten Geschaeftsmails.

    ⚠️ **Ganz oder gar nicht, je Mail.** Wer nur einfaerbt, was die Mail nicht
    selbst festlegt, erzeugt genau diesen Fall. Sagt eine Mail irgendetwas
    ueber Farbe, bekommt sie den hellen Grund, mit dem sie rechnet; sagt sie
    nichts, traegt sie die Farben der Anwendung.
    """
    return bool(html) and _FARBIG.search(html) is not None


def text_aus_html(html: str, laenge: int = 200) -> str:
    """Ein Anreißer für die Liste, aus HTML wenn nichts anderes da ist.

    ⚠️ **Erst was nie angezeigt wird, dann die Marken.** ``_TAGS`` nimmt nur die
    Marken weg; der Text in ``<style>`` blieb stehen, und bei Newslettern stand
    ``#outlook a { padding:0; }`` in der Liste. Der Abgleich holt nur 512 Byte:
    Oft endet der Block gar nicht, deshalb gilt das Dateiende als Ende, und
    eine abgeschnittene Marke am Schluss fällt ebenfalls weg.
    """
    ohne = _KOMMENTARE.sub(" ", html)
    ohne = _UNSICHTBAR.sub(" ", ohne)
    ohne = _TAGS.sub(" ", ohne)
    ohne = _ANGEFANGEN.sub(" ", ohne)
    ohne = (
        ohne.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )
    knapp = _LEERRAUM.sub(" ", ohne).strip()
    return knapp[:laenge]


def anreisser(text: str, laenge: int = 200) -> str:
    """Aus reinem Text. Zitatzeilen fliegen raus — sie sagen nichts Neues."""
    zeilen = [z for z in text.splitlines() if not z.lstrip().startswith(">")]
    return _LEERRAUM.sub(" ", " ".join(zeilen)).strip()[:laenge]
