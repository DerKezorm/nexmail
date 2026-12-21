"""Issue #35: Ordner außer dem Posteingang blieben leer.

Bis 0.39.0 glich der Takt nur den Posteingang ab, das Ziehen in der App
ebenso; die übrigen Ordner kamen nur über „Aktualisieren“ oder als Ziel eines
Verschiebens. Was der Mailserver selbst in Unterordner sortierte, kam nie an.

Jetzt fragt der Takt die übrigen abonnierten Ordner mit ``STATUS`` und gleicht
nur die ab, an denen sich etwas getan hat, begrenzt je Runde. Ein Ordner, der
zum ersten Mal kommt, bringt keine „neue“ Post (sonst liefen Regeln über den
ganzen Bestand), und die Ungelesenen stimmen auch jenseits von
``FLAGS_FENSTER``.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from app.models import Nachricht, Ordner
from app.services import abgleich, anmeldewache, konten, takt
from test_abgleich import FalscherServer, _takt_freigeben, konto  # noqa: F401 - Fixture


class StatusServer(FalscherServer):
    """Der Doppelgänger mit ``STATUS`` und ``SEARCH UNSEEN``, und er merkt sich,
    welche Ordner geöffnet wurden."""

    def __init__(self):
        super().__init__()
        self.geoeffnet: list[str] = []
        self.status_gefragt: list[str] = []
        #: Gesetzt: ``SEARCH UNSEEN`` liefert höchstens so viele (Mengengrenze).
        self.unseen_kappe: int | None = None

    def select_folder(self, pfad, readonly=False):
        self.geoeffnet.append(pfad)
        return super().select_folder(pfad, readonly)

    def folder_status(self, pfad, _felder):
        self.status_gefragt.append(pfad)
        nachrichten = self.ordner[pfad]["nachrichten"]
        return {
            b"MESSAGES": len(nachrichten),
            b"UIDNEXT": max(nachrichten, default=0) + 1,
            b"UIDVALIDITY": self.ordner[pfad]["uidvalidity"],
            b"UNSEEN": sum(1 for n in nachrichten.values() if not n["gelesen"]),
        }

    def search(self, kriterien):
        if kriterien == ["UNSEEN"]:
            treffer = sorted(
                uid
                for uid, n in self.ordner[self._aktuell]["nachrichten"].items()
                if not n["gelesen"]
            )
            if self.unseen_kappe is not None:
                treffer = treffer[-self.unseen_kappe :]
            return treffer
        return super().search(kriterien)


def _welt(db, konto, monkeypatch, *pfade: str) -> StatusServer:
    server = StatusServer()
    server.anlegen("INBOX")
    for pfad in pfade:
        server.anlegen(pfad)
        db.add(Ordner(konto_id=konto.id, pfad=pfad, name=pfad, rolle="eigen"))
    db.commit()
    db.refresh(konto)
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    return server


def _ordner(db, konto, pfad: str) -> Ordner:
    return db.query(Ordner).filter_by(konto_id=konto.id, pfad=pfad).one()


# --- Was „hat sich getan“ heißt ------------------------------------------- #


def test_ein_ordner_ohne_status_gilt_als_unveraendert():
    """Ohne ``STATUS`` kein voller Abgleich bei jedem Blick."""
    assert abgleich.hat_sich_getan(Ordner(uidvalidity=0), None) is False


@pytest.mark.parametrize(
    "status, erwartet",
    [
        ({b"UIDVALIDITY": 7, b"MESSAGES": 3, b"UIDNEXT": 11, b"UNSEEN": 1}, False),
        ({b"UIDVALIDITY": 8, b"MESSAGES": 3, b"UIDNEXT": 11, b"UNSEEN": 1}, True),
        ({b"UIDVALIDITY": 7, b"MESSAGES": 4, b"UIDNEXT": 11, b"UNSEEN": 1}, True),
        ({b"UIDVALIDITY": 7, b"MESSAGES": 3, b"UIDNEXT": 12, b"UNSEEN": 1}, True),
        ({b"UIDVALIDITY": 7, b"MESSAGES": 3, b"UIDNEXT": 11, b"UNSEEN": 2}, True),
    ],
)
def test_status_gegen_den_stand_hier(status, erwartet):
    ordner = Ordner(uidvalidity=7, anzahl=3, hoechste_uid=10, ungelesen=1)
    assert abgleich.hat_sich_getan(ordner, status) is erwartet


def test_ein_nie_abgeglichener_ordner_hat_sich_immer_getan():
    status = {b"UIDVALIDITY": 7, b"MESSAGES": 0, b"UIDNEXT": 1, b"UNSEEN": 0}
    assert abgleich.hat_sich_getan(Ordner(uidvalidity=0), status) is True


# --- Der Abgleich der geänderten Ordner ----------------------------------- #


def test_die_unterordner_kommen_ohne_aktualisieren(db, konto, monkeypatch):
    """Der Fall aus dem Issue: Post im Unterordner kommt ohne Klick an."""
    server = _welt(db, konto, monkeypatch, "Rechnungen", "Rechnungen/2026")
    server.einwerfen("INBOX", 1, "Hallo")
    server.einwerfen("Rechnungen", 1, "Strom")
    server.einwerfen("Rechnungen/2026", 1, "Wasser")

    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    betreffe = {n.betreff for n in db.query(Nachricht).all()}
    assert betreffe == {"Hallo", "Strom", "Wasser"}


def test_ein_unveraenderter_ordner_wird_nicht_geoeffnet(db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch, "Ruhig", "Bewegt")
    server.einwerfen("Ruhig", 1, "Alt")
    server.einwerfen("Bewegt", 1, "Auch alt")
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    server.geoeffnet.clear()
    server.einwerfen("Bewegt", 2, "Neu einsortiert")
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert server.geoeffnet == ["INBOX", "Bewegt"]
    assert "Ruhig" in server.status_gefragt
    assert db.query(Nachricht).filter_by(betreff="Neu einsortiert").count() == 1


def test_nur_der_posteingang_fragt_keinen_anderen_ordner(db, konto, monkeypatch):
    """Die Runden dazwischen bleiben so billig wie bis 0.39.0."""
    server = _welt(db, konto, monkeypatch, "Rechnungen")
    server.einwerfen("Rechnungen", 1, "Strom")

    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)

    assert server.geoeffnet == ["INBOX"]
    assert server.status_gefragt == []


# --- Erster Abgleich eines Ordners: nichts davon ist „neu“ ----------------- #


def test_ein_ordner_der_zum_ersten_mal_kommt_bringt_keine_neue_post(db, konto, monkeypatch):
    """Sonst liefen Regeln über den ganzen Bestand eines Archivs."""
    server = _welt(db, konto, monkeypatch, "Archiv-2019")
    for uid in range(1, 6):
        server.einwerfen("Archiv-2019", uid, f"Alt {uid}")
    regeln = []
    monkeypatch.setattr(abgleich, "_regeln_laufen_lassen", lambda _db, _k, ids: regeln.extend(ids))

    runden = abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert runden["Archiv-2019"].neu == 0
    assert runden["Archiv-2019"].nachgeholt == 5
    assert regeln == []
    assert db.query(Nachricht).count() == 5


def test_danach_ist_neue_post_im_ordner_wieder_neu(db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch, "Newsletter")
    server.einwerfen("Newsletter", 1, "Alt")
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    server.einwerfen("Newsletter", 2, "Frisch einsortiert")
    runden = abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert runden["Newsletter"].neu == 1


def test_der_erste_abgleich_des_posteingangs_bleibt_wie_er_war(db, konto, monkeypatch):
    """Den fängt ``_melden``; Regeln laufen dort wie bis 0.39.0."""
    server = _welt(db, konto, monkeypatch)
    server.einwerfen("INBOX", 1, "Erste")

    runde = abgleich.ordner_abgleichen(server, db, konto, _ordner(db, konto, "INBOX"))

    assert runde.neu == 1


def test_ein_grosser_posteingang_kommt_in_runden_und_meldet_dabei_nichts(db, konto, monkeypatch, lesegeraet):
    """⚠️ Der erste Abgleich eines Postfachs meldet nichts, auch wenn er mehrere Runden braucht (21.12.2026). Seit
    0.39.1 kommt ein neues Postfach in begrenzten Runden; bis 0.41.0 fiel die Marke schon nach der ersten, und jede
    weitere Runde meldete ihren Teil des Bestands als neue Post."""
    server = _welt(db, konto, monkeypatch)
    for uid in range(1, 7):
        server.einwerfen("INBOX", uid, f"Bestand {uid}")
    monkeypatch.setattr(abgleich, "BLOCK", 2)

    for _ in range(3):
        abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() - 1)

    assert db.query(Nachricht).count() == 6
    assert lesegeraet() == []
    # Danach meldet neue Post wie immer.
    server.einwerfen("INBOX", 7, "Danach")
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert [meldung["text"] for meldung in lesegeraet()] == ["Danach"]


def test_eine_runde_ohne_den_posteingang_laesst_die_frage_offen(db, konto, monkeypatch, lesegeraet):
    """Das Nachholen fängt bei einem späteren Ordner an. Dass dort nichts mehr fehlt, sagt nichts über den Posteingang."""
    server = _welt(db, konto, monkeypatch, "Projekte")
    for uid in range(1, 7):
        server.einwerfen("INBOX", uid, f"Bestand {uid}")
    server.einwerfen("Projekte", 1, "Angebot")
    monkeypatch.setattr(abgleich, "BLOCK", 2)

    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() - 1)
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, ab="Projekte")
    assert konto.erstabgleich_durch is False
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert db.query(Nachricht).count() == 7
    assert lesegeraet() == []
    assert konto.erstabgleich_durch is True


# --- Die Zeitgrenze -------------------------------------------------------- #


def test_eine_begrenzte_runde_hoert_nach_einem_block_auf_und_die_naechste_macht_weiter(
    db, konto, monkeypatch
):
    server = _welt(db, konto, monkeypatch, "Gross")
    for uid in range(1, 8):
        server.einwerfen("Gross", uid, f"Mail {uid}")
    monkeypatch.setattr(abgleich, "BLOCK", 2)
    ordner = _ordner(db, konto, "Gross")

    erste = abgleich.ordner_abgleichen(server, db, konto, ordner, bis=time.monotonic() - 1)
    assert erste.unfertig is True
    assert db.query(Nachricht).count() == 2

    zweite = abgleich.ordner_abgleichen(server, db, konto, ordner)
    assert zweite.unfertig is False
    assert db.query(Nachricht).count() == 7
    # ⚠️ Auch über zwei Runden kein „neu“: Die Marke stand gleich oben.
    assert erste.neu == zweite.neu == 0


def test_das_postfach_hoert_an_der_grenze_nach_einem_ordner_auf(db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch, "A", "B")
    server.einwerfen("A", 1, "a")
    server.einwerfen("B", 1, "b")

    runden = abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() - 1)

    assert list(runden) == ["INBOX"]
    assert runden["INBOX"].unfertig is True


# --- Ungelesene jenseits des Flag-Fensters --------------------------------- #


def test_aeltere_anderswo_gelesene_mails_zaehlen_nicht_mehr_als_ungelesen(db, konto, monkeypatch):
    """Der zweite Teil aus dem Issue: Die Zahl im Spam stimmte nicht."""
    server = _welt(db, konto, monkeypatch, "Spam")
    for uid in range(1, 6):
        server.einwerfen("Spam", uid, f"Spam {uid}")
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)
    monkeypatch.setattr(abgleich, "FLAGS_FENSTER", 2)

    # Auf dem Telefon die drei ältesten gelesen: außerhalb des Fensters.
    for uid in (1, 2, 3):
        server.ordner["Spam"]["nachrichten"][uid]["gelesen"] = True
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    ordner = _ordner(db, konto, "Spam")
    assert ordner.ungelesen == 2
    assert {n.uid for n in db.query(Nachricht).filter_by(ordner_id=ordner.id, gelesen=False)} == {4, 5}


def test_eine_gekappte_suche_macht_nichts_gelesen(db, konto, monkeypatch):
    """Mengengrenze (Issue #9): Was die Suche nicht nennt, ist nicht gelesen."""
    server = _welt(db, konto, monkeypatch, "Spam")
    for uid in range(1, 6):
        server.einwerfen("Spam", uid, f"Spam {uid}")
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)
    monkeypatch.setattr(abgleich, "FLAGS_FENSTER", 2)
    server.ordner["Spam"]["nachrichten"][1]["gelesen"] = True
    server.unseen_kappe = 2

    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert _ordner(db, konto, "Spam").ungelesen == 5


