"""Verschieben über Kontogrenzen.

⚠️ **Hier kann Post verlorengehen, und nur hier.** Innerhalb eines Postfachs
macht der Server den Zug in einem Stück; über die Grenze sind zwei Server
beteiligt, und keiner kennt den anderen. Die Reihenfolge ist die ganze
Sicherheit: holen, beim Ziel anhängen, **nachsehen**, erst dann bei der Quelle
löschen.

Wer zuerst löscht, verliert die Mail, sobald der zweite Schritt scheitert — und
er scheitert irgendwann. Andersherum ist der schlimmste Fall eine Mail, die
zweimal da ist. Das sieht man und kann es aufräumen; das andere sieht man
nicht.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest

from app.models import Konto, Nachricht, Ordner
from app.services import abgleich, handeln, imap as imapdienst, konten as kontendienst
from test_abgleich import FalscherServer


class Postserver(FalscherServer):
    """Ein Server, der auch anhängen und löschen kann — und auf Wunsch mogelt."""

    def __init__(self, name: str = "server"):
        super().__init__()
        self.name = name
        self.angehaengt: list[tuple[str, bytes, tuple, object]] = []
        self.geloescht: list[int] = []
        #: ⚠️ Steuert den Fall, in dem ``APPEND`` keinen Fehler wirft und die
        #: Nachricht trotzdem nicht im Ordner landet: Quote, ein Filter auf dem
        #: Zielserver, ein stiller Ablagekorb. Genau dafür wird nachgesehen.
        self.nimmt_wirklich_an = True

    def append(self, pfad, roh, flags=None, datum=None):
        self.angehaengt.append((pfad, roh, tuple(flags or ()), datum))
        if not self.nimmt_wirklich_an:
            return
        uid = max(self.ordner[pfad]["nachrichten"], default=0) + 1
        gelesen = any(b"Seen" in f for f in (flags or ()))
        betreff = ""
        treffer = re.search(rb"^Subject: (.*)$", roh, re.MULTILINE)
        if treffer:
            betreff = treffer.group(1).decode()
        self.einwerfen(pfad, uid, betreff, gelesen=gelesen, roh=roh)

    def add_flags(self, uids, flags):
        for uid in uids:
            eintrag = self.ordner[self._aktuell]["nachrichten"].get(uid)
            if eintrag is not None and any(b"Deleted" in f for f in flags):
                eintrag["geloescht"] = True

    def uid_expunge(self, uids):
        for uid in uids:
            if self.ordner[self._aktuell]["nachrichten"].pop(uid, None) is not None:
                self.geloescht.append(uid)

    def search(self, kriterien):
        """``HEADER Message-ID <…>`` sucht wirklich, alles andere wie bisher."""
        if isinstance(kriterien, list) and len(kriterien) == 3 and kriterien[0] == "HEADER":
            gesucht = kriterien[2].encode()
            return [
                uid
                for uid, e in self.ordner[self._aktuell]["nachrichten"].items()
                if e.get("roh") and gesucht in e["roh"]
            ]
        return super().search(kriterien)

    def fetch(self, uids, felder):
        antwort = super().fetch(uids, felder)
        if any("INTERNALDATE" == str(f) for f in felder):
            for zeile in antwort.values():
                zeile[b"INTERNALDATE"] = datetime(2026, 3, 5, 9, 0, tzinfo=timezone.utc)
        return antwort


def _roh(kennung: str, betreff: str) -> bytes:
    return (
        f"Message-ID: {kennung}\r\nFrom: wer@example.org\r\n"
        f"Subject: {betreff}\r\n\r\nInhalt.\r\n"
    ).encode()


@pytest.fixture
def welt(klient, db, monkeypatch):
    """Zwei Postfächer, jedes mit eigenem Server, zwei Mails im Ausgang."""
    from app.models import Benutzer
    from conftest import einrichten

    einrichten(klient)
    person = db.query(Benutzer).one()

    quelle_srv, ziel_srv = Postserver("quelle"), Postserver("ziel")
    quelle_srv.anlegen("INBOX")
    ziel_srv.anlegen("INBOX")
    ziel_srv.anlegen("Archiv")

    for kennung, adresse in (("ka", "a@beispiel.example"), ("kb", "b@beispiel.example")):
        db.add(
            Konto(
                id=kennung, benutzer_id=person.id, anzeigename=adresse, adresse=adresse,
                imap_server=f"imap.{kennung}.example", imap_benutzer=adresse,
                smtp_server=f"smtp.{kennung}.example", smtp_benutzer=adresse,
            )
        )
    db.flush()

    quelle = Ordner(konto_id="ka", pfad="INBOX", name="INBOX", rolle="posteingang")
    ziel = Ordner(konto_id="kb", pfad="Archiv", name="Archiv", rolle="archiv")
    db.add_all([quelle, ziel])
    db.flush()

    nachrichten = []
    for i, (uid, kennung) in enumerate(((1, "<eins@example.org>"), (2, "<zwei@example.org>"))):
        roh = _roh(kennung, f"Nummer {i + 1}")
        quelle_srv.einwerfen("INBOX", uid, f"Nummer {i + 1}", gelesen=True, roh=roh)
        n = Nachricht(
            benutzer_id=person.id, konto_id="ka", ordner_id=quelle.id, uid=uid,
            betreff=f"Nummer {i + 1}", von_adresse="wer@example.org",
            datum=datetime(2026, 3, 5, 9, tzinfo=timezone.utc),
            message_id=kennung, gelesen=True,
        )
        db.add(n)
        nachrichten.append(n)
    quelle.anzahl = 2
    db.commit()

    monkeypatch.setattr(kontendienst, "passwoerter_lesen", lambda k: ("pw", "pw"))
    monkeypatch.setattr(
        imapdienst, "verbinden",
        lambda server, *a, **k: quelle_srv if "ka" in server else ziel_srv,
    )
    return quelle_srv, ziel_srv, quelle, ziel, nachrichten


def test_die_mail_kommt_beim_anderen_postfach_an(db, welt):
    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt

    weg = handeln.verschieben(db, nachrichten, ziel)

    assert len(ziel_srv.angehaengt) == 2
    assert all(pfad == "Archiv" for pfad, *_ in ziel_srv.angehaengt)
    # Und bei der Quelle ist sie weg — aber erst danach.
    assert sorted(quelle_srv.geloescht) == [1, 2]
    assert db.query(Nachricht).filter(Nachricht.ordner_id == quelle.id).count() == 0
    # Der Rückweg kennt beide Postfächer.
    assert weg.konto_id == "ka"
    assert weg.ziel_konto_id == "kb"


def test_flags_und_datum_wandern_mit(db, welt):
    """⚠️ Ohne sie ist nach einem Umzug jede Mail ungelesen und von heute.

    Bei tausend Mails ist das Postfach damit unbrauchbar.
    """
    _, ziel_srv, _, ziel, nachrichten = welt

    handeln.verschieben(db, nachrichten, ziel)

    _, _, flags, datum = ziel_srv.angehaengt[0]
    assert any(b"Seen" in f for f in flags)
    assert datum == datetime(2026, 3, 5, 9, 0, tzinfo=timezone.utc)


def test_recent_wird_nicht_mitgeschickt(db, welt):
    """``\\Recent`` gehört dem Server, nicht der Nachricht — manche weisen es ab."""
    quelle_srv, ziel_srv, _, ziel, nachrichten = welt
    for eintrag in quelle_srv.ordner["INBOX"]["nachrichten"].values():
        eintrag["schlagworte"] = ["\\Recent"]

    handeln.verschieben(db, nachrichten, ziel)

    for _, _, flags, _ in ziel_srv.angehaengt:
        assert not any(b"ecent" in f for f in flags)


def test_kommt_nichts_an_wird_nichts_geloescht(db, welt):
    """⚠️ **Der Test, um den es geht.**

    ``APPEND`` ohne Fehler heißt nicht, dass die Mail im Ordner liegt: Quote,
    ein Filter auf dem Zielserver, ein stiller Ablagekorb. Wer sich darauf
    verlässt und löscht, hat die Post vernichtet.
    """
    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt
    ziel_srv.nimmt_wirklich_an = False

    with pytest.raises(handeln.HandelnFehler) as fehler:
        handeln.verschieben(db, nachrichten, ziel)

    assert "ziel_unvollstaendig" == str(fehler.value)
    # Nichts weg, weder auf dem Server noch in der Datenbank.
    assert quelle_srv.geloescht == []
    assert sorted(quelle_srv.ordner["INBOX"]["nachrichten"]) == [1, 2]
    assert db.query(Nachricht).filter(Nachricht.ordner_id == quelle.id).count() == 2


def test_geloescht_wird_erst_nach_dem_nachsehen(db, welt, monkeypatch):
    """Die Reihenfolge selbst, nicht ihr Ergebnis."""
    quelle_srv, ziel_srv, _, ziel, nachrichten = welt
    ablauf: list[str] = []

    echtes_append = ziel_srv.append
    echtes_search = ziel_srv.search
    echtes_expunge = quelle_srv.uid_expunge

    def append(*a, **k):
        ablauf.append("anhaengen")
        return echtes_append(*a, **k)

    def search(*a, **k):
        ablauf.append("nachsehen")
        return echtes_search(*a, **k)

    def expunge(*a, **k):
        ablauf.append("loeschen")
        return echtes_expunge(*a, **k)

    monkeypatch.setattr(ziel_srv, "append", append)
    monkeypatch.setattr(ziel_srv, "search", search)
    monkeypatch.setattr(quelle_srv, "uid_expunge", expunge)

    handeln.verschieben(db, nachrichten, ziel)

    assert ablauf.index("anhaengen") < ablauf.index("nachsehen")
    assert ablauf.index("nachsehen") < ablauf.index("loeschen")


# --- Rückgängig über die Grenze ------------------------------------------- #


def _zeilen(db, ordner: Ordner) -> list[str]:
    db.expire_all()
    return sorted(n.betreff for n in db.query(Nachricht).filter_by(ordner_id=ordner.id))


def test_rueckgaengig_holt_die_mail_aus_dem_anderen_postfach(klient, db, welt):
    """⚠️ **Bis zum 27.09.2026 ging das ins Leere.** Der Rückweg trug
    ``ziel_konto_id``, die Adresse ``/zurueck`` verwarf das Feld still, und
    gesucht wurde im QUELLpostfach unter dem Pfad des Ziels. Gefunden wurde
    nichts, gemeldet wurde 0, und die Mail blieb im anderen Postfach.

    Geprüft über die Adresse, nicht über den Dienst: Genau dort ging das Feld
    verloren.
    """
    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt
    weg = handeln.verschieben(db, nachrichten, ziel)
    assert len(ziel_srv.ordner["Archiv"]["nachrichten"]) == 2

    antwort = klient.post("/api/nachrichten/zurueck", json=weg.__dict__)

    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["bewegt"] == 2
    # Auf beiden Servern ...
    assert ziel_srv.ordner["Archiv"]["nachrichten"] == {}
    assert len(quelle_srv.ordner["INBOX"]["nachrichten"]) == 2
    # ... und in nexmails Datenbank, ohne dass jemand abgleicht.
    assert _zeilen(db, quelle) == ["Nummer 1", "Nummer 2"]
    assert _zeilen(db, ziel) == []


def test_rueckgaengig_fasst_kein_fremdes_postfach_an(klient, db, welt):
    """⚠️ **``ziel_konto_id`` kommt aus dem Browser.** Ungeprüft hieße das:
    Wer die Kennung eines fremden Postfachs einsetzt, holt dessen Post in
    seins. Geprüft wird wie beim ersten Postfach, nicht geglaubt."""
    from app.models import Benutzer

    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt
    weg = handeln.verschieben(db, nachrichten, ziel)
    fremd = Benutzer(id="f" * 32, benutzername="fremd", anzeigename="Fremd", passwort_hash="x")
    db.add(fremd)
    db.flush()
    db.get(Konto, "kb").benutzer_id = fremd.id
    db.commit()

    antwort = klient.post("/api/nachrichten/zurueck", json=weg.__dict__)

    assert antwort.status_code == 404, antwort.text
    assert len(ziel_srv.ordner["Archiv"]["nachrichten"]) == 2
    assert quelle_srv.ordner["INBOX"]["nachrichten"] == {}


def test_rueckgaengig_ohne_verbindung_ist_502(klient, db, welt, monkeypatch):
    """Wie jede andere Handlung: Ein Mailserver, der nicht antwortet, ist ein
    502 mit dem Satz dazu, kein 500 ohne Erklärung."""
    _, _, _, ziel, nachrichten = welt
    weg = handeln.verschieben(db, nachrichten, ziel)

    def kein_netz(*a, **k):
        raise imapdienst.Verbindungsfehler(art="netz", kennung="Server not reachable.")

    monkeypatch.setattr(imapdienst, "verbinden", kein_netz)

    antwort = klient.post("/api/nachrichten/zurueck", json=weg.__dict__)

    assert antwort.status_code == 502, antwort.text
    assert antwort.json()["detail"] == "Server not reachable."


# --- Die UIDs der Quelle gelten nur unter ihrer UIDVALIDITY (20.12.2026) --- #


def _quelle_neu_nummerieren(quelle_srv) -> None:
    """Der Anbieter baut den Posteingang der Quelle neu auf: neue UIDVALIDITY.

    Unter UID 1 und 2 liegen danach andere Mails; die gemeinten haben neue UIDs.
    """
    alte = quelle_srv.ordner["INBOX"]["nachrichten"]
    quelle_srv.ordner["INBOX"]["uidvalidity"] = 200
    quelle_srv.ordner["INBOX"]["nachrichten"] = {}
    for uid, kennung in ((1, "<fremd-1@example.org>"), (2, "<fremd-2@example.org>")):
        quelle_srv.einwerfen("INBOX", uid, "Fremd", gelesen=True, roh=_roh(kennung, "Fremd"))
    for i, eintrag in enumerate(alte.values(), start=3):
        quelle_srv.ordner["INBOX"]["nachrichten"][i] = eintrag


def test_neue_uidvalidity_der_quelle_loescht_keine_fremde_mail(klient, db, welt):
    """⚠️ Der Server hat neu nummeriert, nexmail noch nicht abgeglichen.

    Mit den alten UIDs würde eine fremde Mail ins andere Postfach kopiert und
    an der Quelle endgültig gelöscht.
    """
    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt
    quelle.uidvalidity = 100
    db.commit()
    # Ein früherer Versuch hat die gemeinte Mail schon ins Ziel kopiert (der
    # schlimmste Fall der Reihenfolge: zweimal da). Dann besteht auch das
    # Nachsehen über die Message-ID, und nur die UIDVALIDITY hält auf.
    ziel_srv.einwerfen("Archiv", 1, "Nummer 1", gelesen=True, roh=_roh("<eins@example.org>", "Nummer 1"))
    _quelle_neu_nummerieren(quelle_srv)

    antwort = klient.post(
        "/api/nachrichten/verschieben", json={"ids": [nachrichten[0].id], "ordner_id": ziel.id}
    )

    assert antwort.status_code == 400
    assert antwort.json()["detail"] == "schlagwort_ordner_veraltet"
    assert quelle_srv.geloescht == [], "Eine fremde Mail wurde an der Quelle gelöscht."
    assert ziel_srv.angehaengt == []
    assert len(quelle_srv.ordner["INBOX"]["nachrichten"]) == 4


def test_beim_warten_neu_aufgebaute_quelle_loescht_keine_fremde_mail(
    klient, db, welt, monkeypatch
):
    """Der Abgleich hielt das Schloss und hat den neu nummerierten Ordner geholt.

    Die gemeinte Zeile ist danach fort (404); ihre alte UID meint jetzt eine
    andere Mail und darf an keinen der beiden Server gehen.
    """
    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt
    quelle.uidvalidity = 100
    db.commit()
    kennung = nachrichten[0].id
    echt = abgleich.HALTER.schloss
    gelaufen: list[bool] = []

    class Schloss:
        def __init__(self, konto_id):
            self._echt = echt(konto_id)

        def __enter__(self):
            if not gelaufen:
                gelaufen.append(True)
                from app.db import SessionLocal

                _quelle_neu_nummerieren(quelle_srv)
                with SessionLocal() as andere:
                    konto = andere.get(Konto, "ka")
                    ordner = andere.get(Ordner, quelle.id)
                    abgleich.ordner_abgleichen(quelle_srv, andere, konto, ordner)
                    andere.commit()
            return self._echt.__enter__()

        def __exit__(self, *a):
            return self._echt.__exit__(*a)

    monkeypatch.setattr(abgleich.HALTER, "schloss", Schloss)

    antwort = klient.post(
        "/api/nachrichten/verschieben", json={"ids": [kennung], "ordner_id": ziel.id}
    )

    assert antwort.status_code == 404, antwort.text
    assert quelle_srv.geloescht == []
    assert ziel_srv.angehaengt == []


def test_mit_gleicher_uidvalidity_wird_weiter_verschoben(klient, db, welt):
    """Kontrollfall: Stimmt die UIDVALIDITY, zieht die Mail wie bisher um."""
    quelle_srv, ziel_srv, quelle, ziel, nachrichten = welt
    quelle.uidvalidity = 100
    db.commit()

    antwort = klient.post(
        "/api/nachrichten/verschieben", json={"ids": [nachrichten[0].id], "ordner_id": ziel.id}
    )

    assert antwort.status_code == 200
    assert quelle_srv.geloescht == [1]
