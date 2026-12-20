"""Regeln und Signaturen.

⚠️ **Zwei Fehler machen ein Regelwerk unbrauchbar**, und beide sind still:

1. Eine Regel **ohne Bedingung trifft auf alles zu** — dann räumt sie über
   Nacht den ganzen Posteingang leer.
2. Regeln laufen **bei jedem Abgleich über alles** statt nur über Neues — dann
   schieben sie Post zurück, die jemand von Hand woandershin geräumt hat.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.models import Benutzer, Konto, Nachricht, Ordner, Regel, neue_id
from app.services import benutzer as benutzerdienst, regeln, signaturen
from conftest import zweiten_benutzer_anlegen


@pytest.fixture
def person(db) -> Benutzer:
    return benutzerdienst.anlegen(db, "betreiber", "sehr-geheim-123")


@pytest.fixture
def postfach(db, person):
    konto = Konto(
        id=neue_id(),
        benutzer_id=person.id,
        anzeigename="Ich",
        adresse="ich@example.org",
        imap_server="imap.example.org",
        imap_port=993,
        imap_sicherheit="ssl",
        imap_benutzer="ich@example.org",
        smtp_server="smtp.example.org",
        smtp_port=465,
        smtp_sicherheit="ssl",
        smtp_benutzer="ich@example.org",
    )
    db.add(konto)
    db.flush()
    posteingang = Ordner(konto_id=konto.id, pfad="INBOX", name="INBOX", rolle="posteingang")
    archiv = Ordner(konto_id=konto.id, pfad="Archiv", name="Archiv", rolle="archiv")
    db.add_all([posteingang, archiv])
    db.commit()
    return person, konto, posteingang, archiv


def _mail(db, person, konto, ordner, uid, **felder) -> Nachricht:
    n = Nachricht(
        benutzer_id=person.id,
        konto_id=konto.id,
        ordner_id=ordner.id,
        uid=uid,
        betreff=felder.get("betreff", "Ohne"),
        von_name=felder.get("von_name", "Wer"),
        von_adresse=felder.get("von_adresse", "wer@example.org"),
        anreisser=felder.get("anreisser", ""),
        datum=datetime.now(timezone.utc),
    )
    db.add(n)
    db.commit()
    return n


def _regel(db, person, bedingungen, aktionen, **felder) -> Regel:
    r = Regel(
        benutzer_id=person.id,
        name=felder.get("name", "Test"),
        aktiv=felder.get("aktiv", True),
        reihenfolge=felder.get("reihenfolge", 0),
        konto_id=felder.get("konto_id", ""),
        verknuepfung=felder.get("verknuepfung", "und"),
        bedingungen_json=json.dumps(bedingungen),
        aktionen_json=json.dumps(aktionen),
        stopp=felder.get("stopp", False),
    )
    db.add(r)
    db.commit()
    return r


class Flaggenserver:
    """Ein IMAP-Doppelgänger, der nur Flags kennt und mitschreibt."""

    def __init__(self) -> None:
        self.gesetzt: list[tuple[str, tuple[int, ...], bytes]] = []
        self.ordner = ""
        self.weist_ab = False

    def select_folder(self, pfad: str, readonly: bool = False):  # noqa: ARG002
        self.ordner = pfad
        return {b"PERMANENTFLAGS": (rb"\Seen", rb"\*"), b"UIDVALIDITY": 0}

    def add_flags(self, uids, flags):
        if self.weist_ab:
            raise OSError("STORE abgewiesen")
        for flag in flags:
            self.gesetzt.append((self.ordner, tuple(uids), flag))

    def capabilities(self):
        return [b"IMAP4REV1", b"MOVE"]

    def move(self, uids, ziel):
        self.bewegt = [*getattr(self, "bewegt", []), (self.ordner, tuple(uids), ziel)]

    def logout(self) -> None:
        pass


@pytest.fixture(autouse=True)
def server(monkeypatch) -> Flaggenserver:
    from app.services import imap as imapdienst

    doppel = Flaggenserver()
    monkeypatch.setattr(imapdienst, "fuer_konto", lambda *a, **k: doppel)
    return doppel


# --- Treffen --------------------------------------------------------------- #


def test_trifft_auf_den_absender(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, von_adresse="werbung@shop.example")
    r = _regel(db, person, [{"feld": "von", "vergleich": "enthaelt", "wert": "shop.example"}], [])

    assert regeln.regel_trifft(n, r) is True


def test_gross_und_klein_ist_egal(db, postfach):
    """Eine Regel, die an einem großen A scheitert, ist eine Falle."""
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="RECHNUNG Nr. 5")
    r = _regel(db, person, [{"feld": "betreff", "vergleich": "enthaelt", "wert": "rechnung"}], [])

    assert regeln.regel_trifft(n, r) is True


def test_und_verlangt_alle_bedingungen(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Rechnung", von_adresse="a@b.example")
    r = _regel(
        db,
        person,
        [
            {"feld": "betreff", "vergleich": "enthaelt", "wert": "Rechnung"},
            {"feld": "von", "vergleich": "enthaelt", "wert": "gibtesnicht"},
        ],
        [],
    )

    assert regeln.regel_trifft(n, r) is False


def test_oder_genuegt_eine(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Rechnung")
    r = _regel(
        db,
        person,
        [
            {"feld": "betreff", "vergleich": "enthaelt", "wert": "Rechnung"},
            {"feld": "von", "vergleich": "enthaelt", "wert": "gibtesnicht"},
        ],
        [],
        verknuepfung="oder",
    )

    assert regeln.regel_trifft(n, r) is True


def test_eine_regel_ohne_bedingung_trifft_auf_nichts(db, postfach):
    """⚠️ **Der gefährlichste Fall.**

    „Keine Bedingung" darf nicht „alles" heißen — sonst räumt eine halb
    angelegte Regel über Nacht den ganzen Posteingang leer.
    """
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1)
    r = _regel(db, person, [], [{"art": "loeschen"}])

    assert regeln.regel_trifft(n, r) is False


# --- Anwenden --------------------------------------------------------------- #


def test_gelesen_und_markiert(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}, {"art": "markieren"}],
    )

    stand = regeln.anwenden(db, person, [n])

    assert n.gelesen is True
    assert n.markiert is True
    assert stand["gelesen"] == 1 and stand["markiert"] == 1


def test_gelesen_und_markiert_gehen_auf_den_server(db, postfach, server):
    """⚠️ Bis 0.22.2 nur in der Spalte: Der nächste Abgleich nahm es zurück."""
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 7, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}, {"art": "markieren"}],
    )

    regeln.anwenden(db, person, [n])

    assert ("INBOX", (7,), rb"\Seen") in server.gesetzt
    assert ("INBOX", (7,), rb"\Flagged") in server.gesetzt


def _schlagwort(db, person, name="Rechnung"):
    from app.services import schlagworte

    return schlagworte.anlegen(db, person.id, name)


NEWSLETTER = [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}]


def test_das_schlagwort_geht_auf_den_server_und_in_die_zeile(db, postfach, server):
    """Es ist ein IMAP-Keyword: sonst nähme der nächste Abgleich es zurück."""
    person, konto, posteingang, _ = postfach
    wort = _schlagwort(db, person)
    n = _mail(db, person, konto, posteingang, 7, betreff="Newsletter")
    _regel(db, person, NEWSLETTER, [{"art": "schlagwort", "wert": wort.atom}])

    stand = regeln.anwenden(db, person, [n])

    assert ("INBOX", (7,), wort.atom.encode()) in server.gesetzt
    assert wort.atom in json.loads(n.schlagworte)
    assert stand["verschlagwortet"] == 1


def test_das_schlagwort_kommt_vor_dem_verschieben(db, postfach, server, monkeypatch):
    """⚠️ Nach dem MOVE trägt die Mail eine andere UID. Das STORE träfe dann eine
    fremde Mail, und der Server sagte auch noch OK."""
    from app.services import handeln

    person, konto, posteingang, archiv = postfach
    wort = _schlagwort(db, person)
    n = _mail(db, person, konto, posteingang, 7, betreff="Newsletter")
    _regel(
        db,
        person,
        NEWSLETTER,
        [{"art": "verschieben", "wert": str(archiv.id)}, {"art": "schlagwort", "wert": wort.atom}],
    )
    beim_verschieben: list[list] = []
    monkeypatch.setattr(
        handeln, "verschieben", lambda *_a: beim_verschieben.append(list(server.gesetzt))
    )

    regeln.anwenden(db, person, [n])

    assert beim_verschieben == [[("INBOX", (7,), wort.atom.encode())]]


def test_ein_vorhandenes_schlagwort_geht_nicht_noch_einmal_hinaus(db, postfach, server):
    person, konto, posteingang, _ = postfach
    wort = _schlagwort(db, person)
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    n.schlagworte = json.dumps([wort.atom.upper()])
    db.commit()
    _regel(db, person, NEWSLETTER, [{"art": "schlagwort", "wert": wort.atom}])

    regeln.anwenden(db, person, [n])

    assert server.gesetzt == []


def test_weist_der_server_ab_bleibt_die_zeile_ohne_schlagwort(db, postfach, server):
    person, konto, posteingang, _ = postfach
    wort = _schlagwort(db, person)
    server.weist_ab = True
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(db, person, NEWSLETTER, [{"art": "schlagwort", "wert": wort.atom}])

    stand = regeln.anwenden(db, person, [n])

    db.refresh(n)
    assert wort.atom not in (n.schlagworte or "")
    assert stand["verschlagwortet"] == 0


def test_ein_geloeschtes_schlagwort_haelt_die_uebrigen_aktionen_nicht_auf(db, postfach, server):
    """Die Regel kennt nur das Atom; die Definition kann fort sein."""
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        NEWSLETTER,
        [{"art": "schlagwort", "wert": "gibtesnicht"}, {"art": "gelesen"}],
    )

    stand = regeln.anwenden(db, person, [n])

    assert stand["gelesen"] == 1 and stand["verschlagwortet"] == 0


def test_grosse_ordner_gehen_in_bloecken(db, postfach, server, monkeypatch):
    """„Jetzt anwenden" trifft ganze Ordner; ein STORE hat eine Zeilengrenze."""
    person, konto, posteingang, _ = postfach
    monkeypatch.setattr(regeln, "SCHLAGWORT_BLOCK", 2)
    wort = _schlagwort(db, person)
    mails = [_mail(db, person, konto, posteingang, i, betreff="Newsletter") for i in range(1, 6)]
    _regel(db, person, NEWSLETTER, [{"art": "schlagwort", "wert": wort.atom}])

    stand = regeln.anwenden(db, person, mails)

    assert stand["verschlagwortet"] == 5
    assert [len(uids) for _, uids, _ in server.gesetzt] == [2, 2, 1]