# --- Der Takt -------------------------------------------------------------- #


@pytest.fixture
def takt_frei(monkeypatch):
    _takt_freigeben(takt)
    monkeypatch.setattr(takt, "_ordnerblick_faellig", {})
    monkeypatch.setattr(anmeldewache, "von_selbst_faellig", lambda _k: True)


def test_der_takt_sieht_die_uebrigen_ordner_an_und_dann_eine_weile_nicht(
    db, konto, monkeypatch, takt_frei
):
    aufrufe = []

    def merken(_db, _konto, nur_posteingang=False, **kw):
        aufrufe.append("blick" if kw.get("nur_geaenderte") else "posteingang")
        assert kw.get("bis") if kw.get("nur_geaenderte") else nur_posteingang
        return {"INBOX": abgleich.Runde()}

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)

    takt.einmal()
    takt.einmal()

    assert aufrufe == ["blick", "posteingang"]


def test_der_takt_macht_gleich_weiter_wenn_eine_runde_unfertig_war(
    db, konto, monkeypatch, takt_frei
):
    aufrufe = []

    def merken(_db, _konto, nur_posteingang=False, **kw):
        aufrufe.append("blick" if kw.get("nur_geaenderte") else "posteingang")
        return {"INBOX": abgleich.Runde(unfertig=bool(kw.get("nur_geaenderte")))}

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)

    takt.einmal()
    takt.einmal()

    assert aufrufe == ["blick", "blick"]


def test_der_takt_holt_post_im_unterordner_ohne_klick(db, konto, monkeypatch, takt_frei):
    """Einmal über den echten Abgleich, wie im Betrieb."""
    server = _welt(db, konto, monkeypatch, "Vom-Server-sortiert")
    server.einwerfen("Vom-Server-sortiert", 1, "Sortiert")

    takt.einmal()

    assert db.query(Nachricht).filter_by(betreff="Sortiert").count() == 1


# --- Öffnen eines Ordners und ein neues Postfach --------------------------- #


def test_das_oeffnen_zieht_den_ordner_nach(klient, db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch, "Projekte")
    server.einwerfen("Projekte", 1, "Angebot")
    ordner = _ordner(db, konto, "Projekte")

    antwort = klient.post(f"/api/konten/{konto.id}/ordner/{ordner.id}/nachziehen")

    assert antwort.status_code == 202
    assert antwort.json() == {"gestartet": True}
    db.expire_all()
    assert db.query(Nachricht).filter_by(betreff="Angebot").count() == 1
    # Gleich noch einmal: nicht schon wieder.
    nochmal = klient.post(f"/api/konten/{konto.id}/ordner/{ordner.id}/nachziehen")
    assert nochmal.json() == {"gestartet": False}


