"""Ein ZIP mit mbox-Dateien in Ordnern als Baum einspielen.

Erkannt werden die Formen, in denen Thunderbird und Apple Mail ihre Ordner ablegen:

* Thunderbird und ImportExportTools: ``Inbox`` (mbox ohne Endung), daneben ``Inbox.msf`` (Index, übergangen) und die
  Unterordner in ``Inbox.sbd/``.
* ``Name.mbox`` als Datei.
* Apple Mail: ``Name.mbox/mbox`` (daneben ``Info.plist`` und ``table_of_contents``, übergangen).

Jede gewöhnliche Verzeichnisebene ist ebenfalls eine Ordnerebene. Alles landet **unter dem gewählten Ordner**; ein
fehlender Ordner wird angelegt, ein vorhandener gleichen Namens weiterbenutzt.

⚠️ **Nie auf die Platte entpacken.** Jede mbox wird mit ``ZipFile.open`` gelesen und strömt durch ``mbox_lesen``. Ein
Pfad aus dem ZIP ist ein Name für einen IMAP-Ordner, nie ein Dateipfad: ``..``, absolute Pfade und Laufwerke werden
übergangen, bevor überhaupt ein Name daraus wird.

⚠️ **Gezählt wird beim Lesen, nicht dem Verzeichnis geglaubt.** Das Verzeichnis eines ZIP sagt, wie groß ein Eintrag
entpackt ist; ein gebasteltes ZIP sagt dort, was es will. Die Grenzen prüfen deshalb zweimal: vorher am Verzeichnis (dann
kommt die Absage sofort, beim Hochladen) und während des Lesens an den Bytes, die wirklich herauskommen.

⚠️ **``ordner.anlegen`` nimmt das Schloss des Postfachs selbst, ``importieren`` auch.** Das Schloss ist nicht
wiedereintrittsfähig; beides läuft deshalb nacheinander, Ordner für Ordner, nie ineinander.
"""

from __future__ import annotations

import logging
import re
import threading
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import Konto, Ordner
from . import abgleich, austausch, imap as imapdienst, ordner as ordnerdienst
from .austausch import AustauschFehler, Bericht, importieren

logger = logging.getLogger("nexmail.austausch")

#: Wie viele Einträge ein ZIP höchstens haben darf (Dateien und Verzeichnisse zusammen).
MAX_EINTRAEGE = 2_000
#: Wie groß das Verzeichnis am Ende des ZIP höchstens sein darf. Ein Eintrag dort hat 46 Bytes Kopf, dazu Name,
#: Zusatzfelder und Kommentar; 4 MiB lassen ``MAX_EINTRAEGE`` Einträgen je gut 2 KB, weit mehr als ein Pfad aus
#: Thunderbird oder Apple Mail braucht. ⚠️ Das ist die eigentliche Grenze: ``zipfile`` liest so viele Bytes, wie der
#: Schlussblock als Größe nennt, und baut daraus Einträge, bis sie verbraucht sind, gleich welche Zahl dort steht.
MAX_VERZEICHNIS = 4 * 1024 * 1024
#: Wie viele Ordner der Baum höchstens anlegt oder befüllt.
MAX_ORDNER = 500
#: Wie tief der Baum unter dem gewählten Ordner höchstens reicht.
MAX_TIEFE = 10
#: Wie viel ein ZIP entpackt höchstens ergibt, alle Einträge zusammen. So viel wie eine einzelne mbox haben darf
#: (``routers.austausch.MAX_BYTES``).
MAX_ENTPACKT = 4 * 1024 * 1024 * 1024
#: Um wie viel ein Eintrag beim Entpacken höchstens wachsen darf. Post wird gepackt drei- bis zehnmal kleiner; eine
#: Zip-Bombe hundert- bis tausendmal. Kleine Einträge dürfen bis ``BOMBE_SOCKEL`` wachsen, wie sie wollen.
MAX_VERHAELTNIS = 100
BOMBE_SOCKEL = 1 << 20

#: Die Verfahren, die ``zipfile`` ohne fremde Bibliothek entpackt.
_VERFAHREN = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA}