def test_eine_regel_ohne_gewaehltes_schlagwort_wird_abgewiesen():
    with pytest.raises(regeln.RegelFehler) as f:
        regeln.pruefen(NEWSLETTER, [{"art": "schlagwort", "wert": " "}])
    assert str(f.value) == "regel_ohne_schlagwort"


def test_weist_der_server_ab_bleibt_die_mail_ungelesen(db, postfach, server):
    """Ein Haken nur hier wäre beim nächsten Abgleich wieder weg."""
    person, konto, posteingang, _ = postfach
    server.weist_ab = True
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
    )

    stand = regeln.anwenden(db, person, [n])

    db.refresh(n)
    assert n.gelesen is False
    assert stand["gelesen"] == 0


def test_ein_neu_nummerierter_ordner_bekommt_keine_flags(db, postfach, server, monkeypatch):
    """Der Server hat neu nummeriert, nexmail noch nicht abgeglichen: Die UID meinte eine fremde Mail (20.12.2026)."""
    person, konto, posteingang, _ = postfach
    posteingang.uidvalidity = 100
    db.commit()
    monkeypatch.setattr(server, "select_folder", lambda pfad, readonly=False: {b"UIDVALIDITY": 200})
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
    )

    stand = regeln.anwenden(db, person, [n])

    db.refresh(n)
    assert server.gesetzt == []
    assert n.gelesen is False
    assert stand["gelesen"] == 0


