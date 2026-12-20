"""Was der Mailserver beim Senden ablehnt, und was nexmail daraus macht.

⚠️ **Hier spricht das echte ``smtplib`` mit einem echten Socket**, wie in
``test_smtp_crlf.py``. Ein Doppelgänger, der ``_smtp_senden`` ersetzt, sähe
nicht, was ``sendmail`` bei abgelehnten Empfängern zurückgibt oder wirft, und
genau dort lag der Fehler: Die Rückgabe wurde weggeworfen.

Der Doppelgänger nimmt beliebig viele Verbindungen an und lehnt bei ``RCPT``
genau die Adressen ab, die in ``ablehnen`` stehen, mit dem Code dort.
"""

from __future__ import annotations

import smtplib
import socket
import threading
from email import message_from_bytes

import pytest

from app.models import Ausgang, Ordner
from app.services import senden
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture
from test_verfassen import _entwurf


class AblehnenderServer:
    """Ein SMTP-Server, der einzelne Empfänger ablehnt (550 oder 450)."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        #: Adresse (klein) -> (Code, Text)
        self.ablehnen: dict[str, tuple[int, str]] = {}
        #: Je angenommener Mail: (Empfänger, Daten)
        self.zugestellt: list[tuple[list[str], bytes]] = []
        self.faden = threading.Thread(target=self._annehmen, daemon=True)
        self.faden.start()

    def _annehmen(self) -> None:
        while True:
            try:
                verbindung, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._bedienen, args=(verbindung,), daemon=True).start()

    def _bedienen(self, verbindung) -> None:
        with verbindung:
            datei = verbindung.makefile("rb")

            def antworten(zeile: str) -> None:
                verbindung.sendall(zeile.encode("ascii") + b"\r\n")

            antworten("220 mx.test ESMTP")
            empfaenger: list[str] = []
            while True:
                zeile = datei.readline()
                if not zeile:
                    return
                befehl = zeile.strip()
                gross = befehl.upper()
                if gross.startswith((b"EHLO", b"HELO")):
                    antworten("250 mx.test")
                elif gross.startswith(b"MAIL"):
                    empfaenger = []
                    antworten("250 OK")
                elif gross.startswith(b"RCPT"):
                    adresse = befehl.split(b":", 1)[1].strip().strip(b"<>").decode().lower()
                    if adresse in self.ablehnen:
                        code, text = self.ablehnen[adresse]
                        antworten(f"{code} {text}")
                    else:
                        empfaenger.append(adresse)
                        antworten("250 OK")
                elif gross == b"DATA":
                    antworten("354 go ahead")
                    teile = []
                    while True:
                        stueck = datei.readline()
                        if stueck in (b".\r\n", b""):
                            break
                        teile.append(stueck)
                    self.zugestellt.append((list(empfaenger), b"".join(teile)))
                    antworten("250 queued")
                elif gross == b"RSET":
                    empfaenger = []
                    antworten("250 OK")
                elif gross == b"QUIT":
                    antworten("221 bye")
                    return
                else:
                    antworten("250 OK")


@pytest.fixture
def mx(monkeypatch):
    server = AblehnenderServer()

    class OhneTls(smtplib.SMTP):
        """Dieselbe Bibliothek, nur ohne TLS und Anmeldung zum Prüfserver."""

        def __init__(self, host, port, timeout=None):  # noqa: ARG002
            super().__init__("127.0.0.1", server.port, timeout=timeout)

        def starttls(self, *a, **k):  # noqa: ARG002
            return (220, b"ready")

        def login(self, *a, **k):  # noqa: ARG002
            return (235, b"ok")

    monkeypatch.setattr(senden.smtplib, "SMTP", OhneTls)
    yield server
    server.sock.close()


@pytest.fixture
def ablage(db, konto, monkeypatch):  # noqa: F811
    """Ein Postfach mit „Gesendet" auf einem IMAP-Doppelgänger."""
    db.add(Ordner(konto_id=konto.id, pfad="Sent Messages", name="Sent", rolle="gesendet"))
    db.add(Ordner(konto_id=konto.id, pfad="Drafts", name="Drafts", rolle="entwuerfe"))
    db.commit()
    db.refresh(konto)

    server = FalscherServer()
    server.anlegen("INBOX")
    server.anlegen("Sent Messages")
    server.anlegen("Drafts")
    server.abgelegt = []

    def append(pfad, roh, flags, zeitpunkt):  # noqa: ARG001
        server.abgelegt.append((pfad, roh))
        server.einwerfen(pfad, len(server.abgelegt), "X", gelesen=True, roh=roh)
        return f"[APPENDUID 1 {len(server.abgelegt)}]".encode()

    server.append = append
    monkeypatch.setattr(senden.imapdienst, "verbinden", lambda *a, **k: server)
    return konto, server


