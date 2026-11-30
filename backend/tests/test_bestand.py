"""Test "Bestand": every sign-in that worked in 0.33.0 still works in the running version.

The database comes from 0.33.0 itself (``tests/bestand/bauen.py``, stored as ``bestand-0.33.0.sql.gz``, the accounts
and their test values in ``bestand-0.33.0.json``). Each test loads it in place of the fresh test database and then
starts the schema upkeep exactly like a container start after an update (``init_db``). Then it signs in the way each
account could sign in before: username and password (any case), second factor and recovery code, a provider, an open
browser session, a paired iPhone, an API key, an open invitation, a forgotten password.

⚠️ **Nothing here may be adapted to make a new version pass.** A red test means: an installation that runs 0.33.0
today loses a way in after the update. Change the code, not the test. What may grow is the part at the end: ways in
that 0.33.0 did not have and that the account module added (sign-in and a forgotten password by address).

⚠️ **One change to the harness with the account module:** a link by mail is offered only where a system outbox is
filled in. The fixture of 0.33.0 has none (0.33.0 tried to send anyway and failed in silence), so ``post`` fills it in
for the tests that need a mail server; what is asserted stayed the same.

⚠️ **The fixture ages.** Sessions run out after 30 days and invitations after 7; loading pushes those two dates into
the future, and nothing else is touched before the start.
"""

from __future__ import annotations

import gzip
import json
import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect as sa_inspect

sys.path.insert(0, str(Path(__file__).resolve().parent / "nexoidc"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "bestand"))

import oidc_fakes as fakes  # noqa: E402
from bauen import dump_datei, manifest_datei, totp_geheimnis  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import SessionLocal, einstellung_schreiben, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services import anmeldebremse, systempost  # noqa: E402
from app.vendor import nexoidc  # noqa: E402
from app.vendor.nexoidc import attempt, protocol  # noqa: E402

MANIFEST = json.loads(manifest_datei().read_text(encoding="utf-8"))
KONTEN = MANIFEST["konten"]
ANBIETER = MANIFEST["anbieter"]
ADRESSE_DER_APP = MANIFEST["oeffentliche_adresse"]

MIT_PASSWORT = [k for k in KONTEN if k.get("passwort")]
MIT_FAKTOR = [k for k in KONTEN if k.get("zweiter_faktor")]
MIT_ANBIETER = [k for k in KONTEN if k.get("anbieter")]
#: Unique addresses (case ignored): the ones that may sign in and reset a password by address after the change.
_ZAHL = {}
for _k in KONTEN:
    if _k["adresse"]:
        _ZAHL[_k["adresse"].lower()] = _ZAHL.get(_k["adresse"].lower(), 0) + 1
EINDEUTIGE_ADRESSE = [k for k in MIT_PASSWORT if k["adresse"] and _ZAHL[k["adresse"].lower()] == 1]
DOPPELTE_ADRESSE = [k for k in MIT_PASSWORT if k["adresse"] and _ZAHL[k["adresse"].lower()] > 1]

#: The tables and row counts that the start must leave as they are (nothing renamed, nothing deleted).
ZAEHLEN = (
    "benutzer",
    "einladung",
    "sitzung",
    "wiederherstellungscode",
    "oidc_anbieter",
    "oidc_verknuepfung",
    "api_schluessel",
    "konto",
    "ruecksetzung",
)


def _name(konto: dict) -> str:
    return konto["benutzername"]


def _schema(datei: Path) -> tuple[dict[str, set[str]], dict[str, int]]:
    verbindung = sqlite3.connect(str(datei))
    try:
        tabellen = [
            z[0]
            for z in verbindung.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "AND name NOT LIKE 'nachricht_fts%'"
            )
        ]
        spalten = {t: {z[1] for z in verbindung.execute(f'PRAGMA table_info("{t}")')} for t in tabellen}
        zahlen = {t: verbindung.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in ZAEHLEN if t in spalten}
    finally:
        verbindung.close()
    return spalten, zahlen


