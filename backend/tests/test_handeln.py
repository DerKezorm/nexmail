"""Verschieben, archivieren, löschen — und zurücknehmen.

⚠️ **Jeder Test hier prüft, dass der Server es auch erfahren hat.** Eine
Anwendung, die eine Mail nur lokal wegräumt, macht ihrem Besitzer etwas vor:
Auf dem Telefon liegt sie weiter im Posteingang, und beim nächsten Abgleich
springt sie hier zurück.
"""

from __future__ import annotations

import pytest

from app.models import Nachricht, Ordner, utcnow
from app.services import abgleich, handeln
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture


class Server(FalscherServer):
    """Der Doppelgänger, jetzt auch mit Schreibbefehlen."""

    def __init__(self, kann_move: bool = True):
        super().__init__()
        self.kann_move = kann_move
        self.protokoll: list[str] = []

    def capabilities(self):
        grund = [b"IMAP4REV1", b"IDLE", b"UIDPLUS"]
        return grund + ([b"MOVE"] if self.kann_move else [])

    def move(self, uids, ziel):
        self.protokoll.append(f"MOVE {sorted(uids)} -> {ziel}")
        self._umhaengen(uids, ziel)

    def copy(self, uids, ziel):
        self.protokoll.append(f"COPY {sorted(uids)} -> {ziel}")
        for uid in uids:
            eintrag = self.ordner[self._aktuell]["nachrichten"][uid]
            neue = max(self.ordner[ziel]["nachrichten"] or [0]) + 1
            self.ordner[ziel]["nachrichten"][neue] = dict(eintrag)

    def add_flags(self, uids, flags):
        self.protokoll.append(f"STORE +{[f.decode() for f in flags]} {sorted(uids)}")
        for uid in uids:
            if rb"\Deleted" in flags:
                self.ordner[self._aktuell]["nachrichten"][uid]["geloescht"] = True

    def remove_flags(self, uids, flags):  # noqa: ARG002
        self.protokoll.append("STORE -")

    def uid_expunge(self, uids):
        self.protokoll.append(f"UID EXPUNGE {sorted(uids)}")
        for uid in uids:
            self.ordner[self._aktuell]["nachrichten"].pop(uid, None)

    def expunge(self):
        self.protokoll.append("EXPUNGE (blank)")
        weg = [
            uid
            for uid, e in self.ordner[self._aktuell]["nachrichten"].items()
            if e.get("geloescht")
        ]
        for uid in weg:
            del self.ordner[self._aktuell]["nachrichten"][uid]

    def _umhaengen(self, uids, ziel):
        for uid in uids:
            eintrag = self.ordner[self._aktuell]["nachrichten"].pop(uid)
            neue = max(self.ordner[ziel]["nachrichten"] or [0]) + 1
            self.ordner[ziel]["nachrichten"][neue] = eintrag

    def search(self, kriterien):
        if kriterien and kriterien[0] == "HEADER":
            gesucht = kriterien[2]
            # ⚠️ Wie ein echter Server: ``SEARCH HEADER`` ist nach RFC 3501
            # ein TEILSTRING-Vergleich. Ein Doppelgaenger, der exakt
            # vergleicht, machte den Exakt-Filter im Code unpruefbar — und
            # verdeckte, dass eine Kennung in einer anderen stecken kann.
            return [
                uid
                for uid, e in self.ordner[self._aktuell]["nachrichten"].items()
                if gesucht in (e.get("message_id") or "")
            ]
        return sorted(self.ordner[self._aktuell]["nachrichten"])


@pytest.fixture
def welt(db, konto, monkeypatch):  # noqa: F811
    """Ein Postfach mit Posteingang, Archiv und Papierkorb — und drei Mails."""
    for pfad, rolle in (("Archive", "archiv"), ("Deleted Messages", "papierkorb"),
                        ("Junk", "junk")):
        db.add(Ordner(konto_id=konto.id, pfad=pfad, name=pfad, rolle=rolle))
    db.commit()
    db.refresh(konto)

    server = Server()
    for pfad in ("INBOX", "Archive", "Deleted Messages", "Junk"):
        server.anlegen(pfad)
    for uid, betreff in ((1, "Erste"), (2, "Zweite"), (3, "Dritte")):
        server.einwerfen("INBOX", uid, betreff)
        server.ordner["INBOX"]["nachrichten"][uid]["message_id"] = f"<{betreff[:8]}@x.example>"

    monkeypatch.setattr(abgleich.imapdienst, "verbinden", lambda *a, **k: server)
    monkeypatch.setattr(handeln.imapdienst, "verbinden", lambda *a, **k: server)
    monkeypatch.setattr(handeln.imapdienst, "faehigkeiten",
                        lambda klient: [c.decode() for c in klient.capabilities()])

    posteingang = next(o for o in konto.ordner if o.rolle == "posteingang")
    abgleich.ordner_abgleichen(server, db, konto, posteingang)
    return server, konto, posteingang


def _mail(db, betreff: str) -> Nachricht:
    return db.query(Nachricht).filter(Nachricht.betreff == betreff).one()


def test_verschieben_geht_ueber_move(db, welt):
    server, konto, posteingang = welt
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")

    weg = handeln.verschieben(db, [_mail(db, "Zweite")], archiv)

    assert any(z.startswith("MOVE") for z in server.protokoll)
    assert len(server.ordner["Archive"]["nachrichten"]) == 1
    assert weg.ziel_pfad == "Archive"
    # Nicht mehr im Posteingang ...
    im_posteingang = [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=posteingang.id)]
    assert "Zweite" not in im_posteingang
    # ... aber sehr wohl im Archiv.
    im_archiv = [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=archiv.id)]
    assert im_archiv == ["Zweite"]