def test_das_oeffnen_holt_einen_grossen_ordner_in_mehreren_runden(klient, db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch, "Gross")
    for uid in range(1, 8):
        server.einwerfen("Gross", uid, f"Mail {uid}")
    monkeypatch.setattr(abgleich, "BLOCK", 2)
    monkeypatch.setattr(abgleich, "HINTERGRUND_RUNDE_SEKUNDEN", -1.0)
    ordner = _ordner(db, konto, "Gross")

    klient.post(f"/api/konten/{konto.id}/ordner/{ordner.id}/nachziehen")

    db.expire_all()
    assert db.query(Nachricht).filter_by(ordner_id=ordner.id).count() == 7


def test_ein_fremder_oder_unbekannter_ordner_ist_404(klient, db, konto, monkeypatch):
    _welt(db, konto, monkeypatch)
    assert klient.post(f"/api/konten/{konto.id}/ordner/99999/nachziehen").status_code == 404
    assert klient.post(f"/api/konten/gibtsnicht/ordner/1/nachziehen").status_code == 404


# --- Post, die das Öffnen holt, ist dieselbe Post wie die des Takts --------- #
#
# ⚠️ **Von 0.39.1 bis 0.41.0 lief sie an allem vorbei, was der Abgleich nach
# neuer Post tut** (21.12.2026): Regeln, Antworten auf eigene Einladungen,
# Mitteilung. Der Takt holte es nie nach, für ihn war die Mail nicht mehr neu.
# Wer den Posteingang kurz vor dem Takt öffnete, hatte die Mail unsortiert und
# ohne Meldung.


class Flaggenserver(StatusServer):
    """Dazu ``STORE``: Was eine Regel setzt, steht danach auch am Server."""

    def add_flags(self, uids, flags):
        for uid in uids:
            eintrag = self.ordner[self._aktuell]["nachrichten"][uid]
            eintrag["gelesen"] = eintrag["gelesen"] or rb"\Seen" in flags
            eintrag["markiert"] = eintrag["markiert"] or rb"\Flagged" in flags


def _nach_dem_ersten_abgleich(db, konto, monkeypatch, *pfade: str) -> Flaggenserver:
    """Ein Postfach, dessen erster Abgleich durch ist: In jedem Ordner liegt schon eine Mail."""
    server = Flaggenserver()
    for pfad in ("INBOX", *pfade):
        server.anlegen(pfad)
        server.einwerfen(pfad, 1, "Schon da", gelesen=True)
        if pfad != "INBOX":
            db.add(Ordner(konto_id=konto.id, pfad=pfad, name=pfad, rolle="eigen"))
    db.commit()
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)
    db.refresh(konto)
    assert konto.erstabgleich_durch is True
    return server


def _mitschreiben(monkeypatch) -> list[tuple[str, list[str]]]:
    """Was nach einer Runde geschieht, in der Reihenfolge, in der es geschieht."""
    from app.services import push as pushdienst

    ablauf: list[tuple[str, list[str]]] = []

    def schreiber(was):
        def schreiben(db, _konto, kennungen, *_rest):
            if kennungen:
                ablauf.append((was, [db.get(Nachricht, k).betreff for k in kennungen]))

        return schreiben

    monkeypatch.setattr(abgleich, "_regeln_laufen_lassen", schreiber("regeln"))
    monkeypatch.setattr(abgleich, "_antworten_einsammeln", schreiber("antworten"))
    monkeypatch.setattr(pushdienst, "neue_mail_melden", schreiber("meldung"))
    monkeypatch.setattr(abgleich.ereignisse, "melden", lambda _wem: ablauf.append(("oberflaeche", [])))
    return ablauf


def _holen(weg: str, db, konto, pfad: str = "INBOX") -> None:
    if weg == "takt":
        abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)
    else:
        assert abgleich.ordner_nachziehen(konto.id, _ordner(db, konto, pfad).id)


@pytest.fixture
def lesegeraet(db, konto, monkeypatch):
    """Ein angemeldeter Browser wie in ``test_push``: liefert im Klartext, was als Mitteilung hinausginge."""
    from app.models import Benutzer
    from app.services import bildvermittler
    from app.services import push as pushdienst
    from test_push import Browser, Postbote

    # Der Endpunkt des Browsers zeigt ins Internet; nexmail prüft das vor jedem Senden.
    monkeypatch.setattr(
        bildvermittler.socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 443))]
    )
    bote = Postbote()
    monkeypatch.setattr(pushdienst.httpx, "Client", bote)
    browser = Browser()
    browser.anmelden(db, db.get(Benutzer, konto.benutzer_id))
    return lambda: [browser.lesen(rumpf) for _adresse, rumpf, _kopf in bote.sendungen]


@pytest.mark.parametrize("weg", ["takt", "oeffnen"])
def test_neue_post_wird_auf_beiden_wegen_gleich_behandelt(db, konto, monkeypatch, weg):
    """Erst die Regeln, dann die Antworten auf Einladungen, dann die Meldung, zuletzt die Oberfläche: Sonst lädt ein
    offenes Fenster eine Liste, aus der die Regel die Mail gleich wieder herausräumt."""
    server = _nach_dem_ersten_abgleich(db, konto, monkeypatch)
    ablauf = _mitschreiben(monkeypatch)
    server.einwerfen("INBOX", 2, "Zwei")

    _holen(weg, db, konto)

    assert ablauf == [
        ("regeln", ["Zwei"]),
        ("antworten", ["Zwei"]),
        ("meldung", ["Zwei"]),
        ("oberflaeche", []),
    ]


def test_der_ganze_weg_die_regel_greift_und_gemeldet_wird_was_danach_ungelesen_ist(
    klient, db, konto, monkeypatch, lesegeraet
):
    """Über die Route, mit einer echten Regel und einer echten Mitteilung. Die Regel liest den Rundbrief; liefe die
    Meldung vor ihr, ginge eine Sammelmeldung über zwei Mails hinaus."""
    from app.models import Benutzer
    from test_regeln import _regel

    server = _nach_dem_ersten_abgleich(db, konto, monkeypatch)
    _regel(
        db,
        db.get(Benutzer, konto.benutzer_id),
        [{"feld": "betreff", "vergleich": "enthaelt", "wert": "Rundbrief"}],
        [{"art": "gelesen"}],
    )
    server.einwerfen("INBOX", 2, "Rundbrief im Dezember")
    server.einwerfen("INBOX", 3, "Angebot")
    posteingang = _ordner(db, konto, "INBOX")

    antwort = klient.post(f"/api/konten/{konto.id}/ordner/{posteingang.id}/nachziehen")

    assert antwort.json() == {"gestartet": True}
    db.expire_all()
    gelesen = {n.betreff: n.gelesen for n in db.query(Nachricht).filter(Nachricht.uid > 1)}
    assert gelesen == {"Rundbrief im Dezember": True, "Angebot": False}
    assert server.ordner["INBOX"]["nachrichten"][2]["gelesen"] is True
    assert [meldung["text"] for meldung in lesegeraet()] == ["Angebot"]


def test_was_das_oeffnen_behandelt_hat_behandelt_der_takt_nicht_noch_einmal(db, konto, monkeypatch):
    server = _nach_dem_ersten_abgleich(db, konto, monkeypatch)
    ablauf = _mitschreiben(monkeypatch)
    server.einwerfen("INBOX", 2, "Zwei")

    _holen("oeffnen", db, konto)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert [was for was, betreffs in ablauf if betreffs == ["Zwei"]] == ["regeln", "antworten", "meldung"]


def test_das_oeffnen_behandelt_jede_runde_fuer_sich_und_jede_mail_einmal(db, konto, monkeypatch):
    """Kommt viel auf einmal, holt das Öffnen in mehreren Runden; keine Mail fällt dazwischen durch."""
    server = _nach_dem_ersten_abgleich(db, konto, monkeypatch)
    ablauf = _mitschreiben(monkeypatch)
    for uid in range(2, 7):
        server.einwerfen("INBOX", uid, f"Neu {uid}")
    monkeypatch.setattr(abgleich, "BLOCK", 2)
    monkeypatch.setattr(abgleich, "HINTERGRUND_RUNDE_SEKUNDEN", -1.0)

    _holen("oeffnen", db, konto)

    runden = [["Neu 2", "Neu 3"], ["Neu 4", "Neu 5"], ["Neu 6"]]
    assert [betreffs for was, betreffs in ablauf if was == "regeln"] == runden
    assert [betreffs for was, betreffs in ablauf if was == "meldung"] == runden