def _laden(*zusatz: tuple[str, tuple]) -> tuple[dict[str, set[str]], dict[str, int]]:
    """The 0.33.0 database in place of the fresh one, then the start of the running version. ``zusatz``: rows that
    0.33.0 itself writes in the same columns but the fixture does not hold (a picture, a half sign-in), written
    before the start like 0.33.0 would have."""
    engine.dispose()
    ziel = get_settings().db_path
    for rest in ("", "-wal", "-shm"):
        Path(str(ziel) + rest).unlink(missing_ok=True)
    verbindung = sqlite3.connect(str(ziel))
    try:
        verbindung.executescript(gzip.decompress(dump_datei().read_bytes()).decode("utf-8"))
        verbindung.execute("UPDATE sitzung SET gueltig_bis = datetime('now', '+30 days')")
        verbindung.execute("UPDATE einladung SET laeuft_ab = datetime('now', '+7 days') WHERE eingeloest IS NULL")
        # A paired device rests after 365 days unused.
        verbindung.execute("UPDATE sitzung SET zuletzt_gesehen = datetime('now') WHERE art = 'geraet'")
        for befehl, werte in zusatz:
            verbindung.execute(befehl, werte)
        verbindung.commit()
    finally:
        verbindung.close()
    vorher = _schema(ziel)
    init_db()
    anmeldebremse.zuruecksetzen()
    return vorher


@pytest.fixture
def bestand():
    """The 0.33.0 database in place of the fresh one, then the start of the running version.

    Gives back what the old database had (columns per table, rows per counted table), read before the start.
    """
    return _laden()


@pytest.fixture
def anbieter():
    netz = fakes.Network()
    nexoidc.use_transport(netz.transport())
    protocol.clear_caches()
    attempt.forget_used_states()
    fake = netz.add(
        fakes.FakeProvider(
            ANBIETER["issuer"], client_id=ANBIETER["client_id"], client_secret=ANBIETER["client_geheimnis"]
        )
    )
    yield fake
    nexoidc.use_transport(None)
    protocol.clear_caches()
    attempt.forget_used_states()


@pytest.fixture
def post(bestand, monkeypatch):
    """A mail server as the installation would have it: the system outbox is filled in (the fixture of 0.33.0 has
    none, and since the account module a link by mail is offered only with one), and what goes out lands in a list."""
    gesendet: list[dict] = []

    def senden(db, an, betreff, text, html=""):  # noqa: ARG001
        gesendet.append({"an": an, "betreff": betreff, "text": text})

    with SessionLocal() as db:
        einstellung_schreiben(db, systempost.S_SERVER, "smtp.example.com")
        einstellung_schreiben(db, systempost.S_ABSENDER, "nexmail@example.com")
    monkeypatch.setattr(systempost, "senden", senden)
    return gesendet


def browser() -> TestClient:
    # The fixture's public address is https: cookies are Secure there, as in production.
    return TestClient(app, base_url=ADRESSE_DER_APP, follow_redirects=False)


def ich(klient: TestClient) -> dict | None:
    antwort = klient.get("/api/auth/ich")
    return antwort.json() if antwort.status_code == 200 else None


def mit_passwort(klient: TestClient, konto: dict, eingabe: str | None = None, passwort: str | None = None):
    """The sign-in form of 0.33.0: field ``benutzername``, then the code if the account has a second factor."""
    antwort = klient.post(
        "/api/auth/anmelden",
        json={"benutzername": eingabe or _name(konto), "passwort": passwort or konto["passwort"]},
    )
    assert antwort.status_code == 200, (_name(konto), antwort.status_code, antwort.text)
    if antwort.json()["schritt"] == "code":
        code = pyotp.TOTP(totp_geheimnis(konto["zweiter_faktor"])).now()
        zweiter = klient.post("/api/auth/code", json={"code": code})
        assert zweiter.status_code == 200, (_name(konto), zweiter.text)
    else:
        assert antwort.json()["schritt"] == "fertig", antwort.json()


def code_wieder_frei() -> None:
    """A TOTP code counts once per 30 seconds; a second sign-in in the same test needs the step freed again."""
    with engine.begin() as verbindung:
        verbindung.exec_driver_sql("UPDATE benutzer SET totp_letzter_schritt = 0")


