"""Ein ZIP mit mbox-Dateien in Ordnern wird als Baum unter dem gewählten Ordner eingespielt.

⚠️ **Die Gefahren liegen hier am Archiv, nicht an der Post.** Ein ZIP kann lügen (Zip-Bombe), Pfade hinausführen
(``../``), zu viele Einträge haben oder verschlüsselt sein. Nichts davon darf auf die Platte, und nichts darf in
``einfuhr/`` liegen bleiben.
"""

from __future__ import annotations

import io
import zipfile
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.models import Konto, Ordner
from app.services import austausch, imap as imapdienst, konten as kontendienst, umzugsbaum
from conftest import anmelden, zweiten_benutzer_anlegen
from test_umzug import Importserver, _abwarten, _mbox, _roh


class Baumserver(Importserver):
    """Ein Server, der anhängen, anlegen und abonnieren kann, mit wählbarem Trenner und Namensraum."""

    def __init__(self, trenner: bytes = b"/", praefix: str = ""):
        super().__init__()
        self.trenner = trenner
        self.praefix = praefix
        self.angelegt: list[str] = []
        #: Namen, deren Anlegen der Server abweist (Teil des Pfads).
        self.weist_ab: set[str] = set()

    def list_folders(self, *_a, **_k):
        return [((rb"\HasNoChildren",), self.trenner, p) for p in self.ordner]

    def list_sub_folders(self, *_a, **_k):
        return self.list_folders()

    def namespace(self):
        return SimpleNamespace(personal=[(self.praefix, self.trenner.decode())])

    def create_folder(self, pfad):
        if pfad in self.ordner:
            raise RuntimeError("Mailbox already exists")
        if any(wort in pfad for wort in self.weist_ab):
            raise RuntimeError("Permission denied")
        self.angelegt.append(pfad)
        self.anlegen(pfad)

    def subscribe_folder(self, pfad):  # noqa: ARG002
        return None

    def capabilities(self):
        return [b"IMAP4rev1"]


def _zip(dateien: dict[str, bytes], verfahren=zipfile.ZIP_DEFLATED) -> bytes:
    behaelter = io.BytesIO()
    with zipfile.ZipFile(behaelter, "w", verfahren) as archiv:
        for name, inhalt in dateien.items():
            archiv.writestr(name, inhalt)
    return behaelter.getvalue()


def _mb(*rohe: bytes) -> bytes:
    return _mbox(*rohe).getvalue()


def _hoch(klient, ordner_id: int, inhalt: bytes, name: str = "Thunderbird.zip"):
    return klient.post(
        "/api/austausch/import",
        files={"datei": (name, inhalt, "application/zip")},
        data={"ordner_id": str(ordner_id)},
    )


def _einfuhr_leer() -> bool:
    einfuhr = get_settings().data_dir / "einfuhr"
    return not einfuhr.is_dir() or list(einfuhr.iterdir()) == []


def _welt(klient, db, monkeypatch, server: Baumserver, ziel: str = "Archiv"):
    from app.models import Benutzer
    from conftest import einrichten

    einrichten(klient)
    person = db.query(Benutzer).one()
    server.anlegen(ziel)
    db.add(
        Konto(
            id="k1", benutzer_id=person.id, anzeigename="a@example.com",
            adresse="a@example.com", imap_server="imap.example.com",
            imap_benutzer="a@example.com", smtp_server="smtp.example.com",
            smtp_benutzer="a@example.com",
        )
    )
    db.flush()
    ordner = Ordner(konto_id="k1", pfad=ziel, name=ziel.rsplit(server.trenner.decode(), 1)[-1])
    db.add(ordner)
    db.commit()
    monkeypatch.setattr(kontendienst, "passwoerter_lesen", lambda k: ("pw", "pw"))
    monkeypatch.setattr(imapdienst, "verbinden", lambda *a, **k: server)
    return ordner


@pytest.fixture
def welt(klient, db, monkeypatch):
    server = Baumserver()
    return server, _welt(klient, db, monkeypatch, server)


THUNDERBIRD = {
    "Inbox": b"",
    "Inbox.msf": b"// index, keine mbox",
    "Inbox.sbd/Kunden": b"",
    "Inbox.sbd/Kunden.msf": b"x",
    "Inbox.sbd/Kunden.sbd/2024": b"",
}