def test_rueckfall_ohne_move(db, welt):
    """⚠️ Ältere Server kennen MOVE nicht.

    Ohne Rückfallebene funktioniert das Verschieben dann bei manchen
    Postfächern und bei anderen nicht.
    """
    server, konto, _ = welt
    server.kann_move = False
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")

    handeln.verschieben(db, [_mail(db, "Erste")], archiv)

    assert any(z.startswith("COPY") for z in server.protokoll)
    assert any("Deleted" in z for z in server.protokoll)
    # ⚠️ UID EXPUNGE, nicht das blanke EXPUNGE: Das räumt sonst alles ab, was
    # irgendwer als gelöscht markiert hat.
    assert any(z.startswith("UID EXPUNGE") for z in server.protokoll)
    assert not any(z.startswith("EXPUNGE (blank)") for z in server.protokoll)

    assert len(server.ordner["Archive"]["nachrichten"]) == 1
    assert 1 not in server.ordner["INBOX"]["nachrichten"]


def test_loeschen_geht_in_den_papierkorb(db, welt):
    """Nicht endgültig — dafür gibt es „Ordner leeren"."""
    server, konto, _ = welt
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")

    handeln.in_rolle(db, [_mail(db, "Dritte")], "papierkorb")

    assert len(server.ordner["Deleted Messages"]["nachrichten"]) == 1
    # ⚠️ **Der Punkt dieses Tests, seit dem 31.08.2026.** Früher stand hier
    # ``count() == 2``: Die Zeile verschwand lokal und der Papierkorb blieb
    # leer, bis jemand von Hand abglich. Wer eine Mail löscht und sie nirgends
    # wiederfindet, hält das für Datenverlust - zu Recht.
    im_papierkorb = [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=papierkorb.id)]
    assert im_papierkorb == ["Dritte"], (
        "Die gelöschte Nachricht steht nicht im Papierkorb. In der Oberfläche "
        "wäre sie damit spurlos weg."
    )


def test_mehrere_auf_einmal(db, welt):
    server, konto, _ = welt
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")

    weg = handeln.verschieben(db, [_mail(db, "Erste"), _mail(db, "Zweite")], archiv)

    assert len(weg.message_ids) == 2
    assert len(server.ordner["Archive"]["nachrichten"]) == 2
    im_archiv = sorted(n.betreff for n in db.query(Nachricht).filter_by(ordner_id=archiv.id))
    assert im_archiv == ["Erste", "Zweite"]


def test_zurueck_holt_die_mail_wieder(db, welt):
    """⚠️ Gesucht wird über die Message-ID.

    Beim Verschieben vergibt der Zielordner eine neue Nummer — die alte gilt
    dort nicht, und bei einem Server ohne UIDPLUS erfährt man die neue nie.
    """
    server, konto, _ = welt
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")

    weg = handeln.verschieben(db, [_mail(db, "Zweite")], archiv)
    assert len(server.ordner["Archive"]["nachrichten"]) == 1

    zurueck = handeln.zurueck(db, weg)

    assert zurueck == 1
    assert len(server.ordner["Archive"]["nachrichten"]) == 0
    assert len(server.ordner["INBOX"]["nachrichten"]) == 3


def test_zurueck_zieht_beide_ordner_nach(db, welt):
    """⚠️ **Aus dem Betrieb, 27.09.2026.** ``zurueck`` holte die Mail auf dem
    Server zurück und fasste die eigene Datenbank nicht an. In der Liste fehlte
    sie danach bis zum nächsten Takt, und im Archiv stand ein Geist: Nach zwölf
    Hin-und-zurück zeigte der Posteingang 3 statt 6. Dieselbe Regel wie beim
    Verschieben: Fertig ist eine Handlung erst, wenn die Datenbank es weiß.
    """
    server, konto, posteingang = welt
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")

    weg = handeln.verschieben(db, [_mail(db, "Zweite")], archiv)
    assert [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=archiv.id)] == ["Zweite"]

    handeln.zurueck(db, weg)
    db.expire_all()

    im_posteingang = sorted(n.betreff for n in db.query(Nachricht).filter_by(ordner_id=posteingang.id))
    assert im_posteingang == ["Dritte", "Erste", "Zweite"], (
        "Die zurückgeholte Mail fehlt im Posteingang, bis der Takt kommt."
    )
    im_archiv = [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=archiv.id)]
    assert im_archiv == [], "Im Archiv steht die zurückgeholte Mail noch als Geist."
    # Die Zahlen am Ordnerbaum kommen aus denselben Zeilen.
    assert db.get(Ordner, posteingang.id).anzahl == 3
    assert db.get(Ordner, archiv.id).anzahl == 0