def ueber_anbieter(klient: TestClient, fake, person: dict):
    fake.person = dict(person)
    start = klient.get(f"/api/oidc/{ANBIETER['kuerzel']}/start")
    assert start.status_code in (302, 303), start.text
    beim_anbieter = start.headers["location"]
    pfad = urlsplit(parse_qs(urlsplit(beim_anbieter).query)["redirect_uri"][0]).path
    return klient.get(f"{pfad}?{urlencode(fake.authorize(beim_anbieter))}")


# --- The start after the update -------------------------------------------------------------------------------------


def test_the_fixture_is_from_0_33_0():
    assert MANIFEST["fassung"] == "0.33.0"
    roh = gzip.decompress(dump_datei().read_bytes()).decode("utf-8")
    assert 'CREATE TABLE "benutzer"' in roh or "CREATE TABLE benutzer" in roh


def test_the_start_only_adds(bestand):
    """Rule 10 of the plan: new columns with a default, nothing renamed or deleted, no row lost."""
    spalten_vorher, zahlen_vorher = bestand
    spalten_nachher, zahlen_nachher = _schema(get_settings().db_path)
    for tabelle, spalten in spalten_vorher.items():
        assert tabelle in spalten_nachher, f"table {tabelle} is gone"
        fehlt = spalten - spalten_nachher[tabelle]
        assert not fehlt, f"{tabelle}: columns gone {sorted(fehlt)}"
    assert zahlen_nachher == zahlen_vorher


def test_every_account_is_still_there_with_its_names(bestand):
    with SessionLocal() as db:
        from app.models import Benutzer

        leute = {p.benutzername: p for p in db.query(Benutzer).all()}
    assert set(leute) == {_name(k) for k in KONTEN}
    for konto in KONTEN:
        person = leute[_name(konto)]
        assert person.kontaktadresse == konto["adresse"], _name(konto)
        assert bool(person.passwort_hash) == bool(konto.get("passwort")), _name(konto)
        assert person.totp_bestaetigt == bool(konto.get("zweiter_faktor")), _name(konto)
        assert person.ist_betreiber == bool(konto.get("betreiber")), _name(konto)


# --- Username and password ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("konto", MIT_PASSWORT, ids=_name)
def test_username_and_password_still_sign_in(bestand, konto):
    klient = browser()
    mit_passwort(klient, konto)
    assert ich(klient)["benutzername"] == _name(konto)


@pytest.mark.parametrize("konto", MIT_PASSWORT, ids=_name)
def test_the_username_in_other_case_still_signs_in(bestand, konto):
    """0.33.0 compares without case; ``Erika.Muster`` keeps her capitals and may type ``erika.muster``."""
    for eingabe in (_name(konto).lower(), _name(konto).upper()):
        anmeldebremse.zuruecksetzen()
        code_wieder_frei()
        klient = browser()
        mit_passwort(klient, konto, eingabe=eingabe)
        assert ich(klient)["benutzername"] == _name(konto)


@pytest.mark.parametrize("konto", MIT_PASSWORT, ids=_name)
def test_a_wrong_password_is_still_refused(bestand, konto):
    antwort = browser().post(
        "/api/auth/anmelden", json={"benutzername": _name(konto), "passwort": konto["passwort"] + "x"}
    )
    assert antwort.status_code == 401


def test_passwords_shorter_than_the_new_minimum_still_sign_in(bestand):
    """Rule 9: 0.33.0 took 10 characters; the new minimum of 12 is for new passwords only."""
    kurz = [k for k in MIT_PASSWORT if len(k["passwort"]) < 12]
    assert {len(k["passwort"]) for k in kurz} == {10, 11}
    for konto in kurz:
        klient = browser()
        mit_passwort(klient, konto)
        assert ich(klient)["benutzername"] == _name(konto)


@pytest.mark.parametrize("konto", MIT_FAKTOR, ids=_name)
def test_a_recovery_code_still_replaces_the_app(bestand, konto):
    klient = browser()
    antwort = klient.post("/api/auth/anmelden", json={"benutzername": _name(konto), "passwort": konto["passwort"]})
    assert antwort.status_code == 200 and antwort.json()["schritt"] == "code", antwort.text
    zweiter = klient.post("/api/auth/wiederherstellung", json={"code": konto["wiederherstellungscodes"][0]})
    assert zweiter.status_code == 200, zweiter.text
    assert ich(klient)["benutzername"] == _name(konto)


