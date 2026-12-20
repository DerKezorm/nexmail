"""Sicherung und Wiederherstellung.

Der wichtigste Test hier ist ``test_alles_im_datenverzeichnis_ist_entschieden``.
Er prüft nicht „ist die Datenbank drin", sondern dreht es um: **Alles** im
Datenverzeichnis muss entweder ins Archiv gehen oder begründet auf der
Ausnahmeliste stehen. Genau weil in Nexview nur benannte Bestandteile geprüft
wurden, konnte dort ein ganzer Ordner unbemerkt fehlen.
"""

from __future__ import annotations

import os

import io
import json

import pyzipper
import pytest

from app.config import get_settings
from app.services import sicherung
from conftest import EINRICHTUNGSCODE, anmelden, einrichten, zweiten_benutzer_anlegen

PASSWORT = "sehr-geheim-123"
ARCHIVPASSWORT = "archiv-passwort-1"
#: Das des Betreibers aus ``conftest.einrichten``; Erstellen und Einspielen verlangen es noch einmal.
BETREIBERPASSWORT = "sehr-geheim-123"


def _inhalt(daten: bytes) -> list[str]:
    with pyzipper.AESZipFile(io.BytesIO(daten)) as z:
        z.setpassword(ARCHIVPASSWORT.encode())
        return sorted(z.namelist())