def test_verschieben_zwischen_postfaechern_geht_einen_anderen_weg(db, welt, klient):
    """⚠️ **Diese Regel wurde am 02.09.2026 aufgehoben, nicht vergessen.**

    Hier stand bis dahin „geht gar nicht", und der Grund war richtig: Ein
    ``MOVE`` oder ``COPY`` wirkt nur innerhalb einer Verbindung, und eine
    Oberfläche, die es trotzdem anbietet, sähe aus, als ginge es.

    Der Ausweg ist ein anderer Vorgang, kein aufgeweichter alter: holen, beim
    Ziel anhängen, nachsehen, dann bei der Quelle löschen
    (``handeln.ueber_konten``). Was dieser Test noch festhält, ist die
    Weiterleitung dorthin — dass ``verschieben`` die Grenze erkennt und **nicht**
    versucht, sie mit einem COPY zu überfahren. Der Vorgang selbst steht unter
    Wache in ``test_ueber_konten.py``.
    """
    from app.models import Benutzer
    from app.services import konten

    _, konto, _ = welt
    person = db.query(Benutzer).one()
    zweites = konten.anlegen(
        db,
        person,
        konten.Zugangsdaten("Zweit", "zweit@b.example", "i", 993, "ssl", "u", "p",
                            "s", 587, "starttls", "u", "p"),
    )
    fremd = Ordner(konto_id=zweites.id, pfad="Archive", name="Archive", rolle="archiv")
    db.add(fremd)
    db.commit()

    gerufen: list[str] = []
    import app.services.handeln as modul

    echt = modul.ueber_konten
    monkey = pytest.MonkeyPatch()
    monkey.setattr(modul, "ueber_konten", lambda *a, **k: gerufen.append("ueber_konten") or echt(*a, **k))
    try:
        with pytest.raises(Exception):
            # Der Doppelgaenger dieses Tests kennt kein APPEND — der Vorgang
            # scheitert also. Wichtig ist, DASS er gewaehlt wurde.
            handeln.verschieben(db, [_mail(db, "Erste")], fremd)
    finally:
        monkey.undo()

    assert gerufen == ["ueber_konten"], (
        "Der Zug ueber die Kontogrenze wurde nicht an ueber_konten weitergereicht."
    )


def test_nicht_in_denselben_ordner(db, welt):
    _, konto, posteingang = welt
    with pytest.raises(handeln.HandelnFehler, match="liegt_schon_dort"):
        handeln.verschieben(db, [_mail(db, "Erste")], posteingang)


def test_ohne_zielordner_klare_ansage(db, welt, konto):  # noqa: F811
    """Nicht jedes Postfach hat ein Archiv. Dann sagt es das."""
    _, konto_aus_welt, _ = welt
    archiv = next(o for o in konto_aus_welt.ordner if o.rolle == "archiv")
    db.delete(archiv)
    db.commit()
    db.refresh(konto_aus_welt)

    with pytest.raises(handeln.HandelnFehler, match="rolle_ohne_ordner"):
        handeln.in_rolle(db, [_mail(db, "Erste")], "archiv")


def test_leeren_nur_fuer_papierkorb_und_junk(db, welt):
    """⚠️ Der einzige Vorgang ohne Rückweg — deshalb eng begrenzt."""
    _, konto, posteingang = welt
    with pytest.raises(handeln.HandelnFehler, match="nur_papierkorb_und_junk"):
        handeln.ordner_leeren(db, posteingang)


def test_papierkorb_leeren(db, welt):
    server, konto, _ = welt
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")

    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    abgleich.ordner_abgleichen(server, db, konto, papierkorb)
    assert db.query(Nachricht).filter(Nachricht.ordner_id == papierkorb.id).count() == 1

    weg = handeln.ordner_leeren(db, papierkorb)

    assert weg == 1
    assert len(server.ordner["Deleted Messages"]["nachrichten"]) == 0
    assert db.query(Nachricht).filter(Nachricht.ordner_id == papierkorb.id).count() == 0


def test_zaehler_stimmen_nach_dem_zug(db, welt):
    _, konto, posteingang = welt
    db.refresh(posteingang)
    vorher = posteingang.anzahl

    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")

    db.refresh(posteingang)
    assert posteingang.anzahl == vorher - 1
    assert posteingang.ungelesen == 2


# --- Über die Schnittstelle ---------------------------------------------- #


def test_fremde_nachricht_laesst_sich_nicht_verschieben(klient, zweiter_klient, db, welt):
    """⚠️ Eine Liste von Kennungen ist der bequemste Weg, fremde Post mitzunehmen."""
    from conftest import anmelden, zweiten_benutzer_anlegen

    _, konto, _ = welt
    meine = _mail(db, "Erste").id
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")

    _, geheimnis2 = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)

    antwort = zweiter_klient.post(
        "/api/nachrichten/verschieben", json={"ids": [meine], "ordner_id": archiv.id}
    )
    assert antwort.status_code == 404
    assert db.query(Nachricht).filter(Nachricht.id == meine).count() == 1


def test_fremde_mail_in_den_eigenen_ordner_geht_nicht(klient, zweiter_klient, db, welt):
    """⚠️ **Der eigentliche Angriff** — und der Test, der gefehlt hat.

    Der vorige prüft zu wenig: Dort gehört auch der Zielordner dem anderen,
    also greift schon dessen Prüfung. Gefährlich ist der andere Fall: Der
    Angreifer nennt **seinen eigenen** Ordner als Ziel und fremde Nachrichten
    als Fracht. Ohne Besitzprüfung an jeder einzelnen Kennung wandert dann
    fremde Post in sein Postfach.

    Geprüft wird auf **404**, nicht nur „geht nicht": Ein 400 mit „gehört zu
    einem anderen Postfach" verrät bereits, dass es diese Nachricht gibt.
    """
    from conftest import anmelden, zweiten_benutzer_anlegen
    from app.services import konten

    _, konto, _ = welt
    fremde_mail = _mail(db, "Erste").id

    zweiter, geheimnis2 = zweiten_benutzer_anlegen(db)
    eigenes = konten.anlegen(
        db,
        zweiter,
        konten.Zugangsdaten("Meins", "zweit@b.example", "i", 993, "ssl", "u", "p",
                            "s", 587, "starttls", "u", "p"),
    )
    eigener_ordner = Ordner(konto_id=eigenes.id, pfad="Archive", name="Archive", rolle="archiv")
    db.add(eigener_ordner)
    db.commit()

    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)
    antwort = zweiter_klient.post(
        "/api/nachrichten/verschieben",
        json={"ids": [fremde_mail], "ordner_id": eigener_ordner.id},
    )

    assert antwort.status_code == 404, (
        "Die fremde Nachricht wurde nicht als „gibt es nicht“ abgewiesen - "
        f"stattdessen {antwort.status_code}: {antwort.text}"
    )
    assert db.query(Nachricht).filter(Nachricht.id == fremde_mail).count() == 1