def test_schon_gelesenes_geht_nicht_noch_einmal_hinaus(db, postfach, server):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    n.gelesen = True
    db.commit()
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
    )

    regeln.anwenden(db, person, [n])

    assert server.gesetzt == []


def test_eine_abgeschaltete_regel_tut_nichts(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
        aktiv=False,
    )

    regeln.anwenden(db, person, [n])

    assert n.gelesen is False


def test_stopp_beendet_den_lauf(db, postfach):
    """⚠️ Ohne ``stopp`` macht die zweite Regel die erste wieder zunichte."""
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
        reihenfolge=1,
        stopp=True,
    )
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "markieren"}],
        reihenfolge=2,
    )

    regeln.anwenden(db, person, [n])

    assert n.gelesen is True
    assert n.markiert is False, "Die zweite Regel hätte nicht laufen dürfen."


def test_die_reihenfolge_entscheidet(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "markieren"}],
        reihenfolge=2,
        stopp=True,
    )
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
        reihenfolge=1,
        stopp=True,
    )

    regeln.anwenden(db, person, [n])

    assert n.gelesen is True
    assert n.markiert is False


def test_eine_regel_fuer_ein_anderes_postfach_greift_nicht(db, postfach):
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        person,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
        konto_id="ein-anderes",
    )

    regeln.anwenden(db, person, [n])

    assert n.gelesen is False


