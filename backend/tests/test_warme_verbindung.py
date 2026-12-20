"""Warme IMAP-Verbindungen: parken statt abmelden (20.12.2026).

⚠️ **Worum es geht.** Bis 0.40.3 baute jede Handlung eine eigene Verbindung auf
und meldete sich danach ab: fünf bis acht Umläufe zum Mailserver je Klick. Jetzt
parkt ``imap.fuer_konto`` die Verbindung nach einer Handlung im Halter, und die
nächste Handlung desselben Postfachs nimmt sie. Was dabei nie passieren darf:
zwei Verbindungen je Postfach, zwei Fäden an einer, eine tote geparkte Leitung
als Fehler beim Benutzer, eine Verbindung, die im Ruhezustand offen bleibt.

Zwei Doppelgänger: ``Leitung`` ersetzt den Klienten (zählt Aufbau, Befehle,
Abmeldungen; ein echtes ``socketpair`` darunter, damit ein Auflegen des Servers
auf der Leitung lesbar ist), ``ImapDoppel`` ist ein kleiner IMAP-Server über TCP
für die Wege, an denen der echte ``IMAPClient`` mitspielen muss.
"""

from __future__ import annotations

import imaplib
import socket
import threading
import time

import pytest

from app.models import Benutzer, Ordner
from app.services import abgleich, imap as imapdienst, konten
from conftest import einrichten


class Uhr:
    """Die Uhr des Halters, von Hand gestellt."""

    def __init__(self) -> None:
        self.jetzt = 1000.0

    def __call__(self) -> float:
        return self.jetzt

    def weiter(self, sekunden: float) -> None:
        self.jetzt += sekunden


class Zaehler:
    def __init__(self) -> None:
        self.aufbauten: list[Leitung] = []
        self.befehle: list[tuple[int, str]] = []
        self.abmeldungen = 0
        self.gekappt = 0
        self.zugleich = 0
        self.fremd = 0
        #: Offene Verbindungen je Benutzer, und das Höchste, das je zugleich offen war.
        self.offen: dict[str, int] = {}
        self.hoechstens: dict[str, int] = {}
        self._zaehlen = threading.Lock()

    def auf(self, benutzer: str, schritt: int) -> None:
        with self._zaehlen:
            self.offen[benutzer] = self.offen.get(benutzer, 0) + schritt
            self.hoechstens[benutzer] = max(self.hoechstens.get(benutzer, 0), self.offen[benutzer])


class Leitung:
    """Ein Klient, wie ``imap.verbinden`` ihn zurückgibt, nur ohne Mailserver."""

    def __init__(self, zaehler: Zaehler, benutzer: str) -> None:
        self.z = zaehler
        self.benutzer = benutzer
        self.nummer = len(zaehler.aufbauten) + 1
        self.mein, self.server = socket.socketpair()
        self.tot = False
        self.stumm_einmal = False
        self.belegt = threading.Lock()
        self.zu = False
        zaehler.aufbauten.append(self)
        zaehler.auf(benutzer, 1)

    def _schliessen(self) -> None:
        if not self.zu:
            self.zu = True
            self.z.auf(self.benutzer, -1)

    # Was der Server tun kann
    def auflegen(self) -> None:
        """Der Mailserver schließt die Verbindung (Leerlauf-Frist, Neustart)."""
        self.server.close()
        self.tot = True

    def _befehl(self, name: str) -> None:
        if not self.belegt.acquire(blocking=False):
            self.z.zugleich += 1
            raise AssertionError("two threads on one connection")
        try:
            self.z.befehle.append((self.nummer, name))
            if self.stumm_einmal:
                self.stumm_einmal = False
                raise socket.timeout("timed out")
            if self.tot:
                raise imaplib.IMAP4.abort("socket error: EOF")
            time.sleep(0.001)
        finally:
            self.belegt.release()

    # Die Muschelschalen von IMAPClient
    def socket(self):
        return self.mein

    def noop(self):
        self._befehl("NOOP")
        return (b"OK", [])

    def select_folder(self, pfad, readonly=False):  # noqa: ARG002
        self._befehl("SELECT")
        return {b"UIDVALIDITY": 1, b"EXISTS": 0}

    def add_flags(self, uids, flags):  # noqa: ARG002
        self._befehl("STORE")
        return {}

    def append(self, pfad, roh, flags=(), datum=None):  # noqa: ARG002
        self._befehl("APPEND")
        return b"OK"

    def has_capability(self, name):
        return name == "UNSELECT"

    def unselect_folder(self):
        self._befehl("UNSELECT")

    def delete_folder(self, pfad):  # noqa: ARG002
        self._befehl("DELETE")

    def nur_lesbar(self, pfad="INBOX", readonly=False):  # noqa: ARG002
        """``SELECT`` schreibend auf einen Ordner, der nur lesbar ist: imaplib wirft ``readonly``."""
        self._befehl("SELECT")
        raise imaplib.IMAP4.readonly("INBOX is not writable")

    def nein(self):
        """Eine Absage des Servers: Die Antwort kam vollständig, die Leitung ist heil."""
        self._befehl("NEIN")
        raise imaplib.IMAP4.error("NO [NONEXISTENT] no such mailbox")

    def logout(self):
        self.z.abmeldungen += 1
        self._schliessen()
        self.mein.close()

    def shutdown(self):
        self.z.gekappt += 1
        self._schliessen()
        try:
            self.mein.close()
        except OSError:
            pass