def test_im_eigenen_faden_wie_im_betrieb_und_erst_nach_dem_schloss(db, konto, monkeypatch):
    """Im Betrieb läuft das Öffnen im eigenen Faden. Regeln und Meldung kommen dort nach dem Schloss dran, nicht
    darunter: Eine Regel nimmt es selbst, und wer derweil klickt, soll nicht auf alle Regeln warten."""
    server = _nach_dem_ersten_abgleich(db, konto, monkeypatch)
    ablauf = _mitschreiben(monkeypatch)
    schreiber = abgleich._regeln_laufen_lassen  # noqa: SLF001
    unter_schloss = []

    def regeln(sitzung, postfach, kennungen):
        unter_schloss.append(abgleich.HALTER.haelt_hier(postfach.id))
        schreiber(sitzung, postfach, kennungen)

    monkeypatch.setattr(abgleich, "_regeln_laufen_lassen", regeln)
    server.einwerfen("INBOX", 2, "Zwei")
    monkeypatch.setattr(abgleich, "IM_FADEN", True)
    faeden = []
    echt_faden = threading.Thread

    def faden(target, **k):
        f = echt_faden(target=target, **k)
        faeden.append(f)
        return f

    monkeypatch.setattr(abgleich.threading, "Thread", faden)

    _holen("oeffnen", db, konto)
    faeden[0].join(10)

    assert not faeden[0].is_alive()
    assert unter_schloss == [False]
    assert [was for was, _betreffs in ablauf] == ["regeln", "antworten", "meldung", "oberflaeche"]


def test_auch_beim_oeffnen_bleibt_die_wiedervorlage_in_ruhe(db, konto, monkeypatch):
    """Was dort liegt, hat ein Mensch bewusst weggelegt, auch von einem anderen Gerät aus."""
    from app.services import wiedervorlage

    server = _nach_dem_ersten_abgleich(db, konto, monkeypatch, wiedervorlage.ORDNER_NAME, "Projekte")
    ablauf = _mitschreiben(monkeypatch)
    server.einwerfen(wiedervorlage.ORDNER_NAME, 2, "Weggelegt")
    server.einwerfen("Projekte", 2, "Einsortiert")

    _holen("oeffnen", db, konto, wiedervorlage.ORDNER_NAME)

    # Geholt ist sie, und die Liste lädt nach; sonst geschieht nichts.
    assert db.query(Nachricht).filter_by(betreff="Weggelegt").count() == 1
    assert ablauf == [("oberflaeche", [])]
    # Die Gegenprobe im gewöhnlichen Ordner daneben.
    _holen("oeffnen", db, konto, "Projekte")
    assert ("regeln", ["Einsortiert"]) in ablauf


@pytest.mark.parametrize("geoeffnet", ["INBOX", "Projekte"])
def test_ein_klick_vor_dem_ersten_abgleich_meldet_nichts_und_nimmt_ihm_die_marke_nicht(
    db, konto, monkeypatch, lesegeraet, geoeffnet
):
    """⚠️ Der erste Abgleich eines Postfachs meldet nichts, und das entscheidet er selbst. Fiele die Marke schon beim
    Klick in einen Unterordner, wäre der erste Abgleich danach eine Meldung über den ganzen Posteingang."""
    server = _welt(db, konto, monkeypatch, "Projekte")
    for uid in range(1, 4):
        server.einwerfen("INBOX", uid, f"Bestand {uid}")
    server.einwerfen("Projekte", 1, "Angebot")
    assert konto.erstabgleich_durch is False

    _holen("oeffnen", db, konto, geoeffnet)
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True)

    assert lesegeraet() == []
    assert db.query(Nachricht).count() == 4
    # Danach meldet neue Post wie immer.
    server.einwerfen("INBOX", 4, "Danach")
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert [meldung["text"] for meldung in lesegeraet()] == ["Danach"]


def test_ein_neues_postfach_wird_gleich_ganz_abgeglichen(monkeypatch):
    gestartet = []
    monkeypatch.setattr(abgleich, "IM_FADEN", True)
    monkeypatch.setattr(abgleich, "im_hintergrund", lambda k, **kw: gestartet.append((k, kw)) or True)

    abgleich.neues_postfach("p1")

    assert gestartet == [
        ("p1", {"nur_posteingang": False, "nur_geaenderte": True, "begrenzt": True})
    ]


def test_das_anlegen_eines_postfachs_stoesst_den_ersten_abgleich_an(klient, db, monkeypatch):
    """Über den echten Weg: ``POST /api/konten``."""
    from conftest import einrichten
    from app.services import konten as kontendienst
    from test_konten import _eingabe, _guter_befund

    einrichten(klient)
    monkeypatch.setattr(kontendienst, "pruefen", lambda daten, wo="", token="": _guter_befund())
    angestossen = []
    monkeypatch.setattr(abgleich, "neues_postfach", angestossen.append)

    antwort = klient.post("/api/konten", json=_eingabe("neu@example.com"))

    assert antwort.status_code == 201
    assert angestossen == [antwort.json()["id"]]


# --- Nachholen ohne Leerlauf (20.12.2026) ---------------------------------- #
#
# ⚠️ Bis 0.40.3 hieß „die nächste Runde macht weiter“ der nächste Takt: 30 s
# Arbeit, 90 s Warten, beim ersten Abgleich eines großen Postfachs 21 Minuten.


@pytest.fixture
def nachholen_frei(monkeypatch, takt_frei):  # noqa: ARG001
    monkeypatch.setattr(takt, "_unfertig", {})
    monkeypatch.setattr(takt, "NACHHOLEN_PAUSE_SEKUNDEN", 0.01)
    takt._wecken.clear()  # noqa: SLF001
    yield
    takt._wecken.clear()  # noqa: SLF001


def _zweites_postfach(db):
    from app.models import Benutzer

    person = db.query(Benutzer).one()
    return konten.anlegen(
        db,
        person,
        konten.Zugangsdaten(
            anzeigename="Zwei", adresse="zwei@example.org", imap_server="imap.example", imap_port=993,
            imap_sicherheit="ssl", imap_benutzer="zwei", imap_passwort="geheim", smtp_server="smtp.example",
            smtp_port=587, smtp_sicherheit="starttls", smtp_benutzer="zwei@example.org", smtp_passwort="geheim",
        ),
    )


def _unfertig(weiter_bei="Archiv", geholt=10, platz=False):
    return {"INBOX": abgleich.Runde(unfertig=True, nachgeholt=geholt, weiter_bei=weiter_bei, platz_gemacht=platz)}


def test_das_nachholen_nimmt_nur_die_unfertigen_und_alle_ordner(db, konto, monkeypatch, nachholen_frei):
    aufrufe = []
    noch = {"runden": 2}

    def merken(_db, k, nur_posteingang=False, **kw):
        aufrufe.append("blick" if kw.get("nur_geaenderte") else "posteingang")
        assert kw.get("bis") or nur_posteingang
        noch["runden"] -= 1
        return _unfertig() if noch["runden"] > 0 else {"INBOX": abgleich.Runde()}

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)
    takt.einmal()
    assert set(takt._unfertig) == {konto.id}  # noqa: SLF001
    takt.einmal(nachholen=True)
    assert aufrufe == ["blick", "blick"]
    assert takt._unfertig == {}  # noqa: SLF001
    # Nichts mehr unfertig: Das Nachholen fasst niemanden an.
    takt.einmal(nachholen=True)
    assert aufrufe == ["blick", "blick"]