def test_regeln_eines_anderen_benutzers_greifen_nicht(db, postfach):
    """Die übliche Trennung — auch hier."""
    person, konto, posteingang, _ = postfach
    anderer, _ = zweiten_benutzer_anlegen(db)
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(
        db,
        anderer,
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Newsletter"}],
        [{"art": "gelesen"}],
    )

    regeln.anwenden(db, person, [n])

    assert n.gelesen is False


# --- Prüfen der Eingabe ------------------------------------------------------ #


def test_eine_regel_ohne_bedingung_wird_abgewiesen():
    with pytest.raises(regeln.RegelFehler):
        regeln.pruefen([], [{"art": "gelesen"}])


def test_eine_regel_ohne_aktion_wird_abgewiesen():
    with pytest.raises(regeln.RegelFehler):
        regeln.pruefen([{"feld": "von", "vergleich": "enthaelt", "wert": "a"}], [])


def test_verschieben_ohne_ziel_wird_abgewiesen():
    with pytest.raises(regeln.RegelFehler):
        regeln.pruefen(
            [{"feld": "von", "vergleich": "enthaelt", "wert": "a"}], [{"art": "verschieben"}]
        )


def test_eine_leere_bedingung_wird_abgewiesen():
    with pytest.raises(regeln.RegelFehler):
        regeln.pruefen([{"feld": "von", "vergleich": "enthaelt", "wert": "   "}], [{"art": "gelesen"}])


# --- Signaturen --------------------------------------------------------------- #


def test_die_signatur_des_postfachs_schlaegt_die_allgemeine(db, postfach):
    """⚠️ Sonst steht die Firmenanschrift unter der Mail an die Familie."""
    person, konto, _, _ = postfach
    signaturen.anlegen(db, person, "Allgemein", "<p>Viele Grüße</p>", "", standard=True)
    signaturen.anlegen(db, person, "Firma", "<p>Mit freundlichen Grüßen</p>", konto.id, True)

    gefunden = signaturen.fuer_konto(db, person, konto.id)

    assert gefunden is not None
    assert gefunden.name == "Firma"


def test_ohne_eigene_greift_die_allgemeine(db, postfach):
    person, _konto, _, _ = postfach
    signaturen.anlegen(db, person, "Allgemein", "<p>Viele Grüße</p>", "", standard=True)

    assert signaturen.fuer_konto(db, person, "irgendein-konto").name == "Allgemein"


def test_es_gibt_immer_nur_eine_vorgabe(db, postfach):
    """⚠️ Zwei Vorgaben für dasselbe Postfach heißt: Es entscheidet der Zufall."""
    person, konto, _, _ = postfach
    erste = signaturen.anlegen(db, person, "Eins", "<p>A</p>", konto.id, standard=True)
    signaturen.anlegen(db, person, "Zwei", "<p>B</p>", konto.id, standard=True)

    db.refresh(erste)
    assert erste.standard is False


def test_eine_signatur_wird_bereinigt(db, postfach):
    """Sie geht denselben Weg hinaus wie eine Mail."""
    person, _konto, _, _ = postfach

    eintrag = signaturen.anlegen(
        db, person, "Böse", '<p>Hallo<script>alert(1)</script></p>', ""
    )

    assert "script" not in eintrag.html