UNBEKANNT = (550, "5.1.1 <niemand@example.com>: Recipient address rejected: User unknown")


def _senden(klient, konto, **anders):
    nutzlast = {
        "konto_id": konto.id,
        "an": ["carla@example.net"],
        "betreff": "F5 Probe",
        "html": "<p>Hallo</p>",
    }
    nutzlast.update(anders)
    antwort = klient.post("/api/verfassen/senden", json=nutzlast)
    assert antwort.status_code == 200, antwort.text
    return antwort.json()


# --- Nur abgelehnte Empfänger ------------------------------------------- #


def test_ein_endgueltig_abgelehnter_empfaenger_wird_nicht_wiederholt(klient, db, mx, ablage):
    """5xx ist endgültig: gescheitert nach dem ersten Versuch, kein Nachholen."""
    konto, _ = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT

    ergebnis = _senden(klient, konto, an=["niemand@example.com"])

    assert ergebnis["stand"] == "gescheitert"
    zeile = db.get(Ausgang, ergebnis["id"])
    db.refresh(zeile)
    assert zeile.versuche == 1

    # Weder ein Neustart noch „nachschieben" versuchen es noch einmal.
    assert senden.warteschlange_abarbeiten(db)["versucht"] == 0
    assert klient.post("/api/verfassen/ausgang/nachschieben").json()["versucht"] == 0
    db.refresh(zeile)
    assert zeile.versuche == 1
    assert mx.zugestellt == []


def test_der_fehler_nennt_adresse_und_antwort_statt_eines_woerterbuchs(klient, db, mx, ablage):
    konto, _ = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT

    ergebnis = _senden(klient, konto, an=["niemand@example.com"])

    for text in (ergebnis["fehler"], klient.get("/api/verfassen/ausgang").json()[0]["letzter_fehler"]):
        assert "{" not in text and "b'" not in text and "(550," not in text
        assert "niemand@example.com" in text
        assert "550 5.1.1" in text
        assert "User unknown" in text
    assert ergebnis["fehler_art"] == "empfaenger_abgelehnt"
    assert "niemand@example.com (550 5.1.1" in ergebnis["fehler_werte"]["empfaenger"]

    zeile = klient.get("/api/verfassen/ausgang").json()[0]
    assert zeile["fehler_art"] == "empfaenger_abgelehnt"
    assert zeile["fehler_werte"] == ergebnis["fehler_werte"]


def test_ein_voruebergehend_abgelehnter_empfaenger_wird_wiederholt(klient, db, mx, ablage):
    """4xx heißt „später noch einmal": wartet, und der nächste Lauf stellt zu."""
    konto, _ = ablage
    mx.ablehnen["carla@example.net"] = (450, "4.2.0 Mailbox busy, try later")

    ergebnis = _senden(klient, konto)

    assert ergebnis["stand"] == "wartet"
    assert ergebnis["fehler_art"] == "empfaenger_voruebergehend"
    assert "450 4.2.0" in ergebnis["fehler"]

    del mx.ablehnen["carla@example.net"]
    assert senden.warteschlange_abarbeiten(db)["gesendet"] == 1
    assert [e for e, _ in mx.zugestellt] == [["carla@example.net"]]


def test_ein_endgueltig_abgewiesener_inhalt_wird_nicht_wiederholt(db, mx, ablage, monkeypatch):
    """Auch ein 5xx nach DATA ist endgültig, mit der Antwort des Servers."""
    konto, _ = ablage

    def abweisen(*a, **k):  # noqa: ARG001
        raise smtplib.SMTPDataError(552, b"5.3.4 Message size exceeds fixed limit")

    monkeypatch.setattr(smtplib.SMTP, "sendmail", abweisen)
    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    assert zeile.stand == "gescheitert"
    text, art, werte = senden.fehler_lesen(zeile.letzter_fehler)
    assert art == "versand_abgelehnt"
    assert werte["antwort"] == "552 5.3.4 Message size exceeds fixed limit"