def test_das_nachholen_macht_dort_weiter_wo_die_runde_aufhoerte(db, konto, monkeypatch, nachholen_frei):
    """Nicht wieder vorn: kein voller Posteingang je Durchgang."""
    ab = []

    def merken(_db, _k, **kw):
        ab.append(kw.get("ab"))
        return _unfertig("Archiv" if len(ab) == 1 else "Zuletzt")

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)
    takt.einmal()
    takt.einmal(nachholen=True)
    takt.einmal(nachholen=True)
    assert ab == [None, "Archiv", "Zuletzt"]


def test_ohne_fortschritt_hoert_das_nachholen_auf(db, konto, monkeypatch, nachholen_frei):
    """Hört jeder Durchgang vor demselben Ordner auf, ohne etwas zu holen: bis zum nächsten Takt nicht mehr."""
    aufrufe = []

    def merken(_db, _k, **kw):
        aufrufe.append(kw.get("ab"))
        return _unfertig("Archiv", geholt=0)

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)
    takt.einmal()
    assert set(takt._unfertig) == {konto.id}  # noqa: SLF001
    takt.einmal(nachholen=True)
    assert takt._unfertig == {}  # noqa: SLF001
    takt.einmal(nachholen=True)
    assert aufrufe == [None, "Archiv"]
    # Der gewöhnliche Takt fängt es wieder ein.
    takt.einmal()
    assert set(takt._unfertig) == {konto.id}  # noqa: SLF001


def test_nach_dem_platzmachen_erst_nach_einer_ruhe(db, konto, monkeypatch, nachholen_frei):
    """Sonst läse der Mailserver den Posteingang im Sekundenabstand, solange jemand klickt."""
    jetzt = {"t": 1000.0}
    monkeypatch.setattr(takt, "uhr", lambda: jetzt["t"])
    aufrufe = []

    def merken(_db, _k, **kw):
        aufrufe.append(kw.get("ab"))
        return _unfertig("Archiv", geholt=0, platz=True)

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)
    takt.einmal()
    jetzt["t"] += 1
    takt.einmal(nachholen=True)
    assert aufrufe == [None]
    assert not takt._nachholen_bereit(jetzt["t"])  # noqa: SLF001
    jetzt["t"] += takt.NACHHOLEN_RUHE_SEKUNDEN
    takt.einmal(nachholen=True)
    assert aufrufe == [None, "Archiv"]


def test_der_takt_wartet_nicht_bis_zum_naechsten_mal(db, konto, monkeypatch, nachholen_frei):
    """Die Schleife selbst: Nach einer unfertigen Runde geht es sofort weiter, bis alles da ist."""
    zeiten: list[tuple[str, float]] = []

    def einmal(nachholen=False):
        zeiten.append(("nachholen" if nachholen else "takt", time.monotonic()))
        if not nachholen:
            takt._unfertig[konto.id] = takt.Nachholen()  # noqa: SLF001
        elif len(zeiten) >= 4:
            takt._unfertig.pop(konto.id)  # noqa: SLF001
        return {}

    monkeypatch.setattr(takt, "einmal", einmal)
    faden = threading.Thread(target=takt._schleife, args=(0.2,), daemon=True)  # noqa: SLF001
    beginn = time.monotonic()
    faden.start()
    time.sleep(0.5)
    takt._halt.set()  # noqa: SLF001
    takt._wecken.set()  # noqa: SLF001
    faden.join(5)
    assert [a for a, _ in zeiten][:4] == ["takt", "nachholen", "nachholen", "nachholen"]
    assert zeiten[3][1] - beginn < 0.5


def test_der_gewoehnliche_takt_kommt_auch_beim_nachholen_dran(db, konto, monkeypatch, nachholen_frei):
    """Hört das Nachholen nie auf, läuft der Takt trotzdem zu seiner Zeit."""
    zeiten: list[tuple[str, float]] = []

    def einmal(nachholen=False):
        zeiten.append(("nachholen" if nachholen else "takt", time.monotonic()))
        takt._unfertig[konto.id] = takt.Nachholen()  # noqa: SLF001
        return {}

    monkeypatch.setattr(takt, "einmal", einmal)
    faden = threading.Thread(target=takt._schleife, args=(0.3,), daemon=True)  # noqa: SLF001
    beginn = time.monotonic()
    faden.start()
    time.sleep(1.1)
    takt._halt.set()  # noqa: SLF001
    takt._wecken.set()  # noqa: SLF001
    faden.join(5)
    gewoehnlich = [t - beginn for a, t in zeiten if a == "takt"]
    assert len(gewoehnlich) >= 3, zeiten
    assert "nachholen" in [a for a, _ in zeiten]


def test_nach_einer_langen_runde_ruht_der_takt_trotzdem(db, konto, monkeypatch, nachholen_frei):
    """Eine Runde länger als der Takt: Die nächste beginnt erst einen Takt nach ihrem Ende."""
    zeiten: list[tuple[float, float]] = []

    def einmal(nachholen=False):
        beginn = time.monotonic()
        time.sleep(0.4)
        zeiten.append((beginn, time.monotonic()))
        return {}

    monkeypatch.setattr(takt, "einmal", einmal)
    faden = threading.Thread(target=takt._schleife, args=(0.25,), daemon=True)  # noqa: SLF001
    faden.start()
    time.sleep(2.0)
    takt._halt.set()  # noqa: SLF001
    takt._wecken.set()  # noqa: SLF001
    faden.join(5)
    assert len(zeiten) >= 2, zeiten
    pausen = [b[0] - a[1] for a, b in zip(zeiten, zeiten[1:])]
    assert min(pausen) >= 0.2, pausen


def test_ein_scheiterndes_postfach_haelt_das_nachholen_der_anderen_nicht_auf(
    db, konto, monkeypatch, nachholen_frei
):
    zweites = _zweites_postfach(db)
    aufrufe = []

    def merken(_db, k, nur_posteingang=False, **kw):  # noqa: ARG001
        aufrufe.append(k.adresse)
        if k.id == konto.id:
            raise RuntimeError("klemmt")
        return _unfertig(f"Ordner {len(aufrufe)}")

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)
    takt._unfertig.update({konto.id: takt.Nachholen(), zweites.id: takt.Nachholen()})  # noqa: SLF001
    takt.einmal(nachholen=True)
    takt.einmal(nachholen=True)
    assert set(takt._unfertig) == {zweites.id}  # noqa: SLF001
    assert aufrufe.count("zwei@example.org") == 2
    assert aufrufe.count(konto.adresse) == 1


def test_der_abruf_der_app_merkt_nur_sein_postfach_vor(db, konto, monkeypatch, nachholen_frei):
    """Nicht eine Runde über alle Postfächer aller Benutzer."""
    zweites = _zweites_postfach(db)
    aufrufe = []

    def merken(_db, k, **kw):
        aufrufe.append((k.id, kw.get("ab")))
        return _unfertig("Archiv")

    monkeypatch.setattr(abgleich, "konto_abgleichen", merken)
    echt = threading.Thread
    faeden = []

    def faden(target, **k):
        f = echt(target=target, **k)
        faeden.append(f)
        return f

    monkeypatch.setattr(abgleich.threading, "Thread", faden)
    assert abgleich.im_hintergrund(konto.id, nur_posteingang=False, nur_geaenderte=True, begrenzt=True)
    faeden[0].join(10)
    assert takt._wecken.is_set()  # noqa: SLF001
    assert set(takt._unfertig) == {konto.id}  # noqa: SLF001
    aufrufe.clear()
    takt.einmal(nachholen=True)
    assert aufrufe == [(konto.id, "Archiv")]
    assert zweites.id not in takt._unfertig  # noqa: SLF001