#: Dateien, die nie eine mbox sind.
_UEBERGEHEN_NAMEN = {".ds_store", "info.plist", "table_of_contents", "thumbs.db", "desktop.ini"}
_UEBERGEHEN_ENDUNGEN = (".msf", ".plist", ".sqlite", ".db")

_LAUFWERK = re.compile(r"^[A-Za-z]:")
_STEUERZEICHEN = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class Knoten:
    """Ein Ordner des Baums: sein Pfad im ZIP und die mbox-Einträge, die in ihn gehören."""

    pfad: tuple[str, ...]
    eintraege: list[zipfile.ZipInfo] = field(default_factory=list)

    @property
    def anzeige(self) -> str:
        return "/".join(self.pfad)


def ist_zip(datei: Path) -> bool:
    """Am Anfang der Datei erkannt, nicht an ihrem Namen: ``PK\\x03\\x04`` (oder ein leeres ZIP)."""
    with datei.open("rb") as strom:
        kopf = strom.read(4)
    return kopf in (b"PK\x03\x04", b"PK\x05\x06")


def _ebenen(name: str) -> list[str] | None:
    """Die Teile eines Pfads im ZIP, oder ``None``, wenn er zu übergehen ist.

    ⚠️ **Beide Schrägstriche trennen.** Unter Windows gepackte ZIPs tragen manchmal ``\\``; wer nur ``/`` trennt,
    bekommt einen Ordner, der wörtlich ``Inbox.sbd\\Kunden`` heißt.
    """
    if name.startswith(("/", "\\")) or _LAUFWERK.match(name):
        return None
    teile = [t for t in re.split(r"[/\\]", name) if t not in ("", ".")]
    if not teile or ".." in teile:
        return None
    if any(t.lower() == "__macosx" for t in teile):
        return None
    return teile


def _ordnerpfad(teile: list[str]) -> tuple[str, ...] | None:
    """Aus dem Pfad einer Datei im ZIP der Pfad ihres Ordners, oder ``None``, wenn die Datei keine mbox ist."""
    datei = teile[-1]
    klein = datei.lower()
    if klein in _UEBERGEHEN_NAMEN or klein.startswith("._") or klein.endswith(_UEBERGEHEN_ENDUNGEN):
        return None
    verzeichnisse = [_stamm(t) for t in teile[:-1]]
    # Apple Mail: ``Name.mbox/mbox`` ist der Ordner ``Name``.
    if klein == "mbox" and teile[:-1] and teile[-2].lower().endswith(".mbox"):
        return tuple(verzeichnisse)
    # ⚠️ **Eine andere Endung heißt nichts.** „Kunden.alt“ ist ein Thunderbird-Ordner mit Punkt im Namen, keine Datei
    # der Art „alt“. Ob es eine mbox ist, entscheidet der Inhalt (``_ist_mbox``), nicht der Name.
    return (*verzeichnisse, _stamm(datei))


def _stamm(teil: str) -> str:
    """``Inbox.sbd`` und ``Name.mbox`` heißen als Ordner ``Inbox`` und ``Name``."""
    for endung in (".sbd", ".mbox", ".mbx"):
        if teil.lower().endswith(endung) and len(teil) > len(endung):
            return teil[: -len(endung)]
    return teil