@pytest.fixture
def uhr(monkeypatch):
    u = Uhr()
    monkeypatch.setattr(abgleich.HALTER, "uhr", u)
    return u


@pytest.fixture
def warm(monkeypatch, uhr):  # noqa: ARG001
    """Warme Verbindungen an (die übrige Reihe läuft mit 0), 60 Sekunden."""
    monkeypatch.setattr(imapdienst, "warm_sekunden", lambda: 60)
    yield
    abgleich.HALTER.alle_kappen()


@pytest.fixture
def zaehler(monkeypatch):
    z = Zaehler()

    def verbinden(server, port, sicherheit, benutzer, passwort, app_passwort_wo="", token=""):  # noqa: ARG001
        klient = Leitung(z, benutzer)
        merker = imapdienst.VERBINDUNGEN_MERKEN.get()
        if merker is not None:
            merker.append(klient)
        return klient

    monkeypatch.setattr(imapdienst, "verbinden", verbinden)
    return z


def _postfach(db, person, adresse: str, benutzer: str) -> object:
    zugang = konten.Zugangsdaten(
        anzeigename=adresse,
        adresse=adresse,
        imap_server="imap.example",
        imap_port=993,
        imap_sicherheit="ssl",
        imap_benutzer=benutzer,
        imap_passwort="geheim",
        smtp_server="smtp.example",
        smtp_port=587,
        smtp_sicherheit="starttls",
        smtp_benutzer=adresse,
        smtp_passwort="geheim",
    )
    k = konten.anlegen(db, person, zugang)
    db.add(Ordner(konto_id=k.id, pfad="INBOX", name="INBOX", rolle="posteingang"))
    db.commit()
    db.refresh(k)
    return k


@pytest.fixture
def person(klient, db):
    einrichten(klient)
    return db.query(Benutzer).one()


@pytest.fixture
def konto(db, person):
    return _postfach(db, person, "anna@example.org", "anna")


@pytest.fixture
def mensch():
    """Wie in einer Anfrage (``middleware.WarmMiddleware``)."""
    marke = imapdienst.WARM_HALTEN.set(True)
    yield
    imapdienst.WARM_HALTEN.reset(marke)


def handlung(db, konto, *befehle: str, fehler: BaseException | None = None):
    """Eine Handlung, gebaut wie die rund vierzig Aufrufstellen im Code."""
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            for befehl in befehle or ("select",):
                if befehl == "select":
                    klient.select_folder("INBOX", readonly=False)
                elif befehl == "store":
                    klient.add_flags([1], [rb"\Seen"])
                elif befehl == "append":
                    klient.append("Sent", b"x", [rb"\Seen"])
                elif befehl == "nein":
                    try:
                        klient.nein()
                    except imaplib.IMAP4.error:
                        pass
            if fehler is not None:
                raise fehler
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass
        return klient


# --- Zwei Handlungen, eine Anmeldung -------------------------------------- #


def test_zwei_handlungen_brauchen_eine_anmeldung_und_kein_logout(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto, "select", "store")
    uhr.weiter(0.5)
    handlung(db, konto, "select", "store")
    assert len(zaehler.aufbauten) == 1
    assert zaehler.abmeldungen == 0
    assert konto.id in abgleich.HALTER.geparkt()
    # Kein NOOP und kein zweites Anmelden: nur die Befehle der Handlungen.
    assert [b for _, b in zaehler.befehle] == ["SELECT", "STORE", "SELECT", "STORE"]