def test_leeren_fremder_ordner_geht_nicht(klient, zweiter_klient, db, welt):
    from conftest import anmelden, zweiten_benutzer_anlegen

    _, konto, _ = welt
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")

    _, geheimnis2 = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)

    antwort = zweiter_klient.post(f"/api/nachrichten/ordner/{papierkorb.id}/leeren")
    assert antwort.status_code == 404


# --- Andere offene Fenster erfahren es -------------------------------------- #


def test_jede_handlung_am_ganzen_ordner_meldet_sich(db, welt):
    """⚠️ Der Änderungs-Feed des iPhones sieht es über die Datenbank, ein offenes
    Fenster im Browser nur über den Zähler. Rückgängig, Leeren und „alles
    gelesen" liefen an ihm vorbei; der Stand im Browser blieb bis zum Takt alt."""
    from app.models import Benutzer
    from app.routers import nachrichten as wege
    from app.services import ereignisse

    _, konto, posteingang = welt
    person = db.get(Benutzer, konto.benutzer_id)
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    rueck = handeln.in_rolle(db, [_mail(db, "Erste")], "archiv")

    for tun in (
        lambda: wege.ordner_gelesen(posteingang.id, person, db),
        lambda: wege.leeren(papierkorb.id, person, db),
        lambda: wege.zurueck(wege.Rueckwunsch(**rueck.__dict__), person, db),
    ):
        vorher = ereignisse.stand(person.id)
        tun()
        assert ereignisse.stand(person.id) == vorher + 1


# --- Wenn das Postfach nicht antwortet -------------------------------------- #


def test_ein_unerreichbares_postfach_gibt_keinen_500(klient, db, monkeypatch):
    """⚠️ **Aus Schaden entstanden, 01.09.2026.**

    „Markieren" gab einen nackten 500er zurück, weil das Postfach-Passwort
    nicht mehr stimmte. Die Oberfläche zeigte „Das hat nicht geklappt", und im
    Protokoll stand ein Stacktrace. Dabei ist ein Postfach, das die Anmeldung
    abweist, kein Programmfehler — sondern etwas, das der Betreiber richten
    kann, sobald man es ihm sagt.

    Der Auffangbehandler in ``main.py`` macht daraus 502 mit einem Satz.
    Geprüft wird an **einer** Adresse stellvertretend für alle: Genau darum
    steht er zentral und nicht je Route.
    """
    from datetime import datetime, timezone

    from app.models import Konto, Nachricht, Ordner, neue_id
    from app.services import imap as imapdienst
    from conftest import einrichten

    daten = einrichten(klient)
    assert daten

    person = db.query(__import__("app.models", fromlist=["Benutzer"]).Benutzer).first()
    konto = Konto(
        id=neue_id(),
        benutzer_id=person.id,
        anzeigename="Test",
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
    ordner = Ordner(konto_id=konto.id, pfad="INBOX", name="INBOX", rolle="posteingang")
    db.add(ordner)
    db.flush()
    nachricht = Nachricht(
        benutzer_id=person.id,
        konto_id=konto.id,
        ordner_id=ordner.id,
        uid=1,
        betreff="Egal",
        datum=datetime.now(timezone.utc),
    )
    db.add(nachricht)
    db.commit()

    def abgewiesen(*_a, **_k):
        raise imapdienst._anmeldefehler("")  # noqa: SLF001

    monkeypatch.setattr(imapdienst, "verbinden", abgewiesen)

    antwort = klient.post(
        f"/api/nachrichten/{nachricht.id}/flags", json={"markiert": True}, headers={"X-Nex-Sprache": "de"}
    )

    assert antwort.status_code == 502, f"Erwartet 502, bekommen {antwort.status_code}."
    assert "abgewiesen" in antwort.json()["detail"], "Die Meldung sagt nicht, was los ist."

    # Issue #27: Der Satz folgt der Sprache der Oberfläche, ohne Angabe Englisch.
    for koepfe in ({"X-Nex-Sprache": "en"}, {}):
        antwort = klient.post(f"/api/nachrichten/{nachricht.id}/flags", json={"markiert": True}, headers=koepfe)
        assert antwort.status_code == 502
        assert antwort.json()["detail"] == "The user name or password was rejected.", koepfe


# --- Zielordner im Hintergrund (22.11.2026) ------------------------------- #
#
# Gemessen: Von 1,4 s für ein Löschen waren 0,8 s der Abgleich des
# Papierkorbs, mitten in der Anfrage. Er läuft jetzt danach, im eigenen Faden.


class _Faden:
    """Fängt den Faden ab, statt ihn zu starten: So lässt sich prüfen, was die
    Anfrage selbst tut und was erst danach geschieht."""

    gestartet: list["_Faden"] = []

    def __init__(self, target, name="", daemon=None):
        self.target = target
        self.name = name

    def start(self):
        _Faden.gestartet.append(self)


@pytest.fixture
def im_faden(monkeypatch):
    _Faden.gestartet = []
    monkeypatch.setattr(handeln, "NACHZIEHEN_IM_FADEN", True)
    monkeypatch.setattr(handeln.threading, "Thread", _Faden)
    return _Faden.gestartet


def test_loeschen_wartet_nicht_auf_den_papierkorb(db, welt, im_faden):
    server, konto, _ = welt
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")

    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")

    # Auf dem Server liegt sie schon im Papierkorb ...
    assert len(server.ordner["Deleted Messages"]["nachrichten"]) == 1
    # ... aber die Anfrage hat den Papierkorb nicht abgeglichen: Das tut der
    # Faden, der erst danach läuft.
    assert db.query(Nachricht).filter_by(ordner_id=papierkorb.id).count() == 0
    assert [f.name for f in im_faden] == ["nexmail-ziel-nachziehen"]


def test_der_faden_zieht_den_papierkorb_nach_und_meldet_es(db, welt, im_faden, monkeypatch):
    server, konto, _ = welt
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    gemeldet: list[str] = []
    monkeypatch.setattr(handeln.ereignisse, "melden", gemeldet.append)

    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    im_faden[0].target()

    db.expire_all()
    im_korb = [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=papierkorb.id)]
    assert im_korb == ["Erste"]
    # Die Oberfläche erfährt es über die Ereignisse und lädt nach.
    assert gemeldet == [konto.benutzer_id]