def planen(archiv: zipfile.ZipFile) -> list[Knoten]:
    """Den Baum aus dem Verzeichnis des ZIP lesen und die Grenzen prüfen. Eltern stehen vor ihren Kindern."""
    eintraege = archiv.infolist()
    if len(eintraege) > MAX_EINTRAEGE:
        raise AustauschFehler("zip_zu_viele_eintraege", max=MAX_EINTRAEGE)

    knoten: dict[tuple[str, ...], Knoten] = {}
    summe = 0
    for eintrag in eintraege:
        if eintrag.flag_bits & 0x1:
            raise AustauschFehler("zip_verschluesselt")
        if eintrag.is_dir():
            continue
        teile = _ebenen(eintrag.filename)
        if teile is None:
            continue
        pfad = _ordnerpfad(teile)
        if pfad is None or not all(pfad):
            continue
        if eintrag.compress_type not in _VERFAHREN:
            raise AustauschFehler("zip_unlesbar")
        if len(pfad) > MAX_TIEFE:
            raise AustauschFehler("zip_zu_tief", max=MAX_TIEFE)
        summe += eintrag.file_size
        if summe > MAX_ENTPACKT:
            raise AustauschFehler("zip_entpackt_zu_gross", max_gb=MAX_ENTPACKT // (1024**3))
        if eintrag.file_size > eintrag.compress_size * MAX_VERHAELTNIS + BOMBE_SOCKEL:
            raise AustauschFehler("zip_bombe")
        # Die Eltern gehören zum Baum, auch wenn sie selbst keine mbox haben (``Inbox.sbd/`` ohne ``Inbox``).
        for tiefe in range(1, len(pfad) + 1):
            knoten.setdefault(pfad[:tiefe], Knoten(pfad[:tiefe]))
        knoten[pfad].eintraege.append(eintrag)
        if len(knoten) > MAX_ORDNER:
            raise AustauschFehler("zip_zu_viele_ordner", max=MAX_ORDNER)

    if not any(k.eintraege for k in knoten.values()):
        raise AustauschFehler("zip_ohne_mbox")
    # Breitensuche nach Tiefe; innerhalb einer Tiefe in der Reihenfolge des ZIP.
    return sorted(knoten.values(), key=lambda k: len(k.pfad))


@contextmanager
def _oeffnen(datei: Path) -> Iterator[zipfile.ZipFile]:
    """Das hochgeladene ZIP öffnen, aber erst, wenn sein Verzeichnis in die Grenzen passt. Jedes Öffnen geht hier durch.

    ⚠️ **Erst der Schlussblock, dann ``zipfile.ZipFile``.** ``ZipFile`` liest beim Bauen das ganze Verzeichnis und
    legt je Eintrag ein Objekt an; eine Million winziger Einträge kostet so ein Gigabyte Arbeitsspeicher, bevor
    ``planen`` zählen könnte. Gelesen wird der Schlussblock mit ``zipfile._EndRecData``, derselben Funktion, die
    ``ZipFile`` selbst benutzt: So sehen beide dieselben Zahlen, auch bei ZIP64 und mit Kommentar am Ende. Sie ist
    nicht öffentlich; ``test_der_schlussblock_wird_gelesen_wie_zipfile_es_tut`` wird rot, wenn eine künftige
    Python-Fassung sie umbenennt.
    """
    with datei.open("rb") as strom:
        try:
            schluss = zipfile._EndRecData(strom)  # noqa: SLF001
        except (OSError, EOFError, zipfile.BadZipFile) as fehler:
            raise AustauschFehler("zip_unlesbar") from fehler
        if not schluss:
            raise AustauschFehler("zip_unlesbar")
        if (
            schluss[zipfile._ECD_ENTRIES_TOTAL] > MAX_EINTRAEGE  # noqa: SLF001
            or schluss[zipfile._ECD_SIZE] > MAX_VERZEICHNIS  # noqa: SLF001
        ):
            raise AustauschFehler("zip_zu_viele_eintraege", max=MAX_EINTRAEGE)
        # Derselbe offene Strom: Was geprüft wurde, ist, was geladen wird.
        try:
            archiv = zipfile.ZipFile(strom)
        except (zipfile.BadZipFile, EOFError, OSError, NotImplementedError) as fehler:
            raise AustauschFehler("zip_unlesbar") from fehler
        with archiv:
            yield archiv


def pruefen(datei: Path) -> list[Knoten]:
    """Ein hochgeladenes ZIP prüfen, bevor ein Vorgang anläuft: Form und Grenzen, aus dem Verzeichnis."""
    try:
        with _oeffnen(datei) as archiv:
            plan = planen(archiv)
            # Der Name sagt nicht, ob es eine mbox ist (``_ordnerpfad``); der Anfang jedes Eintrags sagt es.
            if not any(_ist_mbox(archiv, e) for k in plan for e in k.eintraege):
                raise AustauschFehler("zip_ohne_mbox")
            return plan
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, NotImplementedError) as fehler:
        raise AustauschFehler("zip_unlesbar") from fehler