def _thunderbird() -> bytes:
    return _zip(
        {
            **THUNDERBIRD,
            "Inbox": _mb(_roh("<a@example.org>", "Eins")),
            "Inbox.sbd/Kunden": _mb(_roh("<b@example.org>", "Zwei")),
            "Inbox.sbd/Kunden.sbd/2024": _mb(_roh("<c@example.org>", "Drei"), _roh("<d@example.org>", "Vier")),
        }
    )


# --- Der Weg über die Route --------------------------------------------- #


def test_ein_thunderbird_baum_legt_drei_ordner_an_und_spielt_ein(klient, db, welt):
    server, ziel = welt

    antwort = _hoch(klient, ziel.id, _thunderbird())
    assert antwort.status_code == 200, antwort.text
    stand = _abwarten(klient, antwort.json()["id"])

    assert stand["fehler"] == ""
    assert server.angelegt == ["Archiv/Inbox", "Archiv/Inbox/Kunden", "Archiv/Inbox/Kunden/2024"]
    assert stand["ordner_angelegt"] == ["Inbox", "Inbox/Kunden", "Inbox/Kunden/2024"]
    assert (stand["ordner_gesamt"], stand["ordner_fertig"], stand["ordner_jetzt"]) == (3, 3, "")
    assert stand["importiert"] == 4
    assert sorted(p for p, *_ in server.angehaengt) == [
        "Archiv/Inbox", "Archiv/Inbox/Kunden", "Archiv/Inbox/Kunden/2024", "Archiv/Inbox/Kunden/2024",
    ]
    # Die Datenbank weiß es: Ordner und Post stehen auch in nexmail.
    konto = db.get(Konto, "k1")
    db.refresh(konto)
    pfade = {o.pfad: o for o in konto.ordner}
    assert {"Archiv/Inbox", "Archiv/Inbox/Kunden", "Archiv/Inbox/Kunden/2024"} <= set(pfade)
    assert _einfuhr_leer()


def test_ein_zweiter_lauf_legt_nichts_doppelt_an(klient, db, welt):
    server, ziel = welt
    _abwarten(klient, _hoch(klient, ziel.id, _thunderbird()).json()["id"])
    angelegt, angehaengt = list(server.angelegt), len(server.angehaengt)

    stand = _abwarten(klient, _hoch(klient, ziel.id, _thunderbird()).json()["id"])

    assert stand["fehler"] == ""
    assert server.angelegt == angelegt
    assert len(server.angehaengt) == angehaengt
    assert (stand["ordner_angelegt"], stand["importiert"], stand["uebersprungen"]) == ([], 0, 4)


def test_ein_vorhandener_ordner_wird_benutzt(klient, db, welt):
    server, ziel = welt
    server.anlegen("Archiv/Kunden")
    db.add(Ordner(konto_id="k1", pfad="Archiv/Kunden", name="Kunden"))
    db.commit()

    stand = _abwarten(
        klient,
        _hoch(klient, ziel.id, _zip({"Kunden.mbox": _mb(_roh("<a@example.org>", "Eins")), "Neu.mbox": b""})).json()["id"],
    )

    assert server.angelegt == ["Archiv/Neu"]
    assert stand["ordner_angelegt"] == ["Neu"]
    assert [p for p, *_ in server.angehaengt] == ["Archiv/Kunden"]


def test_apple_mail_und_gewoehnliche_verzeichnisse(klient, db, welt):
    server, ziel = welt
    daten = _zip(
        {
            "Privat.mbox/mbox": _mb(_roh("<a@example.org>", "Eins")),
            "Privat.mbox/Info.plist": b"<plist/>",
            "Privat.mbox/table_of_contents": b"\x00\x01binaer",
            "__MACOSX/Privat.mbox/._mbox": b"\x00",
            ".DS_Store": b"\x00",
            "Kunden/2024.mbox": _mb(_roh("<b@example.org>", "Zwei")),
            "Kunden/notiz.pdf": b"%PDF",
        }
    )
    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])

    assert stand["fehler"] == ""
    assert sorted(server.angelegt) == ["Archiv/Kunden", "Archiv/Kunden/2024", "Archiv/Privat"]
    assert stand["importiert"] == 2


def test_eine_datei_ohne_from_wird_kein_ordner(klient, db, welt):
    server, ziel = welt
    daten = _zip({"Post": _mb(_roh("<a@example.org>", "Eins")), "Liesmich": b"Nur ein Text.\n"})
    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])
    assert server.angelegt == ["Archiv/Post"]
    assert stand["ordner_fehler"] == []


