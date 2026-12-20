"""Die Texte der neuesten Mails vorladen (15.12.2026).

Anlass: Das Öffnen einer Mail dauerte manchmal mehrere Sekunden. Der Text
kam erst beim ersten Öffnen, über eine eigene Verbindung, und vorher wartete
das Öffnen auf das Schloss des Postfachs, solange ein Abgleich lief.

Jetzt holt der Server die Texte nach jedem Abgleich im Hintergrund, und das
Öffnen liest sie aus der eigenen Datenbank. Geprüft wird hier, was geholt
wird, was nicht, und dass das Vorladen jedem Platz macht, der wartet.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import pytest

from app.models import Nachricht, Ordner
from app.services import abgleich, vorladen
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture
from test_ordner_im_takt import StatusServer


def _mail(betreff: str) -> bytes:
    m = EmailMessage()
    m["Subject"] = betreff
    m["From"] = "anja@example.com"
    kennung = "".join(z for z in betreff if z.isascii() and z.isalnum()) or "mail"
    m["Message-ID"] = f"<{kennung}@example.com>"
    m.set_content(f"Der Text von {betreff}.")
    return m.as_bytes()


def _jetzt(tage: float = 0) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=tage)


class Zaehlserver(StatusServer):
    """Merkt sich, welche UIDs ganz geholt wurden (``BODY.PEEK[]``)."""

    def __init__(self):
        super().__init__()
        self.ganz: list[tuple[str, int]] = []
        self.anmeldungen = 0

    def fetch(self, uids, felder):
        if any(str(f) == "BODY.PEEK[]" for f in felder):
            self.ganz.extend((self._aktuell, u) for u in uids)
        return super().fetch(uids, felder)


@pytest.fixture
def an(monkeypatch):
    monkeypatch.setattr(vorladen, "AN", True)


def _welt(db, konto, monkeypatch, *ordner: tuple[str, str]) -> Zaehlserver:
    server = Zaehlserver()
    server.anlegen("INBOX")
    for pfad, rolle in ordner:
        server.anlegen(pfad)
        db.add(Ordner(konto_id=konto.id, pfad=pfad, name=pfad, rolle=rolle))
    db.commit()
    db.refresh(konto)

    def verbinden(*_a, **_k):
        server.anmeldungen += 1
        return server

    monkeypatch.setattr(abgleich.imapdienst, "verbinden", verbinden)
    return server


def _einwerfen(server, pfad, uid, betreff, tage=0.0):
    server.einwerfen(pfad, uid, betreff, roh=_mail(betreff), datum=_jetzt(tage))


def _geholt(db) -> set[str]:
    db.expire_all()
    return {n.betreff for n in db.query(Nachricht).all() if n.koerper_geholt is not None}


# --- Was nach dem Abgleich schon da ist ----------------------------------- #


def test_nach_dem_abgleich_ist_der_text_neuer_mails_schon_da(db, konto, monkeypatch, an):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Erste")
    _einwerfen(server, "INBOX", 2, "Zweite")

    abgleich.konto_abgleichen(db, konto)

    assert _geholt(db) == {"Erste", "Zweite"}
    zeile = db.query(Nachricht).filter_by(betreff="Erste").one()
    assert "Der Text von Erste." in zeile.koerper_text


def test_eine_vorgeladene_mail_oeffnet_ohne_den_mailserver(klient, db, konto, monkeypatch, an):
    """Der Kern des Ganzen: Öffnen fragt den Mailserver nicht mehr."""
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Sofort da")
    abgleich.konto_abgleichen(db, konto)

    def kein_server(*_a, **_k):
        raise AssertionError("Öffnen hat den Mailserver gefragt")

    monkeypatch.setattr(abgleich.imapdienst, "verbinden", kein_server)
    kennung = db.query(Nachricht).one().id

    voll = klient.get(f"/api/nachrichten/{kennung}")

    assert voll.status_code == 200
    assert "Der Text von Sofort da." in voll.json()["text"]


def test_vorladen_setzt_nichts_gelesen(db, konto, monkeypatch, an):
    """Gelesen ist eine Mail nach zwei Sekunden im Lesebereich, nicht vorher."""
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Ungelesen")

    abgleich.konto_abgleichen(db, konto)

    assert _geholt(db) == {"Ungelesen"}
    assert db.query(Nachricht).one().gelesen is False
    assert server.ordner["INBOX"]["nachrichten"][1]["gelesen"] is False


def test_ausgeschaltet_holt_der_abgleich_keine_texte(db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Nur Kopf")

    abgleich.konto_abgleichen(db, konto)

    assert _geholt(db) == set()
    assert server.ganz == []


# --- Was geholt wird und was nicht ---------------------------------------- #


def test_zu_grosse_mails_holt_erst_das_oeffnen(db, konto, monkeypatch, an):
    # Der Doppelgänger meldet jede Mail mit 4096 Bytes.
    monkeypatch.setattr(vorladen, "MAX_GROESSE", 4095)
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Groß")

    abgleich.konto_abgleichen(db, konto)

    assert _geholt(db) == set()
    assert server.ganz == []


def test_im_posteingang_nur_die_neuesten(db, konto, monkeypatch, an):
    monkeypatch.setattr(vorladen, "POSTEINGANG_ANZAHL", 2)
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Uralt", tage=400)
    _einwerfen(server, "INBOX", 2, "Alt", tage=30)
    _einwerfen(server, "INBOX", 3, "Gestern", tage=1)
    _einwerfen(server, "INBOX", 4, "Heute")

    abgleich.konto_abgleichen(db, konto)

    assert _geholt(db) == {"Gestern", "Heute"}


def test_die_neueste_kommt_zuerst(db, konto, monkeypatch, an):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Alt", tage=3)
    _einwerfen(server, "INBOX", 2, "Neu")
    _einwerfen(server, "INBOX", 3, "Mittel", tage=1)

    abgleich.konto_abgleichen(db, konto)

    assert server.ganz == [("INBOX", 2), ("INBOX", 3), ("INBOX", 1)]


def test_andere_ordner_nur_die_juengsten_tage_und_nie_papierkorb_oder_spam(
    db, konto, monkeypatch, an
):
    server = _welt(
        db,
        konto,
        monkeypatch,
        ("Projekte", "eigen"),
        ("Trash", "papierkorb"),
        ("Junk", "junk"),
    )
    _einwerfen(server, "Projekte", 1, "Projekt neu", tage=1)
    _einwerfen(server, "Projekte", 2, "Projekt alt", tage=vorladen.TAGE + 3)
    _einwerfen(server, "Trash", 1, "Weggeworfen")
    _einwerfen(server, "Junk", 1, "Spam")

    abgleich.konto_abgleichen(db, konto)

    assert _geholt(db) == {"Projekt neu"}


def test_der_ordner_wird_nur_einmal_gewaehlt(db, konto, monkeypatch, an):
    """Drei Mails aus demselben Ordner kosten ein SELECT, nicht drei."""
    server = _welt(db, konto, monkeypatch)
    for uid in (1, 2, 3):
        _einwerfen(server, "INBOX", uid, f"Mail {uid}", tage=uid)
    abgleich.konto_abgleichen(db, konto)
    for n in db.query(Nachricht).all():
        n.koerper_geholt = None
    db.commit()
    server.geoeffnet.clear()

    assert vorladen.runde(db, konto) == 3
    assert server.geoeffnet == ["INBOX"]


def test_ein_datenbankfehler_beendet_die_runde_und_merkt_keine_mail(db, konto, monkeypatch, an):
    """„database is locked“ ist kein Fehler der Mail: Er träfe jede weitere genauso."""
    from sqlalchemy.exc import OperationalError

    server = _welt(db, konto, monkeypatch)
    for uid in (1, 2, 3):
        _einwerfen(server, "INBOX", uid, f"Mail {uid}", tage=uid)
    abgleich.konto_abgleichen(db, konto)
    for n in db.query(Nachricht).all():
        n.koerper_geholt = None
    db.commit()
    versuche = []

    def gesperrt(_db, _nachricht, _roh):
        versuche.append(1)
        raise OperationalError("UPDATE nachricht", {}, Exception("database is locked"))

    monkeypatch.setattr(abgleich, "koerper_ablegen", gesperrt)
    monkeypatch.setattr(vorladen, "_gescheitert", set())
    with pytest.raises(OperationalError):
        vorladen.runde(db, konto)
    assert versuche == [1]
    assert vorladen._gescheitert == set()  # noqa: SLF001


def test_eine_mail_die_sich_nicht_zerlegen_laesst_haelt_die_uebrigen_nicht_auf(
    db, konto, monkeypatch, an
):
    """Die Leitung ist heil: Nur die eine Mail bleibt liegen, die anderen kommen."""
    server = _welt(db, konto, monkeypatch)
    for uid in (1, 2, 3):
        _einwerfen(server, "INBOX", uid, f"Mail {uid}", tage=uid)
    abgleich.konto_abgleichen(db, konto)
    for n in db.query(Nachricht).all():
        n.koerper_geholt = None
    db.commit()
    echt = abgleich.mime.zerlegen

    def zerlegen(roh):
        if b"Mail 1" in roh:
            raise ValueError("kaputter Kopf")
        return echt(roh)

    monkeypatch.setattr(abgleich.mime, "zerlegen", zerlegen)
    monkeypatch.setattr(vorladen, "_gescheitert", set())
    server.ganz.clear()

    assert vorladen.runde(db, konto) == 2
    assert _geholt(db) == {"Mail 2", "Mail 3"}
    # Die neueste zuerst, und nach ihr ging es weiter.
    assert [u for _, u in server.ganz] == [1, 2, 3]
    # Beim nächsten Mal wird die kaputte nicht wieder gefragt.
    server.ganz.clear()
    assert vorladen.runde(db, konto) == 0
    assert server.ganz == []


def test_ein_abgebrochener_abruf_beendet_die_runde(db, konto, monkeypatch, an):
    """Dann kann die Leitung Reste tragen: Kein weiterer Befehl auf ihr."""
    server = _welt(db, konto, monkeypatch)
    for uid in (1, 2, 3):
        _einwerfen(server, "INBOX", uid, f"Mail {uid}", tage=uid)
    abgleich.konto_abgleichen(db, konto)
    for n in db.query(Nachricht).all():
        n.koerper_geholt = None
    db.commit()
    echt = server.fetch

    def fetch(uids, felder):
        if any(str(f) == "BODY.PEEK[]" for f in felder) and 1 in uids:
            server.ganz.append(("INBOX", 1))
            raise abgleich.imapdienst.imaplib.IMAP4.abort("socket error: EOF")
        return echt(uids, felder)

    monkeypatch.setattr(server, "fetch", fetch)
    monkeypatch.setattr(vorladen, "_gescheitert", set())
    server.ganz.clear()

    assert vorladen.runde(db, konto) == 0
    assert server.ganz == [("INBOX", 1)]


def test_eine_mail_ohne_inhalt_wird_nicht_in_jeder_runde_wieder_gefragt(
    db, konto, monkeypatch, an
):
    server = _welt(db, konto, monkeypatch)
    server.einwerfen("INBOX", 1, "Leer", datum=_jetzt())  # kein ``roh``

    abgleich.konto_abgleichen(db, konto)
    abgleich.konto_abgleichen(db, konto)

    assert server.ganz == [("INBOX", 1)]
    assert _geholt(db) == set()


def test_nichts_zu_holen_heisst_keine_anmeldung(db, konto, monkeypatch, an):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Schon da")
    abgleich.konto_abgleichen(db, konto)
    server.anmeldungen = 0

    assert vorladen.runde(db, konto) == 0
    assert server.anmeldungen == 0


def test_hoert_an_der_zeitgrenze_auf(db, konto, monkeypatch, an):
    monkeypatch.setattr(vorladen, "SEKUNDEN", 0.0)
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Eins")

    abgleich.konto_abgleichen(db, konto)

    assert server.ganz == []


# --- Wer Zeit hat, macht Platz -------------------------------------------- #


def test_das_schloss_weiss_dass_jemand_wartet():
    schloss = abgleich.Kontoschloss()
    angefangen = threading.Event()
    drin = threading.Event()

    def warten():
        angefangen.set()
        with schloss:
            drin.set()

    with schloss:
        assert schloss.wird_gewartet() is False
        faden = threading.Thread(target=warten)
        faden.start()
        angefangen.wait(2)
        ende = time.monotonic() + 2
        while not schloss.wird_gewartet() and time.monotonic() < ende:
            time.sleep(0.01)
        assert schloss.wird_gewartet() is True
    assert drin.wait(2)
    faden.join(2)
    assert schloss.wird_gewartet() is False


def test_wer_aufgibt_zaehlt_danach_nicht_mehr_als_wartend():
    schloss = abgleich.Kontoschloss()
    token = abgleich.SCHLOSS_FRIST.set(0.05)
    try:
        assert schloss.wenn_frei() is True
        with pytest.raises(abgleich.WartenFehler):
            with schloss:
                pass
        assert schloss.wird_gewartet() is False
    finally:
        schloss.__exit__(None, None, None)
        abgleich.SCHLOSS_FRIST.reset(token)


def test_ein_belegtes_postfach_laesst_das_vorladen_aus(db, konto, monkeypatch, an):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Später")
    abgleich.konto_abgleichen(db, konto)
    for n in db.query(Nachricht).all():
        n.koerper_geholt = None
    db.commit()
    server.anmeldungen = 0

    schloss = abgleich.HALTER.schloss(konto.id)
    assert schloss.wenn_frei()
    try:
        assert vorladen.runde(db, konto) == 0
        # Und es stellt sich nicht an: Sonst machte der Abgleich ihm Platz.
        assert schloss.wird_gewartet() is False
    finally:
        schloss.__exit__(None, None, None)
    assert server.anmeldungen == 0


def test_wartet_jemand_hoert_das_vorladen_nach_der_laufenden_mail_auf(
    db, konto, monkeypatch, an
):
    server = _welt(db, konto, monkeypatch)
    for uid in (1, 2, 3):
        _einwerfen(server, "INBOX", uid, f"Mail {uid}", tage=uid)
    abgleich.konto_abgleichen(db, konto)
    for n in db.query(Nachricht).all():
        n.koerper_geholt = None
    db.commit()
    server.ganz.clear()

    # Nach der ersten Mail wartet jemand (das Öffnen einer anderen).
    echt = server.fetch

    def fetch(uids, felder):
        antwort = echt(uids, felder)
        if any(str(f) == "BODY.PEEK[]" for f in felder):
            monkeypatch.setattr(abgleich.Kontoschloss, "wird_gewartet", lambda self: True)
        return antwort

    server.fetch = fetch

    assert vorladen.runde(db, konto) == 1
    assert server.ganz == [("INBOX", 1)]


def test_eine_begrenzte_runde_macht_nach_dem_posteingang_platz(db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch, ("Projekte", "eigen"))
    _einwerfen(server, "INBOX", 1, "Hallo")
    _einwerfen(server, "Projekte", 1, "Später")
    monkeypatch.setattr(abgleich.Kontoschloss, "wird_gewartet", lambda self: True)

    runden = abgleich.konto_abgleichen(
        db, konto, nur_geaenderte=True, bis=time.monotonic() + 30
    )

    assert list(runden) == ["INBOX"]
    assert runden["INBOX"].unfertig is True
    assert "Projekte" not in server.geoeffnet


def test_ohne_grenze_macht_der_abgleich_keinen_platz(db, konto, monkeypatch):
    """„Aktualisieren“ wartet jemand ab; das geht ganz durch."""
    server = _welt(db, konto, monkeypatch, ("Projekte", "eigen"))
    _einwerfen(server, "INBOX", 1, "Hallo")
    _einwerfen(server, "Projekte", 1, "Auch")
    monkeypatch.setattr(abgleich.Kontoschloss, "wird_gewartet", lambda self: True)

    runden = abgleich.konto_abgleichen(db, konto)

    assert set(runden) == {"INBOX", "Projekte"}


# --- Öffnen und Vorladen zugleich ----------------------------------------- #


def test_hat_das_vorladen_die_mail_waehrend_des_wartens_geholt_holt_das_oeffnen_nicht_noch_einmal(
    klient, db, konto, monkeypatch
):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Zugleich")
    abgleich.konto_abgleichen(db, konto)
    kennung = db.query(Nachricht).one().id
    server.ganz.clear()

    # Während das Öffnen auf das Schloss wartet, holt das Vorladen die Mail.
    echt = abgleich.HALTER.schloss

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            from app.db import SessionLocal

            with SessionLocal() as andere:
                abgleich.koerper_holen(server, andere, andere.get(Nachricht, kennung))
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)

    voll = klient.get(f"/api/nachrichten/{kennung}")

    assert voll.status_code == 200
    assert "Der Text von Zugleich." in voll.json()["text"]
    assert server.ganz == [("INBOX", 1)]


def _wegnehmen(kennung: int) -> None:
    """Die Zeile so entfernen wie der Abgleich: von außen, an der Sitzung vorbei."""
    from sqlalchemy import delete

    from app.db import SessionLocal

    with SessionLocal() as andere:
        andere.execute(delete(Nachricht).where(Nachricht.id == kennung))
        andere.commit()


def test_verschwindet_die_mail_waehrend_des_wartens_aufs_schloss_ist_sie_404(
    klient, db, konto, monkeypatch
):
    """Der Abgleich hat sie entfernt, während das Öffnen anstand."""
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Gleich weg", tage=900)
    abgleich.konto_abgleichen(db, konto)
    kennung = db.query(Nachricht).one().id
    echt = abgleich.HALTER.schloss

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            _wegnehmen(kennung)
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)

    assert klient.get(f"/api/nachrichten/{kennung}").status_code == 404


def test_verschwindet_die_mail_waehrend_des_abrufs_ist_sie_404(klient, db, konto, monkeypatch):
    """Dasselbe, während der Mailserver den Text liefert: nichts wird halb abgelegt."""
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Unterwegs weg", tage=900)
    abgleich.konto_abgleichen(db, konto)
    kennung = db.query(Nachricht).one().id
    echt = server.fetch

    def fetch(uids, felder):
        antwort = echt(uids, felder)
        if any(str(f) == "BODY.PEEK[]" for f in felder):
            _wegnehmen(kennung)
        return antwort

    monkeypatch.setattr(server, "fetch", fetch)

    assert klient.get(f"/api/nachrichten/{kennung}").status_code == 404
    db.expire_all()
    assert db.query(Nachricht).count() == 0


# --- Die nächste Mail vorausladen (die Oberfläche fragt) ------------------ #


def test_die_oberflaeche_kann_eine_mail_vorausladen(klient, db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Die nächste", tage=900)
    abgleich.konto_abgleichen(db, konto)
    kennung = db.query(Nachricht).one().id

    erst = klient.post(f"/api/nachrichten/{kennung}/vorladen")
    dann = klient.post(f"/api/nachrichten/{kennung}/vorladen")

    assert erst.status_code == 202
    assert erst.json() == {"gestartet": True}
    assert dann.json() == {"gestartet": False}
    assert _geholt(db) == {"Die nächste"}


def test_vorausladen_haelt_die_groessengrenze(klient, db, konto, monkeypatch):
    server = _welt(db, konto, monkeypatch)
    _einwerfen(server, "INBOX", 1, "Riesig")
    abgleich.konto_abgleichen(db, konto)
    monkeypatch.setattr(vorladen, "MAX_GROESSE", 10)
    kennung = db.query(Nachricht).one().id

    antwort = klient.post(f"/api/nachrichten/{kennung}/vorladen")

    assert antwort.json() == {"gestartet": False}
    assert server.ganz == []


def test_eine_fremde_oder_unbekannte_mail_ist_404(klient, db, konto, monkeypatch):
    _welt(db, konto, monkeypatch)
    assert klient.post("/api/nachrichten/999999/vorladen").status_code == 404