def test_eine_lange_pause_kostet_keinen_zusaetzlichen_umlauf_bei_select(db, konto, warm, zaehler, mensch, uhr):
    """Der erste Befehl ist wiederholbar: Er ist selbst die Probe, ohne NOOP davor."""
    handlung(db, konto, "select")
    uhr.weiter(30)
    handlung(db, konto, "select", "store")
    assert len(zaehler.aufbauten) == 1
    assert [b for _, b in zaehler.befehle] == ["SELECT", "SELECT", "STORE"]


def test_vor_einem_append_nach_einer_pause_geht_ein_noop(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto, "select")
    uhr.weiter(5)
    handlung(db, konto, "append")
    assert [b for _, b in zaehler.befehle] == ["SELECT", "NOOP", "APPEND"]
    uhr.weiter(0.2)
    handlung(db, konto, "append")
    assert [b for _, b in zaehler.befehle][-1:] == ["APPEND"]
    assert zaehler.befehle[-2][1] == "APPEND"


def test_ohne_einstellung_wie_bisher(db, konto, zaehler, mensch, uhr, monkeypatch):  # noqa: ARG001
    """``NEXMAIL_IMAP_WARM_SEKUNDEN=0``: jede Handlung meldet sich an und ab."""
    monkeypatch.setattr(imapdienst, "warm_sekunden", lambda: 0)
    for _ in range(3):
        klient = handlung(db, konto, "select", "store")
        assert isinstance(klient, Leitung)
    assert len(zaehler.aufbauten) == 3
    assert zaehler.abmeldungen == 3
    assert abgleich.HALTER.geparkt() == {}


# --- Frist, Höchstalter, Aufräumer ------------------------------------------ #


def test_nach_der_frist_meldet_der_aufraeumer_ab(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto)
    uhr.weiter(30)
    assert abgleich.HALTER.aufraeumen() == 0
    uhr.weiter(31)
    assert abgleich.HALTER.aufraeumen() == 1
    assert zaehler.abmeldungen == 1
    assert abgleich.HALTER.geparkt() == {}
    handlung(db, konto)
    assert len(zaehler.aufbauten) == 2


def test_der_aufraeumer_stellt_sich_nicht_an(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto)
    uhr.weiter(61)
    gehalten = threading.Event()
    los = threading.Event()

    def halten():
        with abgleich.HALTER.schloss(konto.id):
            gehalten.set()
            los.wait(5)

    faden = threading.Thread(target=halten)
    faden.start()
    gehalten.wait(5)
    beginn = time.monotonic()
    assert abgleich.HALTER.aufraeumen() == 0
    assert time.monotonic() - beginn < 0.5
    los.set()
    faden.join(5)
    assert abgleich.HALTER.aufraeumen() == 1


def test_hoechstalter_auch_bei_dauerndem_klicken(db, konto, warm, zaehler, mensch, uhr):
    for _ in range(12):
        handlung(db, konto)
        uhr.weiter(55)
    # 12 x 55 s = 660 s: nach 600 s ab dem Aufbau ist Schluss, danach eine neue.
    # Die alte wird beim Leihen gekappt, nicht abgemeldet: Das spart dem
    # Wartenden den LOGOUT-Umlauf.
    assert len(zaehler.aufbauten) == 2
    assert zaehler.gekappt == 1


def test_der_hintergrund_benutzt_aber_verlaengert_nicht(db, konto, warm, zaehler, uhr):
    marke = imapdienst.WARM_HALTEN.set(True)
    try:
        handlung(db, konto)
    finally:
        imapdienst.WARM_HALTEN.reset(marke)
    frist = abgleich.HALTER.geparkt()[konto.id].warm_bis
    uhr.weiter(40)
    handlung(db, konto)  # der Takt
    assert len(zaehler.aufbauten) == 1
    assert abgleich.HALTER.geparkt()[konto.id].warm_bis == frist
    uhr.weiter(21)
    handlung(db, konto)  # der Takt nach der Frist: abmelden
    assert zaehler.abmeldungen == 1
    assert abgleich.HALTER.geparkt() == {}


def test_der_hintergrund_ohne_geparkte_meldet_ab_wie_bisher(db, konto, warm, zaehler, uhr):
    handlung(db, konto)
    handlung(db, konto)
    assert len(zaehler.aufbauten) == 2
    assert zaehler.abmeldungen == 2
    assert abgleich.HALTER.geparkt() == {}