def test_rueckgaengig_geht_auch_bevor_der_faden_lief(db, welt, im_faden):
    """Rückgängig sucht beim Server über die Message-ID, nicht in der Datenbank."""
    server, konto, posteingang = welt
    weg = handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")

    assert handeln.zurueck(db, weg) == 1
    assert len(server.ordner["Deleted Messages"]["nachrichten"]) == 0
    im_posteingang = [n.betreff for n in db.query(Nachricht).filter_by(ordner_id=posteingang.id)]
    assert "Erste" in im_posteingang


def test_ein_scheiternder_faden_ist_kein_fehler(db, welt, im_faden, monkeypatch, caplog):
    """Die Mail liegt auf dem Server; den Ordner holt dann der nächste Takt."""
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")

    def kaputt(*_a, **_k):
        raise OSError("Leitung weg")

    monkeypatch.setattr(handeln.imapdienst, "fuer_konto", kaputt)
    with caplog.at_level("INFO", logger="nexmail.handeln"):
        im_faden[0].target()
    assert "not refreshed right away" in caplog.text
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]



# --- Die Aufgabe einer Mail, die nexmail gerade selbst verschiebt --- #


def _aufgabe_zu(db, konto, betreff: str):
    from app.models import Benutzer
    from app.services import aufgaben

    benutzer = db.get(Benutzer, konto.benutzer_id)
    aufgabe = aufgaben.anlegen(db, benutzer, _mail(db, betreff).id)
    return benutzer, aufgabe


def _sicht(db, benutzer, aufgabe):
    from app.services import aufgaben

    db.expire_all()
    return next(s for s in aufgaben.alle(db, benutzer) if s.aufgabe.id == aufgabe.id)


def test_die_aufgabe_einer_verschobenen_mail_ist_bis_zum_nachziehen_nicht_verwaist(db, welt, im_faden):
    """Zwischen dem Zug und dem Nachziehen des Ziels ist die Mail unterwegs, nicht weg."""
    _, konto, _ = welt
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")
    benutzer, aufgabe = _aufgabe_zu(db, konto, "Zweite")

    handeln.verschieben(db, [_mail(db, "Zweite")], archiv)

    # Die Zeile im Posteingang ist weg, die im Archiv kommt erst mit dem Faden.
    unterwegs = _sicht(db, benutzer, aufgabe)
    assert unterwegs.verwaist is False
    assert unterwegs.nachricht_id is None

    im_faden[0].target()

    angekommen = _sicht(db, benutzer, aufgabe)
    assert angekommen.verwaist is False
    assert angekommen.nachricht_id == db.query(Nachricht).filter_by(ordner_id=archiv.id).one().id


def test_scheitert_das_nachziehen_gilt_wieder_was_die_datenbank_weiss(db, welt, im_faden, monkeypatch):
    _, konto, _ = welt
    benutzer, aufgabe = _aufgabe_zu(db, konto, "Erste")

    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    assert _sicht(db, benutzer, aufgabe).verwaist is False

    def kaputt(*_a, **_k):
        raise OSError("Leitung weg")

    monkeypatch.setattr(handeln.imapdienst, "fuer_konto", kaputt)
    im_faden[0].target()

    # nexmail weiß nicht, wo sie liegt; das sagt die Aufgabe dann auch.
    assert _sicht(db, benutzer, aufgabe).verwaist is True


def test_unterwegs_endet_spaetestens_nach_der_frist(db, welt, monkeypatch):
    from app.services import aufgaben

    _, konto, _ = welt
    benutzer, aufgabe = _aufgabe_zu(db, konto, "Dritte")
    aufgaben.unterwegs(benutzer.id, [aufgabe.message_id])
    db.delete(_mail(db, "Dritte"))
    db.commit()
    assert _sicht(db, benutzer, aufgabe).verwaist is False

    jetzt = aufgaben.time.monotonic()
    monkeypatch.setattr(aufgaben.time, "monotonic", lambda: jetzt + aufgaben.UNTERWEGS_HOECHSTENS + 1)
    assert _sicht(db, benutzer, aufgabe).verwaist is True
    # Ein anderer Benutzer mit derselben Message-ID ist nie „unterwegs“.
    assert aufgaben.ist_unterwegs("jemand-anders", aufgabe.message_id) is False

