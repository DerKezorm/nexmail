"""Eine Mail zusammenbauen — Antwort, Weiterleitung, neue Nachricht.

⚠️ **Das HTML aus dem Editor wird bereinigt, bevor es hinausgeht.** Nicht weil
dem eigenen Editor zu misstrauen wäre, sondern weil eine weitergeleitete Mail
fremdes HTML in den eigenen Entwurf trägt — und das ist dann genau der
Newsletter, dem man beim Lesen nicht getraut hat.

⚠️ **``In-Reply-To`` und ``References`` sind keine Zierde.** Ohne sie hängt
die Antwort beim Empfänger an keinem Strang, und in dessen Client steht sie
als neue Unterhaltung. Das ist der Unterschied zwischen einem Mail-Client und
einem Formular, das Mails verschickt.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from email import message_from_bytes
from email.message import EmailMessage, Message
from email.utils import formataddr, formatdate, getaddresses, make_msgid

from .. import anfragesprache
from ..meldung import Meldung
from . import bereinigen, mime

logger = logging.getLogger("nexmail.verfassen")


@dataclass
class Anlage:
    dateiname: str
    mime_typ: str
    inhalt: bytes
    #: Gesetzt bei Bildern, die im Text stehen sollen (``cid:``).
    cid: str = ""


@dataclass
class Entwurf:
    von_name: str
    von_adresse: str
    an: list[str]
    kopie: list[str] = field(default_factory=list)
    blindkopie: list[str] = field(default_factory=list)
    betreff: str = ""
    #: Was der Editor erzeugt hat. Wird hier bereinigt.
    html: str = ""
    #: Reiner Text. Fehlt er, wird er aus dem HTML gewonnen.
    text: str = ""
    anlagen: list[Anlage] = field(default_factory=list)
    in_reply_to: str = ""
    references: list[str] = field(default_factory=list)
    #: ``hoch`` | ``normal`` | ``niedrig``. Bei ``normal`` entsteht **keine**
    #: Kopfzeile — so machen es alle Clients, und eine ausdrueckliche
    #: „normal"-Zeile waere nur Rauschen.
    wichtigkeit: str = "normal"
    #: ⚠️ **Kennzeichnet die Mail als Antwort eines Automaten (RFC 3834).**
    #: Ohne das antwortet der Automat auf der anderen Seite zurueck, und zwei
    #: Abwesenheitsnotizen schaukeln sich auf, bis jemand es merkt. Gesetzt
    #: wird es ausschliesslich von ``services/abwesenheit.py``.
    auto_antwort: bool = False
    #: Eine ``.ics`` als zusaetzlicher Teil — fuer Antworten auf
    #: Termin-Einladungen. Der Wert ist der fertige Kalender, die Methode
    #: steht in ``kalender_methode``.
    kalender: str = ""
    kalender_methode: str = "REPLY"


def _adressen(roh: list[str]) -> list[str]:
    return [a.strip() for a in roh if a and a.strip()]


class EmpfaengerFehler(Meldung, ValueError):
    """Ein Empfänger, der keine Adresse ist (``empfaenger_ungueltig``)."""


_EMPFAENGER = re.compile(r"^[^@\s]+@[^@\s.][^@\s]*$")


def empfaenger_pruefen(*listen: list[str]) -> None:
    """Jeder Eintrag ist eine Adresse, mit oder ohne Namen (``Kim <kim@example.com>``), auch mehrere mit Komma.

    ⚠️ **Für Wege ohne Oberfläche davor** (MCP, 20.12.2026): Dort markiert keine rote Blase den Tippfehler, und ein
    Entwurf an „kein at“ lag still in den Entwürfen. Leere Einträge zählen nicht, wie in ``_adressen``.
    """
    for liste in listen:
        for eintrag in _adressen(liste):
            gefunden = getaddresses([eintrag])
            if not gefunden or any(not _EMPFAENGER.match(adresse) for _, adresse in gefunden):
                raise EmpfaengerFehler("empfaenger_ungueltig")


class KopfzeilenFehler(Meldung, ValueError):
    """Ein Wert, der in eine Kopfzeile gehört, trägt einen Zeilenumbruch."""


_UMBRUCH = re.compile(r"[\r\n]+")


def einzeilig(text: str) -> str:
    """Betreff und Dateiname auf einer Zeile: jeder Umbruch ein Leerzeichen."""
    return _UMBRUCH.sub(" ", text or "")


def kopfzeilen_pruefen(entwurf: Entwurf) -> None:
    """Kein Zeilenumbruch in einem Wert, der in eine Kopfzeile oder auf den
    Umschlag geht.

    ⚠️ **Aus der Anfrage kam ein Betreff mit CR LF, und es gab 500**
    (20.12.2026). Eingeschleust wurde nichts, ``email`` weist jeden Umbruch in
    einer Kopfzeile ab; aber eine Absage an eine Anfrage ist ein 400 mit
    Kennung, kein Rückverfolg. Betreff und Dateiname werden einzeilig gemacht
    (``einzeilig``, wie es ein Eingabefeld der Oberfläche täte, und wie er beim
    Weiterleiten aus einer fremden Mail kommen kann); in Adressen, Kennungen
    und Typen ist ein Umbruch nie gemeint und wird abgewiesen. ``feld`` ist der
    Name des Felds in der Anfrage.
    """
    werte: list[tuple[str, str]] = [
        ("von_adresse", entwurf.von_adresse),
        ("von_name", entwurf.von_name),
        ("in_reply_to", entwurf.in_reply_to),
        *(("an", a) for a in entwurf.an),
        *(("kopie", a) for a in entwurf.kopie),
        *(("blindkopie", a) for a in entwurf.blindkopie),
        *(("references", r) for r in entwurf.references),
        *(("mime_typ", a.mime_typ) for a in entwurf.anlagen),
        *(("cid", a.cid) for a in entwurf.anlagen),
    ]
    for feld, wert in werte:
        if wert and _UMBRUCH.search(wert):
            raise KopfzeilenFehler("kopfzeile_mit_umbruch", feld=feld)


def bauen(entwurf: Entwurf) -> tuple[bytes, str]:
    """Aus einem Entwurf eine versandfertige Mail machen.

    Rückgabe: die rohen Bytes und die vergebene ``Message-ID``.
    """
    kopfzeilen_pruefen(entwurf)
    # ⚠️ **Eingebettete Bilder werden Teile der Mail** (Issue #24): Ein Logo in
    # der Signatur steht als ``data:``-Adresse im Text, das Säubern ließe es
    # fallen, und viele Empfänger zeigen ``data:`` ohnehin nicht. Daraus wird
    # ``cid:`` mit einem eingebetteten Teil, wie bei einem eingefügten Bild.
    kennungen: list[str] = []

    def neue_kennung(_n: int) -> str:
        kennungen.append(make_msgid(domain=entwurf.von_adresse.split("@")[-1] or None)[1:-1])
        return kennungen[-1]

    roh, eingebettet = bereinigen.daten_bilder(entwurf.html, neue_kennung) if entwurf.html else ("", [])
    anlagen = list(entwurf.anlagen) + [
        Anlage(dateiname=f"bild-{n + 1}.{art.partition('/')[2]}", mime_typ=art, inhalt=inhalt, cid=kennungen[n])
        for n, (art, inhalt) in enumerate(eingebettet)
    ]
    sauber = bereinigen.fuer_versand(roh) if roh else ""
    text = entwurf.text or (bereinigen.text_aus_html(sauber, laenge=100_000) if sauber else "")

    nachricht = EmailMessage()
    nachricht["From"] = formataddr((entwurf.von_name, entwurf.von_adresse))
    nachricht["To"] = ", ".join(_adressen(entwurf.an))
    if entwurf.kopie:
        nachricht["Cc"] = ", ".join(_adressen(entwurf.kopie))
    nachricht["Subject"] = einzeilig(entwurf.betreff)
    nachricht["Date"] = formatdate(localtime=True)

    kennung = make_msgid(domain=entwurf.von_adresse.split("@")[-1] or None)
    nachricht["Message-ID"] = kennung

    # ⚠️ **Immer beide Kopfzeilen, nicht eine.** Outlook liest ``Importance``,
    # Thunderbird ``X-Priority`` — wer nur eine schreibt, ist fuer die Haelfte
    # der Empfaenger eine gewoehnliche Mail.
    if entwurf.wichtigkeit == "hoch":
        nachricht["Importance"] = "high"
        nachricht["X-Priority"] = "1"
    elif entwurf.wichtigkeit == "niedrig":
        nachricht["Importance"] = "low"
        nachricht["X-Priority"] = "5"

    if entwurf.auto_antwort:
        # RFC 3834 fuer alle, die sich daran halten ...
        nachricht["Auto-Submitted"] = "auto-replied"
        # ... und die Outlook-Welt, die es nicht tut.
        nachricht["X-Auto-Response-Suppress"] = "All"
        nachricht["Precedence"] = "auto_reply"

    if entwurf.in_reply_to:
        nachricht["In-Reply-To"] = entwurf.in_reply_to
    if entwurf.references:
        # ⚠️ Die Kette wächst, sie wird nicht ersetzt. Wer nur die letzte
        # Kennung einträgt, reißt den Strang beim dritten Hin und Her ab.
        nachricht["References"] = " ".join(entwurf.references)

    # ⚠️ **Blindkopie steht in keiner Kopfzeile.** Sie wird beim Versand als
    # Empfänger mitgegeben und sonst nirgends - sonst steht sie bei jedem
    # Empfänger in der Mail, und „blind" war sie nie.

    nachricht.set_content(text or " ")

    # ⚠️ **Der Kalenderteil steht NEBEN dem Text, nicht statt seiner.** Ein
    # Empfaenger ohne Kalenderunterstuetzung soll trotzdem lesen koennen, was
    # geantwortet wurde. Und die ``method`` gehoert an den Medientyp: Ohne sie
    # halten Outlook und Google die Antwort fuer eine neue Einladung.
    if entwurf.kalender:
        nachricht.add_alternative(
            entwurf.kalender,
            subtype="calendar",
            params={"method": entwurf.kalender_methode, "charset": "utf-8"},
        )

    if sauber:
        inline = [a for a in anlagen if a.cid]
        nachricht.add_alternative(_html_seite(sauber), subtype="html")
        for anlage in inline:
            teil = nachricht.get_payload()[-1]
            haupt, _, unter = anlage.mime_typ.partition("/")
            teil.add_related(
                anlage.inhalt,
                maintype=haupt or "image",
                subtype=unter or "png",
                cid=f"<{anlage.cid}>",
                filename=einzeilig(anlage.dateiname),
            )

    for anlage in anlagen:
        if anlage.cid:
            continue
        haupt, _, unter = anlage.mime_typ.partition("/")
        if haupt == "message" and unter.lower() == "rfc822":
            # ⚠️ **Als Nachricht anhängen, nicht als Bytes.** Rohe Bytes würde
            # der Inhaltsverwalter mit Base64 kodieren — und einen Base64-
            # kodierten ``message/rfc822``-Teil kann kaum ein Empfänger
            # öffnen, Pythons eigener Parser eingeschlossen (RFC 2046 erlaubt
            # dort nur 7bit/8bit/binary). Das Zerlegen mit ``compat32`` lässt
            # Kopfzeilen und Körper, wie sie sind; nur die Zeilenenden werden
            # auf die der umgebenden Mail vereinheitlicht.
            nachricht.add_attachment(
                _achtbit_koepfe_lesbar(message_from_bytes(anlage.inhalt)), filename=einzeilig(anlage.dateiname)
            )
            continue
        nachricht.add_attachment(
            anlage.inhalt,
            maintype=haupt or "application",
            subtype=unter or "octet-stream",
            filename=einzeilig(anlage.dateiname),
        )

    return nachricht.as_bytes(), kennung


def _achtbit_koepfe_lesbar(nachricht: Message) -> Message:
    """Kopfzeilen mit rohen 8-Bit-Bytes als Text, damit sie beim Schreiben als UTF-8 kodiert werden.

    ⚠️ **Sonst ``=?unknown-8bit?…?=``** (20.12.2026): ``compat32`` hebt jedes Byte außerhalb von ASCII als
    Ersatzzeichen auf, und die Regel der umgebenden Mail kodiert so etwas als „unbekannter Zeichensatz“: Wer die
    weitergeleitete Mail öffnete, sah Betreff und Absender als Zeichensalat. ``mime.achtbit_lesen`` liest sie wie
    beim Öffnen (UTF-8, sonst windows-1252). Nur solche Zeilen werden angefasst, in ihrer Reihenfolge; alles
    andere bleibt, wie es kam.
    """
    from .mime import achtbit_lesen

    for teil in nachricht.walk():
        zeilen = list(teil.raw_items())
        if not any(_ROHE_BYTES.search(wert) for _, wert in zeilen if isinstance(wert, str)):
            continue
        for name in {n for n, _ in zeilen}:
            del teil[name]
        for name, wert in zeilen:
            teil[name] = achtbit_lesen(wert) if isinstance(wert, str) and _ROHE_BYTES.search(wert) else wert
    return nachricht


#: Ein von ``surrogateescape`` aufgehobenes Byte außerhalb von ASCII.
_ROHE_BYTES = re.compile("[\udc80-\udcff]")


def _html_seite(rumpf: str) -> str:
    """Ein vollständiges Dokument, damit alte Clients nicht raten müssen."""
    return (
        '<!doctype html><html><head><meta charset="utf-8"></head>'
        f"<body>{rumpf}</body></html>"
    )


# --- Antworten und Weiterleiten ------------------------------------------ #

#: Wer eine eigene Adresse als Empfänger einer Antwort einträgt, schreibt sich
#: selbst. Die Liste kommt von außen — nexmail kennt die eigenen Postfächer.
def antwort_empfaenger(
    zerlegt: mime.Zerlegt, eigene: set[str], allen: bool
) -> tuple[list[str], list[str]]:
    """Wer bekommt die Antwort?

    ⚠️ **Die eigene Adresse fliegt heraus.** Sonst schickt man sich bei jedem
    „Allen antworten" eine Kopie an sich selbst - und in einem Verteiler
    verdoppelt sich das mit jeder Runde.
    """
    an = [zerlegt.von.adresse] if zerlegt.von.adresse else []
    if not allen:
        return an, []

    for person in zerlegt.an:
        if person.adresse and person.adresse.lower() not in eigene and person.adresse not in an:
            an.append(person.adresse)

    kopie = [
        p.adresse
        for p in zerlegt.kopie
        if p.adresse and p.adresse.lower() not in eigene and p.adresse not in an
    ]
    return an, kopie


#: Was nexmail beim Antworten und Weiterleiten selbst schreibt, je Sprache.
#:
#: ⚠️ **Das geht an Fremde hinaus** und folgt der Sprache der Oberfläche
#: (``anfragesprache``, Issue #27): Bis 0.37.2 stand hier immer Deutsch, auch
#: wer nexmail auf Englisch benutzte. Eine dritte Sprache braucht hier einen
#: Eintrag, sonst schreibt sie Englisch; die Trennzeile zusätzlich in
#: ``frontend/src/lib/eigenerteil.ts`` (``ZITAT_MARKEN``).
_KOEPFE: dict[str, dict[str, str]] = {
    "de": {
        "antwort": "AW:",
        "weiter": "WG:",
        "schrieb": "Am {datum:%d.%m.%Y um %H:%M} schrieb {wer}:",
        "trennzeile": "---------- Weitergeleitete Nachricht ----------",
        "datum": "%d.%m.%Y %H:%M",
        "von": "Von",
        "am": "Datum",
        "betreff": "Betreff",
        "an": "An",
    },
    "en": {
        "antwort": "Re:",
        "weiter": "Fwd:",
        "schrieb": "On {datum:%Y-%m-%d %H:%M}, {wer} wrote:",
        "trennzeile": "---------- Forwarded message ----------",
        "datum": "%Y-%m-%d %H:%M",
        "von": "From",
        "am": "Date",
        "betreff": "Subject",
        "an": "To",
    },
}

#: Jede Trennzeile über einer Weiterleitung, in allen Sprachen. Die Oberfläche
#: schneidet den eigenen Text daran ab (``test_verfassen`` hält beide Seiten
#: wörtlich aneinander).
TRENNZEILEN = tuple(k["trennzeile"] for k in _KOEPFE.values())


def _koepfe(sprache: str | None) -> dict[str, str]:
    return _KOEPFE.get(sprache or anfragesprache.aktuell()) or _KOEPFE[anfragesprache.STANDARD]


def antwort_betreff(betreff: str, sprache: str | None = None) -> str:
    kern = mime.betreff_kern(betreff)
    vorsatz = _koepfe(sprache)["antwort"]
    return f"{vorsatz} {kern}" if kern else vorsatz


def weiterleitung_betreff(betreff: str, sprache: str | None = None) -> str:
    kern = mime.betreff_kern(betreff)
    vorsatz = _koepfe(sprache)["weiter"]
    return f"{vorsatz} {kern}" if kern else vorsatz


def weiterleitung_anhang_betreff(betreff: str) -> str:
    """Der Betreff beim Weiterleiten **als Anhang**: ``Fwd:`` vor dem Original.

    ⚠️ Bewusst der ganze Originalbetreff, nicht der Kern: Im Anhang steckt die
    Mail mit genau diesem Betreff — wer „AW: …" weiterreicht, will, dass der
    Empfänger dieselbe Zeile liest, die er selbst vor sich hat.
    """
    kern = (betreff or "").strip()
    return f"Fwd: {kern}" if kern else "Fwd:"


def _ortszeit(datum: datetime, zone: tzinfo | None) -> datetime:
    """Die Zeit einer Mail in der Zone des Benutzers (``zeit.anzeigezone``).

    ⚠️ **``zerlegt.datum`` ist UTC** (``mime._datum``). Bis 20.12.2026 stand
    sie so im Zitat- und Weiterleitungskopf: „Am 20.12.2026 um 12:54 schrieb"
    über einer Mail, die um 13:54 kam. ``None`` heißt: die Zone des Rechners.
    """
    return datum.astimezone(zone) if zone is not None else datum.astimezone()


def _zitatkopf(zerlegt: mime.Zerlegt, sprache: str | None, zone: tzinfo | None) -> str:
    return _koepfe(sprache)["schrieb"].format(
        datum=_ortszeit(zerlegt.datum, zone), wer=zerlegt.von.name or zerlegt.von.adresse
    )


def zitat_text(zerlegt: mime.Zerlegt, sprache: str | None = None, zone: tzinfo | None = None) -> str:
    """Das eingerückte Zitat für die Textfassung.

    ⚠️ **Zweite Pflegestelle neben ``frontend/src/i18n/``** — wie
    ``_DRUCK_TEXTE`` in ``routers/nachrichten.py``: Eine dritte Sprache
    braucht in ``_KOEPFE`` einen Eintrag, sonst bekommt sie den englischen Kopf.
    """
    kopf = _zitatkopf(zerlegt, sprache, zone)
    zeilen = (zerlegt.text or bereinigen.text_aus_html(zerlegt.html, 100_000)).splitlines()
    return kopf + "\n" + "\n".join(f"> {z}" for z in zeilen)


def zitat_html(zerlegt: mime.Zerlegt, sprache: str | None = None, zone: tzinfo | None = None) -> str:
    """Dasselbe für die HTML-Fassung.

    ⚠️ Das Zitat wird **bereinigt**, bevor es in den Entwurf wandert. Es ist
    fremdes HTML, und daran ändert sich nichts dadurch, dass man es weiterreicht.
    """
    kopf = _zitatkopf(zerlegt, sprache, zone)
    rumpf = (
        bereinigen.saeubern(zerlegt.html)
        if zerlegt.html
        else "<pre>" + _maskieren(zerlegt.text) + "</pre>"
    )
    return (
        f"<p>{_maskieren(kopf)}</p>"
        '<blockquote style="margin:0 0 0 12px;padding-left:12px;'
        'border-left:2px solid #ccc">' + rumpf + "</blockquote>"
    )


def weiterleitung_html(
    zerlegt: mime.Zerlegt, sprache: str | None = None, zone: tzinfo | None = None
) -> str:
    """Der Kopfblock, den weitergeleitete Mails tragen.

    ⚠️ **Die Trennzeile unten ist ein Vertrag mit der Oberfläche.**
    ``frontend/src/lib/anhang.ts`` (``ZITAT_MARKEN``) schneidet den eigenen
    Text genau an dieser Zeichenkette ab, bevor die Anhang-Erinnerung prüft.
    Wer sie umformuliert oder in eine neue Sprache übersetzt, ohne sie dort
    nachzutragen, macht die Erinnerung bei jeder Weiterleitung zur
    Falschnachfrage — ``test_verfassen`` hält die beiden Seiten deshalb
    wörtlich aneinander.
    """
    k = _koepfe(sprache)
    zeilen = [
        (k["von"], zerlegt.von.name and f"{zerlegt.von.name} <{zerlegt.von.adresse}>" or zerlegt.von.adresse),
        (k["am"], _ortszeit(zerlegt.datum, zone).strftime(k["datum"])),
        (k["betreff"], zerlegt.betreff),
        (k["an"], ", ".join(p.adresse for p in zerlegt.an)),
    ]
    kopf = "".join(f"<div><b>{n}:</b> {_maskieren(w)}</div>" for n, w in zeilen if w)
    rumpf = (
        bereinigen.saeubern(zerlegt.html)
        if zerlegt.html
        else "<pre>" + _maskieren(zerlegt.text) + "</pre>"
    )
    return (
        f"<p>{k['trennzeile']}</p>"
        + kopf
        + "<br>"
        + rumpf
    )


def _maskieren(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def references_fuer_antwort(zerlegt: mime.Zerlegt) -> list[str]:
    """Die Kette für die Antwort — vorhandene plus die beantwortete Kennung."""
    kette = list(zerlegt.references)
    if zerlegt.message_id and zerlegt.message_id not in kette:
        kette.append(zerlegt.message_id)
    # Lange Ketten kürzen, aber die Wurzel behalten: Sie hält den Strang
    # zusammen, die Mitte tut es nicht.
    if len(kette) > 20:
        kette = kette[:1] + kette[-19:]
    return kette