def test_password_sign_in_switched_off_still_keeps_members_out_and_lets_the_operator_in(bestand):
    """nexmail has no blocked accounts; what keeps an account out is "sign-in with password off" (a provider is
    set up in the fixture). That must hold after the update, and the operator must still get in."""
    from app.routers.oidc import SCHLUESSEL_PASSWORT

    with SessionLocal() as db:
        einstellung_schreiben(db, SCHLUESSEL_PASSWORT, "aus")
    for konto in MIT_PASSWORT:
        anmeldebremse.zuruecksetzen()
        klient = browser()
        if konto.get("betreiber"):
            mit_passwort(klient, konto)
            assert ich(klient)["benutzername"] == _name(konto)
        else:
            antwort = klient.post(
                "/api/auth/anmelden", json={"benutzername": _name(konto), "passwort": konto["passwort"]}
            )
            assert antwort.status_code == 401, (_name(konto), antwort.text)


def test_the_brake_still_locks_after_ten_wrong_passwords(bestand):
    """The brake waits between tries; the waits are skipped here so that ten wrong passwords come quickly."""
    konto = next(k for k in MIT_PASSWORT if not k.get("betreiber"))
    klient = browser()
    for _ in range(anmeldebremse.SPERRE_AB_VERSUCH):
        for zaehler in anmeldebremse._zaehler.values():
            zaehler.frei_ab = 0
        klient.post("/api/auth/anmelden", json={"benutzername": _name(konto), "passwort": "falsch-falsch-falsch"})
    antwort = klient.post("/api/auth/anmelden", json={"benutzername": _name(konto), "passwort": konto["passwort"]})
    # konten 0.3.10: Wartet nur der Topf des Kontos (oder die Sperre haelt), antwortet die Anmeldung wie bei einem
    # falschen Passwort; 429 kommt nur bei vollem Topf des Absenders.
    assert antwort.status_code == 401, antwort.text


# --- Providers ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("konto", MIT_ANBIETER, ids=_name)
def test_the_provider_still_signs_in(bestand, anbieter, konto):
    klient = browser()
    zurueck = ueber_anbieter(klient, anbieter, konto["anbieter"])
    assert zurueck.status_code in (302, 303), zurueck.text
    assert "error" not in zurueck.headers["location"], zurueck.headers["location"]
    assert ich(klient)["benutzername"] == _name(konto)


@pytest.mark.parametrize("konto", [k for k in MIT_ANBIETER if not k.get("passwort")], ids=_name)
def test_an_account_without_password_still_has_none(bestand, konto):
    """A provider-only account must not get a password sign-in by the update (no empty or guessed password)."""
    for versuch in ("", " ", _name(konto)):
        antwort = browser().post("/api/auth/anmelden", json={"benutzername": _name(konto), "passwort": versuch or "-"})
        assert antwort.status_code == 401


# --- What is already signed in --------------------------------------------------------------------------------------


def test_an_open_browser_session_stays_open(bestand):
    konto = next(k for k in KONTEN if k.get("sitzung"))
    klient = browser()
    from app.services.sitzung import COOKIE_NAME

    klient.cookies.set(COOKIE_NAME, konto["sitzung"])
    assert (ich(klient) or {}).get("benutzername") == _name(konto)


def test_a_paired_iphone_stays_paired(bestand):
    konto = next(k for k in KONTEN if k.get("geraet"))
    antwort = browser().get("/api/app/1/me", headers={"Authorization": f"Bearer {konto['geraet']}"})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["konto"]["benutzername"] == _name(konto)


def test_an_api_key_keeps_working(bestand):
    konto = next(k for k in KONTEN if k.get("api_schluessel"))
    antwort = browser().get("/api/v1/me", headers={"Authorization": f"Bearer {konto['api_schluessel']}"})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["user"]["username"] == _name(konto)


# --- Invitation and forgotten password ------------------------------------------------------------------------------