def test_ruht_der_server_faellt_das_postfach_aus_dem_nachholen(db, konto, monkeypatch, nachholen_frei):
    """Kein Nachsehen im Sekundentakt, ob die Pause um ist: Das merkt der gewöhnliche Takt."""
    monkeypatch.setattr(anmeldewache, "von_selbst_faellig", lambda _k: False)
    aufrufe = []
    monkeypatch.setattr(abgleich, "konto_abgleichen", lambda *a, **k: aufrufe.append(1) or {})
    takt._unfertig[konto.id] = takt.Nachholen()  # noqa: SLF001
    takt.einmal(nachholen=True)
    assert aufrufe == []
    assert takt._unfertig == {}  # noqa: SLF001
    assert not takt._nachholen_bereit(takt.uhr())  # noqa: SLF001


def test_ein_besetztes_schloss_ruht_und_faellt_nach_ein_paar_versuchen_heraus(db, konto, monkeypatch, nachholen_frei):
    """Import und Export halten das Schloss Minuten: kein Versuch alle sechs Sekunden."""
    jetzt = {"t": 1000.0}
    monkeypatch.setattr(takt, "uhr", lambda: jetzt["t"])
    versuche = []

    def besetzt(*_a, **_k):
        versuche.append(1)
        raise abgleich.WartenFehler("postfach_beschaeftigt", sekunden=30)

    monkeypatch.setattr(abgleich, "konto_abgleichen", besetzt)
    takt._unfertig[konto.id] = takt.Nachholen(weiter_bei="Archiv")  # noqa: SLF001
    for runde in range(takt.NACHHOLEN_BESETZT_HOECHSTENS):
        takt.einmal(nachholen=True)
        takt.einmal(nachholen=True)  # in der Ruhe: kein Versuch
        assert len(versuche) == runde + 1
        jetzt["t"] += takt.NACHHOLEN_RUHE_SEKUNDEN
    assert len(versuche) == takt.NACHHOLEN_BESETZT_HOECHSTENS
    assert takt._unfertig == {}  # noqa: SLF001


def test_ab_einem_ordner_bleibt_der_posteingang_davor_zu(db, konto, monkeypatch):
    server = StatusServer()
    for pfad in ("INBOX", "Archiv", "Zuletzt"):
        server.anlegen(pfad)
        server.einwerfen(pfad, 1, f"Eins in {pfad}")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    abgleich.konto_abgleichen(db, konto)
    for pfad in ("INBOX", "Archiv", "Zuletzt"):
        server.einwerfen(pfad, 2, f"Zwei in {pfad}")
    server.geoeffnet.clear()
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() + 30, ab="Archiv")
    assert server.geoeffnet == ["Archiv", "Zuletzt"]
    # Einen Ordner, den es nicht mehr gibt: dann von vorn.
    server.geoeffnet.clear()
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() + 30, ab="Weg")
    assert server.geoeffnet[0] == "INBOX"


def _neue_post_nach_einem_abgleich(db, konto, monkeypatch):
    server = StatusServer()
    server.anlegen("INBOX")
    server.einwerfen("INBOX", 1, "Eins")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    abgleich.konto_abgleichen(db, konto)
    server.einwerfen("INBOX", 2, "Zwei")
    return server


def _fremd_halten(konto_id, sekunden):
    """Ein anderer Faden nimmt das Postfach und hält es ``sekunden`` lang."""
    haelt = threading.Event()

    def fremd():
        with abgleich.HALTER.schloss(konto_id):
            haelt.set()
            time.sleep(sekunden)

    faden = threading.Thread(target=fremd, daemon=True)
    faden.start()
    assert haelt.wait(5)
    return faden


def test_das_nachholen_gibt_ein_besetztes_postfach_nach_kurzer_frist_auf(db, konto, monkeypatch, nachholen_frei):
    """Der echte Weg: ``einmal`` wartet nicht die Takt-Frist auf ein Postfach, das jemand hält."""
    _neue_post_nach_einem_abgleich(db, konto, monkeypatch)
    monkeypatch.setattr(takt, "NACHHOLEN_SCHLOSS_FRIST", 0.2)
    takt._unfertig[konto.id] = takt.Nachholen()  # noqa: SLF001
    faden = _fremd_halten(konto.id, 2.0)
    beginn = time.monotonic()
    stand = takt.einmal(nachholen=True)
    dauer = time.monotonic() - beginn
    faden.join(5)
    assert stand["gescheitert"] == 1
    assert dauer < 1.5, dauer
    assert takt._unfertig[konto.id].besetzt == 1  # noqa: SLF001


def test_nach_einer_nachhol_runde_wartet_die_regel_wie_im_takt(db, konto, monkeypatch, nachholen_frei):
    """Was nach der Runde das Schloss neu nimmt, behält die Frist des Takts, nicht die kurze."""
    from app.services import regeln as regeldienst

    _neue_post_nach_einem_abgleich(db, konto, monkeypatch)
    monkeypatch.setattr(takt, "NACHHOLEN_SCHLOSS_FRIST", 0.1)
    takt._unfertig[konto.id] = takt.Nachholen()  # noqa: SLF001
    angewandt = []

    def anwenden(_db, _person, nachrichten):
        # Gleich nach der Runde nimmt jemand das Postfach, länger als die kurze Frist.
        faden = _fremd_halten(konto.id, 0.5)
        with abgleich.HALTER.schloss(konto.id):
            angewandt.extend(n.betreff for n in nachrichten)
        faden.join(5)

    monkeypatch.setattr(regeldienst, "anwenden", anwenden)
    takt.einmal(nachholen=True)
    assert angewandt == ["Zwei"]


def _zwei_ordner(db, konto, monkeypatch):
    server = StatusServer()
    for pfad in ("INBOX", "Archiv"):
        server.anlegen(pfad)
        server.einwerfen(pfad, 1, f"Eins in {pfad}")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    abgleich.konto_abgleichen(db, konto)
    for pfad in ("INBOX", "Archiv"):
        server.einwerfen(pfad, 2, f"Zwei in {pfad}")
    return server


def _nach_dem_posteingang(monkeypatch, danach):
    echt = abgleich.ordner_abgleichen

    def abgleichen(klient, db, konto, eintrag, **kw):
        runde = echt(klient, db, konto, eintrag, **kw)
        if eintrag.pfad == "INBOX":
            danach(konto)
        return runde

    monkeypatch.setattr(abgleich, "ordner_abgleichen", abgleichen)


def test_platz_zwischen_zwei_ordnern_zaehlt_als_platz_gemacht(db, konto, monkeypatch):
    """Was ``konto_abgleichen`` in ``Runde`` schreibt, wenn nach dem Posteingang jemand wartet."""
    _zwei_ordner(db, konto, monkeypatch)
    faeden = []

    def jemand_wartet(k):
        schloss = abgleich.HALTER.schloss(k.id)

        def warten():
            with abgleich.HALTER.schloss(k.id):
                pass

        faden = threading.Thread(target=warten, daemon=True)
        faden.start()
        faeden.append(faden)
        frist = time.monotonic() + 5
        while not schloss.wird_gewartet() and time.monotonic() < frist:
            time.sleep(0.01)

    _nach_dem_posteingang(monkeypatch, jemand_wartet)
    runden = abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() + 30)
    for faden in faeden:
        faden.join(5)
    assert runden["INBOX"].platz_gemacht
    assert runden["INBOX"].weiter_bei == "Archiv"
    assert "Archiv" not in runden


def test_an_der_zeitgrenze_zwischen_zwei_ordnern_geht_es_beim_naechsten_weiter(db, konto, monkeypatch):
    _zwei_ordner(db, konto, monkeypatch)
    bis = time.monotonic() + 30
    jetzt = {"t": None}
    echt_uhr = abgleich.time.monotonic

    def nach_der_grenze(_k):
        jetzt["t"] = bis + 1

    monkeypatch.setattr(abgleich.time, "monotonic", lambda: jetzt["t"] if jetzt["t"] is not None else echt_uhr())
    _nach_dem_posteingang(monkeypatch, nach_der_grenze)
    runden = abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=bis)
    assert runden["INBOX"].unfertig
    assert not runden["INBOX"].platz_gemacht
    assert runden["INBOX"].weiter_bei == "Archiv"