# --- Was eine geparkte Verbindung unbrauchbar macht ------------------------- #


@pytest.mark.parametrize("befehle", [("select", "store"), ("append",), ("store",)])
def test_der_server_hat_aufgelegt_die_handlung_gelingt_trotzdem(db, konto, warm, zaehler, mensch, uhr, befehle):
    handlung(db, konto)
    zaehler.aufbauten[0].auflegen()
    uhr.weiter(10)
    handlung(db, konto, *befehle)  # keine Ausnahme
    assert len(zaehler.aufbauten) == 2
    assert zaehler.aufbauten[0].z.gekappt == 1
    # Die Befehle der Handlung liefen alle auf der neuen Leitung.
    assert [b for n, b in zaehler.befehle if n == 2] == [
        {"select": "SELECT", "store": "STORE", "append": "APPEND"}[b] for b in befehle
    ]
    assert abgleich.HALTER.geparkt()[konto.id].klient is zaehler.aufbauten[1]


def test_aufgelegt_nach_kurzer_pause_gelingt_auch(db, konto, warm, zaehler, mensch, uhr):
    """Unter einer Sekunde ohne NOOP: Dann zeigt das Auflegen sich auf der Leitung."""
    handlung(db, konto)
    zaehler.aufbauten[0].auflegen()
    uhr.weiter(0.2)
    handlung(db, konto, "store")
    assert len(zaehler.aufbauten) == 2


def test_eine_stumme_leitung_wird_ersetzt(db, konto, warm, zaehler, mensch, uhr):
    """Netz weg ohne Auflegen: Der erste Befehl läuft in die Frist, dann still neu."""
    handlung(db, konto)
    zaehler.aufbauten[0].stumm_einmal = True
    uhr.weiter(10)
    handlung(db, konto, "select")
    assert len(zaehler.aufbauten) == 2


def test_eine_ausnahme_im_block_wirft_die_verbindung_weg(db, konto, warm, zaehler, mensch, uhr):
    with pytest.raises(ValueError):
        handlung(db, konto, fehler=ValueError("fachlich"))
    assert abgleich.HALTER.geparkt() == {}
    assert zaehler.gekappt == 1
    assert zaehler.abmeldungen == 0
    handlung(db, konto)
    assert len(zaehler.aufbauten) == 2


def test_ein_abriss_unterwegs_wirft_sie_weg_auch_wenn_der_aufrufer_ihn_faengt(db, konto, warm, zaehler, mensch, uhr):
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            zaehler.aufbauten[0].stumm_einmal = True
            try:
                klient.select_folder("INBOX")
            except OSError:
                pass
        finally:
            klient.logout()
    assert abgleich.HALTER.geparkt() == {}
    assert zaehler.gekappt == 1


def test_eine_absage_des_servers_laesst_die_verbindung_heil(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto, "select", "nein")
    assert konto.id in abgleich.HALTER.geparkt()


def test_nur_lesbar_ist_keine_tote_leitung(db, konto, warm, zaehler, mensch, uhr, monkeypatch):
    handlung(db, konto)
    uhr.weiter(10)
    monkeypatch.setattr(Leitung, "select_folder", Leitung.nur_lesbar)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            with pytest.raises(imaplib.IMAP4.readonly):
                klient.select_folder("INBOX", readonly=False)
        finally:
            klient.logout()
    assert len(zaehler.aufbauten) == 1
    assert abgleich.HALTER.geparkt()[konto.id].klient is zaehler.aufbauten[0]


def test_nur_lesbar_mitten_in_der_handlung_laesst_die_leitung_heil(db, konto, warm, zaehler, mensch, uhr, monkeypatch):
    handlung(db, konto)
    uhr.weiter(0.2)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder("Sent", readonly=True)
            monkeypatch.setattr(Leitung, "select_folder", Leitung.nur_lesbar)
            with pytest.raises(imaplib.IMAP4.readonly):
                klient.select_folder("INBOX", readonly=False)
        finally:
            klient.logout()
    assert abgleich.HALTER.geparkt()[konto.id].klient is zaehler.aufbauten[0]


def test_geaenderte_zugangsdaten_nehmen_die_alte_nicht(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto)
    # Am Speicher vorbei geändert: Das Merkmal fängt es beim nächsten Leihen.
    konto.imap_server = "imap2.example"
    handlung(db, konto)
    assert len(zaehler.aufbauten) == 2
    assert zaehler.gekappt == 1
    assert abgleich.HALTER.geparkt()[konto.id].klient is zaehler.aufbauten[1]