class _Zaehler:
    """Liest einen Eintrag und zählt, was wirklich herauskommt.

    ⚠️ **Das ist die eigentliche Grenze.** ``planen`` glaubt dem Verzeichnis; hier zählen die entpackten Bytes, für den
    Eintrag und für den ganzen Vorgang.
    """

    def __init__(self, strom, eintrag: zipfile.ZipInfo, stand: dict):
        self._strom = strom
        self._grenze = eintrag.compress_size * MAX_VERHAELTNIS + BOMBE_SOCKEL
        self._gelesen = 0
        self._stand = stand

    def read(self, anzahl: int = -1) -> bytes:
        block = self._strom.read(anzahl)
        self._gelesen += len(block)
        self._stand["entpackt"] += len(block)
        if self._stand["entpackt"] > MAX_ENTPACKT:
            raise AustauschFehler("zip_entpackt_zu_gross", max_gb=MAX_ENTPACKT // (1024**3))
        if self._gelesen > self._grenze:
            raise AustauschFehler("zip_bombe")
        return block


def saeubern(name: str, trenner: str) -> str:
    """Ein Ordnername aus dem ZIP, Zeichen für Zeichen tauglich gemacht.

    ⚠️ **Ersetzen statt abbrechen.** Thunderbird legt „Rechnungen 1/2026“ als Datei mit verschlüsseltem Namen ab, andere
    Programme schreiben den Punkt hinein (``Kunden.alt``). Der Trenner des Servers (``.`` oder ``/``) machte daraus zwei
    Ebenen; er wird zu ``_``, wie ``/`` und ``\\``. ``ordner.name_pruefen`` sieht danach nichts mehr, das es ablehnen müsste.
    """
    sauber = _STEUERZEICHEN.sub("", name)
    for zeichen in {trenner, "/", "\\"}:
        if zeichen:
            sauber = sauber.replace(zeichen, "_")
    sauber = sauber.strip()[: ordnerdienst.MAX_NAME].strip()
    return sauber or "_"


def _trenner(db: Session, konto: Konto) -> str:
    """Der Trenner des Servers, einmal gefragt (kurz unter dem Schloss, vor dem ersten Ordner)."""
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            return ordnerdienst._trenner(klient)
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass


def _ist_mbox(archiv: zipfile.ZipFile, eintrag: zipfile.ZipInfo) -> bool:
    """Leer (ein Ordner ohne Post) oder mit ``From `` am Anfang. Alles andere ist keine mbox und wird übergangen."""
    if eintrag.file_size == 0:
        return True
    with archiv.open(eintrag) as strom:
        return strom.read(5) == b"From "


def _anlegen(db: Session, konto: Konto, name: str, eltern: Ordner, trenner: str) -> Ordner | None:
    """Einen Ordner des Baums anlegen, oder ``None``, wenn der Server ihn abweist.

    ⚠️ **Ein Punkt im Namen geht nicht überall** (gemessen am 20.12.2026 gegen Dovecot mit Trenner ``/``: „Kunden.alt“
    abgewiesen, mit Trenner ``.`` ist der Punkt ohnehin schon ersetzt). Weist der Server einen Namen mit Punkt ab, kommt
    ein zweiter Versuch mit ``_``; vorher wird nachgesehen, ob es den so benannten schon gibt.
    """
    try:
        return ordnerdienst.anlegen(db, konto, name, eltern)
    except ordnerdienst.OrdnerFehler as fehler:
        logger.info("A folder from the archive was not created: %s.", fehler.kennung)
        if fehler.kennung != "ordner_anlegen_abgewiesen" or "." not in name:
            return None
    ersatz = name.replace(".", "_")
    vorhanden = next((o for o in konto.ordner if o.pfad == f"{eltern.pfad}{trenner}{ersatz}"), None)
    if vorhanden is not None:
        return vorhanden
    try:
        return ordnerdienst.anlegen(db, konto, ersatz, eltern)
    except ordnerdienst.OrdnerFehler as fehler:
        logger.info("A folder from the archive was not created: %s.", fehler.kennung)
        return None


def baum_importieren(
    db: Session,
    konto: Konto,
    ziel: Ordner,
    datei: Path,
    bericht: Bericht,
    halt: threading.Event | None = None,
) -> Bericht:
    """Den Baum eines ZIP unter ``ziel`` anlegen und einspielen, Ordner für Ordner, Eltern zuerst.

    ⚠️ **Ein abgewiesener Ordner kostet nur seinen Zweig.** Seine Unterordner hätten keinen Platz; die übrigen Zweige
    laufen weiter, und der Bericht nennt ihn.

    ⚠️ **``MAX_NACHRICHTEN`` gilt für den ganzen Vorgang**, nicht je Ordner: ``importieren`` zählt im gemeinsamen
    Bericht. Ein zweiter Lauf mit derselben Datei überspringt das Eingespielte und macht weiter.
    """
    stand = {"entpackt": 0}
    with _oeffnen(datei) as archiv:
        plan = planen(archiv)
        bericht.ordner_gesamt = len(plan)
        trenner = _trenner(db, konto)
        fertig: dict[tuple[str, ...], Ordner] = {(): ziel}
        for knoten in plan:
            if halt is not None and halt.is_set():
                bericht.abgebrochen = True
                break
            if bericht.abgeschnitten or bericht.importiert >= austausch.MAX_NACHRICHTEN:
                # Die Grenze gilt für den Vorgang: Kein neuer Ordner mehr, der leer bliebe.
                bericht.abgeschnitten = True
                break
            bericht.ordner_jetzt = knoten.anzeige
            eltern = fertig.get(knoten.pfad[:-1])
            if eltern is None:
                # Der Elternordner ging nicht; er steht schon im Bericht.
                bericht.ordner_fertig += 1
                continue

            eintraege = [e for e in knoten.eintraege if _ist_mbox(archiv, e)]
            if knoten.eintraege and not eintraege and not any(
                k.pfad[: len(knoten.pfad)] == knoten.pfad and k is not knoten for k in plan
            ):
                # Nur Dateien, die keine mbox sind, und keine Unterordner: kein Ordner dafür.
                bericht.ordner_fertig += 1
                continue

            name = saeubern(knoten.pfad[-1], trenner)
            pfad = f"{eltern.pfad}{trenner}{name}"
            # Auch unter dem Ersatznamen von ``_anlegen`` (Punkt zu ``_``), sonst legt der zweite Lauf ihn neu an.
            ersatz = f"{eltern.pfad}{trenner}{name.replace('.', '_')}"
            ordner = next((o for o in konto.ordner if o.pfad == pfad), None) or next(
                (o for o in konto.ordner if o.pfad == ersatz), None
            )
            if ordner is None:
                ordner = _anlegen(db, konto, name, eltern, trenner)
                if ordner is None:
                    bericht.ordner_fehler.append(knoten.anzeige)
                    bericht.ordner_fertig += 1
                    continue
                bericht.ordner_angelegt.append(knoten.anzeige)
            fertig[knoten.pfad] = ordner

            if eintraege and not ordner.waehlbar:
                bericht.ordner_fehler.append(knoten.anzeige)
                eintraege = []
            for eintrag in eintraege:
                if halt is not None and halt.is_set():
                    bericht.abgebrochen = True
                    break
                if eintrag.file_size == 0:
                    continue
                with archiv.open(eintrag) as roh:
                    importieren(db, konto, ordner, _Zaehler(roh, eintrag, stand), bericht, halt, leer_erlaubt=True)
                if bericht.abgeschnitten or bericht.abgebrochen:
                    break
            bericht.ordner_fertig += 1
        bericht.ordner_jetzt = ""

    # Kein einziger Ordner angelegt oder benutzt: Im ZIP stand nichts, das eine mbox ist.
    if len(fertig) == 1 and not bericht.ordner_fehler and not bericht.abgebrochen:
        raise AustauschFehler("zip_ohne_mbox")
    logger.info(
        "Archive into %s: %s folder(s), %s created, %s failed.",
        ziel.pfad,
        len(plan),
        len(bericht.ordner_angelegt),
        len(bericht.ordner_fehler),
    )
    return bericht