def test_eine_abgelehnte_anmeldung_bleibt_wiederholbar(db, mx, ablage, monkeypatch):
    """535 behebt ein neues Passwort; danach soll die Post von selbst gehen."""
    konto, _ = ablage

    def abweisen(self, *a, **k):  # noqa: ARG001
        raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")

    monkeypatch.setattr(senden.smtplib.SMTP, "login", abweisen)
    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    assert zeile.stand == "wartet"


def test_aeltere_zeilen_mit_blossem_text_bleiben_lesbar(klient, db, ablage):
    """Was vor dem Update im Ausgang lag, trägt nur einen Text."""
    konto, _ = ablage
    zeile = senden.einreihen(db, konto, _entwurf(betreff="Alt"))
    zeile.stand = "gescheitert"
    zeile.letzter_fehler = "Connection refused"
    db.commit()

    eintrag = klient.get("/api/verfassen/ausgang").json()[0]
    assert eintrag["letzter_fehler"] == "Connection refused"
    assert eintrag["fehler_art"] == ""
    assert eintrag["fehler_werte"] == {}


# --- Erneut senden aus dem offenen Fenster ------------------------------- #


def test_erneut_senden_ersetzt_den_vorigen_versuch(klient, db, mx, ablage):
    """Kein Doppel im Postausgang: Der zweite Versuch nimmt den ersten mit."""
    konto, _ = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT

    erst = _senden(klient, konto, an=["niemand@example.com"])
    assert erst["stand"] == "gescheitert"

    zweit = _senden(klient, konto, an=["carla@example.net"], ersetzt_ausgang=erst["id"])

    assert zweit["stand"] == "gesendet"
    assert db.query(Ausgang).filter(Ausgang.id == erst["id"]).count() == 0
    assert not senden._datei(erst["id"]).exists()
    assert klient.get("/api/verfassen/ausgang").json() == []
    assert [e for e, _ in mx.zugestellt] == [["carla@example.net"]]


def test_ein_inzwischen_gesendeter_versuch_wird_nicht_verdoppelt(klient, db, mx, ablage):
    """Ging der erste doch noch hinaus, geht der zweite nicht auch noch."""
    konto, _ = ablage
    mx.ablehnen["carla@example.net"] = (450, "4.2.0 try later")
    erst = _senden(klient, konto)
    del mx.ablehnen["carla@example.net"]
    senden.warteschlange_abarbeiten(db)
    assert len(mx.zugestellt) == 1

    antwort = klient.post(
        "/api/verfassen/senden",
        json={
            "konto_id": konto.id,
            "an": ["carla@example.net"],
            "betreff": "F5 Probe",
            "html": "<p>Hallo</p>",
            "ersetzt_ausgang": erst["id"],
        },
    )

    assert antwort.status_code == 409
    assert antwort.json()["detail"] == "schon_unterwegs"
    assert len(mx.zugestellt) == 1


def test_ein_fremder_eintrag_wird_nicht_angefasst(klient, zweiter_klient, db, mx, ablage):
    from conftest import anmelden, zweiten_benutzer_anlegen

    konto, _ = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT
    fremd = _senden(klient, konto, an=["niemand@example.com"])

    zweiter, geheimnis2 = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)
    antwort = zweiter_klient.post(
        "/api/verfassen/senden",
        json={"konto_id": konto.id, "an": ["x@example.org"], "ersetzt_ausgang": fremd["id"]},
    )

    # Das fremde Postfach lehnt ab (404), und der Eintrag bleibt.
    assert antwort.status_code == 404
    assert db.query(Ausgang).filter(Ausgang.id == fremd["id"]).count() == 1


def test_die_gesendete_mail_ist_dieselbe_wie_vorher(klient, db, mx, ablage):
    """Kontrollfall: ohne Ablehnung geht alles wie bisher."""
    konto, server = ablage
    ergebnis = _senden(klient, konto)

    assert ergebnis["stand"] == "gesendet"
    assert ergebnis["fehler"] == "" and ergebnis["fehler_art"] == ""
    empfaenger, daten = mx.zugestellt[0]
    assert empfaenger == ["carla@example.net"]
    assert message_from_bytes(daten)["Subject"] == "F5 Probe"
    assert [p for p, _ in server.abgelegt] == ["Sent Messages"]