def test_ein_thunderbird_ordner_mit_punkt_ist_eine_mbox_und_weicht_dem_server_aus(klient, db, welt):
    """„Kunden.alt“ ohne ``.mbox`` ist ein Thunderbird-Ordner, keine Datei der Art „alt“. Ein Server, der den Punkt im
    Namen abweist (Dovecot mit Trenner ``/``), bekommt ihn mit ``_``; der zweite Lauf findet ihn wieder."""
    server, ziel = welt
    server.weist_ab = {"Kunden.alt"}
    daten = _zip({"Kunden.alt": _mb(_roh("<a@example.org>", "Eins")), "Kunden.alt.sbd/2024": _mb(_roh("<b@example.org>", "Zwei"))})

    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])
    assert (stand["fehler"], stand["ordner_fehler"]) == ("", [])
    assert server.angelegt == ["Archiv/Kunden_alt", "Archiv/Kunden_alt/2024"]
    assert sorted(p for p, *_ in server.angehaengt) == ["Archiv/Kunden_alt", "Archiv/Kunden_alt/2024"]

    zweiter = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])
    assert (zweiter["ordner_angelegt"], zweiter["importiert"], zweiter["uebersprungen"]) == ([], 0, 2)
    assert server.angelegt == ["Archiv/Kunden_alt", "Archiv/Kunden_alt/2024"]


def test_der_trenner_im_namen_wird_ersetzt_bei_namensraum_inbox(klient, db, monkeypatch):
    """Ein Server mit ``INBOX.`` und Trenner ``.``: „Kunden.alt“ würde zwei Ebenen, der Punkt wird zu ``_``."""
    server = Baumserver(trenner=b".", praefix="INBOX.")
    ziel = _welt(klient, db, monkeypatch, server, ziel="INBOX.Archiv")
    daten = _zip({"Kunden.alt.mbox": _mb(_roh("<a@example.org>", "Eins")), "Inbox.sbd/Unter": b""})

    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])

    assert stand["fehler"] == ""
    assert sorted(server.angelegt) == ["INBOX.Archiv.Inbox", "INBOX.Archiv.Inbox.Unter", "INBOX.Archiv.Kunden_alt"]
    assert [p for p, *_ in server.angehaengt] == ["INBOX.Archiv.Kunden_alt"]


def test_pfade_aus_dem_zip_fuehren_nicht_hinaus(klient, db, welt):
    """``../x``, ``/abs`` und ``C:\\x`` werden übergangen; auf der Platte entsteht nichts außer dem Upload."""
    server, ziel = welt
    vorher = sorted(p.name for p in get_settings().data_dir.iterdir())
    daten = _zip(
        {
            "../Ausbruch": _mb(_roh("<a@example.org>", "Eins")),
            "/Absolut": _mb(_roh("<b@example.org>", "Zwei")),
            "C:\\Laufwerk": _mb(_roh("<c@example.org>", "Drei")),
            "Gut/../../Raus": _mb(_roh("<d@example.org>", "Vier")),
            "Bleibt": _mb(_roh("<e@example.org>", "Fuenf")),
        }
    )
    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])

    assert server.angelegt == ["Archiv/Bleibt"]
    assert stand["importiert"] == 1
    assert sorted(p.name for p in get_settings().data_dir.iterdir() if p.name != "einfuhr") == [
        n for n in vorher if n != "einfuhr"
    ]
    assert _einfuhr_leer()


def test_ein_abgewiesener_ordner_kostet_nur_seinen_zweig(klient, db, welt):
    server, ziel = welt
    server.weist_ab = {"Gesperrt"}
    daten = _zip(
        {
            "Gesperrt": _mb(_roh("<a@example.org>", "Eins")),
            "Gesperrt.sbd/Kind": _mb(_roh("<b@example.org>", "Zwei")),
            "Offen": _mb(_roh("<c@example.org>", "Drei")),
        }
    )
    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])

    assert stand["fehler"] == ""
    assert server.angelegt == ["Archiv/Offen"]
    assert stand["ordner_fehler"] == ["Gesperrt"]
    assert (stand["ordner_fertig"], stand["ordner_gesamt"]) == (3, 3)
    assert stand["importiert"] == 1