# --- Die Zeile verschwindet, während auf das Schloss gewartet wird --- #


def _wegnehmen(*kennungen: int) -> None:
    """Die Zeilen so entfernen wie der Abgleich: von außen, an der Sitzung vorbei."""
    from sqlalchemy import delete

    from app.db import SessionLocal

    with SessionLocal() as andere:
        andere.execute(delete(Nachricht).where(Nachricht.id.in_(kennungen)))
        andere.commit()


@pytest.fixture
def weg_beim_warten(monkeypatch):
    """Wer das Schloss nimmt, findet die genannten Zeilen schon entfernt vor."""
    echt = abgleich.HALTER.schloss
    kennungen: list[int] = []

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            if kennungen:
                _wegnehmen(*kennungen)
                kennungen.clear()
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)
    return kennungen


def test_flags_an_einer_mail_die_beim_warten_verschwand_sind_404(klient, db, welt, weg_beim_warten):
    """Und der Server bekommt keinen Befehl an eine UID, die nichts mehr meint."""
    server, _, _ = welt
    kennung = _mail(db, "Zweite").id
    weg_beim_warten.append(kennung)

    antwort = klient.post(f"/api/nachrichten/{kennung}/flags", json={"gelesen": True})

    assert antwort.status_code == 404
    assert not [z for z in server.protokoll if z.startswith("STORE")]


def test_flags_an_einer_mail_die_beim_befehl_verschwand_sind_404(klient, db, welt, monkeypatch):
    server, _, _ = welt
    kennung = _mail(db, "Zweite").id
    echt = server.add_flags

    def add_flags(uids, flags):
        echt(uids, flags)
        _wegnehmen(kennung)

    monkeypatch.setattr(server, "add_flags", add_flags)

    antwort = klient.post(f"/api/nachrichten/{kennung}/flags", json={"markiert": True})

    assert antwort.status_code == 404


def test_loeschen_einer_mail_die_beim_warten_verschwand_ist_404(klient, db, welt, weg_beim_warten):
    """Kein ``MOVE`` mit ihrer alten UID: Nach einer neuen ``UIDVALIDITY`` meint sie eine andere Mail."""
    server, _, _ = welt
    kennung = _mail(db, "Zweite").id
    weg_beim_warten.append(kennung)

    antwort = klient.post("/api/nachrichten/loeschen", json={"ids": [kennung]})

    assert antwort.status_code == 404
    assert not [z for z in server.protokoll if z.startswith("MOVE")]


def test_aus_einer_auswahl_geht_nur_was_noch_da_ist(klient, db, welt, weg_beim_warten):
    server, _, _ = welt
    erste, zweite = _mail(db, "Erste"), _mail(db, "Zweite")
    weg_beim_warten.append(zweite.id)

    antwort = klient.post("/api/nachrichten/loeschen", json={"ids": [erste.id, zweite.id]})

    assert antwort.status_code == 200
    assert antwort.json()["bewegt"] == 1
    assert [z for z in server.protokoll if z.startswith("MOVE")] == [
        f"MOVE [{erste.uid}] -> Deleted Messages"
    ]


def test_endgueltig_loeschen_einer_mail_die_beim_warten_verschwand_ist_404(
    klient, db, welt, weg_beim_warten
):
    """Ohne Rückweg: Hier ginge mit der alten UID eine fremde Mail für immer verloren."""
    server, konto, _ = welt
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    abgleich.ordner_abgleichen(server, db, konto, papierkorb)
    kennung = db.query(Nachricht).filter(Nachricht.ordner_id == papierkorb.id).one().id
    server.protokoll.clear()
    weg_beim_warten.append(kennung)

    antwort = klient.post("/api/nachrichten/endgueltig", json={"ids": [kennung]})

    assert antwort.status_code == 404
    assert server.protokoll == []
    assert len(server.ordner["Deleted Messages"]["nachrichten"]) == 1


def test_scheitert_ein_ordner_bricht_eine_verschwundene_mail_im_naechsten_nichts_ab(
    klient, db, welt, weg_beim_warten, monkeypatch
):
    """Nach dem ``rollback`` des ersten Teils lädt jede Zeile neu; eine fort­gegangene darf nicht werfen."""
    from app.services import imap as imapdienst

    server, konto, _ = welt
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    handeln.in_rolle(db, [_mail(db, "Zweite")], "junk")
    for rolle in ("papierkorb", "junk"):
        ordner = next(o for o in konto.ordner if o.rolle == rolle)
        abgleich.ordner_abgleichen(server, db, konto, ordner)
    im_papierkorb = _mail(db, "Erste").id
    im_junk = _mail(db, "Zweite").id
    weg_beim_warten.append(im_junk)
    echt = server.add_flags

    def add_flags(uids, flags):
        if server._aktuell == "Deleted Messages":
            raise imapdienst.Verbindungsfehler(imapdienst.Fehlerart.NICHT_ERREICHBAR, "weg", "weg")
        echt(uids, flags)

    monkeypatch.setattr(server, "add_flags", add_flags)

    antwort = klient.post("/api/nachrichten/endgueltig", json={"ids": [im_papierkorb, im_junk]})

    assert antwort.status_code == 502
    assert len(server.ordner["Junk"]["nachrichten"]) == 1