def test_ein_gescheiterter_nachhol_durchgang_ruht_bis_zum_takt(monkeypatch, nachholen_frei, caplog):
    """Wirft ``einmal(nachholen=True)`` als Ganzes, kommt der Durchgang nicht jede Pause wieder."""
    import logging

    aufrufe: list[bool] = []

    def scheitern(nachholen=False):
        aufrufe.append(nachholen)
        if nachholen:
            raise RuntimeError("database is locked")
        return {}

    monkeypatch.setattr(takt, "einmal", scheitern)
    takt._unfertig["postfach"] = takt.Nachholen()  # noqa: SLF001
    caplog.set_level(logging.WARNING, logger="nexmail.takt")
    faden = threading.Thread(target=takt._schleife, args=(1000,), daemon=True)  # noqa: SLF001
    faden.start()
    takt._wecken.set()  # noqa: SLF001
    time.sleep(0.3)
    takt._halt.set()  # noqa: SLF001
    takt._wecken.set()  # noqa: SLF001
    faden.join(5)
    zeilen = [r for r in caplog.records if "catch-up round failed" in r.getMessage()]
    assert aufrufe == [True]
    assert len(zeilen) == 1
    assert "postfach" in takt._unfertig  # noqa: SLF001 - der nächste Takt versucht es wieder


@pytest.mark.parametrize("schloss_frist", [None, 5.0])
def test_die_zeile_ueber_ein_besetztes_schloss_nennt_konto_abgleichen(db, konto, monkeypatch, caplog, schloss_frist):
    """Wer wartet und aufgibt, liest als Halter die Stelle in ``konto_abgleichen``, nicht die Hülle."""
    import logging

    server = StatusServer()
    server.anlegen("INBOX")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    drin, weiter = threading.Event(), threading.Event()
    echt = abgleich.ordner_abgleichen

    def haengen(*a, **kw):
        drin.set()
        weiter.wait(5)
        return echt(*a, **kw)

    monkeypatch.setattr(abgleich, "ordner_abgleichen", haengen)

    def runde():
        from app.db import SessionLocal

        with SessionLocal() as eigene:
            abgleich.konto_abgleichen(eigene, eigene.get(type(konto), konto.id), schloss_frist=schloss_frist)

    faden = threading.Thread(target=runde, daemon=True)
    faden.start()
    assert drin.wait(5)
    caplog.set_level(logging.INFO, logger="nexmail.abgleich")
    marke = abgleich.SCHLOSS_FRIST.set(0.05)
    try:
        with pytest.raises(abgleich.WartenFehler):
            with abgleich.HALTER.schloss(konto.id):
                pass
    finally:
        abgleich.SCHLOSS_FRIST.reset(marke)
        weiter.set()
        faden.join(5)
    zeilen = [r.getMessage() for r in caplog.records if "gave up on the mailbox lock" in r.getMessage()]
    assert len(zeilen) == 1
    assert "held by abgleich.py:" in zeilen[0]
    assert " konto_abgleichen " in zeilen[0], zeilen[0]


def test_die_schleife_dreht_nach_weckrufen_und_bei_ruhendem_eintrag_nicht_leer(monkeypatch, nachholen_frei):
    """Zählt, wie oft die Schleife nachsieht: fünf Weckrufe und ein Eintrag, der noch ruht."""
    runden: list[bool] = []
    monkeypatch.setattr(takt, "einmal", lambda nachholen=False: runden.append(nachholen) or {})
    gezaehlt = {"n": 0}
    echt = takt._naechstes_nachholen  # noqa: SLF001

    def zaehlen():
        gezaehlt["n"] += 1
        return echt()

    monkeypatch.setattr(takt, "_naechstes_nachholen", zaehlen)
    takt._unfertig["ruht"] = takt.Nachholen(nicht_vor=takt.uhr() + 1000)  # noqa: SLF001
    faden = threading.Thread(target=takt._schleife, args=(1000,), daemon=True)  # noqa: SLF001
    faden.start()
    for _ in range(5):
        time.sleep(0.05)
        takt._wecken.set()  # noqa: SLF001
    time.sleep(0.35)
    takt._halt.set()  # noqa: SLF001
    takt._wecken.set()  # noqa: SLF001
    faden.join(5)
    assert runden == []
    assert gezaehlt["n"] <= 8, gezaehlt["n"]


def test_nach_einem_gescheiterten_nehmen_gilt_wieder_die_frist_des_aufrufers():
    """Die kurze Frist gilt nur fürs Nehmen, auch wenn es scheitert."""
    k = "postfach-besetzt"
    haelt, los = threading.Event(), threading.Event()

    def fremd():
        with abgleich.HALTER.schloss(k):
            haelt.set()
            los.wait(5)

    faden = threading.Thread(target=fremd, daemon=True)
    faden.start()
    assert haelt.wait(5)
    aussen = abgleich.SCHLOSS_FRIST.set(30.0)
    try:
        with pytest.raises(abgleich.WartenFehler):
            with abgleich._schloss_nehmen(k, 0.05):  # noqa: SLF001
                pass
        assert abgleich.SCHLOSS_FRIST.get() == 30.0
    finally:
        abgleich.SCHLOSS_FRIST.reset(aussen)
        los.set()
        faden.join(5)


def test_ein_weckruf_vor_der_zeit_dreht_keine_gewoehnliche_runde(db, konto, monkeypatch, nachholen_frei):
    """Ohne Unfertiges weckt ``_wecken`` die Schleife, aber über alle Postfächer geht es erst zum Takt."""
    runden = []
    monkeypatch.setattr(takt, "einmal", lambda nachholen=False: runden.append(nachholen) or {})
    faden = threading.Thread(target=takt._schleife, args=(1000,), daemon=True)  # noqa: SLF001
    faden.start()
    for _ in range(5):
        time.sleep(0.05)
        takt._wecken.set()  # noqa: SLF001
    time.sleep(0.2)
    takt._halt.set()  # noqa: SLF001
    takt._wecken.set()  # noqa: SLF001
    faden.join(5)
    assert runden == []


@pytest.mark.parametrize("takt_an", [True, False])
def test_ein_klick_bekommt_das_schloss_binnen_eines_blocks(db, konto, monkeypatch, takt_an):
    """Eine begrenzte Runde macht nach jedem Block Platz, nicht erst nach dem Ordner.

    Nur, wenn der Takt läuft und den Rest nachholt; ohne Takt läuft der Ordner zu Ende.
    """
    from app.models import Nachricht

    monkeypatch.setattr(takt, "laeuft", lambda: takt_an)
    server = StatusServer()
    server.anlegen("INBOX")
    for uid in range(1, abgleich.BLOCK * 6 + 1):
        server.einwerfen("INBOX", uid, f"Mail {uid}")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    echt = server.fetch
    erster_block = threading.Event()

    def langsam(uids, felder):
        if len(uids) > 1:
            erster_block.set()
            time.sleep(0.3)
        return echt(uids, felder)

    monkeypatch.setattr(server, "fetch", langsam)
    ergebnis = {}

    def runde():
        from app.db import SessionLocal

        with SessionLocal() as eigene:
            k = eigene.get(type(konto), konto.id)
            ergebnis.update(abgleich.konto_abgleichen(eigene, k, nur_geaenderte=True, bis=time.monotonic() + 30))

    faden = threading.Thread(target=runde)
    faden.start()
    assert erster_block.wait(10)
    beginn = time.monotonic()
    with abgleich.HALTER.schloss(konto.id):
        gewartet = time.monotonic() - beginn
    faden.join(10)
    if takt_an:
        assert gewartet < 1.0, gewartet
        assert ergebnis["INBOX"].platz_gemacht
        assert ergebnis["INBOX"].weiter_bei == "INBOX"
    else:
        assert not ergebnis["INBOX"].platz_gemacht
        assert not ergebnis["INBOX"].unfertig
        db.expire_all()
        assert db.query(Nachricht).count() == abgleich.BLOCK * 6