def test_die_grenze_der_nachrichten_gilt_fuer_den_ganzen_vorgang(klient, db, welt, monkeypatch):
    server, ziel = welt
    monkeypatch.setattr(austausch, "MAX_NACHRICHTEN", 2)
    daten = _zip(
        {
            "A": _mb(_roh("<a@example.org>", "Eins"), _roh("<b@example.org>", "Zwei")),
            "B": _mb(_roh("<c@example.org>", "Drei")),
        }
    )
    stand = _abwarten(klient, _hoch(klient, ziel.id, daten).json()["id"])
    assert (stand["importiert"], stand["abgeschnitten"]) == (2, True)
    assert server.angelegt == ["Archiv/A"]


# --- Absagen ohne Rest ---------------------------------------------------- #


def _absage(klient, ziel, daten: bytes) -> tuple[int, str, dict]:
    antwort = _hoch(klient, ziel.id, daten)
    koerper = antwort.json()
    return antwort.status_code, koerper.get("detail"), koerper.get("werte") or {}


def test_eine_zip_bombe_wird_abgewiesen(klient, welt):
    server, ziel = welt
    bombe = _zip({"Inbox": b"From x\r\n" + b"\0" * (8 << 20)})
    assert len(bombe) < 100_000

    assert _absage(klient, ziel, bombe)[:2] == (400, "zip_bombe")
    assert server.angelegt == [] and _einfuhr_leer()


def test_die_entpackte_summe_ist_gedeckelt(klient, welt, monkeypatch):
    server, ziel = welt
    monkeypatch.setattr(umzugsbaum, "MAX_ENTPACKT", 1000)
    daten = _zip({"A": _mb(*(_roh(f"<{i}@example.org>", f"Mail {i}") for i in range(10)))})

    code, kennung, werte = _absage(klient, ziel, daten)
    assert (code, kennung) == (400, "zip_entpackt_zu_gross")
    assert "max_gb" in werte
    assert server.angelegt == [] and _einfuhr_leer()


def test_die_entpackte_summe_wird_beim_lesen_gezaehlt(db, welt, monkeypatch, tmp_path):
    """Das Verzeichnis kann lügen: Die Grenze greift auch an den Bytes, die wirklich herauskommen."""
    server, ziel = welt
    datei = tmp_path / "baum.zip"
    datei.write_bytes(_zip({"A": _mb(*(_roh(f"<{i}@example.org>", f"Mail {i}") for i in range(50)))}))
    echtes = umzugsbaum.planen

    def geschoent(archiv):
        plan = echtes(archiv)
        monkeypatch.setattr(umzugsbaum, "MAX_ENTPACKT", 2000)
        return plan

    monkeypatch.setattr(umzugsbaum, "planen", geschoent)
    konto = db.get(Konto, "k1")
    with pytest.raises(austausch.AustauschFehler) as fehler:
        umzugsbaum.baum_importieren(db, konto, ziel, datei, austausch.Bericht())
    assert fehler.value.kennung == "zip_entpackt_zu_gross"
    assert len(server.angehaengt) < 50


def test_zu_viele_eintraege_werden_abgewiesen(klient, welt, monkeypatch):
    server, ziel = welt
    monkeypatch.setattr(umzugsbaum, "MAX_EINTRAEGE", 5)
    daten = _zip({f"O{i}": b"" for i in range(6)})
    assert _absage(klient, ziel, daten) == (400, "zip_zu_viele_eintraege", {"max": 5})
    assert server.angelegt == [] and _einfuhr_leer()


def test_zu_viele_ordner_werden_abgewiesen(klient, welt, monkeypatch):
    _, ziel = welt
    monkeypatch.setattr(umzugsbaum, "MAX_ORDNER", 3)
    daten = _zip({f"O{i}": b"" for i in range(4)})
    assert _absage(klient, ziel, daten) == (400, "zip_zu_viele_ordner", {"max": 3})
    assert _einfuhr_leer()


def test_zu_tief_wird_abgewiesen(klient, welt):
    _, ziel = welt
    tief = "/".join(f"E{i}" for i in range(11))
    assert _absage(klient, ziel, _zip({tief: b""})) == (400, "zip_zu_tief", {"max": 10})
    assert _einfuhr_leer()


