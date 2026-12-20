"""Eine Mail auseinandernehmen.

Was hier hereinkommt, ist dreißig Jahre gewachsener Wildwuchs: Kopfzeilen in
sechs Kodierungen, Zeichensätze, die gelogen sind, verschachtelte Teile,
Anhänge ohne Namen. Die Regel für alles hier lautet deshalb: **niemals
abstürzen, immer etwas zurückgeben.** Eine Mail, die nexmail nicht anzeigen
kann, ist schlimmer als eine, die schief aussieht.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import logging
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from datetime import datetime, timezone

from charset_normalizer import from_bytes

logger = logging.getLogger("nexmail.mime")

#: Kodierungen, die jede Bytefolge annehmen und deshalb nie einen Fehler
#: werfen - siehe die Begruendung in ``text_entziffern``.
NIE_FEHLSCHLAGEND = {
    "iso-8859-1", "iso8859-1", "latin-1", "latin1", "latin_1", "l1",
    "windows-1252", "cp1252", "iso-8859-15", "iso8859-15",
    "ascii", "us-ascii",
}

#: Wie viel Text je Nachricht für die Suche aufgehoben wird. Eine einzelne
#: Mail mit einem angehängten Roman soll den Index nicht sprengen.
TEXT_GRENZE = 64 * 1024


def achtbit_lesen(wert: str) -> str:
    """Rohe 8-Bit-Bytes in einer Kopfzeile zu Text machen.

    ``email`` liest Kopfzeilen als ASCII und hebt jedes andere Byte als
    Ersatzzeichen (``surrogateescape``) auf. Rohes UTF-8 im Kopf ist seit
    RFC 6532 erlaubt und in der Wildnis häufig (Dateinamen, Absendernamen);
    deshalb zuerst UTF-8, sonst windows-1252, das jedes Byte annimmt.
    """
    try:
        roh = wert.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return wert
    try:
        return roh.decode("utf-8")
    except UnicodeDecodeError:
        return roh.decode("windows-1252", "replace")


class _Leseregel(email.policy.Compat32):
    """compat32, aber jede Kopfzeile kommt als ``str`` heraus.

    ⚠️ **compat32 gibt bei 8-Bit-Bytes ein ``email.header.Header`` zurück,
    keine Zeichenkette** (``Compat32._sanitize_header``). Jedes ``.strip()``,
    ``.lower()`` oder ``parsedate_to_datetime`` darauf warf bis zum
    20.12.2026 einen ``AttributeError``: Eine Mail mit einem Umlaut in der
    ``Date:``-Zeile oder einem rohen UTF-8-Dateinamen im
    ``Content-Disposition`` ließ sich nicht öffnen (500), im Lesebereich wie
    in der iPhone-App. Hier wird der Wert stattdessen entziffert, und zwar
    an der einen Stelle, durch die jedes ``get``, ``get_all``,
    ``get_filename`` und ``get_param`` geht.
    """

    def header_fetch_parse(self, name, value):
        if isinstance(value, str):
            return achtbit_lesen(value)
        return value


#: Die Regel für jedes Lesen einer fremden Mail (auch nur ihres Kopfes).
LESEREGEL = _Leseregel()


@dataclass
class Person:
    name: str
    adresse: str


@dataclass
class Anhangteil:
    teil_id: str
    dateiname: str
    mime: str
    groesse: int
    #: Der Wert aus ``Content-ID``, ohne spitze Klammern. ⚠️ Er heißt nicht,
    #: dass der Teil im Text steht: siehe ``ist_eingebettet``.
    cid: str = ""
    inhalt: bytes = b""

    def eingebettet(self, html: str) -> bool:
        return ist_eingebettet(self.cid, self.mime, html)

    def hash(self) -> str:
        return hashlib.sha256(self.inhalt).hexdigest()


def ist_eingebettet(cid: str, mime: str, html: str) -> bool:
    """Steht dieser Teil im Text, statt in der Anhangsleiste?

    ⚠️ **Eine ``Content-ID`` allein heißt gar nichts.** Bis 0.24.3 galt jeder
    Teil mit Content-ID als eingebettet und verschwand aus der Leiste. Outlook
    und Exchange geben aber auch gewöhnlichen Anhängen eine; ein PDF mit
    ``Content-Disposition: attachment`` war dann nirgends zu sehen (Issue #14).
    Eingebettet ist deshalb nur ein **Bild**, auf das der Text per ``cid:``
    auch wirklich zeigt; denn nur das zeigt der Lesebereich an seiner Stelle.

    Rechnet nur mit dem, was gespeichert ist (Content-ID, Typ, HTML), damit
    es auch für Mails gilt, die vor dieser Regel geholt wurden.
    """
    if not cid or not (mime or "").lower().startswith("image/"):
        return False
    return f"cid:{cid}".lower() in (html or "").lower()


@dataclass
class Zerlegt:
    betreff: str
    von: Person
    an: list[Person]
    kopie: list[Person]
    datum: datetime
    message_id: str
    in_reply_to: str
    references: list[str]
    text: str
    html: str
    anhaenge: list[Anhangteil] = field(default_factory=list)
    #: ⚠️ In gewoehnlicher Post ist das immer leer — eine versandte Mail traegt
    #: absichtlich keine ``Bcc``-Kopfzeile. Sie steht nur in Entwuerfen, die
    #: ``senden._mit_blindkopie`` beim Abbruch eigens hineinschreibt. Ohne
    #: dieses Feld verlor ein wieder geoeffneter Entwurf seine Blindkopie.
    blindkopie: list[Person] = field(default_factory=list)


def kopf_lesen(wert: str | None) -> str:
    """Eine Kopfzeile lesbar machen — egal in welcher Kodierung sie steckt.

    ⚠️ Fällt das hier um, ist die ganze Mail nicht anzeigbar. Deshalb wird
    jeder Fehler geschluckt und der Rohwert genommen: Ein schief aussehender
    Betreff ist besser als eine Nachricht, die es nicht in die Liste schafft.
    """
    if not wert:
        return ""
    wert = str(wert)
    try:
        return str(make_header(decode_header(wert))).strip()
    except Exception:  # noqa: BLE001
        return wert.strip()


def _personen(nachricht: Message, feld: str) -> list[Person]:
    roh = nachricht.get_all(feld, [])
    ergebnis = []
    for name, adresse in getaddresses([str(w) for w in roh]):
        if not adresse:
            continue
        ergebnis.append(Person(name=kopf_lesen(name), adresse=adresse.strip().lower()))
    return ergebnis


def text_entziffern(roh: bytes, angegeben: str | None) -> str:
    """Bytes zu Text — und dem angegebenen Zeichensatz nicht blind glauben.

    ⚠️ **Der angegebene Zeichensatz ist oft falsch.** „iso-8859-1" steht in
    unzähligen Mails, die in Wahrheit UTF-8 sind; das Ergebnis sind dann
    Buchstaben wie „Ã¼". Deshalb: erst der angegebene Wert, und wenn er nicht
    aufgeht, raten lassen - und ganz zum Schluss stur mit Ersatzzeichen.
    """
    if not roh:
        return ""

    if angegeben:
        name = angegeben.strip().lower()

        # ⚠️ **Diese Kodierungen lehnen nichts ab.** latin-1 und Verwandte
        # bilden jedes Byte auf irgendein Zeichen ab - ein Versuch mit
        # ``strict`` gelingt deshalb *immer* und liefert bei einer in
        # Wahrheit UTF-8 kodierten Mail „GrÃ¼ÃŸe" statt „Grüße". Der
        # Fehlerfall, den man abfangen wollte, tritt nie ein.
        #
        # Deshalb bei genau diesen Angaben zuerst UTF-8 versuchen: Geht das
        # auf, war die Angabe gelogen - und das ist sie in unzähligen Mails.
        if name in NIE_FEHLSCHLAGEND:
            try:
                return roh.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                pass

        try:
            return roh.decode(name, errors="strict")
        except (LookupError, UnicodeDecodeError):
            pass

    try:
        geraten = from_bytes(roh).best()
        if geraten is not None:
            return str(geraten)
    except Exception:  # noqa: BLE001
        pass

    return roh.decode("utf-8", errors="replace")


def _datum(nachricht: Message) -> datetime:
    roh = nachricht.get("Date")
    if roh:
        try:
            wert = parsedate_to_datetime(roh)
            if wert.tzinfo is None:
                wert = wert.replace(tzinfo=timezone.utc)
            return wert.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass
    # Kein oder kaputtes Datum. Nicht abstürzen - die Mail bekommt „jetzt"
    # und rutscht damit an den Anfang der Liste, wo sie auffällt.
    return datetime.now(timezone.utc)


def _dateiname(teil: Message, nummer: str) -> str:
    name = teil.get_filename()
    if name:
        return kopf_lesen(name)
    # ⚠️ **Der Kalenderteil einer Einladung hat meist keinen Namen**, auch
    # nexmails eigener nicht (``text/calendar`` neben dem Text). Bis zum
    # 20.12.2026 hiess er „Anhang-2.calendar", eine Endung, die kein
    # Programm oeffnet. Outlook und Google nennen ihn ``invite.ics``.
    if teil.get_content_type() == "text/calendar":
        return "invite.ics"
    endung = {"text/plain": ".txt", "text/html": ".html"}.get(teil.get_content_type(), "")
    unterart = teil.get_content_subtype() or "dat"
    return f"Anhang-{nummer}{endung or '.' + unterart}"


def zerlegen(roh: bytes) -> Zerlegt:
    """Eine ganze Mail zerlegen.

    ⚠️ **Fällt das Zerlegen trotzdem um, zeigt die Mail ihren rohen Text**
    statt eines Serverfehlers: Eine kaputte Mail zeigt, was lesbar ist. Der
    Fehler steht mit Rückverfolgung im Protokoll, damit er behoben wird.
    """
    try:
        return _zerlegen(roh)
    except Exception:  # noqa: BLE001
        logger.exception("A message could not be parsed; it is shown as raw text.")
        kopf, _, rumpf = roh.replace(b"\r\n", b"\n").partition(b"\n\n")
        return Zerlegt(
            betreff="",
            von=Person("", ""),
            an=[],
            kopie=[],
            datum=datetime.now(timezone.utc),
            message_id="",
            in_reply_to="",
            references=[],
            text=text_entziffern(rumpf or kopf, None)[:TEXT_GRENZE],
            html="",
            anhaenge=[],
        )


#: Eine Zeile, die wie eine MIME-Grenze aussieht (RFC 2046: bis 70 Zeichen).
_GRENZE_GERATEN = re.compile(rb"--([0-9A-Za-z'()+_,\-./:=?]{1,70})[ \t]*")


def _grenze_raten(rumpf: bytes) -> bytes | None:
    """Die Grenze eines multipart ohne (brauchbare) ``boundary`` raten.

    Steht in der ersten nicht leeren Zeile ``--x`` und weiter unten
    ``--x--``, ist ``x`` die Grenze, die der Kopf verschwiegen hat.
    """
    for zeile in rumpf.lstrip(b"\r\n").splitlines()[:1]:
        treffer = _GRENZE_GERATEN.fullmatch(zeile.rstrip(b"\r"))
        if treffer and b"--" + treffer.group(1) + b"--" in rumpf:
            return treffer.group(1)
    return None


def _zerlegen(roh: bytes) -> Zerlegt:
    nachricht = email.message_from_bytes(roh, policy=LESEREGEL)

    text_teile: list[str] = []
    html_teile: list[str] = []
    anhaenge: list[Anhangteil] = []

    def durchgehen(teil: Message, nummer: str) -> None:
        # ⚠️ **message/rfc822 VOR der multipart-Weiche.** Eine angehaengte Mail
        # meldet is_multipart() == True, und die Schleife stieg bis zum
        # 02.09.2026 in sie HINEIN: Ihr Text wurde Teil des eigenen Textes,
        # und in der Anhangsleiste erschien - nichts. Die Liste zeigte das
        # Bueroklammer-Symbol (das kommt vom Server aus BODYSTRUCTURE), die
        # geoeffnete Mail widersprach ihr. Aufgefallen beim ersten
        # "Als Anhang weiterleiten" an ein eigenes Postfach.
        if nummer and (teil.get_content_type() or "").lower() == "message/rfc822":
            innen = teil.get_payload(0) if teil.is_multipart() else None
            try:
                rohbytes = innen.as_bytes() if innen is not None else (teil.get_payload(decode=True) or b"")
            except Exception:  # noqa: BLE001 - eine kaputte Anlage ist kein Absturzgrund
                rohbytes = b""
            name = teil.get_filename()
            if not name:
                innen_betreff = kopf_lesen(innen.get("Subject")) if innen is not None else ""
                name = eml_dateiname(innen_betreff or "Nachricht")
            anhaenge.append(
                Anhangteil(
                    teil_id=nummer,
                    dateiname=kopf_lesen(name),
                    mime="message/rfc822",
                    groesse=len(rohbytes),
                    cid="",
                    inhalt=rohbytes,
                )
            )
            return

        if teil.is_multipart():
            for i, unter in enumerate(teil.get_payload(), start=1):
                durchgehen(unter, f"{nummer}.{i}" if nummer else str(i))
            return

        typ = (teil.get_content_type() or "").lower()

        # ⚠️ **Ein multipart, das sich nicht zerlegen ließ, ist Text, kein
        # Anhang.** Ohne ``boundary``, mit einer Grenze, die nie kommt, oder
        # mit Klartext unter ``multipart/alternative`` liefert ``email`` den
        # Rumpf als einen Teil. Bis zum 20.12.2026 stand er dann als
        # „Anhang-1.mixed" in der Leiste und der Lesebereich blieb leer.
        if typ.startswith("multipart/"):
            try:
                rumpf = teil.get_payload(decode=True) or b""
            except Exception:  # noqa: BLE001
                rumpf = b""
            grenze = _grenze_raten(rumpf)
            if grenze is not None:
                neu = email.message_from_bytes(
                    b"Content-Type: " + typ.encode() + b'; boundary="' + grenze + b'"\r\n\r\n' + rumpf,
                    policy=LESEREGEL,
                )
                if neu.is_multipart() and neu.get_payload():
                    for i, unter in enumerate(neu.get_payload(), start=1):
                        durchgehen(unter, f"{nummer}.{i}" if nummer else str(i))
                    return
            text_teile.append(text_entziffern(rumpf, teil.get_content_charset()))
            return

        verfuegung = (teil.get("Content-Disposition") or "").lower()
        cid = (teil.get("Content-ID") or "").strip().strip("<>")

        try:
            inhalt = teil.get_payload(decode=True) or b""
        except Exception:  # noqa: BLE001 - kaputte Kodierung ist kein Absturzgrund
            inhalt = b""

        # ⚠️ **Eine Content-ID macht einen Text- oder HTML-Teil nicht zum
        # Anhang.** LinkedIn gibt beiden Fassungen seines ``multipart/
        # alternative`` eine; bis 0.38.0 war der Lesebereich dann leer und die
        # Leiste zeigte „Anhang-1.txt" und „Anhang-2.html" (Issue #28). Bei
        # Bildern bleibt die Content-ID ein Grund: Sie stehen im Text.
        ist_textteil = typ in ("text/plain", "text/html")
        ist_anhang = (
            "attachment" in verfuegung
            or bool(teil.get_filename())
            or (bool(cid) and not ist_textteil)
        )

        if not ist_anhang and typ == "text/plain":
            text_teile.append(text_entziffern(inhalt, teil.get_content_charset()))
            return
        if not ist_anhang and typ == "text/html":
            html_teile.append(text_entziffern(inhalt, teil.get_content_charset()))
            return

        anhaenge.append(
            Anhangteil(
                teil_id=nummer or "1",
                dateiname=_dateiname(teil, nummer or "1"),
                mime=typ or "application/octet-stream",
                groesse=len(inhalt),
                cid=cid,
                inhalt=inhalt,
            )
        )

    durchgehen(nachricht, "")

    referenzen = re.findall(r"<[^>]+>", nachricht.get("References", "") or "")

    return Zerlegt(
        betreff=kopf_lesen(nachricht.get("Subject")),
        von=(_personen(nachricht, "From") or [Person("", "")])[0],
        an=_personen(nachricht, "To"),
        kopie=_personen(nachricht, "Cc"),
        blindkopie=_personen(nachricht, "Bcc"),
        datum=_datum(nachricht),
        message_id=(nachricht.get("Message-ID") or "").strip(),
        in_reply_to=(nachricht.get("In-Reply-To") or "").strip(),
        references=[r.strip() for r in referenzen],
        text="\n".join(text_teile)[:TEXT_GRENZE],
        html="\n".join(html_teile),
        anhaenge=anhaenge,
    )


#: Was in einem Dateinamen nichts verloren hat — die Zeichen, die Windows
#: verbietet, plus das Anführungszeichen, das im ``content-disposition``-Kopf
#: die Klammer wäre. Ein Betreff kommt von außen; er darf den Namen füllen,
#: aber nicht formen.
#:
#: ⚠️ **Steuerzeichen gehören dazu.** Ein kodierter Betreff
#: (``=?utf-8?B?…?=``) kann nach dem Entziffern ``\r\n`` enthalten — und der
#: Name landet wörtlich im ``content-disposition``-Kopf der Antwort. Ein
#: Zeilenumbruch dort ist eine eingeschleuste Kopfzeile, kein Dateiname.
_DATEINAME_TABU = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


def eml_dateiname(betreff: str) -> str:
    """Ein Dateiname für die Roh-``.eml``, den jedes Betriebssystem annimmt.

    Gemeinsam für den ``.eml``-Download und das Weiterleiten als Anhang —
    der Empfänger soll dieselbe Datei sehen, die man selbst herunterlädt.
    """
    name = _DATEINAME_TABU.sub("_", (betreff or "nachricht").strip())[:80]
    return f"{name or 'nachricht'}.eml"


def anhang_disposition(name: str) -> str:
    """Einen ``content-disposition``-Kopf bauen, den jeder Name übersteht.

    ⚠️ **Der Name kommt aus der Mail, der Kopf verträgt nur Latin-1.** Ein
    Betreff oder Dateiname mit Emoji oder CJK-Zeichen ließ den Download vorher
    mit einem 500 umfallen — ``UnicodeEncodeError`` beim Serialisieren des
    Kopfes. Deshalb RFC 6266/5987: ein ASCII-Rückfall in ``filename`` und der
    echte Name prozentkodiert in ``filename*`` — den lesen alle Browser.

    ⚠️ **Jeder Name außerhalb von ASCII, nicht erst außerhalb von Latin-1**
    (20.12.2026). „Übersicht März.pdf“ ging vorher roh als Latin-1 im
    ``filename`` hinaus; Chromium liest das nicht und speicherte „_ ….pdf“.
    Gilt für alles, was nexmail herunterlädt: Anhang, ``.eml``, Ordner,
    Kalender.

    Steuerzeichen fallen hier heraus — ein ``\\r\\n`` im Kopf wäre eine
    eingeschleuste Kopfzeile, kein Dateiname.
    """
    import unicodedata
    from urllib.parse import quote

    sauber = "".join(z for z in name if z >= " " and z != "\x7f").replace('"', "").replace("\\", "")
    if sauber.isascii():
        return f'attachment; filename="{sauber}"'
    # Ohne Akzente statt ohne Buchstaben: „Ubersicht“ statt „bersicht“.
    flach = unicodedata.normalize("NFKD", sauber).encode("ascii", "ignore").decode("ascii").strip()
    return f"attachment; filename=\"{flach or 'anhang'}\"; filename*=UTF-8''{quote(sauber)}"


# --- Stränge ------------------------------------------------------------- #

#: Was am Anfang eines Betreffs weggeschnitten wird, um zwei Nachrichten
#: demselben Strang zuzuordnen.
#:
#: ⚠️ **Deutsch gehört dazu.** „AW:" und „WG:" sind hierzulande der Normalfall,
#: und wer nur „Re:" und „Fwd:" abschneidet, macht aus einem Hin und Her drei
#: verschiedene Stränge.
_PRAEFIX = re.compile(
    r"^\s*(?:(?:re|aw|antw|fw|fwd|wg|sv|vs|rif|odp|res|enc)\s*(?:\[\d+\])?\s*:\s*)+",
    re.IGNORECASE,
)


def betreff_kern(betreff: str) -> str:
    return _PRAEFIX.sub("", betreff or "").strip()
