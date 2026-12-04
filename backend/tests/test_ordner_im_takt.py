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

import time

import pytest

from app.models import Nachricht, Ordner
from app.services import abgleich, anmeldewache, takt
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