# --- Einer von mehreren abgelehnt ---------------------------------------- #


def _teilweise_pruefen(klient, db, mx, server, ausgang_id):
    """Was nach einem Teilversand gelten muss, egal auf welchem Weg er lief."""
    # Die übrigen haben die Mail, und sie liegt in „Gesendet".
    assert [e for e, _ in mx.zugestellt] == [["carla@example.net"]]
    assert [p for p, _ in server.abgelegt] == ["Sent Messages"]

    # Der Postausgang sagt, wer sie nicht bekam und warum.
    zeilen = klient.get("/api/verfassen/ausgang").json()
    assert [z["id"] for z in zeilen] == [ausgang_id]
    zeile = zeilen[0]
    assert zeile["gesendet"] is not None
    assert zeile["fehler_art"] == "teilweise_zugestellt"
    assert "niemand@example.com (550 5.1.1" in zeile["fehler_werte"]["empfaenger"]
    assert "carla@example.net" not in zeile["fehler_werte"]["empfaenger"]
    assert "niemand@example.com" in zeile["letzter_fehler"]

    # Und kein Lauf schickt sie noch einmal an die übrigen.
    senden.warteschlange_abarbeiten(db)
    senden.faellige_geplante(db)
    klient.post("/api/verfassen/ausgang/nachschieben")
    assert len(mx.zugestellt) == 1


def test_ein_abgelehnter_von_mehreren_wird_gemeldet(klient, db, mx, ablage):
    """Sofort gesendet: „gesendet" für die übrigen, und der Abgelehnte steht da."""
    konto, server = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT

    ergebnis = _senden(klient, konto, an=["carla@example.net", "niemand@example.com"])

    assert ergebnis["stand"] == "gesendet"
    assert ergebnis["fehler_art"] == "teilweise_zugestellt"
    assert "niemand@example.com" in ergebnis["fehler"]
    assert "niemand@example.com (550 5.1.1" in ergebnis["fehler_werte"]["empfaenger"]
    _teilweise_pruefen(klient, db, mx, server, ergebnis["id"])


def test_auch_der_geplante_versand_meldet_den_abgelehnten(klient, db, mx, ablage):
    """Geplant oder mit Rückhol-Frist: Das Fenster ist längst zu, wenn er abgelehnt wird."""
    konto, server = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT

    ergebnis = _senden(
        klient, konto, an=["carla@example.net"], kopie=["niemand@example.com"], rueckhol_sekunden=30
    )
    assert ergebnis["senden_ab"]
    zeile = db.get(Ausgang, ergebnis["id"])
    zeile.senden_ab = zeile.angelegt  # die Frist ist um
    db.commit()

    assert senden.faellige_geplante(db) == 1
    _teilweise_pruefen(klient, db, mx, server, ergebnis["id"])


def test_auch_der_versand_nach_einem_neustart_meldet_den_abgelehnten(klient, db, mx, ablage):
    konto, server = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT
    zeile = senden.einreihen(
        db, konto, _entwurf(an=["carla@example.net"], blindkopie=["niemand@example.com"])
    )

    senden.warteschlange_abarbeiten(db)

    _teilweise_pruefen(klient, db, mx, server, zeile.id)


def test_der_abbruch_legt_den_entwurf_nur_an_die_abgelehnten_ab(klient, db, mx, ablage):
    """Wer die Adresse im Entwurf berichtigt, schickt den übrigen nichts zweimal."""
    konto, server = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT
    mx.ablehnen["weg@example.org"] = UNBEKANNT
    ergebnis = _senden(
        klient,
        konto,
        an=["Carla <carla@example.net>", "niemand@example.com"],
        kopie=["sabine@example.org"],
        blindkopie=["weg@example.org", "heimlich@example.org"],
    )
    assert ergebnis["stand"] == "gesendet"

    antwort = klient.post(f"/api/verfassen/ausgang/{ergebnis['id']}/abbrechen")

    assert antwort.status_code == 200, antwort.text
    entwurf = message_from_bytes(next(r for p, r in server.abgelegt if p == "Drafts"))
    assert entwurf["To"] == "niemand@example.com"
    assert entwurf["Cc"] is None
    assert entwurf["Bcc"] == "weg@example.org"
    assert entwurf["Subject"] == "F5 Probe"
    assert klient.get("/api/verfassen/ausgang").json() == []
    assert not senden._datei(ergebnis["id"]).exists()