def test_ordner_als_gelesen_uebergeht_eine_mail_die_beim_warten_verschwand(
    klient, db, welt, weg_beim_warten
):
    server, _, posteingang = welt
    zweite = _mail(db, "Zweite")
    weg_beim_warten.append(zweite.id)

    antwort = klient.post(f"/api/nachrichten/ordner/{posteingang.id}/gelesen")

    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["bewegt"] == 2
    assert [z for z in server.protokoll if z.startswith("STORE")] == ["STORE +['\\\\Seen'] [1, 3]"]
    db.expire_all()
    assert {n.betreff for n in db.query(Nachricht).filter_by(gelesen=True)} == {"Erste", "Dritte"}


# --- Dieselbe Kennung, eine andere Mail (20.12.2026) ------------------------ #


@pytest.fixture
def neu_aufgebaut_beim_warten(monkeypatch):
    """Wer das Schloss nimmt, findet einen Ordner vom Abgleich neu aufgebaut vor.

    ``vorher`` bekommt Server, Postfach und Ordner und nummeriert neu; der
    Abgleich läuft danach in eigener Sitzung, wie der Takt.
    """
    from app.db import SessionLocal
    from app.models import Konto

    echt = abgleich.HALTER.schloss
    auftrag: list = []

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            if auftrag:
                server, konto_id, ordner_id, vorher = auftrag.pop()
                vorher(server)
                with SessionLocal() as andere:
                    abgleich.ordner_abgleichen(
                        server, andere, andere.get(Konto, konto_id), andere.get(Ordner, ordner_id)
                    )
                    andere.commit()
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)
    return auftrag


def test_endgueltig_loeschen_trifft_nach_neuaufbau_keine_mail_mit_derselben_kennung(
    klient, db, welt, neu_aufgebaut_beim_warten
):
    """⚠️ SQLite vergibt die Kennungen der Zeilen nach einem Neuaufbau wieder.

    Der Papierkorb wird beim Warten neu nummeriert und neu abgeglichen. Die
    neue Zeile der fremden Mail trägt dann Kennung, Ordner und UID der
    gemeinten; nur ihre Message-ID verrät, dass es eine andere ist.
    """
    server, konto, _ = welt
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    abgleich.ordner_abgleichen(server, db, konto, papierkorb)
    gemeint = db.query(Nachricht).filter(Nachricht.ordner_id == papierkorb.id).one()
    kennung, uid = gemeint.id, gemeint.uid

    def neu_nummerieren(srv):
        alte = list(srv.ordner["Deleted Messages"]["nachrichten"].values())
        srv.ordner["Deleted Messages"]["uidvalidity"] = 200
        srv.ordner["Deleted Messages"]["nachrichten"] = {}
        srv.einwerfen("Deleted Messages", uid, "Fremd")
        srv.ordner["Deleted Messages"]["nachrichten"][uid]["message_id"] = "<fremd@x.test>"
        for i, eintrag in enumerate(alte, start=uid + 1):
            srv.ordner["Deleted Messages"]["nachrichten"][i] = eintrag

    neu_aufgebaut_beim_warten.append((server, konto.id, papierkorb.id, neu_nummerieren))
    server.protokoll.clear()

    antwort = klient.post("/api/nachrichten/endgueltig", json={"ids": [kennung]})

    betreffs = {e["betreff"] for e in server.ordner["Deleted Messages"]["nachrichten"].values()}
    assert "Fremd" in betreffs, "Eine fremde Mail wurde endgültig gelöscht."
    assert antwort.status_code == 404
    assert not [z for z in server.protokoll if z.startswith("STORE")]


def _neu_nummeriert(server, pfad: str) -> None:
    """Der Server nummeriert neu, nexmail hat noch nicht abgeglichen: Unter UID 1 liegt eine fremde Mail."""
    alte = list(server.ordner[pfad]["nachrichten"].values())
    server.ordner[pfad]["uidvalidity"] = 200
    server.ordner[pfad]["nachrichten"] = {}
    server.einwerfen(pfad, 1, "Fremd")
    for i, eintrag in enumerate(alte, start=2):
        server.ordner[pfad]["nachrichten"][i] = eintrag


def test_endgueltig_loeschen_nach_neuer_uidvalidity_loescht_nichts(klient, db, welt):
    """⚠️ Ohne Rückweg: Mit der alten UID wäre eine fremde Mail für immer weg."""
    server, konto, _ = welt
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    abgleich.ordner_abgleichen(server, db, konto, papierkorb)
    kennung = db.query(Nachricht).filter(Nachricht.ordner_id == papierkorb.id).one().id
    _neu_nummeriert(server, "Deleted Messages")
    server.protokoll.clear()

    antwort = klient.post("/api/nachrichten/endgueltig", json={"ids": [kennung]})

    assert antwort.status_code == 409, antwort.text
    assert antwort.json()["detail"] == "ordner_veraltet"
    assert not [z for z in server.protokoll if z.startswith(("STORE", "UID EXPUNGE"))]
    assert len(server.ordner["Deleted Messages"]["nachrichten"]) == 2


def test_verschieben_nach_neuer_uidvalidity_bewegt_nichts(klient, db, welt):
    server, _, _ = welt
    kennung = _mail(db, "Zweite").id
    _neu_nummeriert(server, "INBOX")
    server.protokoll.clear()

    antwort = klient.post("/api/nachrichten/loeschen", json={"ids": [kennung]})

    assert antwort.status_code == 409, antwort.text
    assert antwort.json()["detail"] == "ordner_veraltet"
    assert not [z for z in server.protokoll if z.startswith(("MOVE", "COPY"))]