def test_ein_neues_passwort_wirft_die_geparkte_sofort_hinaus(db, konto, person, warm, zaehler, mensch, uhr):
    handlung(db, konto)
    zugang = konten.Zugangsdaten(
        anzeigename="anna",
        adresse="anna@example.org",
        imap_server="imap.example",
        imap_port=993,
        imap_sicherheit="ssl",
        imap_benutzer="anna",
        imap_passwort="neu-und-geheim",
        smtp_server="smtp.example",
        smtp_port=587,
        smtp_sicherheit="starttls",
        smtp_benutzer="anna@example.org",
        smtp_passwort="",
    )
    konten.aendern(db, person, konto.id, zugang)
    assert abgleich.HALTER.geparkt() == {}
    assert zaehler.gekappt == 1


def test_ein_entferntes_postfach_nimmt_seine_verbindung_mit(db, konto, person, warm, zaehler, mensch, uhr):
    handlung(db, konto)
    konten.entfernen(db, person, konto.id)
    assert abgleich.HALTER.geparkt() == {}
    assert zaehler.gekappt == 1


# --- Wer nie eine geparkte bekommt ------------------------------------------ #


def test_ohne_schloss_eine_eigene_verbindung_die_nie_parkt(db, konto, warm, zaehler, mensch, uhr):
    """Die IDLE-Wache und der Verbindungstest verbinden ohne Schloss."""
    handlung(db, konto)
    geparkt = abgleich.HALTER.geparkt()[konto.id].klient
    eigene = imapdienst.fuer_konto(db, konto)
    assert isinstance(eigene, Leitung)
    assert eigene is not geparkt
    eigene.logout()
    assert abgleich.HALTER.geparkt()[konto.id].klient is geparkt


def test_das_schloss_eines_anderen_fadens_reicht_nicht(db, konto, warm, zaehler, mensch, uhr):
    handlung(db, konto)
    gehalten, los = threading.Event(), threading.Event()

    def halten():
        with abgleich.HALTER.schloss(konto.id):
            gehalten.set()
            los.wait(5)

    faden = threading.Thread(target=halten)
    faden.start()
    gehalten.wait(5)
    try:
        eigene = imapdienst.fuer_konto(db, konto)
        assert isinstance(eigene, Leitung)
        eigene.logout()
    finally:
        los.set()
        faden.join(5)
    assert len(zaehler.aufbauten) == 2


def test_die_postfachwache_leiht_nie(db, konto, warm, zaehler, mensch, uhr, monkeypatch):
    """``postfachwache._lauschen`` verbindet ohne Schloss: Ihre IDLE-Leitung ist nie die geparkte."""
    from app.services import postfachwache

    handlung(db, konto)
    geparkt = abgleich.HALTER.geparkt()[konto.id].klient
    gesehen = []
    monkeypatch.setattr(postfachwache, "_kann_idle", lambda klient: gesehen.append(klient) or False)
    konto.idle_aktiv = True
    db.commit()
    assert postfachwache._lauschen(konto.id, threading.Event()) == postfachwache.KEIN_IDLE
    assert gesehen and gesehen[0] is not geparkt and isinstance(gesehen[0], Leitung)
    assert abgleich.HALTER.geparkt()[konto.id].klient is geparkt


# --- Zwei Postfächer, mehrere Fäden ---------------------------------------- #


def test_zwei_postfaecher_und_mehrere_faeden_teilen_nie(db, person, warm, zaehler, monkeypatch):
    monkeypatch.setattr(abgleich.HALTER, "uhr", time.monotonic)
    a = _postfach(db, person, "anna@example.org", "anna")
    b = _postfach(db, person, "bert@example.org", "bert")
    kennungen = {a.id: "anna", b.id: "bert"}
    fehler: list[BaseException] = []
    from app.db import SessionLocal

    def arbeiten(konto_id: str, mensch: bool) -> None:
        imapdienst.WARM_HALTEN.set(mensch)
        try:
            with SessionLocal() as sitzung:
                k = sitzung.get(type(a), konto_id)
                for _ in range(40):
                    with abgleich.HALTER.schloss(konto_id):
                        klient = imapdienst.fuer_konto(sitzung, k)
                        try:
                            klient.select_folder("INBOX")
                            roh = klient.__dict__.get("_leih_klient", klient)
                            if roh.benutzer != kennungen[konto_id]:
                                zaehler.fremd += 1
                        finally:
                            klient.logout()
        except BaseException as f:  # noqa: BLE001
            fehler.append(f)

    halt = threading.Event()

    def aufraeumen():
        while not halt.is_set():
            abgleich.HALTER.aufraeumen()

    faeden = [threading.Thread(target=arbeiten, args=(k, m)) for k in (a.id, b.id) for m in (True, False, True)]
    putzer = threading.Thread(target=aufraeumen)
    putzer.start()
    beginn = time.monotonic()
    for f in faeden:
        f.start()
    for f in faeden:
        f.join(30)
    halt.set()
    putzer.join(5)
    assert not fehler
    assert time.monotonic() - beginn < 20
    assert zaehler.zugleich == 0
    assert zaehler.fremd == 0
    # Je Postfach nie mehr als eine Verbindung zugleich offen.
    assert zaehler.hoechstens == {"anna": 1, "bert": 1}