@pytest.mark.parametrize(
    "roh",
    [
        b"From: a@example.com\nTo: x@example.com, y@example.com\nCc: z@example.com\nSubject: s\n\nText\n",
        b"From: a@example.com\r\nTo: x@example.com, y@example.com\r\nSubject: s\r\n\r\nText\r\n",
        b"From: a@example.com\r\nSubject: s\r\nTo: x@example.com, y@example.com\r\n\r\nText\r\n",
        b"From: a@example.com\nSubject: s\nCc: x@example.com, y@example.com\n\nText\n",
        b"From: a@example.com\r\nSubject: s\r\nTo: x@example.com,\r\n y@example.com\r\n\r\nText\r\n",
        b"From: a@example.com\r\nSubject: s\r\nTo: x@example.com, y@example.com",
    ],
    ids=["lf", "crlf", "crlf-an-zuletzt", "lf-kopie-zuletzt", "crlf-gefaltet-zuletzt", "ohne-rumpf"],
)
def test_der_entwurf_an_die_abgelehnten_kennt_jedes_zeilenende(roh):
    """Auch mit CRLF und mit den Empfängern in der letzten Kopfzeile bleibt
    keiner der übrigen stehen, und Betreff und Text bleiben, was sie waren."""
    entwurf = message_from_bytes(senden._nur_an_die_abgelehnten(roh, ["y@example.com"]))

    sichtbar = (entwurf.get_all("To") or []) + (entwurf.get_all("Cc") or [])
    assert [a.strip() for a in sichtbar if a.strip()] == ["y@example.com"]
    assert entwurf["Subject"] == "s"
    assert entwurf["From"] == "a@example.com"
    assert entwurf.get_payload().strip() == ("" if roh.endswith(b"y@example.com") else "Text")


def test_ohne_ablehnung_bleibt_nichts_im_ausgang(klient, db, mx, ablage):
    """Kontrollfall: Mehrere Empfänger, keiner abgelehnt."""
    konto, server = ablage
    ergebnis = _senden(klient, konto, an=["carla@example.net", "sabine@example.org"])

    assert ergebnis["stand"] == "gesendet" and ergebnis["fehler"] == ""
    assert klient.get("/api/verfassen/ausgang").json() == []
    assert not senden._datei(ergebnis["id"]).exists()


# --- Das Datum der Zustellung ---------------------------------------------- #

ZUSTELLUNG = "Sun, 20 Dec 2026 14:02:00 +0100"


@pytest.mark.parametrize("weg", ["geplant", "neustart"])
def test_date_ist_der_zeitpunkt_der_zustellung(db, mx, ablage, monkeypatch, weg):
    """Geplant oder nach einem Neustart: ``Date`` sagt, wann sie hinausging,
    und die Kopie in „Gesendet" ist dieselbe Mail, mit derselben ``Message-ID``."""
    from app.models import utcnow

    konto, server = ablage
    zeile = senden.einreihen(
        db, konto, _entwurf(an=["carla@example.net"]), senden_ab=utcnow() if weg == "geplant" else None
    )
    eingereiht = message_from_bytes(senden._datei(zeile.id).read_bytes())
    assert eingereiht["Date"] != ZUSTELLUNG

    monkeypatch.setattr(senden, "formatdate", lambda localtime=False: ZUSTELLUNG)
    if weg == "geplant":
        assert senden.faellige_geplante(db) == 1
    else:
        assert senden.warteschlange_abarbeiten(db)["gesendet"] == 1

    draussen = message_from_bytes(mx.zugestellt[0][1])
    abgelegt = message_from_bytes(next(r for p, r in server.abgelegt if p == "Sent Messages"))
    assert draussen["Date"] == ZUSTELLUNG
    assert abgelegt["Date"] == ZUSTELLUNG
    assert len(draussen.get_all("Date")) == 1
    assert draussen["Message-ID"] == abgelegt["Message-ID"] == eingereiht["Message-ID"] == zeile.message_id
    # Sonst bleibt alles, wie es eingereiht wurde.
    assert draussen["Subject"] == eingereiht["Subject"]
    # (auf dem Draht mit CRLF, siehe ``mit_crlf``)
    text = draussen.get_payload(0).get_payload(decode=True).replace(b"\r\n", b"\n")
    assert text == eingereiht.get_payload(0).get_payload(decode=True)