def test_eine_fremde_signatur_gehoert_mir_nicht(db, postfach):
    person, _konto, _, _ = postfach
    anderer, _ = zweiten_benutzer_anlegen(db)
    seine = signaturen.anlegen(db, anderer, "Seine", "<p>X</p>", "")

    with pytest.raises(signaturen.SignaturFehler):
        signaturen.entfernen(db, person, seine.id)


# --- Die Zeile verschwindet, während auf das Schloss gewartet wird --- #


@pytest.fixture
def weg_beim_warten(monkeypatch):
    """Wer das Schloss nimmt, findet die genannten Zeilen schon entfernt vor (wie nach einem Abgleich)."""
    from sqlalchemy import delete

    from app.db import SessionLocal
    from app.services import abgleich

    echt = abgleich.HALTER.schloss
    kennungen: list[int] = []

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            if kennungen:
                with SessionLocal() as andere:
                    andere.execute(delete(Nachricht).where(Nachricht.id.in_(kennungen)))
                    andere.commit()
                kennungen.clear()
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)
    return kennungen


def test_gelesen_uebergeht_eine_mail_die_beim_warten_verschwand(db, postfach, server, weg_beim_warten):
    """„Jetzt anwenden" auf einen großen Ordner wartet gern auf einen laufenden Abgleich."""
    person, konto, posteingang, _ = postfach
    bleibt = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    geht = _mail(db, person, konto, posteingang, 2, betreff="Newsletter")
    _regel(db, person, NEWSLETTER, [{"art": "gelesen"}])
    weg_beim_warten.append(geht.id)

    stand = regeln.anwenden(db, person, [bleibt, geht])

    assert stand["gelesen"] == 1
    assert server.gesetzt == [("INBOX", (1,), rb"\Seen")]
    db.expire_all()
    assert db.get(Nachricht, bleibt.id).gelesen is True


def test_verschieben_einer_mail_die_beim_warten_verschwand_haelt_nichts_auf(
    db, postfach, server, weg_beim_warten
):
    """Die Regeln laufen im Abgleich: Eine fortgegangene Mail darf ihn nicht abbrechen."""
    person, konto, posteingang, archiv = postfach
    n = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    _regel(db, person, NEWSLETTER, [{"art": "verschieben", "wert": str(archiv.id)}])
    weg_beim_warten.append(n.id)

    stand = regeln.anwenden(db, person, [n])

    assert stand["verschoben"] == 0


def test_verschoben_zaehlt_nur_was_wirklich_umzog(db, postfach, server, weg_beim_warten, monkeypatch):
    """Von zwei Mails ist eine beim Warten fortgegangen: Eine zog um, nicht zwei (20.12.2026)."""
    from app.services import handeln

    # Den Zielordner holt der Doppelgänger nicht nach; hier zählt nur der Zug.
    monkeypatch.setattr(handeln, "ziel_nachziehen", lambda *a, **k: None)
    person, konto, posteingang, archiv = postfach
    bleibt = _mail(db, person, konto, posteingang, 1, betreff="Newsletter")
    geht = _mail(db, person, konto, posteingang, 2, betreff="Newsletter")
    _regel(db, person, NEWSLETTER, [{"art": "verschieben", "wert": str(archiv.id)}])
    weg_beim_warten.append(geht.id)

    stand = regeln.anwenden(db, person, [bleibt, geht])

    assert server.bewegt == [("INBOX", (1,), archiv.pfad)]
    assert stand["verschoben"] == 1


# --- Jedes Feld mal jeder Vergleich ---------------------------------------- #
#
# ⚠️ **Als Tabelle, weil die Lücke in der Mitte lag** (20.12.2026): „ist",
# „beginnt mit" und „endet auf" trafen beim Empfänger nie und „ist" beim
# Inhalt nie, während „enthält" überall ging. Ein Test je Feld mit „enthält"
# sah das nicht.

def _tabellenmail(db, person, konto, ordner):
    import json as _json

    n = _mail(
        db,
        person,
        konto,
        ordner,
        77,
        betreff="Rechnung Mai",
        von_name="Anja Kessler",
        von_adresse="anja@shop.test",
    )
    n.an_json = _json.dumps(
        [{"n": "Carla Beispiel", "a": "carla@example.net"}, {"n": "", "a": "bernd@example.org"}]
    )
    n.kopie_json = _json.dumps([{"n": "Sabine", "a": "sabine@example.com"}])
    n.anreisser = "Hallo Alias"
    n.koerper_text = "Hallo Alias\n"
    db.commit()
    return n