def test_das_oeffnen_eines_ordners_macht_nicht_nach_jedem_block_platz(db, konto, monkeypatch):
    """Wie vor dem Nachholen: Seine Runden sind als ganze Runden gezählt, Platz gibt es dazwischen."""
    from app.models import Nachricht, Ordner

    server = StatusServer()
    server.anlegen("INBOX")
    server.anlegen("Archiv")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    abgleich.konto_abgleichen(db, konto)
    for uid in range(1, abgleich.BLOCK * 3 + 1):
        server.einwerfen("Archiv", uid, f"Mail {uid}")
    archiv = db.query(Ordner).filter_by(konto_id=konto.id, pfad="Archiv").one()
    echt = server.fetch
    erster_block = threading.Event()

    def langsam(uids, felder):
        if len(uids) > 1:
            erster_block.set()
            time.sleep(0.2)
        return echt(uids, felder)

    monkeypatch.setattr(server, "fetch", langsam)
    monkeypatch.setattr(abgleich, "ORDNER_OEFFNEN_RUNDEN", 1)
    monkeypatch.setattr(abgleich, "IM_FADEN", True)  # sonst liefe es gleich, ohne Wartenden
    faeden = []
    echt_faden = threading.Thread

    def faden(target, **k):
        f = echt_faden(target=target, **k)
        faeden.append(f)
        return f

    monkeypatch.setattr(abgleich.threading, "Thread", faden)
    assert abgleich.ordner_nachziehen(konto.id, archiv.id)
    assert erster_block.wait(10)
    from app.db import SessionLocal

    with abgleich.HALTER.schloss(konto.id), SessionLocal() as eigene:
        da = eigene.query(Nachricht).filter_by(ordner_id=archiv.id).count()
    for f in faeden:
        f.join(10)
    assert len(faeden) == 1
    assert da == abgleich.BLOCK * 3


# --- Der Takt überspringt einen unveränderten Posteingang (20.12.2026) ------ #


class ModseqServer(StatusServer):
    """Mit ``CONDSTORE``: Jede Änderung hebt ``HIGHESTMODSEQ``, wie bei Dovecot."""

    def __init__(self, condstore=True):
        super().__init__()
        self.condstore = condstore
        self.modseq = 1
        self.befehle: list[str] = []

    def has_capability(self, name):
        return self.condstore and name == "CONDSTORE"

    def aendern(self):
        self.modseq += 1

    def folder_status(self, pfad, felder):
        self.befehle.append("STATUS")
        stand = super().folder_status(pfad, felder)
        if b"HIGHESTMODSEQ" in felder:
            if not self.condstore:
                from imapclient.exceptions import IMAPClientError

                raise IMAPClientError("STATUS failed")
            stand[b"HIGHESTMODSEQ"] = self.modseq
        return stand

    def select_folder(self, pfad, readonly=False):
        self.befehle.append("SELECT")
        return super().select_folder(pfad, readonly)


@pytest.fixture
def modseq(db, konto, monkeypatch):
    monkeypatch.setattr(abgleich, "_STAND_VOR_ABGLEICH", {})
    server = ModseqServer()
    server.anlegen("INBOX")
    server.einwerfen("INBOX", 1, "Eins")
    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    server.befehle.clear()
    return server


def _inbox_geoeffnet(server) -> int:
    return server.befehle.count("SELECT")


def test_ein_unveraenderter_posteingang_wird_im_takt_nicht_geoeffnet(db, konto, modseq):
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert modseq.befehle == ["STATUS", "STATUS"]


def test_neue_post_wird_trotzdem_gleich_geholt(db, konto, modseq):
    modseq.einwerfen("INBOX", 2, "Zwei")
    modseq.aendern()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert db.query(Nachricht).filter_by(betreff="Zwei").count() == 1


def test_ein_faehnchen_vom_telefon_kommt_mit_der_naechsten_runde(db, konto, modseq):
    """Weder ``MESSAGES`` noch ``UNSEEN`` ändern sich: Nur ``HIGHESTMODSEQ`` verrät es."""
    modseq.ordner["INBOX"]["nachrichten"][1]["markiert"] = True
    modseq.aendern()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert db.query(Nachricht).filter_by(betreff="Eins").one().markiert is True


def test_was_waehrend_des_abgleichs_geschah_kommt_in_der_runde_danach(db, konto, modseq, monkeypatch):
    """Gemerkt wird der Stand von VOR dem Abgleich."""
    modseq.aendern()
    echt = modseq.search

    def mittendrin(kriterien):
        modseq.ordner["INBOX"]["nachrichten"][1]["markiert"] = True
        modseq.aendern()
        return echt(kriterien)

    monkeypatch.setattr(modseq, "search", mittendrin)
    monkeypatch.setattr(abgleich, "FLAGS_FENSTER", 0)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    monkeypatch.setattr(modseq, "search", echt)
    monkeypatch.setattr(abgleich, "FLAGS_FENSTER", 500)
    modseq.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _inbox_geoeffnet(modseq) == 1
    assert db.query(Nachricht).filter_by(betreff="Eins").one().markiert is True


def test_ohne_condstore_gleicht_der_takt_jedes_mal_ab(db, konto, modseq):
    modseq.condstore = False
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _inbox_geoeffnet(modseq) == 2
    assert "STATUS" not in modseq.befehle


def test_highestmodseq_null_ist_kein_beweis(db, konto, modseq):
    """RFC 7162: 0 heißt, der Ordner hat keine dauerhaften Mod-Sequenzen; ein Fähnchen hebt ihn nicht."""
    modseq.modseq = 0
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _inbox_geoeffnet(modseq) == 2


def test_eine_falsche_zahl_hier_gleicht_trotzdem_ab(db, konto, modseq):
    """Der Server änderte nichts, aber hier steht etwas anderes (ein ``STORE`` ging schief)."""
    zeile = db.query(Nachricht).filter_by(betreff="Eins").one()
    zeile.gelesen = True
    ordner = _ordner(db, konto, "INBOX")
    ordner.ungelesen = 0
    db.commit()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _inbox_geoeffnet(modseq) == 1
    db.refresh(zeile)
    assert zeile.gelesen is False


def test_nach_einer_unfertigen_runde_gleicht_die_naechste_ab(db, konto, modseq, monkeypatch):
    for uid in range(2, 6):
        modseq.einwerfen("INBOX", uid, f"Mail {uid}")
    modseq.aendern()
    monkeypatch.setattr(abgleich, "BLOCK", 1)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True, bis=time.monotonic() - 1)
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _inbox_geoeffnet(modseq) == 2


def test_ein_gescheiterter_abgleich_merkt_sich_nichts(db, konto, modseq, monkeypatch):
    modseq.aendern()
    echt = abgleich.ordner_abgleichen
    monkeypatch.setattr(abgleich, "ordner_abgleichen", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("klemmt")))
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    monkeypatch.setattr(abgleich, "ordner_abgleichen", echt)
    modseq.befehle.clear()
    abgleich.konto_abgleichen(db, konto, nur_posteingang=True)
    assert _inbox_geoeffnet(modseq) == 1


def test_der_blick_ueber_alle_ordner_oeffnet_den_posteingang_immer(db, konto, modseq):
    """Er kommt alle fünf Minuten und ist die Grenze für alles, was ``STATUS`` nicht sieht."""
    abgleich.konto_abgleichen(db, konto, nur_geaenderte=True, bis=time.monotonic() + 30)
    abgleich.konto_abgleichen(db, konto)
    assert _inbox_geoeffnet(modseq) == 2
