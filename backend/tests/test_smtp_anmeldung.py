"""Anmelden am Postausgang mit XOAUTH2, gegen einen strengen Server (Issue #37).

⚠️ **Issue #37.** Bis 0.40.3 schickte nexmail ``AUTH XOAUTH2`` ohne EHLO davor:
Nach STARTTLS vergisst ``smtplib`` die Begrüßung (RFC 3207), bei Port 465 gab
es nie eine, und ``docmd`` holt sie nicht nach (``login`` schon). Ein strenger
Server wie Microsofts antwortet darauf mit 503 „bad sequence“, und nexmail
hielt die 503 für Erfolg (übernommen aus ``smtplib.auth``, wo sie nach einem
EHLO „schon angemeldet“ heißt). Der Verbindungstest meldete Erfolg, das
Senden scheiterte mit ``530 5.7.57 Client not authenticated to send mail``.

⚠️ **Die Leitung in ``test_senden_oauth.py`` konnte das nie zeigen:** Sie nimmt
jede Reihenfolge an und antwortet auf jedes AUTH mit 235. Deshalb spricht hier
das echte ``smtplib`` über einen echten Socket mit TLS (Zertifikat zur
Laufzeit erzeugt) mit einem Server, der die Reihenfolge prüft wie ein echter.
Der Test tauscht nur das Vertrauen in das Zertifikat, nicht den Weg.
"""

from __future__ import annotations

import base64
import datetime as dt
import ipaddress
import json
import socket
import ssl
import threading
from pathlib import Path

import pytest

from app.models import Benutzer
from app.services import imap as imapdienst
from app.services import mailoauth, senden
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture
from test_mailoauth import anbieter  # noqa: F401 - Fixture
from test_verfassen import _entwurf

#: Das Token, das der falsche Token-Endpunkt (``test_mailoauth.Anbieter``) ausgibt.
TOKEN = "zugriff-1"
#: Eines, das der Server stattdessen erwartet: Das ausgegebene wird dann abgelehnt.
ANDERES_TOKEN = "ein-anderes-token"


# --- Das Zertifikat --------------------------------------------------------- #