def test_ordner_als_gelesen_nach_neuer_uidvalidity_setzt_nichts(klient, db, welt):
    """Mit den alten UIDs bekämen fremde Mails ``\\Seen`` (20.12.2026), dieselbe Prüfung wie beim Verschieben."""
    server, _, posteingang = welt
    _neu_nummeriert(server, "INBOX")
    server.protokoll.clear()

    antwort = klient.post(f"/api/nachrichten/ordner/{posteingang.id}/gelesen")

    assert antwort.status_code == 409, antwort.text
    assert antwort.json()["detail"] == "ordner_veraltet"
    assert not [z for z in server.protokoll if z.startswith("STORE")]
    assert not server.ordner["INBOX"]["nachrichten"][1].get("gelesen")
    db.expire_all()
    assert db.query(Nachricht).filter(Nachricht.gelesen.is_(False)).count() == 3


def test_flags_einer_mail_nach_neuer_uidvalidity_setzen_nichts(klient, db, welt):
    """Dieselbe Prüfung für die eine Mail: Unter ihrer alten UID liegt jetzt eine fremde."""
    server, _, _ = welt
    kennung = _mail(db, "Zweite").id
    _neu_nummeriert(server, "INBOX")
    server.protokoll.clear()

    antwort = klient.post(f"/api/nachrichten/{kennung}/flags", json={"gelesen": True, "markiert": True})

    assert antwort.status_code == 409, antwort.text
    assert antwort.json()["detail"] == "ordner_veraltet"
    assert not [z for z in server.protokoll if z.startswith("STORE")]
    db.expire_all()
    assert not _mail(db, "Zweite").gelesen


# --- Der Ordner verschwindet, während auf das Schloss gewartet wird (20.12.2026) --- #


@pytest.fixture
def ordner_weg_beim_warten(monkeypatch):
    """Wer das Schloss nimmt, findet die genannten Ordner samt Mails entfernt vor, wie nach dem Abgleich der Ordnerliste."""
    from sqlalchemy import delete

    from app.db import SessionLocal

    echt = abgleich.HALTER.schloss
    kennungen: list[int] = []

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            if kennungen:
                with SessionLocal() as andere:
                    andere.execute(delete(Nachricht).where(Nachricht.ordner_id.in_(kennungen)))
                    andere.execute(delete(Ordner).where(Ordner.id.in_(kennungen)))
                    andere.commit()
                kennungen.clear()
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)
    return kennungen


def test_leeren_eines_ordners_der_beim_warten_verschwand_ist_404(
    klient, db, welt, ordner_weg_beim_warten
):
    """Bisher ``StaleDataError`` beim Festschreiben der Zähler, also 500."""
    server, konto, _ = welt
    handeln.in_rolle(db, [_mail(db, "Erste")], "papierkorb")
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    ordner_weg_beim_warten.append(papierkorb.id)
    server.protokoll.clear()

    antwort = klient.post(f"/api/nachrichten/ordner/{papierkorb.id}/leeren")

    assert antwort.status_code == 404, antwort.text
    assert not [z for z in server.protokoll if z.startswith(("STORE", "UID EXPUNGE", "EXPUNGE"))]


def test_gelesen_in_einem_ordner_der_beim_warten_verschwand_ist_404(
    klient, db, welt, ordner_weg_beim_warten
):
    server, _, posteingang = welt
    ordner_weg_beim_warten.append(posteingang.id)
    server.protokoll.clear()

    antwort = klient.post(f"/api/nachrichten/ordner/{posteingang.id}/gelesen")

    assert antwort.status_code in (200, 404), antwort.text
    assert not [z for z in server.protokoll if z.startswith("STORE")]


def test_nachziehen_eines_ordners_der_beim_warten_verschwand_bleibt_still(
    db, welt, ordner_weg_beim_warten
):
    """Der Zielordner nach einem Zug: fort heißt nichts mehr nachzuziehen, kein Fehler."""
    server, konto, _ = welt
    archiv = next(o for o in konto.ordner if o.rolle == "archiv")
    ordner_weg_beim_warten.append(archiv.id)

    handeln.ziel_nachziehen(konto.id, archiv.id, db=db)


def test_aufraeumen_eines_ordners_der_beim_warten_verschwand_bleibt_still(
    db, welt, ordner_weg_beim_warten
):
    server, konto, _ = welt
    papierkorb = next(o for o in konto.ordner if o.rolle == "papierkorb")
    ordner_weg_beim_warten.append(papierkorb.id)

    assert handeln.alte_entfernen(db, papierkorb, utcnow()) == 0



def test_jeder_neue_zug_fegt_abgelaufene_eintraege_aus(monkeypatch):
    """Ein Eintrag, den nie jemand liest (Mail ohne Aufgabe, Zug gescheitert), bleibt nicht bis zum Neustart."""
    from app.services import aufgaben

    monkeypatch.setattr(aufgaben, "_UNTERWEGS", {})
    jetzt = aufgaben.time.monotonic()
    monkeypatch.setattr(aufgaben.time, "monotonic", lambda: jetzt)
    aufgaben.unterwegs("person-a", ["<alt@x.test>"])

    monkeypatch.setattr(aufgaben.time, "monotonic", lambda: jetzt + aufgaben.UNTERWEGS_HOECHSTENS + 1)
    aufgaben.unterwegs("person-b", ["<neu@x.test>"])

    assert set(aufgaben._UNTERWEGS) == {("person-b", "<neu@x.test>")}  # noqa: SLF001