def test_the_open_invitation_keeps_its_username(bestand):
    """Rule 7: an invitation from 0.33.0 names the username; it stays that name."""
    offen = MANIFEST["offene_einladung"]
    klient = browser()
    vorschau = klient.get(f"/api/einladung/{offen['schluessel']}")
    assert vorschau.status_code == 200, vorschau.text
    assert vorschau.json()["benutzername"] == offen["benutzername"]
    neues_passwort = "Bestand-gast-neu-2026"
    annahme = klient.post(f"/api/einladung/{offen['schluessel']}", json={"passwort": neues_passwort})
    assert annahme.status_code == 201, annahme.text
    selbst = ich(klient)
    assert selbst["benutzername"] == offen["benutzername"]
    assert selbst["kontaktadresse"] == offen["adresse"]
    anmeldebremse.zuruecksetzen()
    zweiter = browser()
    mit_passwort(zweiter, {"benutzername": offen["benutzername"], "passwort": neues_passwort})
    assert ich(zweiter)["benutzername"] == offen["benutzername"]


def _link_schluessel(mail: dict) -> str:
    treffer = re.search(re.escape(ADRESSE_DER_APP) + r"/\S+", mail["text"])
    assert treffer, mail["text"]
    return treffer.group(0).rstrip(".,)").rsplit("/", 1)[-1]


@pytest.mark.parametrize("konto", EINDEUTIGE_ADRESSE, ids=_name)
def test_forgot_password_with_the_username_still_sends_a_link(bestand, post, konto):
    antwort = browser().post("/api/auth/kennwort-vergessen", json={"benutzername": _name(konto)})
    assert antwort.status_code == 202
    assert [m["an"].lower() for m in post] == [konto["adresse"].lower()]
    neues = "Bestand-ganz-neu-2026"
    gesetzt = browser().post(
        "/api/auth/kennwort-neu", json={"schluessel": _link_schluessel(post[0]), "passwort": neues}
    )
    assert gesetzt.status_code == 204, gesetzt.text
    anmeldebremse.zuruecksetzen()
    klient = browser()
    mit_passwort(klient, konto, passwort=neues)
    assert ich(klient)["benutzername"] == _name(konto)


@pytest.mark.parametrize("konto", DOPPELTE_ADRESSE, ids=_name)
def test_forgot_password_for_a_shared_address_never_reaches_the_other_account(bestand, post, konto):
    """0.33.0 sends the link of ``kim`` to kim's address, which lou has too. Whether that stays is open (rule 3 of
    the draft); what may never happen is a link for one account going out on behalf of the other."""
    antwort = browser().post("/api/auth/kennwort-vergessen", json={"benutzername": _name(konto)})
    assert antwort.status_code == 202
    assert len(post) <= 1
    for mail in post:
        assert mail["an"] == konto["adresse"]
        assert _name(konto) in mail["text"]


def test_forgot_password_without_an_address_still_sends_nothing_and_says_the_same(bestand, post):
    konto = next(k for k in MIT_PASSWORT if not k["adresse"])
    antwort = browser().post("/api/auth/kennwort-vergessen", json={"benutzername": _name(konto)})
    assert antwort.status_code == 202
    assert post == []


# --- Since the account module: ways in that 0.33.0 did not have ----------------------------------------------------
#
# Rules 2 and 3 of the draft: an address of 0.33.0 counts (signing in, a forgotten password) as long as no other
# account has it; one that two accounts share opens neither.


@pytest.mark.parametrize("konto", EINDEUTIGE_ADRESSE, ids=_name)
def test_a_unique_contact_address_signs_in(bestand, konto):
    klient = browser()
    mit_passwort(klient, konto, eingabe=konto["adresse"].upper())
    assert ich(klient)["benutzername"] == _name(konto)


@pytest.mark.parametrize("konto", EINDEUTIGE_ADRESSE, ids=_name)
def test_forgot_password_takes_a_unique_address(bestand, post, konto):
    browser().post("/api/auth/kennwort-vergessen", json={"benutzername": konto["adresse"]})
    assert [m["an"].lower() for m in post] == [konto["adresse"].lower()]