# --- Takt-Wache und Herunterfahren ----------------------------------------- #


def test_die_takt_wache_kennt_auch_die_wiederverwendete(db, konto, warm, zaehler, uhr):
    marke = imapdienst.WARM_HALTEN.set(True)
    try:
        handlung(db, konto)
    finally:
        imapdienst.WARM_HALTEN.reset(marke)
    offen: list = []
    merker = imapdienst.VERBINDUNGEN_MERKEN.set(offen)
    try:
        with abgleich.HALTER.schloss(konto.id):
            klient = imapdienst.fuer_konto(db, konto)
            try:
                assert offen == [zaehler.aufbauten[0]]
                klient.select_folder("INBOX")
                # Die Wache kappt (``takt.wache_runde``): Der nächste Befehl scheitert.
                for k in offen:
                    imapdienst.leitung_kappen(k)
                zaehler.aufbauten[0].tot = True
                with pytest.raises(imaplib.IMAP4.abort):
                    klient.add_flags([1], [rb"\Seen"])
            finally:
                klient.logout()
    finally:
        imapdienst.VERBINDUNGEN_MERKEN.reset(merker)
    assert abgleich.HALTER.geparkt() == {}


def test_geparkt_verlaesst_sie_die_liste_der_takt_wache(db, konto, warm, zaehler, mensch, uhr):
    """Sonst kappte die Wache nach 30 Minuten eine Leitung, die inzwischen ein Mensch benutzt."""
    offen: list = []
    merker = imapdienst.VERBINDUNGEN_MERKEN.set(offen)
    try:
        handlung(db, konto)  # frisch aufgebaut, gemerkt, geparkt
        assert offen == []
        handlung(db, konto)  # geliehen, gemerkt, wieder geparkt
        assert offen == []
    finally:
        imapdienst.VERBINDUNGEN_MERKEN.reset(merker)
    assert abgleich.HALTER.geparkt()[konto.id].klient is zaehler.aufbauten[0]


def test_herunterfahren_kappt_alles_sofort(db, person, warm, zaehler, mensch, uhr):
    a = _postfach(db, person, "anna@example.org", "anna")
    b = _postfach(db, person, "bert@example.org", "bert")
    handlung(db, a)
    handlung(db, b)
    assert len(abgleich.HALTER.geparkt()) == 2
    beginn = time.monotonic()
    assert abgleich.aufraeumer_anhalten() == 2
    assert time.monotonic() - beginn < 1.0
    assert abgleich.HALTER.geparkt() == {}
    assert zaehler.abmeldungen == 0
    assert zaehler.gekappt == 2


# --- Der echte IMAPClient gegen einen IMAP-Doppelgänger über TCP ----------- #