def test_verschluesselt_wird_abgewiesen(klient, welt):
    _, ziel = welt
    roh = bytearray(_zip({"Inbox": _mb(_roh("<a@example.org>", "Eins"))}, zipfile.ZIP_STORED))
    # Das Bit „verschlüsselt“ im lokalen Kopf und im Verzeichnis setzen; die Daten selbst sind egal.
    for marke in (b"PK\x03\x04", b"PK\x01\x02"):
        stelle = roh.find(marke)
        versatz = 6 if marke == b"PK\x03\x04" else 8
        roh[stelle + versatz] |= 0x1
    assert _absage(klient, ziel, bytes(roh))[:2] == (400, "zip_verschluesselt")
    assert _einfuhr_leer()


def test_ein_zip_ohne_mbox_sagt_es(klient, welt):
    _, ziel = welt
    daten = _zip({"bild.png": b"\x89PNG", "Inbox.msf": b"x"})
    assert _absage(klient, ziel, daten)[:2] == (400, "zip_ohne_mbox")
    assert _einfuhr_leer()


def test_ein_kaputtes_zip_sagt_es(klient, welt):
    _, ziel = welt
    assert _absage(klient, ziel, b"PK\x03\x04" + b"kaputt" * 20)[:2] == (400, "zip_unlesbar")
    assert _einfuhr_leer()


def test_eine_einzelne_mbox_geht_wie_bisher(klient, welt):
    server, ziel = welt
    stand = _abwarten(klient, _hoch(klient, ziel.id, _mb(_roh("<a@example.org>", "Eins")), name="x.mbox").json()["id"])
    assert (stand["importiert"], stand["ordner_gesamt"], stand["ordner_angelegt"]) == (1, 0, [])
    assert server.angelegt == []


# --- Das Verzeichnis, bevor ``zipfile`` es lädt -------------------------- #


def _viele(anzahl: int, laenge: int = 1) -> bytes:
    """Ein ZIP mit ``anzahl`` leeren Einträgen, ungepackt, mit Namen von ``laenge`` Zeichen."""
    behaelter = io.BytesIO()
    with zipfile.ZipFile(behaelter, "w", zipfile.ZIP_STORED) as archiv:
        for i in range(anzahl):
            archiv.writestr(f"{i:0{laenge}d}", b"")
    return behaelter.getvalue()


def _klein_gezaehlt(daten: bytes) -> bytes:
    """Den Schlussblock auf einen einzigen Eintrag drehen; das Verzeichnis selbst bleibt, wie es ist."""
    roh = bytearray(daten)
    stelle = roh.rfind(b"PK\x05\x06")
    roh[stelle + 8 : stelle + 12] = (1).to_bytes(2, "little") * 2
    return bytes(roh)


@pytest.fixture
def gezaehlt(monkeypatch):
    """Zählt, wie oft ``zipfile.ZipFile`` gebaut wird; erst einschalten, wenn die Testdaten gebaut sind."""
    zahl = {"gebaut": 0}
    echt = zipfile.ZipFile

    class Zaehlend(echt):
        def __init__(self, *a, **k):
            zahl["gebaut"] += 1
            super().__init__(*a, **k)

    return zahl, lambda: monkeypatch.setattr(zipfile, "ZipFile", Zaehlend)


def test_viele_eintraege_werden_abgewiesen_bevor_zipfile_sie_laedt(klient, welt, gezaehlt):
    server, ziel = welt
    daten = _viele(30_000)
    zahl, einschalten = gezaehlt
    einschalten()

    assert _absage(klient, ziel, daten) == (400, "zip_zu_viele_eintraege", {"max": umzugsbaum.MAX_EINTRAEGE})
    assert zahl["gebaut"] == 0
    assert server.angelegt == [] and _einfuhr_leer()


def test_ein_grosses_verzeichnis_mit_kleiner_zahl_wird_abgewiesen(klient, welt, gezaehlt):
    """``zipfile`` baut Einträge, bis die Bytes des Verzeichnisses verbraucht sind, gleich welche Zahl dasteht."""
    server, ziel = welt
    daten = _klein_gezaehlt(_viele(30_000, laenge=120))
    schluss = zipfile._EndRecData(io.BytesIO(daten))
    assert schluss[zipfile._ECD_ENTRIES_TOTAL] == 1
    assert schluss[zipfile._ECD_SIZE] > umzugsbaum.MAX_VERZEICHNIS
    zahl, einschalten = gezaehlt
    einschalten()

    assert _absage(klient, ziel, daten) == (400, "zip_zu_viele_eintraege", {"max": umzugsbaum.MAX_EINTRAEGE})
    assert zahl["gebaut"] == 0
    assert server.angelegt == [] and _einfuhr_leer()