def test_archiv_traegt_datenbank_und_manifest(klient):
    einrichten(klient)
    antwort = klient.post("/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT})
    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "application/zip"
    assert "attachment" in antwort.headers["content-disposition"]

    namen = _inhalt(antwort.content)
    assert "nexmail.db" in namen
    assert "manifest.json" in namen


def test_archiv_ohne_passwort_gibt_es_nicht(klient):
    einrichten(klient)
    antwort = klient.post("/api/sicherung/erstellen", json={"passwort": ""})
    assert antwort.status_code == 422


def test_ohne_anmeldung_kein_archiv(klient):
    einrichten(klient)
    klient.cookies.clear()
    antwort = klient.post("/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT})
    assert antwort.status_code == 401


def test_rundlauf(klient, db):
    """Sichern, etwas ändern, einspielen — der Stand von vorher ist wieder da."""
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content

    klient.put("/api/einstellungen", json={"oeffentliche_adresse": "https://danach.example"})
    assert (
        klient.get("/api/einstellungen").json()["oeffentliche_adresse"]
        == "https://danach.example"
    )

    antwort = klient.post(
        "/api/sicherung/einspielen",
        files={"datei": ("sicherung.zip", archiv, "application/zip")},
        data={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT},
    )
    assert antwort.status_code == 200, antwort.text

    # Die Einstellung von *nach* der Sicherung ist weg - so soll es sein.
    from app.db import SessionLocal, einstellung_lesen

    with SessionLocal() as frisch:
        assert einstellung_lesen(frisch, "oeffentliche_adresse") == ""


def test_falsches_passwort_sagt_das_auch(klient):
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content

    antwort = klient.post(
        "/api/sicherung/einspielen",
        files={"datei": ("sicherung.zip", archiv, "application/zip")},
        data={"betreiber_passwort": BETREIBERPASSWORT, "passwort": "ganz-anderes-passwort"},
    )
    assert antwort.status_code == 400
    assert "archiv_passwort_falsch" == antwort.json()["detail"]


def test_keine_zip_datei(klient):
    einrichten(klient)
    antwort = klient.post(
        "/api/sicherung/einspielen",
        files={"datei": ("nicht.zip", b"das ist kein zip", "application/zip")},
        data={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT},
    )
    assert antwort.status_code == 400


def test_falscher_schluessel_ersetzt_nichts(klient):
    """⚠️ Der Test, der eine laufende Installation rettet.

    Wenn der Schlüssel nicht zur Datenbank im Archiv passt, wären alle
    Postfach-Passwörter danach unlesbar. Also wird **vorher** geprüft und
    nichts angefasst — und die Meldung sagt, was fehlt.
    """
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content

    # In den Tests kommt der Schlüssel aus der Umgebung, liegt also nicht im
    # Archiv. Ein anderer Schlüssel schließt den Daten-Schlüssel nicht auf.
    einstellungen = get_settings()
    vorher = einstellungen.secret_key
    einstellungen.secret_key = "ein-ganz-anderer-schluessel"
    try:
        antwort = klient.post(
            "/api/sicherung/einspielen",
            files={"datei": ("sicherung.zip", archiv, "application/zip")},
            data={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT},
        )
    finally:
        einstellungen.secret_key = vorher

    assert antwort.status_code == 400
    assert "schluessel_passt_nicht" == antwort.json()["detail"]

    # Und die laufende Installation steht noch.
    assert klient.get("/api/auth/ich").status_code == 200


def test_einspielen_vor_einrichtung_schliesst_sich(klient):
    """Wie beim ersten Konto: offen, bis es einen Benutzer gibt."""
    ohne_code = klient.post(
        "/api/sicherung/einspielen-vor-einrichtung",
        files={"datei": ("x.zip", b"kaputt", "application/zip")},
        data={"passwort": ARCHIVPASSWORT},
    )
    # Seit dem Kontenmodul schuetzt der Einrichtungscode auch diesen Weg.
    assert ohne_code.status_code == 403 and ohne_code.json()["detail"] == "setup_code_wrong"
    antwort = klient.post(
        "/api/sicherung/einspielen-vor-einrichtung",
        files={"datei": ("x.zip", b"kaputt", "application/zip")},
        data={"passwort": ARCHIVPASSWORT, "einrichtungscode": os.environ["NEXMAIL_SETUP_TOKEN"]},
    )
    # Offen - der Inhalt ist Unsinn, aber der Weg ist da.
    assert antwort.status_code == 400

    einrichten(klient)
    zu = klient.post(
        "/api/sicherung/einspielen-vor-einrichtung",
        files={"datei": ("x.zip", b"kaputt", "application/zip")},
        data={"passwort": ARCHIVPASSWORT},
    )
    assert zu.status_code == 404


def _ordner_im_code() -> set[str]:
    """Jeder Name, den nexmails Code als ``data_dir / "name"`` schreibt (ohne ``vendor/``: Die Bausteine bekommen ihren
    Ordner von nexmail, ihre eigenen Vorgaben gelten hier nicht). Dateien (mit Punkt) bleiben außen vor; die
    Datenbank und den Schlüssel gibt es ohnehin."""
    import re
    from pathlib import Path

    wurzel = Path(__file__).resolve().parent.parent / "app"
    muster = re.compile(r'data_dir\s*/\s*"([^"/]+)"')
    namen = set()
    for datei in wurzel.rglob("*.py"):
        if "vendor" in datei.relative_to(wurzel).parts:
            continue
        namen |= set(muster.findall(datei.read_text(encoding="utf-8")))
    return {n for n in namen if "." not in n}


def test_der_waechter_findet_die_ordner_im_code():
    """Sonst prüfte der Wächter unten still eine leere Menge."""
    assert {"blobs", "sicherungen", "logs", "ausgang", "einfuhr", "locales"} <= _ordner_im_code()


def test_alles_im_datenverzeichnis_ist_entschieden(klient):
    """⚠️ **Der Wächter.**

    Wer eine neue Datei ins Datenverzeichnis legt, muss entscheiden, ob sie in
    eine Sicherung gehört. Dieser Test erzwingt die Entscheidung — er ist
    nicht dazu da, hinterher durch einen Eintrag auf der Ausnahmeliste
    beruhigt zu werden.
    """
    einrichten(klient)

    # Ein realistisches Datenverzeichnis herstellen.
    einstellungen = get_settings()
    (einstellungen.data_dir / "blobs").mkdir(exist_ok=True)
    (einstellungen.data_dir / "blobs" / "abc123").write_bytes(b"ein Anhang")
    (einstellungen.data_dir / "sicherungen").mkdir(exist_ok=True)
    (einstellungen.data_dir / "sicherungen" / "alt.db").write_bytes(b"alt")
    (einstellungen.data_dir / "logs").mkdir(exist_ok=True)
    (einstellungen.data_dir / "ausgang").mkdir(exist_ok=True)
    (einstellungen.data_dir / "ausgang" / "wartet.eml").write_bytes(b"From: a@b.example")
    # ⚠️ **Und jeder Ordner, den der Code im Datenverzeichnis anlegt** (20.12.2026). Vorher stand hier nur die Liste
    # oben, und ``einfuhr`` (Umzug) fiel nur auf, wenn ``test_umzug.py`` vorher lief und den Ordner liegen ließ: in
    # dieser Reihenfolge rot, allein grün. Jetzt stellt der Wächter den Fall selbst her.
    angelegt = []
    for name in _ordner_im_code():
        ordner = einstellungen.data_dir / name
        if not ordner.exists():
            ordner.mkdir()
            (ordner / "probe").write_bytes(b"x")
            angelegt.append(ordner)

    try:
        archiv = klient.post(
            "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
        ).content
        eintraege = sicherung.datenverzeichnis_eintraege()
    finally:
        import shutil

        for ordner in angelegt:
            shutil.rmtree(ordner, ignore_errors=True)
    im_archiv = set(_inhalt(archiv))

    # Was im Archiv unter welchem Namen liegt. Ordner tragen dort ein
    # Praefix - deshalb reicht ein Name-zu-Name-Vergleich nicht.
    abbildung = {
        "nexmail.db": sicherung.DATENBANK_IM_ARCHIV,
        "secret.key": sicherung.SCHLUESSEL_IM_ARCHIV,
    }
    praefixe = {"ausgang": "ausgang/"}

    unentschieden = []
    for name in eintraege:
        if abbildung.get(name) in im_archiv:
            continue
        vorbau = praefixe.get(name)
        if vorbau and any(e.startswith(vorbau) for e in im_archiv):
            continue
        if name in sicherung.NICHT_INS_ARCHIV:
            continue
        unentschieden.append(name)

    assert not unentschieden, (
        "Diese Einträge im Datenverzeichnis landen weder im Archiv noch stehen "
        f"sie begründet auf der Ausnahmeliste: {unentschieden}\n\n"
        "Das ist keine Aufforderung, sie einzutragen. Die Frage ist, ob sie in "
        "eine Sicherung gehören - und wenn dir kein Grund einfällt, warum "
        "nicht, gehören sie hinein."
    )


def test_ungesendete_post_ist_im_archiv(klient):
    """⚠️ Was im Ausgang liegt, hat noch niemand bekommen.

    Es ist Zustand, kein Zwischenspeicher — wer es weglässt, verliert bei
    einer Wiederherstellung genau die Mails, die noch niemand hat. Diese
    Entscheidung hat der Wächter erzwungen, als das Verzeichnis entstand.
    """
    einrichten(klient)
    einstellungen = get_settings()
    ausgang = einstellungen.data_dir / "ausgang"
    ausgang.mkdir(exist_ok=True)
    (ausgang / "abc123.eml").write_bytes(
        b"From: a@b.example" + bytes([13, 10, 13, 10]) + b"noch nicht raus"
    )

    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content

    assert "ausgang/abc123.eml" in _inhalt(archiv)


def test_jede_ausnahme_hat_einen_grund():
    ohne = [n for n, grund in sicherung.NICHT_INS_ARCHIV.items() if len(grund.strip()) < 40]
    assert not ohne, f"Ohne brauchbare Begründung ausgenommen: {ohne}"


def test_anhaenge_sind_nicht_im_archiv(klient):
    """Bewusst nicht im Archiv — die Sicherung soll klein genug bleiben."""
    einrichten(klient)
    einstellungen = get_settings()
    (einstellungen.data_dir / "blobs").mkdir(exist_ok=True)
    (einstellungen.data_dir / "blobs" / "grosser-anhang").write_bytes(b"x" * 10_000)

    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content
    assert not any("blobs" in n for n in _inhalt(archiv))


def test_manifest_nennt_was_fehlt(klient):
    """Wer das Archiv öffnet, soll ohne uns verstehen, was er hat."""
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content

    with pyzipper.AESZipFile(io.BytesIO(archiv)) as z:
        z.setpassword(ARCHIVPASSWORT.encode())
        manifest = json.loads(z.read(sicherung.MANIFEST_IM_ARCHIV))

    assert manifest["anwendung"] == "nexmail"
    assert "blobs" in manifest["nicht_enthalten"]


def test_schluessel_wandert_ins_archiv(klient):
    """⚠️ Die wichtigste Zusage der ganzen Sicherung.

    Ohne ``secret.key`` im Archiv sind beim Einspielen alle Postfach-Passwörter
    unlesbar. Genau in Nexview ist das der teuer gelernte Punkt.

    Dieser Test entstand, weil die Mutationsprobe ihn vermisst hat: In der
    Testumgebung kommt der Schlüssel aus ``NEXMAIL_SECRET_KEY``, also lief der
    Zweig „Datei danebenlegen" nie - und man konnte das Mitnehmen des
    Schlüssels abschalten, ohne dass ein einziger Test rot wurde.
    """
    einrichten(klient)

    einstellungen = get_settings()
    vorher = einstellungen.secret_key
    einstellungen.key_path.write_text(vorher + chr(10), encoding="utf-8")
    einstellungen.secret_key = ""  # jetzt kommt er von der Platte
    try:
        archiv = klient.post(
            "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
        ).content
        namen = _inhalt(archiv)

        assert sicherung.SCHLUESSEL_IM_ARCHIV in namen, (
            "Der Schlüssel fehlt im Archiv. Beim Einspielen wären damit alle "
            "Postfach-Passwörter unlesbar."
        )
        assert "SCHLUESSEL-FEHLT.txt" not in namen

        with pyzipper.AESZipFile(io.BytesIO(archiv)) as z:
            z.setpassword(ARCHIVPASSWORT.encode())
            assert z.read(sicherung.SCHLUESSEL_IM_ARCHIV).decode().strip() == vorher

        import json as _json

        with pyzipper.AESZipFile(io.BytesIO(archiv)) as z:
            z.setpassword(ARCHIVPASSWORT.encode())
            manifest = _json.loads(z.read(sicherung.MANIFEST_IM_ARCHIV))
        assert manifest["schluessel_dabei"] is True
    finally:
        einstellungen.secret_key = vorher
        einstellungen.key_path.unlink(missing_ok=True)


def test_hinweis_wenn_der_schluessel_aus_der_umgebung_kommt(klient):
    """⚠️ Ohne diesen Hinweis ist das Archiv eine Falle.

    Kommt der Schlüssel aus NEXMAIL_SECRET_KEY, liegt er nicht bei — und wer
    das erst beim Einspielen merkt, hat die Postfächer verloren.
    """
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content

    namen = _inhalt(archiv)
    assert "SCHLUESSEL-FEHLT.txt" in namen

    with pyzipper.AESZipFile(io.BytesIO(archiv)) as z:
        z.setpassword(ARCHIVPASSWORT.encode())
        text = z.read("SCHLUESSEL-FEHLT.txt").decode("utf-8")
    assert "NEXMAIL_SECRET_KEY" in text


# --- Nur der Betreiber (seit 20.12.2026) ------------------------------------------------------------------------------
#
# ⚠️ Bis 0.40.3 verlangten Erstellen, Prüfen und Einspielen unter ``/api/sicherung`` nur eine Anmeldung: Jeder
# Benutzer bekam die ganze Datenbank samt Schlüssel und konnte eine eigene einspielen, in der er Betreiber ist.


def _gewoehnlicher(zweiter_klient, db):
    _, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    return zweiter_klient


def test_ein_gewoehnlicher_benutzer_erstellt_keine_sicherung(klient, zweiter_klient, db):
    einrichten(klient)
    fremder = _gewoehnlicher(zweiter_klient, db)
    antwort = fremder.post(
        "/api/sicherung/erstellen",
        json={"passwort": ARCHIVPASSWORT, "betreiber_passwort": "auch-geheim-456"},
    )
    assert antwort.status_code == 403
    assert antwort.json()["detail"] == "nur_betreiber"
    assert "PK" not in antwort.text[:2]


@pytest.mark.parametrize("pfad", ["/api/sicherung/pruefen", "/api/sicherung/einspielen"])
def test_ein_gewoehnlicher_benutzer_prueft_und_spielt_nichts_ein(klient, zweiter_klient, db, pfad):
    """Mit einem echten Archiv und den richtigen Passwörtern: Es liegt am Recht, nicht an der Eingabe."""
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content
    fremder = _gewoehnlicher(zweiter_klient, db)
    antwort = fremder.post(
        pfad,
        files={"datei": ("sicherung.zip", archiv, "application/zip")},
        data={"passwort": ARCHIVPASSWORT, "betreiber_passwort": "auch-geheim-456"},
    )
    assert antwort.status_code == 403
    assert antwort.json()["detail"] == "nur_betreiber"
    # Und der zweite ist weiter da und weiter kein Betreiber: nichts wurde eingespielt.
    ich = fremder.get("/api/auth/ich")
    assert ich.status_code == 200 and ich.json()["ist_betreiber"] is False


@pytest.mark.parametrize("bestaetigung", ["", "falsch-falsch-1"])
def test_der_betreiber_bestaetigt_erstellen_mit_seinem_passwort(klient, bestaetigung):
    einrichten(klient)
    antwort = klient.post(
        "/api/sicherung/erstellen", json={"passwort": ARCHIVPASSWORT, "betreiber_passwort": bestaetigung}
    )
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == {"code": "wrong_password"}


def test_der_betreiber_bestaetigt_einspielen_mit_seinem_passwort(klient):
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content
    klient.put("/api/einstellungen", json={"oeffentliche_adresse": "https://danach.example"})
    antwort = klient.post(
        "/api/sicherung/einspielen",
        files={"datei": ("sicherung.zip", archiv, "application/zip")},
        data={"passwort": ARCHIVPASSWORT, "betreiber_passwort": "falsch-falsch-1"},
    )
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == {"code": "wrong_password"}
    from app.db import SessionLocal, einstellung_lesen

    with SessionLocal() as frisch:
        assert einstellung_lesen(frisch, "oeffentliche_adresse") == "https://danach.example"


def test_vor_der_einrichtung_geht_das_einspielen_weiter_ohne_anmeldung(klient):
    """Eine frische Installation: kein Konto, also auch kein Betreiber, nur der Einrichtungscode."""
    from sqlalchemy import text

    from app.db import Base, engine, init_db

    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content
    # Wie ``conftest.frische_datenbank``: alles leer, als wäre die Installation neu.
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as verbindung:
        verbindung.execute(text("DROP TABLE IF EXISTS nachricht_fts"))
    init_db()
    klient.cookies.clear()
    assert klient.get("/api/setup/status").json()["eingerichtet"] is False

    antwort = klient.post(
        "/api/sicherung/einspielen-vor-einrichtung",
        files={"datei": ("sicherung.zip", archiv, "application/zip")},
        data={"passwort": ARCHIVPASSWORT, "einrichtungscode": EINRICHTUNGSCODE},
    )
    assert antwort.status_code == 200, antwort.text
    anmeldung = klient.post("/api/auth/anmelden", json={"benutzername": "betreiber", "passwort": BETREIBERPASSWORT})
    assert anmeldung.status_code == 200


@pytest.mark.parametrize("pfad", ["/api/sicherung/erstellen", "/api/sicherung/einspielen"])
def test_beide_wege_wollen_eine_anmeldung(klient, pfad):
    einrichten(klient)
    klient.cookies.clear()
    assert klient.post(pfad, json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}).status_code == 401


def test_die_groesse_wird_beim_lesen_gezaehlt_nicht_danach():
    """⚠️ **Sonst liegt die Datei schon im Speicher, wenn die Grenze greift.**

    Bis zum 03.09.2026 stand hier `daten = await datei.read()` und die Prüfung
    eine Zeile später. Bei `MAX_BYTES = 512 MB` heißt das: Der Container nimmt
    sich das halbe Gigabyte, bevor er ablehnt — und dieser Weg ist über
    `/api/sicherung/einspielen-vor-einrichtung` **ohne Anmeldung** erreichbar.
    Der Nachbarrouter (mbox-Upload) macht es seit jeher in Blöcken richtig.

    Gezählt wird, wie viele Bytes wirklich gelesen wurden, nicht die Laufzeit:
    Genau darum geht es.
    """
    import asyncio

    from app.routers import sicherung as router

    class ZaehlendeDatei:
        """Tut so, als wäre sie doppelt so groß wie erlaubt."""

        def __init__(self) -> None:
            self.gelesen = 0
            self.uebrig = router.MAX_BYTES * 2

        async def read(self, groesse: int = -1) -> bytes:
            if groesse < 0:  # der alte Weg: alles auf einmal
                block = b"x" * self.uebrig
                self.uebrig = 0
            else:
                block = b"x" * min(groesse, self.uebrig)
                self.uebrig -= len(block)
            self.gelesen += len(block)
            return block

    datei = ZaehlendeDatei()
    with pytest.raises(Exception) as fehler:
        asyncio.run(router._gelesen(datei))  # noqa: SLF001 - genau das ist der Prüfling

    assert getattr(fehler.value, "status_code", None) == 413
    # ⚠️ Ein Block Toleranz: Der Abbruch kommt, sobald die Grenze überschritten
    # ist, also einen Block danach.
    assert datei.gelesen <= router.MAX_BYTES + router.UPLOAD_BLOCK, (
        f"{datei.gelesen} Bytes gelesen, obwohl bei {router.MAX_BYTES} Schluss ist."
    )


def test_eine_kleine_sicherung_kommt_vollstaendig_an():
    """Die Gegenprobe: Blockweise lesen darf nichts abschneiden."""
    import asyncio

    from app.routers import sicherung as router

    inhalt = bytes(range(256)) * 9000  # gut 2 MB, also mehrere Blöcke

    class Datei:
        def __init__(self) -> None:
            self.rest = inhalt

        async def read(self, groesse: int = -1) -> bytes:
            block = self.rest if groesse < 0 else self.rest[:groesse]
            self.rest = b"" if groesse < 0 else self.rest[groesse:]
            return block

    assert asyncio.run(router._gelesen(Datei())) == inhalt  # noqa: SLF001


# --- Was im Archiv steht, ist fremd: Grenzen beim Auspacken (20.12.2026) -------------------------------------------


MB = 1024 * 1024


def _archiv_mit(teile: dict[str, bytes]) -> bytes:
    puffer = io.BytesIO()
    with pyzipper.AESZipFile(puffer, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
        z.setpassword(ARCHIVPASSWORT.encode())
        for name, inhalt in teile.items():
            z.writestr(name, inhalt)
    return puffer.getvalue()


def _hochladen(klient, pfad: str, archiv: bytes):
    """Die Anfrage, und wie viel Speicher sie dabei höchstens zusätzlich nahm (alle Fäden, ``tracemalloc``)."""
    import tracemalloc

    tracemalloc.start()
    try:
        antwort = klient.post(
            pfad,
            files={"datei": ("sicherung.zip", archiv, "application/zip")},
            data={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT},
        )
        spitze = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return antwort, spitze


@pytest.mark.parametrize("pfad", ["/api/sicherung/pruefen", "/api/sicherung/einspielen"])
def test_ein_aufgeblaehtes_manifest_wird_nicht_gelesen(klient, pfad):
    """50 MB Leerzeichen packen sich auf rund 50 KB; vorher landeten sie beim Prüfen ganz im Speicher."""
    einrichten(klient)
    archiv = _archiv_mit({"nexmail.db": b"", "manifest.json": b" " * (50 * MB)})
    assert len(archiv) < MB
    antwort, spitze = _hochladen(klient, pfad, archiv)
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "archiv_zu_gross"
    assert spitze < 10 * MB


def test_ein_aufgeblaehter_schluessel_wird_nicht_gelesen(klient):
    einrichten(klient)
    archiv = _archiv_mit({"nexmail.db": b"", "manifest.json": b"{}", "secret.key": b"A" * (20 * MB)})
    antwort, spitze = _hochladen(klient, "/api/sicherung/einspielen", archiv)
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "archiv_zu_gross"
    assert spitze < 10 * MB


def test_die_datenbank_wird_nur_entpackt_wenn_die_platte_sie_traegt(klient, monkeypatch):
    """Die Datenbank geht auf die Platte, nicht in den Speicher; dort darf sie nicht mehr nehmen, als frei ist."""
    einrichten(klient)
    archiv = klient.post(
        "/api/sicherung/erstellen", json={"betreiber_passwort": BETREIBERPASSWORT, "passwort": ARCHIVPASSWORT}
    ).content
    klient.put("/api/einstellungen", json={"oeffentliche_adresse": "https://danach.example"})
    monkeypatch.setattr(sicherung, "_freier_platz", lambda ordner: sicherung.PLATZ_RESERVE + 1000)

    antwort, _ = _hochladen(klient, "/api/sicherung/einspielen", archiv)
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "archiv_zu_gross"
    from app.db import SessionLocal, einstellung_lesen

    with SessionLocal() as frisch:
        assert einstellung_lesen(frisch, "oeffentliche_adresse") == "https://danach.example"


def test_eine_gelogene_groessenangabe_hilft_nicht(klient):
    """Das Verzeichnis des Archivs behauptet 100 Bytes, drin sind 50 MB: gelesen wird höchstens die Angabe."""
    import struct

    einrichten(klient)
    archiv = bytearray(_archiv_mit({"nexmail.db": b"", "manifest.json": b" " * (50 * MB)}))
    with pyzipper.AESZipFile(io.BytesIO(bytes(archiv))) as z:
        info = z.getinfo("manifest.json")
    # Lokaler Kopf: Größe entpackt an Stelle 22; Verzeichniseintrag: an Stelle 24.
    struct.pack_into("<I", archiv, info.header_offset + 22, 100)
    start = 0
    while (stelle := archiv.find(b"PK\x01\x02", start)) >= 0:
        laenge = struct.unpack_from("<H", archiv, stelle + 28)[0]
        if archiv[stelle + 46 : stelle + 46 + laenge] == b"manifest.json":
            struct.pack_into("<I", archiv, stelle + 24, 100)
        start = stelle + 4
    antwort, spitze = _hochladen(klient, "/api/sicherung/pruefen", bytes(archiv))
    assert antwort.status_code in (200, 400)
    assert spitze < 10 * MB


def test_ein_archiv_ohne_datenbank_sagt_das(klient):
    """Bis 20.12.2026 fing ``except RuntimeError`` die eigene Meldung ab, und es hieß „Passwort falsch“."""
    einrichten(klient)
    antwort, _ = _hochladen(klient, "/api/sicherung/einspielen", _archiv_mit({"manifest.json": b"{}"}))
    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "archiv_ohne_datenbank"