class ImapDoppel:
    """Ein winziger IMAP-Server: Gruß, LOGIN, SELECT, NOOP, UID STORE, LOGOUT.

    ``auflegen()`` schließt jede offene Verbindung (wie ein Neustart des
    Mailservers), ``schweigen = True`` lässt offene Verbindungen nicht mehr
    antworten (Netz still weg), neue Verbindungen antworten weiter.
    """

    def __init__(self) -> None:
        self.lauscher = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.lauscher.bind(("127.0.0.1", 0))
        self.lauscher.listen(8)
        self.port = self.lauscher.getsockname()[1]
        self.anmeldungen = 0
        self.befehle: list[str] = []
        self.offen: list[socket.socket] = []
        self.schweigen_fuer: set[int] = set()
        #: So lange überlegt der Server vor der Antwort auf ``SELECT`` (großer Ordner).
        self.select_dauer = 0.0
        self.halt = threading.Event()
        threading.Thread(target=self._annehmen, daemon=True).start()

    def _annehmen(self) -> None:
        self.lauscher.settimeout(0.1)
        while not self.halt.is_set():
            try:
                verbindung, _ = self.lauscher.accept()
            except OSError:
                continue
            self.offen.append(verbindung)
            threading.Thread(target=self._bedienen, args=(verbindung,), daemon=True).start()

    def _bedienen(self, v: socket.socket) -> None:
        def senden(text: str) -> None:
            v.sendall(text.encode() + b"\r\n")

        try:
            senden("* OK [CAPABILITY IMAP4rev1 UIDPLUS] Doppel bereit")
            puffer = b""
            while not self.halt.is_set():
                daten = v.recv(4096)
                if not daten:
                    return
                puffer += daten
                while b"\r\n" in puffer:
                    zeile, puffer = puffer.split(b"\r\n", 1)
                    if id(v) in self.schweigen_fuer:
                        continue
                    marke, _, rest = zeile.decode().partition(" ")
                    befehl = rest.split(" ", 1)[0].upper()
                    if befehl == "UID":
                        befehl = "UID " + rest.split(" ")[1].upper()
                    self.befehle.append(befehl)
                    if befehl == "CAPABILITY":
                        senden("* CAPABILITY IMAP4rev1 UIDPLUS")
                    elif befehl == "LOGIN":
                        self.anmeldungen += 1
                    elif befehl == "SELECT":
                        time.sleep(self.select_dauer)
                        senden("* 3 EXISTS")
                        senden("* OK [UIDVALIDITY 7] UIDs valid")
                        senden(f"{marke} OK [READ-WRITE] SELECT completed")
                        continue
                    elif befehl == "UID STORE":
                        senden("* 1 FETCH (UID 1 FLAGS (\\Seen))")
                    elif befehl == "LOGOUT":
                        senden("* BYE Doppel sagt tschuess")
                        senden(f"{marke} OK LOGOUT completed")
                        return
                    senden(f"{marke} OK {befehl} completed")
        except OSError:
            return
        finally:
            try:
                v.close()
            except OSError:
                pass

    def auflegen(self) -> None:
        for v in list(self.offen):
            try:
                v.sendall(b"* BYE Doppel startet neu\r\n")
                v.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.offen.clear()

    def schweigen(self) -> None:
        self.schweigen_fuer = {id(v) for v in self.offen}

    def ende(self) -> None:
        self.halt.set()
        self.auflegen()
        self.lauscher.close()


@pytest.fixture
def doppel(db, konto):
    server = ImapDoppel()
    konto.imap_server = "127.0.0.1"
    konto.imap_port = server.port
    konto.imap_sicherheit = "keine"
    db.commit()
    yield server
    abgleich.HALTER.alle_kappen()
    server.ende()


def _echte_handlung(db, konto) -> None:
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder("INBOX", readonly=False)
            klient.add_flags([1], [rb"\Seen"])
        finally:
            try:
                klient.logout()
            except Exception:  # noqa: BLE001
                pass


def test_echter_klient_zwei_handlungen_eine_anmeldung(db, konto, warm, doppel, mensch, uhr):
    _echte_handlung(db, konto)
    uhr.weiter(5)
    _echte_handlung(db, konto)
    assert doppel.anmeldungen == 1
    assert "LOGOUT" not in doppel.befehle
    assert doppel.befehle.count("NOOP") == 0


def test_echter_klient_nach_neustart_des_mailservers(db, konto, warm, doppel, mensch, uhr):
    _echte_handlung(db, konto)
    doppel.auflegen()
    time.sleep(0.1)
    uhr.weiter(5)
    _echte_handlung(db, konto)  # keine Ausnahme
    assert doppel.anmeldungen == 2


def test_echter_klient_ersetzt_eine_stille_leitung_nach_der_gewoehnlichen_frist(
    db, konto, warm, doppel, mensch, uhr, monkeypatch
):
    """Der Server schweigt auf der alten Leitung: nach ``ZEITGRENZE`` still eine neue."""
    monkeypatch.setattr(imapdienst, "ZEITGRENZE", 1)
    _echte_handlung(db, konto)
    doppel.schweigen()
    uhr.weiter(5)
    beginn = time.monotonic()
    _echte_handlung(db, konto)
    assert time.monotonic() - beginn < 3.0
    assert doppel.anmeldungen == 2