@pytest.mark.parametrize("konto", DOPPELTE_ADRESSE, ids=_name)
def test_a_shared_address_never_signs_in(bestand, post, konto):
    """Rule 3, true today and after the change: an address that two accounts share opens neither."""
    antwort = browser().post(
        "/api/auth/anmelden", json={"benutzername": konto["adresse"], "passwort": konto["passwort"]}
    )
    assert antwort.status_code == 401
    browser().post("/api/auth/kennwort-vergessen", json={"benutzername": konto["adresse"]})
    assert post == []


# --- Part 2 of the account module: second factor, sessions, pictures, system mail -----------------------------------
#
# What 0.33.0 had of these must hold after the update: the authenticator apps and codes people set up, the browsers
# and iPhones that are signed in, the pictures, the mail server of the operator. New is only what the draft decided
# (pictures for every signed-in account, a letter instead of initials, "stay signed in", the lock at the account).


def _konto_id(konto: dict) -> str:
    from app.models import Benutzer

    with SessionLocal() as db:
        return db.query(Benutzer).filter(Benutzer.benutzername == _name(konto)).one().id


@pytest.mark.parametrize("konto", MIT_FAKTOR, ids=_name)
def test_the_authenticator_of_0_33_0_is_the_seed_of_the_module(bestand, konto):
    """The module reads the sealed seed of 0.33.0 as it is: the app on the phone keeps its entry."""
    from app.services import konten_store

    with SessionLocal() as db:
        store = konten_store.store_fuer(db)
        assert store.totp_seed(_konto_id(konto)) == totp_geheimnis(konto["zweiter_faktor"])
        assert store.second_factor(_konto_id(konto)) == "active"


def test_browser_sessions_of_0_33_0_are_remembered_and_full(bestand):
    """0.33.0 kept every session for 30 days, sliding: that is "stay signed in", and so they stay."""
    from app.models import Sitzung

    with SessionLocal() as db:
        zeilen = db.query(Sitzung).all()
        assert zeilen and all(z.merken for z in zeilen)
        assert all(z.stufe == "full" for z in zeilen if z.bestaetigt)


def test_a_half_sign_in_of_0_33_0_is_discarded_and_never_a_session():
    """Password right, code still missing: such a row must never count as a full session (konten 0.3.1). The start
    drops it; the owner types the password again. Full sessions stay."""
    from app.models import Sitzung

    mona = next(k for k in MIT_FAKTOR if k.get("geraet"))
    _laden(
        (
            "INSERT INTO sitzung (id, benutzer_id, token_hash, bestaetigt, geraet, adresse, art, angelegt,"
            " zuletzt_gesehen, gueltig_bis) SELECT 'halb', id, ?, 0, 'testclient', '', 'browser', datetime('now'),"
            " datetime('now'), datetime('now', '+5 minutes') FROM benutzer WHERE benutzername = ?",
            ("a" * 64, _name(mona)),
        ),
    )
    with SessionLocal() as db:
        assert db.get(Sitzung, "halb") is None
        assert db.query(Sitzung).filter(Sitzung.bestaetigt.is_(False)).count() == 0
        assert db.query(Sitzung).count() > 0


def test_a_profile_picture_of_0_33_0_still_shows_and_now_to_every_signed_in_account():
    bild = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    erika = next(k for k in KONTEN if k.get("sitzung"))
    jonas = next(k for k in MIT_PASSWORT if k["benutzername"] == "jonas")
    _laden(
        (
            "UPDATE benutzer SET profilbild = ?, profilbild_am = datetime('now') WHERE benutzername = ?",
            (bild, _name(jonas)),
        ),
    )
    klient = browser()
    from app.services.sitzung import COOKIE_NAME

    klient.cookies.set(COOKIE_NAME, erika["sitzung"])
    antwort = klient.get(f"/api/auth/profilbild/{_konto_id(jonas)}")
    assert antwort.status_code == 200, antwort.text
    assert antwort.content == bild
    assert browser().get(f"/api/auth/profilbild/{_konto_id(jonas)}").status_code == 401