#: (Feld, Vergleich, Wert, trifft?)
TABELLE = [
    # Absender: Name und Adresse zählen je für sich.
    ("von", "enthaelt", "shop.test", True),
    ("von", "enthaelt", "nirgends", False),
    ("von", "enthaelt_nicht", "nirgends", True),
    ("von", "enthaelt_nicht", "kessler", False),
    ("von", "ist", "anja@shop.test", True),
    ("von", "ist", "Anja Kessler", True),
    ("von", "ist", "anja", False),
    ("von", "beginnt", "anja@", True),
    ("von", "beginnt", "kessler", False),
    ("von", "endet", "@shop.test", True),
    ("von", "endet", "anja", False),
    # Empfänger: An und Kopie, jeder Name und jede Adresse für sich.
    ("an", "enthaelt", "carla", True),
    ("an", "enthaelt", "niemand", False),
    ("an", "enthaelt_nicht", "niemand", True),
    ("an", "enthaelt_nicht", "bernd", False),
    ("an", "ist", "carla@example.net", True),
    ("an", "ist", "sabine@example.com", True),
    ("an", "ist", "Carla Beispiel", True),
    ("an", "ist", "carla", False),
    ("an", "beginnt", "carla", True),
    ("an", "beginnt", "bernd@", True),
    ("an", "beginnt", "example", False),
    ("an", "endet", "@example.org", True),
    ("an", "endet", "beispiel", True),
    ("an", "endet", "@example.de", False),
    # Betreff.
    ("betreff", "enthaelt", "rechnung", True),
    ("betreff", "enthaelt", "juni", False),
    ("betreff", "enthaelt_nicht", "juni", True),
    ("betreff", "enthaelt_nicht", "mai", False),
    ("betreff", "ist", "rechnung mai", True),
    ("betreff", "ist", "rechnung", False),
    ("betreff", "beginnt", "rechnung", True),
    ("betreff", "beginnt", "mai", False),
    ("betreff", "endet", "mai", True),
    ("betreff", "endet", "rechnung", False),
    # Inhalt.
    ("inhalt", "enthaelt", "alias", True),
    ("inhalt", "enthaelt", "tschüss", False),
    ("inhalt", "enthaelt_nicht", "tschüss", True),
    ("inhalt", "enthaelt_nicht", "hallo", False),
    ("inhalt", "ist", "hallo alias", True),
    ("inhalt", "ist", "hallo", False),
    ("inhalt", "beginnt", "hallo", True),
    ("inhalt", "beginnt", "alias", False),
    ("inhalt", "endet", "alias", True),
    ("inhalt", "endet", "hallo", False),
]


@pytest.mark.parametrize(("feld", "vergleich", "wert", "trifft"), TABELLE)
def test_jedes_feld_mal_jeder_vergleich(db, postfach, feld, vergleich, wert, trifft):
    person, konto, posteingang, _ = postfach
    n = _tabellenmail(db, person, konto, posteingang)
    r = _regel(db, person, [{"feld": feld, "vergleich": vergleich, "wert": wert}], [])

    assert regeln.regel_trifft(n, r) is trifft


def test_die_tabelle_deckt_jedes_feld_und_jeden_vergleich_ab():
    paare = {(f, v) for f, v, _, _ in TABELLE}
    for feld in regeln.FELDER:
        for vergleich in regeln.VERGLEICHE:
            assert (feld, vergleich) in paare, (feld, vergleich)
            # Je Paar ein Treffer und ein Nicht-Treffer: Sonst bestünde eine
            # Regel, die immer oder nie trifft.
            assert {t for f, v, _, t in TABELLE if (f, v) == (feld, vergleich)} == {True, False}


def test_ohne_text_prueft_der_inhalt_den_anreisser(db, postfach):
    """Der Abgleich holt nur Kopfdaten; dann ist der Anreißer, was da ist."""
    person, konto, posteingang, _ = postfach
    n = _mail(db, person, konto, posteingang, 78, anreisser="Ihre Bestellung ist unterwegs")
    r = _regel(db, person, [{"feld": "inhalt", "vergleich": "beginnt", "wert": "ihre bestellung"}], [])

    assert regeln.regel_trifft(n, r) is True