def test_echter_klient_ein_traeges_select_ist_keine_tote_leitung(db, konto, warm, doppel, mensch, uhr, monkeypatch):
    """Die kurze Frist der Probe gilt nur für das ``NOOP``, nicht für den ersten echten Befehl."""
    monkeypatch.setattr(imapdienst, "PROBE_FRIST", 0.2)
    _echte_handlung(db, konto)
    doppel.select_dauer = 0.6
    uhr.weiter(5)
    _echte_handlung(db, konto)
    assert doppel.anmeldungen == 1
    assert doppel.befehle.count("SELECT") == 2


def test_echter_klient_geparkt_mit_keepalive(db, konto, warm, doppel, mensch, uhr):
    """Stirbt die Leitung still beim Parken, merkt es der Kern, nicht erst der Mensch."""
    _echte_handlung(db, konto)
    sock = abgleich.HALTER.geparkt()[konto.id].klient.socket()
    assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
    if hasattr(socket, "TCP_KEEPIDLE"):
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == imapdienst.KEEPALIVE_NACH


def test_echter_klient_abmelden_durch_den_aufraeumer(db, konto, warm, doppel, mensch, uhr):
    _echte_handlung(db, konto)
    uhr.weiter(61)
    assert abgleich.HALTER.aufraeumen() == 1
    assert doppel.befehle[-1] == "LOGOUT"


# --- Über die Route: die Anfrage ist der Mensch ---------------------------- #


def test_zwei_klicks_ueber_die_route_eine_anmeldung(klient, db, konto, warm, uhr, monkeypatch):
    """``middleware.WarmMiddleware`` setzt den Menschen: ohne sie parkte nichts."""
    from test_handeln import Server

    from app.models import Nachricht

    server = Server()
    server.anlegen("INBOX")
    server.einwerfen("INBOX", 1, "Erste")
    aufbauten: list[int] = []
    abmeldungen: list[int] = []
    monkeypatch.setattr(server, "logout", lambda: abmeldungen.append(1))

    def verbinden(*_a, **_k):
        aufbauten.append(1)
        return server

    monkeypatch.setattr(imapdienst, "verbinden", verbinden)
    posteingang = konto.ordner[0]
    abgleich.ordner_abgleichen(server, db, konto, posteingang)
    db.commit()
    mail = db.query(Nachricht).one()
    for gelesen in (True, False, True):
        antwort = klient.post(f"/api/nachrichten/{mail.id}/flags", json={"gelesen": gelesen})
        assert antwort.status_code == 200, antwort.text
        uhr.weiter(2)
    assert len(aufbauten) == 1
    assert abmeldungen == []
    assert konto.id in abgleich.HALTER.geparkt()


def test_den_gewaehlten_ordner_loeschen_waehlt_ihn_erst_ab(db, konto, warm, zaehler, mensch, uhr):
    """Eine frische Verbindung hätte nichts gewählt; die geparkte trägt den Ordner der Handlung davor."""
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder("Alt", readonly=False)
        finally:
            klient.logout()
    uhr.weiter(0.3)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.delete_folder("Alt")
            klient.delete_folder("Anderer")
        finally:
            klient.logout()
    assert [b for _, b in zaehler.befehle] == ["SELECT", "UNSELECT", "DELETE", "DELETE"]


@pytest.mark.parametrize("wie", ["aufgelegt", "stumm"])
def test_abwaehlen_auf_einer_toten_leitung_braucht_nach_dem_neuaufbau_nichts(
    db, konto, warm, zaehler, mensch, uhr, wie
):
    """Die neue Verbindung hat nichts gewählt: kein ``UNSELECT`` auf ihr, das der Server mit BAD beantwortete.

    Aufgelegt sieht die Hülle vorher auf der Leitung (dann das ``NOOP``), stumm erst am ``UNSELECT`` selbst.
    """
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.select_folder("Alt", readonly=False)
        finally:
            klient.logout()
    if wie == "aufgelegt":
        zaehler.aufbauten[0].auflegen()
        uhr.weiter(5)
    else:
        zaehler.aufbauten[0].stumm_einmal = True
        uhr.weiter(0.3)
    with abgleich.HALTER.schloss(konto.id):
        klient = imapdienst.fuer_konto(db, konto)
        try:
            klient.delete_folder("Alt")
        finally:
            klient.logout()
    assert len(zaehler.aufbauten) == 2
    assert [b for n, b in zaehler.befehle if n == 2] == ["DELETE"]