@pytest.mark.parametrize("gedreht", [False, True], ids=["viele", "grosses_verzeichnis"])
def test_der_weg_im_hintergrund_oeffnet_nicht_an_der_grenze_vorbei(db, welt, gezaehlt, tmp_path, gedreht):
    server, ziel = welt
    datei = tmp_path / "baum.zip"
    datei.write_bytes(_klein_gezaehlt(_viele(30_000, laenge=120)) if gedreht else _viele(30_000))
    zahl, einschalten = gezaehlt
    einschalten()

    with pytest.raises(austausch.AustauschFehler) as fehler:
        umzugsbaum.baum_importieren(db, db.get(Konto, "k1"), ziel, datei, austausch.Bericht())
    assert fehler.value.kennung == "zip_zu_viele_eintraege"
    assert zahl["gebaut"] == 0
    assert server.angelegt == []


def test_ein_zip_mit_kommentar_am_ende_geht_durch(klient, welt, gezaehlt):
    server, ziel = welt
    behaelter = io.BytesIO()
    with zipfile.ZipFile(behaelter, "w", zipfile.ZIP_DEFLATED) as archiv:
        archiv.writestr("Inbox", _mb(_roh("<a@example.org>", "Eins")))
        archiv.comment = b"Exported by a mail client " * 20
    zahl, einschalten = gezaehlt
    einschalten()

    antwort = _hoch(klient, ziel.id, behaelter.getvalue())
    assert antwort.status_code == 200, antwort.text
    stand = _abwarten(klient, antwort.json()["id"])
    assert (stand["fehler"], stand["importiert"], server.angelegt) == ("", 1, ["Archiv/Inbox"])
    # Geprüft und eingespielt, also zweimal geöffnet, beide Male durch dieselbe Stelle.
    assert zahl["gebaut"] == 2
    assert _einfuhr_leer()


def test_der_schlussblock_wird_gelesen_wie_zipfile_es_tut():
    """``umzugsbaum._oeffnen`` benutzt ein nicht öffentliches Stück von ``zipfile``. Gibt es das nicht mehr, hier rot."""
    daten = _zip({"Inbox": b"", "Inbox.sbd/Kunden": b""})
    schluss = zipfile._EndRecData(io.BytesIO(daten))
    with zipfile.ZipFile(io.BytesIO(daten)) as archiv:
        eintraege = len(archiv.infolist())
        groesse = sum(46 + len(e.orig_filename.encode()) + len(e.extra) + len(e.comment) for e in archiv.infolist())
    assert (schluss[zipfile._ECD_ENTRIES_TOTAL], schluss[zipfile._ECD_SIZE]) == (eintraege, groesse)


# --- Zwei Benutzer -------------------------------------------------------- #


def test_ein_zweiter_benutzer_spielt_nichts_in_fremde_postfaecher(klient, db, welt):
    server, ziel = welt
    erster = _hoch(klient, ziel.id, _thunderbird())
    assert erster.status_code == 200
    _abwarten(klient, erster.json()["id"])

    _, geheimnis = zweiten_benutzer_anlegen(db, "zweiter")
    klient.cookies.clear()
    anmelden(klient, "zweiter", "auch-geheim-456", geheimnis)

    assert klient.get(f"/api/austausch/vorgang/{erster.json()['id']}").status_code == 404
    assert klient.get("/api/austausch/vorgang").json() is None
    vorher = len(server.angelegt)
    assert _hoch(klient, ziel.id, _thunderbird()).status_code == 404
    assert len(server.angelegt) == vorher
    assert _einfuhr_leer()


# --- Namen ---------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "trenner", "erwartet"),
    [
        ("Kunden.alt", ".", "Kunden_alt"),
        ("a/b", ".", "a_b"),
        ("a\\b", "/", "a_b"),
        ("Rechnung 1/2026", "/", "Rechnung 1_2026"),
        ("  \x01 ", "/", "_"),
        ("x" * 150, "/", "x" * 100),
    ],
)
def test_namen_werden_zeichenweise_gesaeubert(name, trenner, erwartet):
    assert umzugsbaum.saeubern(name, trenner) == erwartet