@pytest.mark.parametrize(
    ("roh", "erwartet"),
    [
        (b"From: a@example.com\r\nDate: alt\r\nSubject: x\r\n\r\nDate: im Text\r\n",
         b"From: a@example.com\r\nDate: NEU\r\nSubject: x\r\n\r\nDate: im Text\r\n"),
        # gefaltet, und als letzte Kopfzeile
        (b"From: a@example.com\nDate: Mon,\n 1 Jan 2024\n\nText\n", b"From: a@example.com\nDate: NEU\n\nText\n"),
        # ohne Date
        (b"From: a@example.com\r\n\r\nText", b"Date: NEU\r\nFrom: a@example.com\r\n\r\nText"),
        # X-Original-Date bleibt
        (b"X-Original-Date: alt\r\nDate: alt\r\n\r\n", b"X-Original-Date: alt\r\nDate: NEU\r\n\r\n"),
    ],
)
def test_mit_versanddatum(monkeypatch, roh, erwartet):
    monkeypatch.setattr(senden, "formatdate", lambda localtime=False: "NEU")
    assert senden.mit_versanddatum(roh) == erwartet


# --- Zeilenumbrüche in Kopfzeilen aus der Anfrage -------------------------- #


def test_ein_betreff_mit_umbruch_wird_einzeilig(klient, db, mx, ablage):
    """Kein 500 mehr, und nichts wird eingeschleust: Der Umbruch wird ein Leerzeichen."""
    konto, server = ablage
    ergebnis = _senden(klient, konto, betreff="F5 inj\r\nBcc: heimlich@example.org")

    assert ergebnis["stand"] == "gesendet"
    empfaenger, daten = mx.zugestellt[0]
    assert empfaenger == ["carla@example.net"]
    mail = message_from_bytes(daten)
    assert mail["Subject"] == "F5 inj Bcc: heimlich@example.org"
    assert mail["Bcc"] is None


def test_ein_dateiname_mit_umbruch_wird_einzeilig(klient, db, mx, ablage):
    import base64

    konto, _ = ablage
    _senden(
        klient,
        konto,
        anlagen=[{"dateiname": "a\r\nb.txt", "mime_typ": "text/plain", "inhalt_b64": base64.b64encode(b"x").decode()}],
    )
    mail = message_from_bytes(mx.zugestellt[0][1])
    assert [t.get_filename() for t in mail.walk() if t.get_filename()] == ["a b.txt"]


@pytest.mark.parametrize(
    ("feld", "wert"),
    [
        ("an", ["carla@example.net\r\nBcc: heimlich@example.org"]),
        ("kopie", ["sabine@example.org\nX-Y: z"]),
        ("blindkopie", ["heimlich@example.org\r\n"]),
        ("in_reply_to", "<a@example.com>\r\nX-Y: z"),
        ("references", ["<a@example.com>\nX-Y: z"]),
    ],
)
@pytest.mark.parametrize("weg", ["/api/verfassen/senden", "/api/verfassen/entwurf"])
def test_ein_umbruch_in_einer_adresse_ist_ein_400_mit_kennung(klient, db, mx, ablage, feld, wert, weg):
    konto, _ = ablage
    nutzlast = {"konto_id": konto.id, "an": ["carla@example.net"], "betreff": "F5", "html": "<p>x</p>", feld: wert}

    antwort = klient.post(weg, json=nutzlast)

    assert antwort.status_code == 400, antwort.text
    assert antwort.json() == {"detail": "kopfzeile_mit_umbruch", "werte": {"feld": feld}}
    assert db.query(Ausgang).count() == 0
    assert mx.zugestellt == []


def test_ein_abgewiesener_umbruch_ersetzt_den_vorigen_versuch_nicht(klient, db, mx, ablage):
    konto, _ = ablage
    mx.ablehnen["niemand@example.com"] = UNBEKANNT
    erst = _senden(klient, konto, an=["niemand@example.com"])

    antwort = klient.post(
        "/api/verfassen/senden",
        json={"konto_id": konto.id, "an": ["x@example.org\r\n"], "ersetzt_ausgang": erst["id"]},
    )

    assert antwort.status_code == 400
    assert db.query(Ausgang).filter(Ausgang.id == erst["id"]).count() == 1