def test_the_mail_server_of_0_33_0_sends_the_system_mails(bestand, monkeypatch):
    """The operator's settings, written by the code of 0.33.0 (``systempost.schreiben`` is unchanged since), are what
    the mail module sends with: server, port, security, user, password, sender and its name."""
    from app.services import post_store

    with SessionLocal() as db:
        systempost.schreiben(
            db,
            systempost.Postausgang(
                server="smtp.example.com",
                port=465,
                sicherheit="ssl",
                benutzer="nexmail",
                absender="nexmail@example.com",
                absendername="Haus Beispiel",
            ),
            "geheim-smtp",
        )
    with SessionLocal() as db:
        einstellungen = post_store.PostStore(db).mail_settings()
    assert (einstellungen.host, einstellungen.port, einstellungen.security) == ("smtp.example.com", 465, "tls")
    assert (einstellungen.user, einstellungen.password) == ("nexmail", "geheim-smtp")
    assert (einstellungen.sender, einstellungen.sender_name) == ("nexmail@example.com", "Haus Beispiel")


def test_the_operator_resets_a_lost_phone_and_the_paired_iphone_goes(bestand):
    """Part 2: the operator takes the second factor of an account whose phone is gone; the paired iPhone is
    disconnected too (on by default), and the owner signs in with the password alone."""
    betreiber = next(k for k in KONTEN if k.get("betreiber"))
    mona = next(k for k in MIT_FAKTOR if k.get("geraet"))
    klient = browser()
    mit_passwort(klient, betreiber)
    antwort = klient.post(
        f"/api/benutzer/{_konto_id(mona)}/zweiter-faktor-zuruecksetzen", json={"passwort": betreiber["passwort"]}
    )
    assert antwort.status_code == 200, antwort.text
    iphone = browser().get("/api/app/1/me", headers={"Authorization": f"Bearer {mona['geraet']}"})
    assert iphone.status_code == 401
    wieder = browser().post("/api/auth/anmelden", json={"benutzername": _name(mona), "passwort": mona["passwort"]})
    assert wieder.status_code == 200 and wieder.json()["schritt"] == "fertig", wieder.text


# --- konten 1.2.0: the language of an account's mails ---------------------------------------------------------------


@pytest.fixture
def bestand_mit_sprache():
    """The 0.33.0 database as the version before konten 1.2.0 leaves it: its start added ``benutzer.sprache`` (the
    way ``init_db`` adds every column), the operator chose German and jonas French; nobody has a browser language,
    the column comes with this version."""
    return _laden(
        ("ALTER TABLE benutzer ADD COLUMN sprache VARCHAR(16) DEFAULT ''", ()),
        ("UPDATE benutzer SET sprache = ? WHERE benutzername = ?", ("de", "betreiber")),
        ("UPDATE benutzer SET sprache = ? WHERE benutzername = ?", ("fr", "jonas")),
    )


def _sprachen(name: str) -> tuple[str, str, str]:
    from app.models import Benutzer
    from app.services import kontenpost

    with SessionLocal() as db:
        person = db.query(Benutzer).filter(Benutzer.benutzername == name).one()
        return person.sprache, person.browser_sprache, kontenpost.mail_sprache(db, person.id)


def test_after_the_update_nobody_has_a_browser_language_and_the_mails_speak_as_before(bestand):
    for konto in KONTEN:
        # 0.33.0 knew no language at all: English, as before.
        assert _sprachen(_name(konto)) == ("", "", "en"), _name(konto)


def test_a_kept_language_stays_and_the_browser_counts_only_without_one(bestand_mit_sprache):
    jonas = next(k for k in KONTEN if _name(k) == "jonas")
    erika = next(k for k in KONTEN if _name(k) == "Erika.Muster")
    assert _sprachen("betreiber") == ("de", "", "de")
    assert _sprachen("jonas") == ("fr", "", "fr")
    # Without a language of its own and without a browser yet: the operator's, as before.
    assert _sprachen("Erika.Muster") == ("", "", "de")
    assert _sprachen("mona") == ("", "", "de")

    klient = browser()
    klient.headers["Accept-Language"] = "en-GB,en;q=0.9"
    mit_passwort(klient, erika)
    assert _sprachen("Erika.Muster") == ("", "en", "en")

    klient = browser()
    klient.headers["Accept-Language"] = "de-DE,de;q=0.9"
    mit_passwort(klient, jonas)
    assert _sprachen("jonas") == ("fr", "de", "fr")
    assert ich(klient)["sprache"] == "fr"
