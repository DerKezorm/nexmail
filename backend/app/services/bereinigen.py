"""HTML aus fremden Mails entschärfen.

⚠️ **Eine Mail ist fremder Code, den ein Unbekannter geschickt hat.** Das ist
die gefährlichste Fläche der ganzen Anwendung, und sie wird an drei Stellen
verteidigt — hier ist die erste:

1. **Hier**, im Server: ``nh3`` mit Positivliste. Weg sind ``script``,
   ``style``, ``iframe``, ``object``, ``form``, alle ``on*``-Attribute und
   ``javascript:``-Verweise.
2. **Bilder**: Jedes ``src`` wird zu ``data-nexmail-src``. Der Browser darf die
   Adresse gar nicht erst anfassen — sonst hat der Absender seine Bestätigung
   schon, dass und wann gelesen wurde.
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
#: erlaubt, weil Mails ohne Inline-Stile unlesbar aussehen - nh3 filtert darin
#: nach eigener Liste und laesst ``expression()`` und ``url()`` nicht durch.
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

_IMG_SRC = re.compile(r"(<img\b[^>]*?)\ssrc=", re.IGNORECASE)
#: Ein Bild mit ``src="cid:…"``. Die Kennung steht je nach Anführungszeichen
#: in Gruppe 2, 3 oder 4.
#: ⚠️ **Gruppe 1 endet VOR dem ``src=``.** Nur so lässt sich das Attribut ganz
#: entfernen, wenn die Kennung unbekannt ist — siehe ``cid_einsetzen``.
_IMG_CID = re.compile(
    r"""(<img\b[^>]*?\s)src=(?:"cid:([^"]*)"|'cid:([^']*)'|cid:([^\s>]*))""",
    re.IGNORECASE,
)
#: Ein ausgeklinktes Bild. Die Adresse steht je nach Anführungszeichen in
#: Gruppe 2, 3 oder 4 — dasselbe Muster wie bei ``_IMG_CID``.
_IMG_AUSGEKLINKT = re.compile(
    rf"""(<img\b[^>]*?\s){BILD_MERKMAL}=(?:"([^"]*)"|'([^']*)'|([^\s>]*))""",
    re.IGNORECASE,
)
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

    def tauschen(treffer: re.Match[str]) -> str:
        nonlocal anzahl
        # Steht direkt hinter dem src ein cid:, bleibt alles, wie es ist.
        rest = html[treffer.end() : treffer.end() + 12].lstrip("\"' ")
        if rest[:4].lower() == "cid:":
            return treffer.group(0)
        anzahl += 1
        return f"{treffer.group(1)} {BILD_MERKMAL}="

    return _IMG_SRC.sub(tauschen, html), anzahl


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

    def tauschen(treffer: re.Match[str]) -> str:
        kennung = treffer.group(2) or treffer.group(3) or treffer.group(4) or ""
        adresse = quellen.get(kennung.strip())
        if adresse is None:
            # ⚠️ **Das Attribut ganz weg, nicht leer.** Bis zum 02.09.2026
            # stand hier ``src=""`` — und ein leeres ``src`` ist für den
            # Browser kein fehlendes Bild, sondern ein **kaputtes**: Er malt
            # das Bruchsymbol samt Alt-Text. Genau so sahen am 02.09.2026 zwei
            # echte Mails aus, und es sah aus wie ein Fehler beim Laden,
            # obwohl das Bild schlicht nicht beilag. Ohne ``src`` greift
            # ``img:not([src]) { display: none }`` im Lesebereich, und die
            # Lücke bleibt still.
            return treffer.group(1)
        sicher = (
            adresse.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
        )
        return f'{treffer.group(1)}src="{sicher}"'

    return _IMG_CID.sub(tauschen, html)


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

    def tauschen(treffer: re.Match[str]) -> str:
        roh = unescape(treffer.group(2) or treffer.group(3) or treffer.group(4) or "")
        if not roh.strip():
            return f'{treffer.group(1)}src=""'
        sicher = (
            adresse(roh.strip()).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
        )
        return f'{treffer.group(1)}src="{sicher}"'

    return _IMG_AUSGEKLINKT.sub(tauschen, html)


def fuer_anzeige(roh_html: str) -> tuple[str, int]:
    """Der ganze Weg für den Lesebereich: säubern, dann Bilder ausklinken."""
    sauber = saeubern(roh_html)
    return bilder_ausklinken(sauber)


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
    return re.sub(rf'\s{BILD_MERKMAL}="[^"]*"', "", sauber)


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