def _zertifikat_bauen(ordner: Path, *, ip: str = "", dns: str = "") -> tuple[Path, Path]:
    """Ein selbst signiertes Zertifikat für ``ip`` oder ``dns``, nur für diesen Lauf."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    schluessel = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "strict.test")])
    jetzt = dt.datetime.now(dt.timezone.utc)
    zert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(schluessel.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(jetzt - dt.timedelta(minutes=5))
        .not_valid_after(jetzt + dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(ip))] if ip else [x509.DNSName(dns)]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(schluessel, hashes.SHA256())
    )
    zert_datei = ordner / "zert.pem"
    schluessel_datei = ordner / "schluessel.pem"
    zert_datei.write_bytes(zert.public_bytes(serialization.Encoding.PEM))
    schluessel_datei.write_bytes(
        schluessel.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return zert_datei, schluessel_datei


@pytest.fixture(scope="module")
def zertifikat(tmp_path_factory) -> tuple[Path, Path]:
    """Das Zertifikat des Doppelgängers für 127.0.0.1; ihm wird vertraut."""
    return _zertifikat_bauen(tmp_path_factory.mktemp("smtp-tls"), ip="127.0.0.1")


@pytest.fixture(scope="module")
def fremdes_zertifikat(tmp_path_factory) -> tuple[Path, Path]:
    """Richtiger Rechnername, aber niemand vertraut ihm (selbst signiert)."""
    return _zertifikat_bauen(tmp_path_factory.mktemp("smtp-tls-fremd"), ip="127.0.0.1")


@pytest.fixture(scope="module")
def falscher_name(tmp_path_factory) -> tuple[Path, Path]:
    """Vertraut, aber für einen anderen Rechner ausgestellt."""
    return _zertifikat_bauen(tmp_path_factory.mktemp("smtp-tls-name"), dns="mail.example.org")


@pytest.fixture
def vertrauen(zertifikat, falscher_name, monkeypatch):
    """nexmail prüft gegen ``ssl.create_default_context()``; hier vertraut der
    genau den Zertifikaten ``zertifikat`` und ``falscher_name``."""
    echt = ssl.create_default_context

    def mit_doppelgaenger(*args, **kwargs):
        kontext = echt(*args, **kwargs)
        kontext.load_verify_locations(cafile=str(zertifikat[0]))
        kontext.load_verify_locations(cafile=str(falscher_name[0]))
        return kontext

    monkeypatch.setattr(ssl, "create_default_context", mit_doppelgaenger)


# --- Der strenge Server ----------------------------------------------------- #


class StrengerSmtp:
    """Ein SMTP-Server an 127.0.0.1, der sich an die Reihenfolge hält.

    - Begrüßung, EHLO nennt die Fähigkeiten: unverschlüsselt (587) nur
      ``STARTTLS``, verschlüsselt ``AUTH PLAIN XOAUTH2``.
    - Nach STARTTLS ist das EHLO vergessen (RFC 3207).
    - AUTH ohne EHLO davor: ``503``.
    - ``AUTH XOAUTH2`` mit falschem Token: ``334`` mit der Fehlerangabe, dann
      wartet er auf die leere Zeile und sagt ``535``.
    - MAIL ohne Anmeldung: ``530 5.7.57``.
    - ``auth_mit_503``: AUTH auch nach dem EHLO mit 503 beantwortet.

    Er schreibt mit, welche Befehle kamen (ohne Inhalt der Anmeldung).
    """

    def __init__(
        self,
        zertifikat: tuple[Path, Path],
        *,
        sicherheit: str = "starttls",
        benutzer: str = "",
        token: str = TOKEN,
        passwort: str = "",
        bietet_xoauth2: bool = True,
        sofort_absage: bool = False,
        auth_mit_503: bool = False,
        absage: str = "5.7.3 Authentication unsuccessful",
    ) -> None:
        self.sicherheit = sicherheit
        self.benutzer = benutzer
        self.token = token
        self.passwort = passwort
        self.bietet_xoauth2 = bietet_xoauth2
        self.sofort_absage = sofort_absage
        self.auth_mit_503 = auth_mit_503
        self.absage = absage
        self.kontext = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.kontext.load_cert_chain(str(zertifikat[0]), str(zertifikat[1]))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        # Kurz, damit ``schliessen`` den Faden nicht warten lässt.
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        #: Je Verbindung die Befehle in ihrer Reihenfolge, mit der Antwort.
        self.verbindungen: list[list[tuple[str, int]]] = []
        #: Was per DATA ankam.
        self.mails: list[bytes] = []
        #: Je Verbindung: war sie am Ende angemeldet?
        self.angemeldet: list[bool] = []
        self.fehler: list[BaseException] = []
        #: Verbindungen, deren TLS-Handschlag der Gegenüber abbrach.
        self.handschlag_abgebrochen = 0
        self._ende = threading.Event()
        self.faden = threading.Thread(target=self._annehmen, daemon=True)
        self.faden.start()

    def schliessen(self) -> None:
        self._ende.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.faden.join(timeout=5)

    # -- Ablauf -- #

    def _annehmen(self) -> None:
        while not self._ende.is_set():
            try:
                roh, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                self._bedienen(roh)
            except (ConnectionResetError, BrokenPipeError):
                # Der Gegenüber hat aufgelegt (etwa nach TLS-Bytes an einen Klartextserver).
                pass
            except Exception as fehler:  # noqa: BLE001 - der Test sieht es in ``fehler``
                self.fehler.append(fehler)
            finally:
                try:
                    roh.close()
                except OSError:
                    pass

    def _bedienen(self, roh: socket.socket) -> None:
        roh.settimeout(10)
        verbindung = roh
        tls = False
        if self.sicherheit == "ssl":
            try:
                verbindung = self.kontext.wrap_socket(roh, server_side=True)
            except (ssl.SSLError, OSError):
                self.handschlag_abgebrochen += 1
                return
            tls = True
        datei = verbindung.makefile("rb")
        protokoll: list[tuple[str, int]] = []
        self.verbindungen.append(protokoll)
        self.angemeldet.append(False)
        nummer = len(self.angemeldet) - 1
        hallo = False

        def antworten(code: int, *zeilen: str, befehl: str) -> None:
            protokoll.append((befehl, code))
            text = b""
            for i, zeile in enumerate(zeilen):
                trenner = "-" if i < len(zeilen) - 1 else " "
                text += f"{code}{trenner}{zeile}\r\n".encode("ascii")
            verbindung.sendall(text)

        antworten(220, "strict.test ESMTP ready", befehl="(Begrüßung)")
        while True:
            zeile = datei.readline()
            if not zeile:
                return
            befehl = zeile.rstrip(b"\r\n")
            wort = befehl.split(b" ", 1)[0].upper().decode("ascii", "replace")
            if wort in ("EHLO", "HELO"):
                hallo = True
                if wort == "HELO":
                    antworten(250, "strict.test", befehl=wort)
                elif not tls:
                    antworten(250, "strict.test", "SIZE 1000000", "STARTTLS", befehl=wort)
                else:
                    verfahren = "AUTH PLAIN XOAUTH2" if self.bietet_xoauth2 else "AUTH PLAIN"
                    antworten(250, "strict.test", "SIZE 1000000", verfahren, "8BITMIME", befehl=wort)
            elif wort == "STARTTLS":
                if tls or not hallo:
                    antworten(503, "5.5.1 Bad sequence of commands", befehl=wort)
                    continue
                antworten(220, "2.0.0 Ready to start TLS", befehl=wort)
                try:
                    verbindung = self.kontext.wrap_socket(roh, server_side=True)
                except (ssl.SSLError, OSError):
                    self.handschlag_abgebrochen += 1
                    return
                datei = verbindung.makefile("rb")
                tls = True
                # RFC 3207: Was vor dem TLS gesagt wurde, gilt nicht mehr.
                hallo = False
            elif wort == "AUTH":
                teile = befehl.split(b" ")
                verfahren = teile[1].upper().decode("ascii", "replace") if len(teile) > 1 else ""
                anzeige = f"AUTH {verfahren}"
                if not hallo:
                    antworten(503, "5.5.2 Send hello first", befehl=anzeige)
                elif self.auth_mit_503:
                    antworten(503, "5.5.1 Bad sequence of commands", befehl=anzeige)
                elif not tls:
                    antworten(538, "5.7.11 Encryption required", befehl=anzeige)
                elif verfahren == "XOAUTH2" and self.bietet_xoauth2:
                    erwartet = mailoauth.xoauth2(self.benutzer, self.token).encode("utf-8")
                    angabe = base64.b64decode(teile[2]) if len(teile) > 2 else b""
                    if angabe == erwartet:
                        self.angemeldet[nummer] = True
                        antworten(235, "2.7.0 Authentication successful", befehl=anzeige)
                    elif self.sofort_absage:
                        antworten(535, self.absage, befehl=anzeige)
                    else:
                        fehlerangabe = base64.b64encode(
                            json.dumps({"status": "401", "schemes": "bearer"}).encode()
                        ).decode()
                        antworten(334, fehlerangabe, befehl=anzeige)
                        leer = datei.readline().rstrip(b"\r\n")
                        if leer:
                            antworten(501, "5.5.2 Expected an empty line", befehl="(Antwort auf 334)")
                        else:
                            antworten(535, self.absage, befehl="(leere Zeile)")
                elif verfahren == "PLAIN":
                    angabe = base64.b64decode(teile[2]) if len(teile) > 2 else b""
                    if angabe == f"\0{self.benutzer}\0{self.passwort}".encode():
                        self.angemeldet[nummer] = True
                        antworten(235, "2.7.0 Authentication successful", befehl=anzeige)
                    else:
                        antworten(535, self.absage, befehl=anzeige)
                else:
                    antworten(504, "5.7.4 Unrecognized authentication type", befehl=anzeige)
            elif wort == "MAIL":
                if not self.angemeldet[nummer]:
                    antworten(530, "5.7.57 Client not authenticated to send mail", befehl=wort)
                else:
                    antworten(250, "2.1.0 Sender OK", befehl=wort)
            elif wort == "RCPT":
                code = 250 if self.angemeldet[nummer] else 530
                antworten(code, "2.1.5 Recipient OK" if code == 250 else "5.7.57 Not authenticated", befehl=wort)
            elif wort == "DATA":
                antworten(354, "Start mail input", befehl=wort)
                teile_daten = []
                while True:
                    z = datei.readline()
                    if not z or z == b".\r\n":
                        break
                    teile_daten.append(z)
                self.mails.append(b"".join(teile_daten))
                antworten(250, "2.6.0 Queued mail for delivery", befehl="(Inhalt)")
            elif wort in ("RSET", "NOOP"):
                antworten(250, "2.0.0 OK", befehl=wort)
            elif wort == "QUIT":
                antworten(221, "2.0.0 Bye", befehl=wort)
                return
            elif not befehl:
                antworten(500, "5.3.3 Unrecognized command", befehl="(leere Zeile)")
            else:
                antworten(500, "5.3.3 Unrecognized command", befehl=wort)

    # -- Auswertung -- #

    def abgebrochene_handschlaege(self, erwartet: int, frist: float = 5.0) -> int:
        """Der Gegenüber bricht ab, bevor der Faden des Servers es merkt:
        kurz warten, bis die Zahl erreicht ist (nie auf die Uhr allein)."""
        import time

        ende = time.monotonic() + frist
        while self.handschlag_abgebrochen < erwartet and time.monotonic() < ende:
            time.sleep(0.01)
        return self.handschlag_abgebrochen

    def befehle(self, nummer: int = -1) -> list[str]:
        return [b for b, _ in self.verbindungen[nummer]]


@pytest.fixture
def strenger(zertifikat, vertrauen):
    """Baut auf Wunsch einen Server; am Ende gehen alle wieder zu."""
    offen: list[StrengerSmtp] = []

    def bauen(mit_zertifikat: tuple[Path, Path] | None = None, **optionen) -> StrengerSmtp:
        server = StrengerSmtp(mit_zertifikat or zertifikat, **optionen)
        offen.append(server)
        return server

    yield bauen
    for server in offen:
        server.schliessen()
        assert server.fehler == [], server.fehler


@pytest.fixture
def imap_ablage(monkeypatch):
    """Die Gesendet-Ablage geht an einen IMAP-Doppelgänger, nicht ins Netz."""
    server = FalscherServer()
    server.anlegen("INBOX")
    monkeypatch.setattr(senden.imapdienst, "verbinden", lambda *a, **k: server)
    return server


def _mit_zustimmung(db, konto, art: str, server: StrengerSmtp, sicherheit: str):  # noqa: F811
    person = db.query(Benutzer).one()
    mailoauth.anbieter_setzen(db, art, "kennung", "geheim")
    zugang = mailoauth.einloesen(db, person, art, "code-1", "https://mail.example.com/z")
    konto.oauth_zugang_id = zugang.id
    konto.smtp_server = "127.0.0.1"
    konto.smtp_port = server.port
    konto.smtp_sicherheit = sicherheit
    db.commit()
    return zugang


# --- Senden ----------------------------------------------------------------- #


@pytest.mark.parametrize("sicherheit", ["starttls", "ssl"])
@pytest.mark.parametrize("art", ["microsoft", "google"])
def test_mit_zustimmung_geht_die_mail_hinaus(
    db, konto, anbieter, strenger, imap_ablage, art, sicherheit  # noqa: F811
):
    """Der gemeldete Fall: 587 mit STARTTLS (und 465 dazu), Microsoft und Google."""
    server = strenger(sicherheit=sicherheit, benutzer=konto.smtp_benutzer)
    _mit_zustimmung(db, konto, art, server, sicherheit)

    zeile = senden.einreihen(db, konto, _entwurf())
    senden.versenden(db, zeile)

    db.refresh(zeile)
    assert zeile.stand == "gesendet", zeile.letzter_fehler
    assert len(server.mails) == 1
    befehle = server.befehle()
    # Erst die Begrüßung (nach TLS noch einmal), dann die Anmeldung, dann die Post.
    vor_auth = befehle[: befehle.index("AUTH XOAUTH2")]
    assert vor_auth[-1] == "EHLO"
    assert ("AUTH XOAUTH2", 235) in server.verbindungen[-1]
    assert befehle.index("AUTH XOAUTH2") < befehle.index("MAIL")


def test_eine_abgelehnte_zustimmung_wird_nicht_als_versand_abgelehnt_gemeldet(
    db, konto, anbieter, strenger, imap_ablage  # noqa: F811
):
    """Eine Absage der Anmeldung ist keine Absage der Mail: Der Eintrag bleibt
    wiederholbar und kommt nie bis MAIL."""
    server = strenger(benutzer=konto.smtp_benutzer, token=ANDERES_TOKEN)
    _mit_zustimmung(db, konto, "microsoft", server, "starttls")

    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    assert zeile.stand == "wartet"
    assert server.mails == []
    assert "MAIL" not in server.befehle()
    assert ("AUTH XOAUTH2", 334) in server.verbindungen[-1]
    assert ("(leere Zeile)", 535) in server.verbindungen[-1]


def test_der_passwortweg_laeuft_wie_vorher(db, konto, strenger, imap_ablage):  # noqa: F811
    """Kontrollfall: ``login()`` holt das EHLO selbst nach; daran ändert sich nichts."""
    server = strenger(benutzer=konto.smtp_benutzer, passwort="geheim")
    konto.smtp_server = "127.0.0.1"
    konto.smtp_port = server.port
    db.commit()

    zeile = senden.einreihen(db, konto, _entwurf())
    senden.versenden(db, zeile)

    db.refresh(zeile)
    assert zeile.stand == "gesendet", zeile.letzter_fehler
    assert ("AUTH PLAIN", 235) in server.verbindungen[-1]
    assert len(server.mails) == 1


# --- Der Verbindungstest ---------------------------------------------------- #


@pytest.mark.parametrize("sicherheit", ["starttls", "ssl"])
def test_der_verbindungstest_meldet_erfolg_nur_nach_gelungener_anmeldung(strenger, sicherheit):
    server = strenger(sicherheit=sicherheit, benutzer="kim@example.org")

    imapdienst.smtp_pruefen("127.0.0.1", server.port, sicherheit, "kim@example.org", "", token=TOKEN)

    assert server.angemeldet == [True]
    assert ("AUTH XOAUTH2", 235) in server.verbindungen[0]


@pytest.mark.parametrize("sicherheit", ["starttls", "ssl"])
def test_der_verbindungstest_meldet_ein_abgelehntes_token(strenger, sicherheit):
    """⚠️ Bis 0.40.3 meldete er hier Erfolg: Die 503 auf das AUTH ohne EHLO galt
    als Anmeldung."""
    server = strenger(sicherheit=sicherheit, benutzer="kim@example.org", token=ANDERES_TOKEN)

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        imapdienst.smtp_pruefen("127.0.0.1", server.port, sicherheit, "kim@example.org", "", token=TOKEN)

    assert fehler.value.art == imapdienst.Fehlerart.ANMELDUNG
    assert server.angemeldet == [False]
    # Nach der 334 die leere Zeile, und danach nichts, was der Server nicht versteht.
    assert ("(leere Zeile)", 535) in server.verbindungen[0]
    assert all(code != 500 for _, code in server.verbindungen[0])


def test_eine_sofortige_absage_bekommt_keine_leere_zeile(strenger):
    """Die leere Zeile gehört nur hinter eine 334; nach einer 535 wäre sie ein
    Befehl, den der Server nicht kennt."""
    server = strenger(benutzer="kim@example.org", token=ANDERES_TOKEN, sofort_absage=True)

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        imapdienst.smtp_pruefen("127.0.0.1", server.port, "starttls", "kim@example.org", "", token=TOKEN)

    assert fehler.value.art == imapdienst.Fehlerart.ANMELDUNG
    assert ("AUTH XOAUTH2", 535) in server.verbindungen[0]
    assert "(leere Zeile)" not in server.befehle(0)


def test_ohne_xoauth2_im_angebot_wird_nicht_ins_blaue_angemeldet(strenger):
    """Bietet der Server XOAUTH2 nicht an (etwa der falsche Port oder ein Server
    ohne OAuth), sagt nexmail das, statt das Token trotzdem hinzuschicken."""
    server = strenger(benutzer="kim@example.org", bietet_xoauth2=False)

    with pytest.raises(imapdienst.Verbindungsfehler):
        imapdienst.smtp_pruefen("127.0.0.1", server.port, "starttls", "kim@example.org", "", token=TOKEN)

    assert not any(b.startswith("AUTH") for b in server.befehle(0))
    assert server.angemeldet == [False]


def test_der_verbindungstest_mit_passwort_laeuft_wie_vorher(strenger):
    """Kontrollfall für den Verbindungstest."""
    server = strenger(benutzer="kim@example.org", passwort="richtig")

    imapdienst.smtp_pruefen("127.0.0.1", server.port, "starttls", "kim@example.org", "richtig")

    assert server.angemeldet == [True]


def test_eine_503_ist_auch_nach_dem_ehlo_keine_anmeldung(strenger):
    """Auf einer frischen Verbindung kann niemand „schon angemeldet“ sein; eine
    503 heißt dort immer „falsche Reihenfolge“."""
    server = strenger(benutzer="kim@example.org", auth_mit_503=True)

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        imapdienst.smtp_pruefen("127.0.0.1", server.port, "starttls", "kim@example.org", "", token=TOKEN)

    assert fehler.value.art == imapdienst.Fehlerart.ANMELDUNG
    assert ("AUTH XOAUTH2", 503) in server.verbindungen[0]
    assert "(leere Zeile)" not in server.befehle(0)


# --- Das Zertifikat wird geprüft, auch auf 465 ------------------------------ #
#
# ⚠️ Bis 20.12.2026 prüfte nexmail auf Port 465 gar nichts (``SMTP_SSL`` ohne
# ``context``): Passwort und Token gingen an jeden Server, der sich meldete.


def _kein_auth(server: StrengerSmtp) -> None:
    """Weder Passwort noch Token sind beim Server angekommen."""
    for befehle in server.verbindungen:
        assert not any(b.startswith("AUTH") for b, _ in befehle), befehle
    assert server.angemeldet == [False] * len(server.angemeldet)
    assert server.mails == []


@pytest.mark.parametrize("sicherheit", ["ssl", "starttls"])
@pytest.mark.parametrize("welches", ["fremdes_zertifikat", "falscher_name"])
@pytest.mark.parametrize("weg", ["token", "passwort"])
def test_der_verbindungstest_lehnt_ein_ungueltiges_zertifikat_ab(
    strenger, request, sicherheit, welches, weg
):
    """587 ist der Kontrollfall: Dort wurde immer geprüft."""
    server = strenger(
        mit_zertifikat=request.getfixturevalue(welches),
        sicherheit=sicherheit,
        benutzer="kim@example.org",
        passwort="richtig",
    )
    token = TOKEN if weg == "token" else ""
    passwort = "" if weg == "token" else "richtig"

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        imapdienst.smtp_pruefen(
            "127.0.0.1", server.port, sicherheit, "kim@example.org", passwort, token=token
        )

    assert fehler.value.art == imapdienst.Fehlerart.VERSCHLUESSELUNG
    assert fehler.value.kennung == "zertifikat_ungueltig"
    assert server.abgebrochene_handschlaege(1) == 1
    _kein_auth(server)


@pytest.mark.parametrize("sicherheit", ["ssl", "starttls"])
@pytest.mark.parametrize("welches", ["fremdes_zertifikat", "falscher_name"])
def test_senden_geht_nicht_an_ein_ungueltiges_zertifikat(
    db, konto, anbieter, strenger, imap_ablage, request, sicherheit, welches  # noqa: F811
):
    server = strenger(
        mit_zertifikat=request.getfixturevalue(welches),
        sicherheit=sicherheit,
        benutzer=konto.smtp_benutzer,
    )
    _mit_zustimmung(db, konto, "microsoft", server, sicherheit)

    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    assert zeile.stand == "wartet"
    _, art, werte = senden.fehler_lesen(zeile.letzter_fehler)
    assert art == "zertifikat_ungueltig"
    assert werte == {"server": "127.0.0.1"}
    assert server.abgebrochene_handschlaege(1) == 1
    _kein_auth(server)


def test_eine_eigene_zertifizierungsstelle_ueber_ssl_cert_file(
    db, konto, fremdes_zertifikat, imap_ablage, monkeypatch, tmp_path  # noqa: F811
):
    """Wer eine eigene Zertifizierungsstelle hat, setzt ``SSL_CERT_FILE`` im
    Container; ``create_default_context`` liest die Variable bei jedem Aufruf.
    Ohne den Tausch des Vertrauens oben: nur die Variable."""
    server = StrengerSmtp(fremdes_zertifikat, sicherheit="ssl", benutzer=konto.smtp_benutzer, passwort="geheim")
    try:
        monkeypatch.setenv("SSL_CERT_FILE", str(fremdes_zertifikat[0]))
        konto.smtp_server = "127.0.0.1"
        konto.smtp_port = server.port
        konto.smtp_sicherheit = "ssl"
        db.commit()

        zeile = senden.einreihen(db, konto, _entwurf())
        senden.versenden(db, zeile)

        db.refresh(zeile)
        assert zeile.stand == "gesendet", zeile.letzter_fehler
        assert len(server.mails) == 1
    finally:
        server.schliessen()
    assert server.fehler == []


# --- Was der Benutzer bei einer Absage liest -------------------------------- #
#
# ⚠️ Bis 20.12.2026 stand eine abgewiesene Anmeldung roh als ``(535, b'…')`` im
# Postausgang, und ein Postfach mit Zustimmung las im Verbindungstest „user
# name or password was rejected“, obwohl es gar kein Passwort hat.

ABSAGE_MIT_ADRESSE = "5.7.3 Authentication unsuccessful for kim.beispiel@example.org"


def _ausgang_fehler(zeile) -> tuple[str, str, dict[str, str]]:
    return senden.fehler_lesen(zeile.letzter_fehler)


def test_senden_mit_abgelehnter_zustimmung_sagt_was_zu_tun_ist(
    db, konto, anbieter, strenger, imap_ablage, caplog  # noqa: F811
):
    from app.services.protokoll import adresse_kuerzen

    server = strenger(benutzer=konto.smtp_benutzer, token=ANDERES_TOKEN, absage=ABSAGE_MIT_ADRESSE)
    _mit_zustimmung(db, konto, "microsoft", server, "starttls")

    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    text, art, werte = _ausgang_fehler(zeile)
    assert art == "anmeldung_oauth_abgewiesen"
    assert werte == {}
    assert text == imapdienst.satz("anmeldung_oauth_abgewiesen", "en")
    # Die Antwort des Servers steht nicht im Postausgang, gekürzt im Protokoll.
    assert "535" not in zeile.letzter_fehler and "example.org" not in zeile.letzter_fehler
    protokoll = "\n".join(z.getMessage() for z in caplog.records)
    assert "kim.beispiel@example.org" not in protokoll
    assert adresse_kuerzen("kim.beispiel@example.org") in protokoll
    assert zeile.stand == "wartet"


def test_senden_mit_abgewiesenem_passwort_nennt_das_passwort(db, konto, strenger, imap_ablage):  # noqa: F811
    server = strenger(benutzer=konto.smtp_benutzer, passwort="ein-anderes")
    konto.smtp_server = "127.0.0.1"
    konto.smtp_port = server.port
    db.commit()

    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    text, art, _ = _ausgang_fehler(zeile)
    assert art == "anmeldung_abgewiesen"
    assert text == imapdienst.satz("anmeldung_abgewiesen", "en")
    assert zeile.stand == "wartet"


def test_senden_an_einen_server_ohne_xoauth2(db, konto, anbieter, strenger, imap_ablage):  # noqa: F811
    server = strenger(benutzer=konto.smtp_benutzer, bietet_xoauth2=False)
    _mit_zustimmung(db, konto, "google", server, "starttls")

    zeile = senden.einreihen(db, konto, _entwurf())
    with pytest.raises(senden.SendeFehler):
        senden.versenden(db, zeile)

    db.refresh(zeile)
    text, art, _ = _ausgang_fehler(zeile)
    assert art == "oauth_nicht_angeboten"
    assert text == imapdienst.satz("oauth_nicht_angeboten", "en")
    _kein_auth(server)


@pytest.mark.parametrize(
    ("optionen", "token", "passwort", "kennung"),
    [
        ({"token": ANDERES_TOKEN}, TOKEN, "", "anmeldung_oauth_abgewiesen"),
        ({"bietet_xoauth2": False}, TOKEN, "", "oauth_nicht_angeboten"),
        ({"passwort": "richtig"}, "", "falsch", "anmeldung_abgewiesen"),
    ],
)
def test_der_verbindungstest_nennt_den_weg_der_anmeldung(strenger, optionen, token, passwort, kennung):
    server = strenger(benutzer="kim@example.org", absage=ABSAGE_MIT_ADRESSE, **optionen)

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        imapdienst.smtp_pruefen("127.0.0.1", server.port, "starttls", "kim@example.org", passwort, token=token)

    assert fehler.value.kennung == kennung
    assert fehler.value.art == imapdienst.Fehlerart.ANMELDUNG
    assert "example.org" not in fehler.value.text


@pytest.mark.parametrize(
    "art", ["anmeldung_abgewiesen", "anmeldung_oauth_abgewiesen", "oauth_nicht_angeboten", "zertifikat_ungueltig"]
)
def test_jede_art_der_anmeldung_hat_ihren_satz_in_der_oberflaeche(art):
    """Die Oberfläche setzt ``ausgang.fehler_<art>`` zusammen; fehlt der
    Schlüssel, stünde dort nur der englische Satz des Servers."""
    ordner = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n"
    for sprache in ("de", "en"):
        katalog = json.loads((ordner / f"{sprache}.json").read_text(encoding="utf-8"))
        assert katalog["ausgang"].get(f"fehler_{art}"), (sprache, art)
    assert art in imapdienst.SAETZE


# --- Ein abgelehntes Zertifikat ist kein vertauschter Port ------------------ #


@pytest.mark.parametrize("welches", ["fremdes_zertifikat", "falscher_name"])
def test_imap_nennt_ein_ungueltiges_zertifikat(strenger, request, welches):
    """Für den Handschlag reicht ein TLS-Server; IMAP spricht danach niemand."""
    server = strenger(mit_zertifikat=request.getfixturevalue(welches), sicherheit="ssl")

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        imapdienst.verbinden("127.0.0.1", server.port, "ssl", "kim@example.org", "richtig")

    assert fehler.value.art == imapdienst.Fehlerart.VERSCHLUESSELUNG
    assert fehler.value.kennung == "zertifikat_ungueltig"
    assert fehler.value.werte == {"server": "127.0.0.1"}
    assert server.abgebrochene_handschlaege(1) == 1


@pytest.mark.parametrize("weg", ["smtp", "imap"])
def test_ein_klartextserver_auf_dem_ssl_port_behaelt_den_alten_satz(strenger, weg):
    """Kein Zertifikatsfehler, sondern vertauschte Verschlüsselung."""
    server = strenger(sicherheit="starttls", benutzer="kim@example.org", passwort="richtig")

    with pytest.raises(imapdienst.Verbindungsfehler) as fehler:
        if weg == "smtp":
            imapdienst.smtp_pruefen("127.0.0.1", server.port, "ssl", "kim@example.org", "richtig")
        else:
            imapdienst.verbinden("127.0.0.1", server.port, "ssl", "kim@example.org", "richtig")

    assert fehler.value.art == imapdienst.Fehlerart.VERSCHLUESSELUNG
    assert fehler.value.kennung == "verschluesselung"
    _kein_auth(server)
