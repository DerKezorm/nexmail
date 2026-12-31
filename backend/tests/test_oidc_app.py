"""Die Anmeldung ueber Anbieter, soweit nexmail sie selbst leistet.

Was in jeder App gleich ist, pruefen die Vertragstests in ``tests/nexoidc``. Hier steht, was nur nexmail hat:

- die Liste von 0.21 (Wanderung beim Start, Rueckleitadresse ``…/zurueck``, Rueckweg auf derselben Tabelle);
- ``aktiv`` als Spiegel fuer 0.21, das Geheimnis zweimal, die Nummern fuer das Modul;
- Sitzung mit ``SameSite=strict`` (Durchreichen beim Verknuepfen), Bremse je Absender, Passwort-Anmeldung abschaltbar,
  die Kontenliste mit Marken, die Rueckfrage beim Speichern der oeffentlichen Adresse, das Schema hinter dem Proxy;
- Einladungen ohne Rechte (die Teile der Vertragstests zu Einladungen, die "editor" verlangen, in nexmails Begriffen).
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

sys.path.insert(0, str(Path(__file__).resolve().parent / "nexoidc"))

import oidc_fakes as fakes
from conftest import einrichten

from app import crypto
from app.config import get_settings
from app.db import SessionLocal, einstellung_lesen, einstellung_schreiben, engine
from app.main import app
from app.middleware import SchemaVomProxyMiddleware
from app.models import Benutzer, Einladung, OidcAnbieter, OidcVerknuepfung
from app.services import anmeldebremse, konten_store, oidc_wanderung
from app.services import einladung as einladungsdienst
from app.services.oidc_store import alter_kontext
from app.vendor import nexoidc
from app.vendor.nexoidc import attempt, protocol, secret_context

BETREIBER, PASSWORT = "betreiber", "sehr-geheim-123"


def einstellung_setzen(schluessel: str, wert: str) -> None:
    with SessionLocal() as db:
        einstellung_schreiben(db, schluessel, wert)


def einstellung_holen(schluessel: str) -> str:
    # ⚠️ Jede Sitzung wird geschlossen: Eine offene haelt unter Windows die WAL-Datei fest, und die Wiederherstellung
    # in einem spaeteren Test kann sie dann nicht loeschen.
    with SessionLocal() as db:
        return einstellung_lesen(db, schluessel)


@pytest.fixture
def netz():
    netz = fakes.Network()
    nexoidc.use_transport(netz.transport())
    protocol.clear_caches()
    attempt.forget_used_states()
    yield netz
    nexoidc.use_transport(None)
    protocol.clear_caches()
    attempt.forget_used_states()


@pytest.fixture
def sso(netz):
    return netz.add(fakes.FakeProvider())


def browser() -> TestClient:
    return TestClient(app, base_url="http://testserver", follow_redirects=False)


@pytest.fixture
def betreiber() -> TestClient:
    klient = browser()
    einrichten(klient, BETREIBER, PASSWORT)
    return klient


def anbieter_anlegen(betreiber: TestClient, fake, slug: str = "sso", **mehr) -> dict:
    antwort = betreiber.post(
        "/api/oidc/admin/providers",
        json={
            "label": slug.upper(),
            "slug": slug,
            "issuer": fake.issuer,
            "client_id": fake.client_id,
            "client_secret": fake.client_secret,
            **mehr,
        },
    )
    assert antwort.status_code == 201, antwort.text
    return antwort.json()


def ziel(antwort) -> str:
    assert antwort.status_code in (302, 303), (antwort.status_code, antwort.text[:200])
    return antwort.headers["location"]


def fehler_in(antwort) -> str | None:
    return parse_qs(urlsplit(ziel(antwort)).query).get("error", [None])[0]


def hin_und_zurueck(klient: TestClient, fake, slug: str = "sso", *, einladung: str | None = None, **kopf):
    start = klient.get(f"/api/oidc/{slug}/start", params={"invite": einladung} if einladung else {})
    beim_anbieter = ziel(start)
    pfad = urlsplit(parse_qs(urlsplit(beim_anbieter).query)["redirect_uri"][0]).path
    return klient.get(f"{pfad}?{urlencode(fake.authorize(beim_anbieter))}", headers=kopf)


def wer(klient: TestClient) -> str | None:
    antwort = klient.get("/api/auth/ich")
    return antwort.json()["benutzername"] if antwort.status_code == 200 else None


def verknuepfen(klient: TestClient, fake, slug: str = "sso", passwort: str = PASSWORT, **kopf):
    antwort = klient.post(f"/api/oidc/{slug}/link", json={"password": passwort})
    assert antwort.status_code == 200, antwort.text
    url = antwort.json()["url"]
    pfad = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).path
    return klient.get(f"{pfad}?{urlencode(fake.authorize(url))}", headers=kopf)


# --- Die Liste von 0.21 ----------------------------------------------------------------------------------------------


def eintrag_wie_021(kuerzel: str, issuer: str, client_id: str, geheimnis: str = "", *, aktiv: bool = True) -> str:
    """Ein Eintrag so, wie 0.21 ihn schrieb: nur ihre Spalten, Geheimnis mit ihrem Kontext."""
    from app.models import neue_id

    kennung = neue_id()
    wert = crypto.verschluesseln(geheimnis, alter_kontext(kennung)) if geheimnis else ""
    with engine.begin() as verbindung:
        verbindung.execute(
            text(
                "INSERT INTO oidc_anbieter (id, kuerzel, anzeigename, issuer, client_id, client_secret, scopes, "
                "aktiv, angelegt) VALUES (:id, :k, :a, :i, :c, :s, 'openid email profile', :aktiv, "
                "'2026-10-09 10:00:00')"
            ),
            {"id": kennung, "k": kuerzel, "a": kuerzel.title(), "i": issuer, "c": client_id, "s": wert, "aktiv": aktiv},
        )
    return kennung


def verknuepfung_wie_021(benutzer_id: str, issuer: str, subject: str) -> None:
    with engine.begin() as verbindung:
        verbindung.execute(
            text(
                "INSERT INTO oidc_verknuepfung (benutzer_id, issuer, subject, adresse_bestaetigt, angelegt) "
                "VALUES (:b, :i, :s, 0, '2026-10-09 10:00:00')"
            ),
            {"b": benutzer_id, "i": issuer, "s": subject},
        )


def benutzer_id(name: str) -> str:
    with SessionLocal() as db:
        return db.scalar(select(Benutzer.id).where(Benutzer.benutzername == name))


def test_the_list_of_0_21_keeps_its_redirect_address_and_signs_in_there(betreiber, sso, caplog):
    """Eintraege von 0.21 behalten ``/api/oidc/<kuerzel>/zurueck``; die Wanderung
    sichert vorher, ordnet die Verknuepfungen zu und laesst beim zweiten Start alles in Ruhe."""
    einstellung_setzen("oeffentliche_adresse", "http://testserver")
    eintrag_wie_021("keycloak", sso.issuer + "/", sso.client_id, sso.client_secret)
    # 0.21 speicherte ``iss`` des Tokens an der Verknuepfung.
    verknuepfung_wie_021(benutzer_id(BETREIBER), sso.issuer, "person-1")
    ordner = get_settings().data_dir / "sicherungen"
    vorher = set(ordner.glob("*.db")) if ordner.is_dir() else set()

    oidc_wanderung.laufen(engine)

    nachher = set(ordner.glob("*.db"))
    assert len(nachher - vorher) == 1, "vor der Wanderung wird gesichert"
    with SessionLocal() as db:
        row = db.scalar(select(OidcAnbieter).where(OidcAnbieter.kuerzel == "keycloak"))
        assert row.redirect_path == "/api/oidc/keycloak/zurueck"
        assert row.issuer == sso.issuer + "/", "der Aussteller behaelt seine Schreibweise"
        assert row.eingeschaltet is True and row.trusts_second_factor is True and row.managed == ""
        assert crypto.entschluesseln(row.client_secret_enc, secret_context(row.nummer)) == sso.client_secret
        link = db.scalar(select(OidcVerknuepfung))
        assert link.anbieter_id == row.id
    eintraege = betreiber.get("/api/oidc/admin/providers").json()
    assert eintraege[0]["redirect_uri"] == "http://testserver/api/oidc/keycloak/zurueck"
    klient = browser()
    antwort = hin_und_zurueck(klient, sso, "keycloak")
    assert urlsplit(ziel(antwort)).path == "/" and wer(klient) == BETREIBER
    # Zweiter Start: still.
    caplog.clear()
    oidc_wanderung.laufen(engine)
    assert set(ordner.glob("*.db")) == nachher
    assert "0.21" not in caplog.text


def test_the_button_entry_of_0_21_counts_as_set_up_through_authentik(betreiber):
    eintrag_wie_021("authentik", "https://auth.example.com/application/o/nexmail/", "abc")
    eintrag_wie_021("authentik-zwei", "https://auth.example.com/application/o/nexmail-2/", "def")
    oidc_wanderung.laufen(engine)
    with SessionLocal() as db:
        verwaltet = dict(db.execute(select(OidcAnbieter.kuerzel, OidcAnbieter.managed)).all())
    assert verwaltet == {"authentik": "authentik", "authentik-zwei": ""}


def test_every_new_column_has_a_default_so_0_21_keeps_writing(betreiber):
    """0.21 kennt die neuen Spalten nicht. Auf einer Datenbank, die der neue Code angelegt hat, legt sie weiter
    Eintraege, Verknuepfungen, Konten und Sitzungen an (rohe INSERTs nur mit ihren Spalten)."""
    with engine.connect() as verbindung:
        for tabelle, neue in (
            ("oidc_anbieter", {"client_secret_enc", "auto_create", "trusts_second_factor", "managed", "position",
                               "registered_redirect"}),
            ("oidc_verknuepfung", {"email", "adresse_bestaetigt"}),
        ):
            spalten = {zeile[1]: zeile for zeile in verbindung.execute(text(f"PRAGMA table_info({tabelle})"))}
            for name in neue:
                assert spalten[name][4] is not None, f"{tabelle}.{name} ohne Vorgabe"
        for name in ("nummer", "eingeschaltet", "redirect_path"):
            spalten = {zeile[1]: zeile for zeile in verbindung.execute(text("PRAGMA table_info(oidc_anbieter)"))}
            assert spalten[name][3] == 0, f"oidc_anbieter.{name} muss NULL erlauben"
    kennung = eintrag_wie_021("alt", "https://alt.example.com", "x")
    verknuepfung_wie_021(benutzer_id(BETREIBER), "https://alt.example.com", "s-1")
    # Ein Konto von 0.21 hat keine Nummer (ihr Modell kennt die Spalte nicht); die echte alte Fassung prueft die
    # Rueckweg-Probe (``bericht.md``), hier nur die Folge.
    with engine.begin() as verbindung:
        verbindung.execute(text("UPDATE benutzer SET nummer = NULL"))
    with SessionLocal() as db:
        row = db.get(OidcAnbieter, kennung)
        assert (row.auto_create, row.trusts_second_factor, row.managed, row.position) == (False, True, "", 0)
        assert row.nummer is None and row.redirect_path is None
    oidc_wanderung.laufen(engine)
    with SessionLocal() as db:
        assert db.get(OidcAnbieter, kennung).nummer is not None
        assert db.scalar(select(Benutzer.nummer).where(Benutzer.benutzername == BETREIBER)) is not None


def test_aktiv_is_what_0_21_sees_and_its_switch_comes_back(betreiber, sso):
    """``aktiv`` ist an nur mit Eintrag an UND „Anbieter prueft den zweiten Faktor selbst" (0.21 fragt keinen Code).
    Schaltet 0.21 um, gilt das beim naechsten Start auch hier."""
    eintrag = anbieter_anlegen(betreiber, sso, trusts_second_factor=False)

    def zeile() -> OidcAnbieter:
        with SessionLocal() as db:
            return db.scalar(select(OidcAnbieter).where(OidcAnbieter.kuerzel == "sso"))

    assert zeile().aktiv is False and zeile().eingeschaltet is True
    # 0.21 schaltet ihn ein: dort fragte nach dem Anbieter niemand den Code.
    with engine.begin() as verbindung:
        verbindung.execute(text("UPDATE oidc_anbieter SET aktiv = 1 WHERE kuerzel = 'sso'"))
    oidc_wanderung.laufen(engine)
    assert (zeile().aktiv, zeile().eingeschaltet, zeile().trusts_second_factor) == (True, True, True)
    # 0.21 schaltet ihn aus.
    with engine.begin() as verbindung:
        verbindung.execute(text("UPDATE oidc_anbieter SET aktiv = 0 WHERE kuerzel = 'sso'"))
    oidc_wanderung.laufen(engine)
    assert zeile().eingeschaltet is False
    assert betreiber.get("/api/oidc/admin/providers").json()[0]["enabled"] is False
    assert eintrag["id"] == zeile().nummer


def test_a_secret_0_21_changed_is_taken_over(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    with SessionLocal() as db:
        row = db.scalar(select(OidcAnbieter))
        assert crypto.entschluesseln(row.client_secret, alter_kontext(row.id)) == sso.client_secret
        row.client_secret = crypto.verschluesseln("neu-aus-alt", alter_kontext(row.id))
        db.commit()
    oidc_wanderung.laufen(engine)
    with SessionLocal() as db:
        row = db.scalar(select(OidcAnbieter))
        assert crypto.entschluesseln(row.client_secret_enc, secret_context(row.nummer)) == "neu-aus-alt"


def test_a_link_whose_entry_got_another_issuer_in_0_21_signs_in_nowhere_until_it_is_back(betreiber, sso, netz):
    anbieter_anlegen(betreiber, sso)
    verknuepfen(betreiber, sso)
    anderer = netz.add(fakes.FakeProvider("https://other.example.com", client_id=sso.client_id))
    with engine.begin() as verbindung:
        verbindung.execute(text("UPDATE oidc_anbieter SET issuer = :i"), {"i": anderer.issuer})
    oidc_wanderung.laufen(engine)
    with SessionLocal() as db:
        assert db.scalar(select(OidcVerknuepfung)).anbieter_id is None
    anderer.client_secret = sso.client_secret
    assert fehler_in(hin_und_zurueck(browser(), anderer)) == "oidc_no_account"
    with engine.begin() as verbindung:
        verbindung.execute(text("UPDATE oidc_anbieter SET issuer = :i"), {"i": sso.issuer})
    oidc_wanderung.laufen(engine)
    klient = browser()
    hin_und_zurueck(klient, sso)
    assert wer(klient) == BETREIBER


def test_saving_the_same_issuer_keeps_how_it_was_written(betreiber, sso):
    eintrag_wie_021("sso", sso.issuer + "/", sso.client_id, sso.client_secret)
    oidc_wanderung.laufen(engine)
    item = betreiber.get("/api/oidc/admin/providers").json()[0]
    body = {k: item[k] for k in ("label", "issuer", "client_id", "scopes", "enabled", "auto_create",
                                 "trusts_second_factor")}
    antwort = betreiber.put(f"/api/oidc/admin/providers/{item['id']}", json={**body, "label": "Neu", "client_secret": ""})
    assert antwort.status_code == 200, antwort.text
    with SessionLocal() as db:
        assert db.scalar(select(OidcAnbieter.issuer)) == sso.issuer + "/"


# --- Sitzung, Bremse, Routen --------------------------------------------------------------------------------------


def test_the_brake_is_not_fed_by_returns_without_an_attempt(betreiber, sso):
    """Eine Rueckkehr ohne gueltiges Anlauf-Cookie (``?error=``, Muell, erfundener Kurzname) fuettert die Bremse
    nie: sonst sperrte jeder Fremde alle anderen hinter demselben Proxy aus."""
    get_settings().client_ip = "direct"
    try:
        anbieter_anlegen(betreiber, sso)
        fremd = browser()
        for _ in range(anmeldebremse.SPERRE_AB_VERSUCH + 2):
            fremd.get("/api/oidc/sso/callback?error=access_denied")
            fremd.get("/api/oidc/sso/callback?code=x&state=y")
            fremd.get("/api/oidc/gibtsnicht/callback?code=x&state=y")
            fremd.get("/api/oidc/sso/zurueck?code=x&state=y")
        assert not any(k.startswith("oidc:") for k in anmeldebremse._zaehler), "die Bremse wurde gefuettert"
        start = browser().get("/api/oidc/sso/start")
        assert "authorize" in ziel(start)
        # Mit gueltigem Anlauf und falschem Code zaehlt es.
        klient = browser()
        ziel_url = ziel(klient.get("/api/oidc/sso/start"))
        state = parse_qs(urlsplit(ziel_url).query)["state"][0]
        assert fehler_in(klient.get(f"/api/oidc/sso/callback?code=falsch&state={state}")) == "oidc_token_refused"
        assert anmeldebremse._zaehler["oidc:adresse:testclient"].versuche == 1
    finally:
        get_settings().client_ip = ""


def test_a_provider_named_authentik_is_not_hidden_by_the_fixed_routes(betreiber, netz):
    """Der Knopf legt den Kurznamen ``authentik`` an; ``/api/oidc/authentik/address`` und Co. duerfen dessen Start
    und Rueckkehr nicht verdecken."""
    fake = netz.add(fakes.FakeProvider("https://auth.example.com/application/o/nexmail/"))
    verknuepft = anbieter_anlegen(betreiber, fake, "authentik")
    assert verknuepft["slug"] == "authentik"
    verknuepfen(betreiber, fake, "authentik")
    klient = browser()
    antwort = hin_und_zurueck(klient, fake, "authentik")
    assert urlsplit(ziel(antwort)).path == "/" and wer(klient) == BETREIBER


def test_linking_bounces_once_to_see_the_strict_session(betreiber, sso):
    """Das Sitzungs-Cookie ist ``SameSite=strict``; ein Browser schickt es bei der Rueckkehr vom Anbieter (fremde
    Seite) nicht mit. Die Rueckkehr reicht dann einmal durch (eigene Seite, nichts verbraucht) und nimmt danach das
    Konto aus der Sitzung."""
    anbieter_anlegen(betreiber, sso)
    antwort = betreiber.post("/api/oidc/sso/link", json={"password": PASSWORT})
    url = antwort.json()["url"]
    pfad = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).path
    zurueck = f"{pfad}?{urlencode(sso.authorize(url))}"
    sitzung = betreiber.cookies.get("nexmail_sitzung")
    betreiber.cookies.delete("nexmail_sitzung")
    erst = betreiber.get(zurueck, headers={"Sec-Fetch-Site": "cross-site"})
    assert erst.status_code == 200 and 'http-equiv="refresh"' in erst.text
    assert zurueck.replace("&", "&amp;") in erst.text
    betreiber.cookies.set("nexmail_sitzung", sitzung, path="/api")
    dann = betreiber.get(zurueck, headers={"Sec-Fetch-Site": "same-origin"})
    assert fehler_in(dann) is None and urlsplit(ziel(dann)).path == "/konto/sicherheit"
    with SessionLocal() as db:
        assert db.scalar(select(OidcVerknuepfung.subject)) == "person-1"


def test_without_a_session_a_bounced_linking_ends_refused(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    url = betreiber.post("/api/oidc/sso/link", json={"password": PASSWORT}).json()["url"]
    pfad = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).path
    zurueck = f"{pfad}?{urlencode(sso.authorize(url))}"
    betreiber.cookies.delete("nexmail_sitzung")
    dann = betreiber.get(zurueck, headers={"Sec-Fetch-Site": "same-origin"})
    assert fehler_in(dann) == "oidc_link_mismatch"


# --- Ein Konto ohne Passwort verknuepft einen weiteren Anbieter (oidc 1.4.0, Issue 39) ------------------------------


#: ``Sec-Fetch-Site`` beim ersten und beim zweiten Aufruf. Ueber einfaches ``http`` (ausser ``localhost``) fehlt der Kopf.
HTTPS = ({"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-origin"})
HTTP: tuple[dict[str, str], dict[str, str]] = ({}, {})


def durchgereicht(seite) -> str:
    """Wohin die Durchreiche-Seite den Browser schickt."""
    assert seite.status_code == 200, (seite.status_code, seite.headers)
    gefunden = re.search(r'http-equiv="refresh" content="0;url=([^"]+)"', seite.text)
    assert gefunden, seite.text[:300]
    return html.unescape(gefunden.group(1))


def rueckkehr_im_browser(klient: TestClient, fake, url: str, *, vorbau: str = "", koepfe=HTTPS):
    """Die Rueckkehr vom Anbieter, wie ein Browser sie macht: Das Sitzungs-Cookie ist ``SameSite=strict`` und bleibt
    beim ersten Aufruf weg (``TestClient`` schickte es mit), nexmail reicht einmal durch, dann faehrt es mit."""
    zurueck = f"{urlsplit(parse_qs(urlsplit(url).query)['redirect_uri'][0]).path}?{urlencode(fake.authorize(url))}"
    sitzung = klient.cookies.get("nexmail_sitzung")
    klient.cookies.delete("nexmail_sitzung")
    weiter = durchgereicht(klient.get(zurueck, headers=koepfe[0]))
    assert weiter.startswith(f"{zurueck}&"), weiter
    klient.cookies.set("nexmail_sitzung", sitzung, path=f"{vorbau}/api")
    return klient.get(weiter, headers=koepfe[1])


@pytest.mark.parametrize("koepfe", [HTTPS, HTTP], ids=["https", "http"])
def test_linking_with_a_password_works_over_https_and_plain_http(betreiber, sso, koepfe):
    """Bis 0.42.0 hing das Durchreichen an ``Sec-Fetch-Site: cross-site``. Ueber ``http://<Adresse im Heimnetz>``
    schickt kein Browser den Kopf, und jedes Verknuepfen endete mit ``oidc_link_mismatch``."""
    anbieter_anlegen(betreiber, sso)
    url = betreiber.post("/api/oidc/sso/link", json={"password": PASSWORT}).json()["url"]
    assert ziel(rueckkehr_im_browser(betreiber, sso, url, koepfe=koepfe)) == "/konto/sicherheit?linked=sso"
    assert verknuepft(BETREIBER) == {("sso", "person-1")}


@pytest.mark.parametrize("koepfe", [HTTPS, HTTP], ids=["https", "http"])
def test_a_linking_bounces_only_once_when_the_session_stays_away(betreiber, sso, koepfe):
    """Wer wirklich abgemeldet ist, landet nach einem Durchreichen auf der Kontoseite, nie in einer Schleife."""
    anbieter_anlegen(betreiber, sso)
    zurueck = _link_zurueck(betreiber, sso)
    betreiber.cookies.delete("nexmail_sitzung")
    weiter = durchgereicht(betreiber.get(zurueck, headers=koepfe[0]))
    # Auch wenn der Browser den zweiten Aufruf noch als fremd ausweist oder gar nichts sagt.
    dann = betreiber.get(weiter, headers=koepfe[0])
    assert ziel(dann) == "/konto/sicherheit?error=oidc_link_mismatch"
    assert verknuepft(BETREIBER) == set()


def _anna_ohne_passwort(betreiber, sso) -> TestClient:
    """Ein zweiter Benutzer: ``anna`` kommt ueber eine Einladung bei ``sso`` herein und ist angemeldet."""
    with SessionLocal() as db:
        _, schluessel = einladungsdienst.aussprechen(db, benutzername="anna", adresse="anna@example.com")
    sso.person = {"sub": "p-anna", "preferred_username": "anna", "email": "anna@example.com"}
    klient = browser()
    hin_und_zurueck(klient, sso, einladung=schluessel)
    assert wer(klient) == "anna"
    return klient


def _neuer_anbieter(betreiber, netz):
    neu = netz.add(fakes.FakeProvider("https://new.example.com"))
    neu.person = {"sub": "n-anna", "preferred_username": "anna"}
    anbieter_anlegen(betreiber, neu, "neu")
    return neu


def verknuepft(name: str) -> set[tuple[str, str]]:
    """(Kurzname, Kennung beim Anbieter) je Verknuepfung des Kontos."""
    with SessionLocal() as db:
        return set(
            db.execute(
                select(OidcAnbieter.kuerzel, OidcVerknuepfung.subject)
                .join(OidcVerknuepfung, OidcVerknuepfung.anbieter_id == OidcAnbieter.id)
                .join(Benutzer, Benutzer.id == OidcVerknuepfung.benutzer_id)
                .where(Benutzer.benutzername == name)
            ).tuples()
        )


@pytest.mark.parametrize("koepfe", [HTTPS, HTTP], ids=["https", "http"])
def test_an_account_without_a_password_moves_to_another_provider(betreiber, sso, netz, koepfe):
    """Issue 39 im Ganzen: ueber den alten Anbieter gekommen, kein Passwort. Bestaetigen beim alten, weiter zum neuen,
    verknuepft; danach den alten loesen und ueber den neuen anmelden. Beide Rueckkehren sehen die Sitzung erst nach dem
    Durchreichen."""
    anbieter_anlegen(betreiber, sso)
    anna = _anna_ohne_passwort(betreiber, sso)
    neu = _neuer_anbieter(betreiber, netz)
    zeilen = {z["slug"]: z for z in anna.get("/api/oidc/me").json()}
    assert (zeilen["sso"]["only"], zeilen["neu"]["confirm"], zeilen["neu"]["confirm_label"]) == (True, "provider", "SSO")

    start = anna.post("/api/oidc/neu/link", json={"password": ""})
    assert start.status_code == 200, start.text
    beim_alten = start.json()["url"]
    assert beim_alten.startswith(f"{sso.base}/authorize?") and "max_age=300" in beim_alten
    beim_neuen = ziel(rueckkehr_im_browser(anna, sso, beim_alten, koepfe=koepfe))
    assert beim_neuen.startswith(f"{neu.base}/authorize?"), beim_neuen
    assert verknuepft("anna") == {("sso", "p-anna")}, "das Bestaetigen allein verknuepft nichts"
    assert ziel(rueckkehr_im_browser(anna, neu, beim_neuen, koepfe=koepfe)) == "/konto/sicherheit?linked=neu"
    assert verknuepft("anna") == {("sso", "p-anna"), ("neu", "n-anna")}
    assert verknuepft(BETREIBER) == set() and wer(anna) == "anna"

    assert [z["only"] for z in anna.get("/api/oidc/me").json()] == [False, False]
    assert anna.delete("/api/oidc/sso/link").status_code == 204
    frisch = browser()
    assert ziel(hin_und_zurueck(frisch, neu, "neu")) == "/" and wer(frisch) == "anna"
    assert fehler_in(hin_und_zurueck(browser(), sso)) == "oidc_no_account"
    letzter = anna.delete("/api/oidc/neu/link")
    assert (letzter.status_code, letzter.json()["detail"]) == (409, "oidc_only_account")


def test_the_confirming_return_without_the_session_links_nothing(betreiber, sso, netz):
    """Kommt die Sitzung auch nach dem Durchreichen nicht mit, oder ist es die eines anderen Kontos, endet das
    Bestaetigen auf der Kontoseite mit der Kennung, nicht beim neuen Anbieter und nicht in einer neuen Sitzung."""
    anbieter_anlegen(betreiber, sso)
    anna = _anna_ohne_passwort(betreiber, sso)
    _neuer_anbieter(betreiber, netz)
    fremde_sitzung = betreiber.cookies.get("nexmail_sitzung")
    for sitzung in (None, fremde_sitzung):
        url = anna.post("/api/oidc/neu/link", json={"password": ""}).json()["url"]
        eigene = anna.cookies.get("nexmail_sitzung")
        anna.cookies.delete("nexmail_sitzung")
        if sitzung:
            anna.cookies.set("nexmail_sitzung", sitzung, path="/api")
        zurueck = f"/api/oidc/sso/callback?{urlencode(sso.authorize(url))}"
        antwort = anna.get(zurueck, headers={"Sec-Fetch-Site": "same-origin"})
        assert ziel(antwort) == "/konto/sicherheit?error=oidc_link_mismatch"
        assert wer(anna) == (BETREIBER if sitzung else None)
        if sitzung:
            anna.cookies.delete("nexmail_sitzung")
        anna.cookies.set("nexmail_sitzung", eigene, path="/api")
    assert verknuepft("anna") == {("sso", "p-anna")} and verknuepft(BETREIBER) == set()


def test_the_account_decides_how_it_confirms_never_the_request(betreiber, sso, netz):
    """Zwei Benutzer am selben Anbieter. Der Betreiber hat ein Passwort: Leer oder gar keins geschickt ist ein falsches,
    obwohl sein verknuepfter Anbieter bestaetigen koennte. ``anna`` hat keins: Ein mitgeschicktes aendert nichts."""
    anbieter_anlegen(betreiber, sso)
    verknuepfen(betreiber, sso)
    anna = _anna_ohne_passwort(betreiber, sso)
    neu = _neuer_anbieter(betreiber, netz)
    for koerper in ({"password": ""}, {}):
        antwort = betreiber.post("/api/oidc/neu/link", json=koerper)
        assert (antwort.status_code, antwort.json()["detail"]) == (400, "kennwort_falsch"), antwort.text
        assert "set-cookie" not in antwort.headers
    richtig = betreiber.post("/api/oidc/neu/link", json={"password": PASSWORT})
    assert richtig.json()["url"].startswith(f"{neu.base}/authorize?"), "mit Passwort geht es gleich zum neuen"
    irgendeins = anna.post("/api/oidc/neu/link", json={"password": PASSWORT})
    assert irgendeins.json()["url"].startswith(f"{sso.base}/authorize?"), "ohne Passwort bestaetigt der alte"


def test_linking_asks_the_password_again(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    antwort = betreiber.post("/api/oidc/sso/link", json={"password": "falsch-falsch"})
    assert antwort.status_code == 400 and antwort.json()["detail"] == "kennwort_falsch"


def test_a_provider_that_does_not_check_the_second_factor_asks_the_code(betreiber, sso):
    from conftest import aktueller_code, zwei_faktor_an

    geheimnis, _ = zwei_faktor_an(betreiber)
    anbieter_anlegen(betreiber, sso, trusts_second_factor=False)
    verknuepfen(betreiber, sso)
    klient = browser()
    antwort = hin_und_zurueck(klient, sso)
    assert ziel(antwort) == "/anmelden?schritt=code" and wer(klient) is None
    with SessionLocal() as db:
        db.execute(text("UPDATE benutzer SET totp_letzter_schritt = 0"))
        db.commit()
    code = klient.post("/api/auth/code", json={"code": aktueller_code(geheimnis)})
    assert code.status_code == 200 and wer(klient) == BETREIBER




ADRESSE = "https://mail.example"


def _konto_ohne_passwort(betreiber, sso, *, vertraut: bool = False) -> None:
    """``anna`` kommt ueber eine Einladung beim Anbieter herein (kein Passwort), danach verlangt der Betreiber einen
    zweiten Faktor von allen."""
    anbieter_anlegen(betreiber, sso, trusts_second_factor=vertraut)
    with SessionLocal() as db:
        _, schluessel = einladungsdienst.aussprechen(db, benutzername="anna", adresse="anna@example.com")
    sso.person = {"sub": "p-anna", "preferred_username": "anna", "email": "anna@example.com"}
    erst = browser()
    hin_und_zurueck(erst, sso, einladung=schluessel)
    assert wer(erst) == "anna"
    assert betreiber.put("/api/oidc/admin/anmeldung", json={"zwei_faktor_fuer_alle": True}).status_code == 200


def _https_browser() -> TestClient:
    """Ein Browser auf der oeffentlichen https-Adresse: Das Anlauf-Cookie des Anbieters folgt ihr (``Secure``)."""
    return TestClient(app, base_url=ADRESSE, follow_redirects=False)


def test_an_account_without_a_password_adds_a_passkey_where_the_factor_is_required_and_is_in(betreiber, sso):
    """konten 1.4.0, in allen Apps gleich (``common.factor_spared``): Verlangt der Betreiber einen zweiten Faktor und
    prueft der Anbieter ihn nicht, ist ein Konto ohne Passwort gesperrt, bis es auf der Anmeldeseite
    (``?schritt=einrichten``) einen Passkey hinzufuegt, keine Authenticator-App. Liste und Hinzufuegen gehen mit der
    halben Sitzung, danach ist sie voll; die Codes kommen mit."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "nexkonten"))
    from webauthn_device import Device

    from app.vendor.nexkonten import passkeys

    passkeys.forget()
    _konto_ohne_passwort(betreiber, sso)
    einstellung_setzen("oeffentliche_adresse", ADRESSE)

    klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/anmelden?schritt=einrichten" and wer(klient) is None
    einrichtung = klient.get("/api/auth/einrichtung").json()
    assert (einrichtung["hat_kennwort"], einrichtung["geheimnis"], einrichtung["benutzername"]) == (False, "", "anna")
    abgelehnt = klient.post("/api/auth/code", json={"code": "123456"})
    assert (abgelehnt.status_code, abgelehnt.json()["detail"]) == (409, "oidc_account"), abgelehnt.text

    liste = klient.get("/api/auth/passkeys")
    assert liste.status_code == 200 and liste.json()["passkeys"] == [] and liste.json()["passkeys_can_add"] is True
    start = klient.post("/api/auth/passkeys/start", json={"passwort": ""})
    assert start.status_code == 200, start.text
    geraet = Device(ADRESSE, "mail.example")
    neu = klient.post("/api/auth/passkeys", json={"credential": geraet.create(start.json()), "name": "Laptop"})
    assert neu.status_code == 201, neu.text
    assert len(neu.json()["recovery_codes"]) == 10
    ich = klient.get("/api/auth/ich").json()
    stand = (ich["benutzername"], ich["zweiter_faktor"], ich["passkeys"], ich["offene_codes"])
    assert stand == ("anna", "passkey", 1, 10)
    passkeys.forget()


@pytest.mark.parametrize("lage", ["ohne_adresse", "http_adresse", "passkeys_aus"])
def test_an_account_without_a_password_is_spared_where_no_passkey_can_be_added_here(betreiber, sso, lage):
    """konten 1.4.0 (``common.factor_spared``): Laesst sich hier kein Passkey anlegen (keine eingetragene https-Adresse,
    oder der Betreiber hat Passkeys ausgeschaltet), verlangt „fuer alle“ von einem Konto ohne Passwort keinen Faktor;
    sonst sperrte es sich aus. Seite und ``ich`` sagen dasselbe: ``none``."""
    _konto_ohne_passwort(betreiber, sso)
    klient = browser()
    if lage == "http_adresse":
        einstellung_setzen("oeffentliche_adresse", "http://mail.example")
    elif lage == "passkeys_aus":
        einstellung_setzen("oeffentliche_adresse", ADRESSE)
        assert betreiber.put("/api/oidc/admin/anmeldung", json={"passkeys_erlaubt": False}).status_code == 200
        klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/" and wer(klient) == "anna"
    assert klient.get("/api/auth/ich").json()["zweiter_faktor"] == "none"


def _anna() -> str:
    with SessionLocal() as db:
        return db.scalar(select(Benutzer.id).where(Benutzer.benutzername == "anna"))


def _faktor_des_kontos(konto: str) -> str:
    """Was Geraete und Schluessel fragen: das Konto als Ganzes, ohne Sitzung."""
    with SessionLocal() as db:
        return konten_store.store_fuer(db).second_factor(konto)


def _schluessel_ruhen(konto: str) -> bool:
    """Die Regel der Schluessel (``/api/v1``, MCP, Verbindungen): ``keys_wait`` des Schluesselmoduls."""
    from app.services import schluessel_store

    with SessionLocal() as db:
        return schluessel_store.store_fuer(db).keys_wait(konto)


def _unvertrauten_anbieter_verknuepfen(betreiber, netz, konto: str) -> None:
    """Ein zweiter Anbieter, der den zweiten Faktor nicht prueft, mit einer Identitaet des Kontos."""
    anderer = netz.add(fakes.FakeProvider("https://other.example.com"))
    anbieter_anlegen(betreiber, anderer, slug="anderer", trusts_second_factor=False)
    with SessionLocal() as db:
        anbieter_id = db.scalar(select(OidcAnbieter.id).where(OidcAnbieter.kuerzel == "anderer"))
        db.add(OidcVerknuepfung(benutzer_id=konto, anbieter_id=anbieter_id, issuer=anderer.issuer, subject="p-2"))
        db.commit()


def test_a_provider_trusted_with_the_second_factor_spares_an_account_without_a_password(betreiber, sso, netz):
    """konten 1.4.0: Eine Anmeldung ueber einen Anbieter, dem der Betreiber den zweiten Faktor anvertraut
    (``provider_checked``), verschont die Sitzung, auch wo sich ein Passkey anlegen liesse und das Konto noch an
    einem Anbieter haengt, der ihn nicht prueft. Die Sitzung behaelt es (``anbieter_geprueft``): ``ich`` sagt ``none``
    wie die Seite; das Konto als Ganzes schuldet den Passkey weiter."""
    _konto_ohne_passwort(betreiber, sso, vertraut=True)
    _unvertrauten_anbieter_verknuepfen(betreiber, netz, _anna())
    einstellung_setzen("oeffentliche_adresse", ADRESSE)
    klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/" and wer(klient) == "anna"
    assert klient.get("/api/auth/ich").json()["zweiter_faktor"] == "none"
    assert _faktor_des_kontos(_anna()) == "required"


def test_an_account_through_trusted_providers_only_keeps_its_devices_and_keys(betreiber, sso, netz):
    """konten 1.4.0 (``factor_spared``, ``trusted_providers_only``): Haengt ein Konto ohne Passwort nur an Anbietern,
    die dem Betreiber den zweiten Faktor abnehmen, sind auch seine Geraete und Schluessel verschont, die keine eigene
    Anmeldung haben. Kommt ein Anbieter dazu, der ihn nicht prueft, ruhen sie wie bisher, bis ein Passkey da ist."""
    _konto_ohne_passwort(betreiber, sso, vertraut=True)
    einstellung_setzen("oeffentliche_adresse", ADRESSE)
    klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/" and wer(klient) == "anna"
    assert klient.get("/api/auth/ich").json()["zweiter_faktor"] == "none"
    assert _faktor_des_kontos(_anna()) == "none" and not _schluessel_ruhen(_anna())

    link = klient.post("/api/app-kopplung", json={"adresse": ADRESSE})
    assert link.status_code == 201, link.text
    teile = re.search(r"pairing=([^&]+)&secret=([^&]+)", link.json()["link"])
    app_klient = TestClient(app, base_url=ADRESSE)
    abgeholt = app_klient.post(
        f"/api/app/1/pairing/{teile[1]}/key", headers={"X-Pairing-Secret": teile[2]}, json={"device": "iPhone"}
    )
    assert abgeholt.status_code == 200, abgeholt.text
    traeger = {"Authorization": f"Bearer {abgeholt.json()['key']}"}
    assert app_klient.get("/api/app/1/me", headers=traeger).status_code == 200

    _unvertrauten_anbieter_verknuepfen(betreiber, netz, _anna())
    assert _faktor_des_kontos(_anna()) == "required" and _schluessel_ruhen(_anna())
    # Das Geraet ruht (``second_factor_required`` des Moduls, in nexmails alter Form der App ``nicht_angemeldet``).
    assert app_klient.get("/api/app/1/me", headers=traeger).status_code == 401


# --- Nach dem Anbieter der Passkey, wie nach dem Passwort (konten 1.4.0) ------------------------------------------


def _passkey_fuer_anna(betreiber, sso):
    """``anna`` ohne Passwort, Faktor fuer alle, ein unvertrauter Anbieter: Sie legt auf der Pflichtseite ihren
    Passkey an und bekommt die Codes."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "nexkonten"))
    from webauthn_device import Device

    _konto_ohne_passwort(betreiber, sso)
    einstellung_setzen("oeffentliche_adresse", ADRESSE)
    erst = _https_browser()
    assert ziel(hin_und_zurueck(erst, sso)) == "/anmelden?schritt=einrichten"
    geraet = Device(ADRESSE, "mail.example")
    start = erst.post("/api/auth/passkeys/start", json={"passwort": ""})
    neu = erst.post("/api/auth/passkeys", json={"credential": geraet.create(start.json()), "name": "Laptop"})
    assert neu.status_code == 201, neu.text
    return geraet


def _mit_passkey_anmelden(klient: TestClient, geraet):
    start = klient.post("/api/auth/passkey/start")
    assert start.status_code == 200, start.text
    return klient.post("/api/auth/passkey", json={"credential": geraet.get(start.json())})


def test_after_an_untrusted_provider_an_account_without_a_password_waits_for_its_passkey(betreiber, sso):
    """Nach einem Anbieter, der den zweiten Faktor nicht prueft, fragt nexmail den Passkey ab wie nach dem Passwort
    (``common.next_step``): dieselbe Seite ``?schritt=passkey``, mit Codefeld, solange Codes uebrig sind."""
    from app.vendor.nexkonten import passkeys

    passkeys.forget()
    geraet = _passkey_fuer_anna(betreiber, sso)
    klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/anmelden?schritt=passkey&code=1" and wer(klient) is None
    assert _mit_passkey_anmelden(klient, geraet).status_code == 200
    assert wer(klient) == "anna"
    passkeys.forget()


def test_after_a_trusted_provider_an_account_with_a_passkey_is_in(betreiber, sso, netz):
    """Prueft der Anbieter den zweiten Faktor selbst (``provider_checked``), fragt nexmail keinen Passkey ab, auch
    wenn das Konto noch an einem Anbieter haengt, der ihn nicht prueft (dann verschont nur diese Anmeldung)."""
    from app.vendor.nexkonten import passkeys

    passkeys.forget()
    _passkey_fuer_anna(betreiber, sso)
    with SessionLocal() as db:
        db.execute(update(OidcAnbieter).values(trusts_second_factor=True))
        db.commit()
    _unvertrauten_anbieter_verknuepfen(betreiber, netz, _anna())
    assert _faktor_des_kontos(_anna()) == "passkey"
    klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/" and wer(klient) == "anna"
    passkeys.forget()


def test_after_an_untrusted_provider_an_account_with_a_password_and_a_passkey_only_waits_for_it(betreiber, sso):
    """Ein Konto mit Passwort, dessen zweiter Faktor nur ein Passkey ist, kommt ueber einen unvertrauten Anbieter
    nicht ohne ihn herein (der Code-Schritt des Anbieters kennt nur die Authenticator-App)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "nexkonten"))
    from webauthn_device import Device

    from app.vendor.nexkonten import passkeys

    passkeys.forget()
    anbieter_anlegen(betreiber, sso, trusts_second_factor=False)
    verknuepfen(betreiber, sso)
    einstellung_setzen("oeffentliche_adresse", ADRESSE)
    geraet = Device(ADRESSE, "mail.example")
    start = betreiber.post("/api/auth/passkeys/start", json={"passwort": PASSWORT})
    neu = betreiber.post("/api/auth/passkeys", json={"credential": geraet.create(start.json()), "name": "Laptop"})
    assert neu.status_code == 201, neu.text
    assert betreiber.put("/api/oidc/admin/anmeldung", json={"zwei_faktor_fuer_alle": True}).status_code == 200

    klient = _https_browser()
    assert ziel(hin_und_zurueck(klient, sso)) == "/anmelden?schritt=passkey&code=1" and wer(klient) is None
    assert _mit_passkey_anmelden(klient, geraet).status_code == 200
    assert wer(klient) == BETREIBER
    passkeys.forget()


# --- Passwort-Anmeldung, Kontenliste, oeffentliche Adresse --------------------------------------------------------


def test_password_sign_in_switches_off_only_with_an_active_provider_and_the_operator_keeps_it(betreiber, sso):
    assert betreiber.put("/api/oidc/admin/anmeldung", json={"passwort": False}).status_code == 409
    eintrag = anbieter_anlegen(betreiber, sso)
    assert betreiber.put("/api/oidc/admin/anmeldung", json={"passwort": False}).json()["passwort"] is False
    with SessionLocal() as db:
        from app.services import benutzer as benutzerdienst

        benutzerdienst.anlegen(db, "mitglied", "auch-sehr-geheim-1")
    seite = browser().get("/api/oidc/anmeldeseite").json()
    assert seite == {"providers": [{"slug": "sso", "label": "SSO"}], "password": False}
    abgewiesen = browser().post("/api/auth/anmelden", json={"benutzername": "mitglied", "passwort": "auch-sehr-geheim-1"})
    assert abgewiesen.status_code == 401 and abgewiesen.json()["detail"] == "anmeldung_falsch"
    selbst = browser().post("/api/auth/anmelden", json={"benutzername": BETREIBER, "passwort": PASSWORT})
    assert selbst.status_code == 200
    # Eine Einladung nimmt dann kein Passwort an.
    with SessionLocal() as db:
        _, schluessel = einladungsdienst.aussprechen(db, benutzername="neu", adresse="neu@example.com")
    assert browser().get(f"/api/einladung/{schluessel}").json()["passwort"] is False
    assert browser().post(f"/api/einladung/{schluessel}", json={"passwort": "noch-ein-kennwort"}).status_code == 403
    # Kein aktiver Anbieter mehr: Das Passwort gilt von selbst wieder.
    item = betreiber.get("/api/oidc/admin/providers").json()[0]
    body = {k: item[k] for k in ("label", "issuer", "client_id", "scopes", "auto_create", "trusts_second_factor")}
    assert betreiber.put(f"/api/oidc/admin/providers/{eintrag['id']}", json={**body, "enabled": False}).status_code == 200
    wieder = browser().post("/api/auth/anmelden", json={"benutzername": "mitglied", "passwort": "auch-sehr-geheim-1"})
    assert wieder.status_code == 200


def test_the_account_list_shows_the_links_and_the_operator_unlinks_with_the_own_password(betreiber, sso):
    eintrag = anbieter_anlegen(betreiber, sso)
    verknuepfen(betreiber, sso)
    zeilen = betreiber.get("/api/benutzer").json()["benutzer"]
    ich = next(z for z in zeilen if z["benutzername"] == BETREIBER)
    assert ich["anbieter"] == [{"id": eintrag["id"], "slug": "sso", "label": "SSO"}] and ich["nummer"] > 0
    weg = betreiber.request(
        "DELETE", f"/api/oidc/admin/accounts/{ich['nummer']}/links/{eintrag['id']}", json={"password": PASSWORT}
    )
    assert weg.status_code == 204
    assert betreiber.get("/api/benutzer").json()["benutzer"][0]["anbieter"] == []


def test_saving_or_clearing_the_public_address_asks_while_a_provider_knows_it(betreiber, sso):
    einstellung_setzen("oeffentliche_adresse", "https://mail.example.org")
    anbieter_anlegen(betreiber, sso)
    for neu in ("https://other.example.org", ""):
        gefragt = betreiber.put("/api/einstellungen", json={"oeffentliche_adresse": neu, "zeitzone": ""})
        assert gefragt.status_code == 409 and gefragt.json()["detail"] == "public_url_change"
        assert gefragt.json()["werte"]["hand"] == 1
        assert einstellung_holen("oeffentliche_adresse") == "https://mail.example.org"
    ja = betreiber.put(
        "/api/einstellungen", json={"oeffentliche_adresse": "", "zeitzone": "", "adresse_bestaetigt": True}
    )
    assert ja.status_code == 200 and einstellung_holen("oeffentliche_adresse") == ""
    # Dieselbe Adresse noch einmal (nur die Zeitzone geaendert) fragt nichts.
    assert betreiber.put("/api/einstellungen", json={"oeffentliche_adresse": "", "zeitzone": "UTC"}).status_code == 200


def test_the_time_zone_alone_leaves_the_public_address(betreiber, sso):
    """Befundsuche 28.11.2026: die Karte „Zeitzone des Servers“ schickte die beim Öffnen gemerkte Adresse mit; war sie
    nicht geladen, leerte das Speichern der Zeitzone die öffentliche Adresse still. Ein fehlendes Feld bleibt jetzt,
    wie es ist (auch ohne Rückfrage eines Anmeldeanbieters), und eine abgewiesene Zone schreibt auch die Adresse nicht."""
    einstellung_setzen("oeffentliche_adresse", "https://mail.example.org")
    anbieter_anlegen(betreiber, sso)
    antwort = betreiber.put("/api/einstellungen", json={"zeitzone": "Europe/Berlin"})
    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {"oeffentliche_adresse": "https://mail.example.org", "zeitzone": "Europe/Berlin"}
    assert einstellung_holen("oeffentliche_adresse") == "https://mail.example.org"
    assert einstellung_holen("zeitzone") == "Europe/Berlin"
    # Nur die Adresse: die Zone bleibt.
    assert betreiber.put(
        "/api/einstellungen", json={"oeffentliche_adresse": "https://mail.example.org"}
    ).status_code == 200
    assert einstellung_holen("zeitzone") == "Europe/Berlin"
    falsch = betreiber.put(
        "/api/einstellungen", json={"oeffentliche_adresse": "", "zeitzone": "Mars/Olymp", "adresse_bestaetigt": True}
    )
    assert falsch.status_code == 400
    assert einstellung_holen("oeffentliche_adresse") == "https://mail.example.org"


@pytest.mark.parametrize(
    "adresse", ["https://exa mple.org", "https://app.example.org/../x", "https://bücher.example.org", "https://a.example.org/?x=1"]
)
def test_the_public_address_is_checked_as_strictly_as_the_module_does(betreiber, adresse):
    antwort = betreiber.put("/api/einstellungen", json={"oeffentliche_adresse": adresse, "zeitzone": ""})
    assert antwort.status_code == 400, antwort.text
    assert einstellung_holen("oeffentliche_adresse") == ""


# --- Einladungen ohne Rechte ----------------------------------------------------------------------------------------


def test_an_invitation_through_a_provider_makes_one_account_named_by_the_provider(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    with SessionLocal() as db:
        _, schluessel = einladungsdienst.aussprechen(
            db, benutzername="annalena", adresse="anna@example.com", anzeigename="Anna Lena"
        )
    sso.person = {"sub": "p-anna", "preferred_username": "anna@example.com", "email": "anders@example.com"}
    klient = browser()
    antwort = hin_und_zurueck(klient, sso, einladung=schluessel)
    assert urlsplit(ziel(antwort)).path == "/" and wer(klient) == "anna"
    with SessionLocal() as db:
        person = db.scalar(select(Benutzer).where(Benutzer.benutzername == "anna"))
        assert (person.anzeigename, person.kontaktadresse, person.passwort_hash) == ("Anna Lena", "anna@example.com", "")
        assert db.scalar(select(Einladung.eingeloest)) is not None
    assert fehler_in(browser().get("/api/oidc/sso/start", params={"invite": schluessel})) == "invite_invalid"


def test_a_known_identity_with_an_invitation_signs_in_and_uses_it_up(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    verknuepfen(betreiber, sso)
    with SessionLocal() as db:
        _, schluessel = einladungsdienst.aussprechen(db, benutzername="zweiter", adresse="z@example.com")
        vorher = len(db.scalars(select(Benutzer.id)).all())
    klient = browser()
    hin_und_zurueck(klient, sso, einladung=schluessel)
    assert wer(klient) == BETREIBER
    with SessionLocal() as db:
        assert len(db.scalars(select(Benutzer.id)).all()) == vorher
        assert db.scalar(select(Einladung.eingeloest)) is not None


# --- Hinter einem Proxy ---------------------------------------------------------------------------------------------


async def _schema_hinter(client_ip: str, kopfzeilen: list[tuple[bytes, bytes]], art: str = "http") -> str:
    gesehen: dict[str, str] = {}

    async def innen(scope, receive, send):
        gesehen["schema"] = scope["scheme"]

    vorher = get_settings().client_ip
    get_settings().client_ip = client_ip
    try:
        await SchemaVomProxyMiddleware(innen)(
            {"type": art, "scheme": "ws" if art == "websocket" else "http", "headers": kopfzeilen}, None, None
        )
    finally:
        get_settings().client_ip = vorher
    return gesehen["schema"]


@pytest.mark.parametrize(
    ("client_ip", "kopf", "art", "erwartet"),
    [
        ("", [(b"x-forwarded-proto", b"https")], "http", "http"),
        ("direct", [(b"x-forwarded-proto", b"https")], "http", "http"),
        ("proxy", [(b"x-forwarded-proto", b"https")], "http", "https"),
        ("proxy", [(b"X-Forwarded-Proto", b"HTTPS")], "http", "https"),
        ("proxy", [(b"x-forwarded-proto", b"https, http")], "http", "http"),
        ("proxy", [(b"x-forwarded-proto", b"http"), (b"x-forwarded-proto", b"https")], "http", "https"),
        ("proxy", [(b"x-forwarded-proto", b"gopher")], "http", "http"),
        ("proxy:2", [(b"x-forwarded-proto", b"https")], "websocket", "wss"),
        ("proxy", [], "http", "http"),
    ],
)
def test_the_scheme_comes_from_a_trusted_proxy_only_rightmost(client_ip, kopf, art, erwartet):
    import asyncio

    assert asyncio.run(_schema_hinter(client_ip, kopf, art)) == erwartet


def test_behind_a_trusted_proxy_the_redirect_address_is_https(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    get_settings().client_ip = "proxy"
    try:
        start = browser().get("/api/oidc/sso/start", headers={"X-Forwarded-Proto": "https"})
        assert parse_qs(urlsplit(ziel(start)).query)["redirect_uri"][0].startswith("https://testserver/")
    finally:
        get_settings().client_ip = ""
    fremd = browser().get("/api/oidc/sso/start", headers={"X-Forwarded-Proto": "https"})
    assert parse_qs(urlsplit(ziel(fremd)).query)["redirect_uri"][0].startswith("http://testserver/")


# --- Kennungen -------------------------------------------------------------------------------------------------------


def test_every_code_of_the_oidc_routes_has_a_text_in_the_module_wording():
    """``routers/oidc.abgelehnt`` gibt Kennungen des Moduls hinaus; uebersetzt werden sie aus dessen Wortlauten
    (``oidc.error``, ``oidc.formError``) oder von der Seite selbst (die Rueckfragen zur Adresse)."""
    import ast
    import json

    wurzel = Path(__file__).resolve().parents[2]
    wortlaut = json.loads((wurzel / "frontend/src/vendor/nexoidc/oidc.de.json").read_text(encoding="utf-8"))["oidc"]
    bekannt = set(wortlaut["error"]) | set(wortlaut["formError"])
    rueckfragen = {"public_url_change", "public_url_invalid", "public_url_needed"}
    genannt: set[str] = set()
    for datei in (wurzel / "backend/app/routers").glob("*.py"):
        for knoten in ast.walk(ast.parse(datei.read_text(encoding="utf-8"))):
            if isinstance(knoten, ast.Call) and getattr(knoten.func, "attr", getattr(knoten.func, "id", "")) == "abgelehnt":
                erst = knoten.args[1]
                if isinstance(erst, ast.Constant):
                    genannt.add(erst.value)
    assert genannt, "keine Stelle gefunden: der Waechter sieht nichts"
    assert genannt - bekannt - rueckfragen == set()
    assert {"too_many_attempts", "oidc_not_configured", "public_url_change"} <= genannt


# --- Zwei Eintraege, derselbe Aussteller ---------------------------------------------------------------------------


def test_two_entries_of_one_issuer_refuse_an_identity_the_other_holds_when_signing_in(betreiber, sso):
    """0.21 haelt ``(issuer, subject)`` eindeutig, ueber Eintraege hinweg. Meldet jemand dieselbe Identitaet ueber den
    zweiten Eintrag an (Entra ``common`` und ein Mandant, authentik zweimal), antwortet nexmail mit der Kennung
    ``oidc_subject_taken``, nicht mit einem Datenbankfehler (500); es entsteht kein Konto."""
    anbieter_anlegen(betreiber, sso, "aa")
    anbieter_anlegen(betreiber, sso, "bb", auto_create=True)
    verknuepfen(betreiber, sso, "aa")
    with SessionLocal() as db:
        konten = len(db.scalars(select(Benutzer.id)).all())
    klient = browser()
    antwort = hin_und_zurueck(klient, sso, "bb")
    assert fehler_in(antwort) == "oidc_subject_taken" and wer(klient) is None
    with SessionLocal() as db:
        assert len(db.scalars(select(Benutzer.id)).all()) == konten, "kein Konto aus der halben Anmeldung"
        assert [(z.anbieter_id is not None, z.subject) for z in db.scalars(select(OidcVerknuepfung))] == [
            (True, "person-1")
        ]


def test_two_entries_of_one_issuer_refuse_an_identity_the_other_holds_when_linking(betreiber, sso):
    anbieter_anlegen(betreiber, sso, "aa")
    anbieter_anlegen(betreiber, sso, "bb")
    verknuepfen(betreiber, sso, "aa")
    with SessionLocal() as db:
        from app.services import benutzer as benutzerdienst

        benutzerdienst.anlegen(db, "mitglied", "auch-sehr-geheim-1")
        vorher = [(z.anbieter_id, z.benutzer_id, z.subject) for z in db.scalars(select(OidcVerknuepfung))]
    mitglied = browser()
    assert mitglied.post("/api/auth/anmelden", json={"benutzername": "mitglied", "passwort": "auch-sehr-geheim-1"}).status_code == 200
    antwort = verknuepfen(mitglied, sso, "bb", passwort="auch-sehr-geheim-1")
    assert fehler_in(antwort) == "oidc_subject_taken"
    with SessionLocal() as db:
        assert [(z.anbieter_id, z.benutzer_id, z.subject) for z in db.scalars(select(OidcVerknuepfung))] == vorher


# --- Passwort-Anmeldung aus: dieselbe Antwort wie bei einem falschen Passwort ---------------------------------------


def test_with_password_sign_in_off_a_member_gets_the_answer_of_a_wrong_password(betreiber, sso):
    """Die Ablehnung kommt VOR der Passwortpruefung und sieht aus wie ein falsches Passwort: Sonst bestaetigte sie
    einem Fremden, dass ein geratenes Passwort stimmt."""
    anbieter_anlegen(betreiber, sso)
    assert betreiber.put("/api/oidc/admin/anmeldung", json={"passwort": False}).status_code == 200
    with SessionLocal() as db:
        from app.services import benutzer as benutzerdienst

        benutzerdienst.anlegen(db, "mitglied", "auch-sehr-geheim-1")
    richtig = browser().post("/api/auth/anmelden", json={"benutzername": "mitglied", "passwort": "auch-sehr-geheim-1"})
    falsch = browser().post("/api/auth/anmelden", json={"benutzername": "mitglied", "passwort": "falsch-falsch-1"})
    unbekannt = browser().post("/api/auth/anmelden", json={"benutzername": "niemand", "passwort": "falsch-falsch-1"})
    for antwort in (richtig, falsch, unbekannt):
        assert antwort.status_code == 401 and antwort.json()["detail"] == "anmeldung_falsch"
        assert "set-cookie" not in antwort.headers
    assert richtig.json() == falsch.json() == unbekannt.json()
    # Der Betreiber kommt weiter mit dem Passwort herein.
    assert browser().post("/api/auth/anmelden", json={"benutzername": BETREIBER, "passwort": PASSWORT}).status_code == 200


# --- Was die Mutationsprobe der Pruefung nicht fing ------------------------------------------------------------------


def test_guessing_invitation_keys_is_braked(betreiber, sso):
    """Der Schluessel einer Einladung oeffnet ein Konto; wer ihn rät, wird nach zehn Fehlversuchen aufgehalten (dieselbe
    Bremse wie beim Annehmen mit Passwort)."""
    anbieter_anlegen(betreiber, sso)
    schluessel = "falscher-schluessel-1234"
    for _ in range(anmeldebremse.SPERRE_AB_VERSUCH):
        antwort = browser().post("/api/oidc/sso/einladung", json={"schluessel": schluessel})
        assert antwort.status_code == 200, antwort.text
        # Die kurzen Wartezeiten ab dem vierten Fehlversuch gehoeren nicht zu dieser Probe.
        for zaehler in anmeldebremse._zaehler.values():
            if zaehler.versuche < anmeldebremse.SPERRE_AB_VERSUCH:
                zaehler.frei_ab = 0.0
    gesperrt = browser().post("/api/oidc/sso/einladung", json={"schluessel": schluessel})
    assert gesperrt.status_code == 429 and gesperrt.json()["detail"] == "zu_viele_versuche"


def test_a_new_account_takes_the_providers_address_but_it_does_not_count(betreiber, sso):
    """Kontenmodul: Ein Konto ohne Einladung (``auto_create``) nimmt die Adresse des Anbieters, wenn kein anderes
    Konto sie hat, mit Herkunft „Anbieter“; sie **zaehlt nicht** (weder Anmelden noch Passwort vergessen), bis der
    Mensch sie bestaetigt. Anbieter melden Adressen unzuverlaessig. Zum Zuordnen dient sie nie."""
    anbieter_anlegen(betreiber, sso, auto_create=True)
    sso.person = {"sub": "p-neu", "preferred_username": "neu", "email": "fremd@example.com"}
    klient = browser()
    hin_und_zurueck(klient, sso)
    assert wer(klient) == "neu"
    with SessionLocal() as db:
        person = db.scalar(select(Benutzer).where(Benutzer.benutzername == "neu"))
        assert (person.kontaktadresse, person.kontaktadresse_zaehlt, person.kontaktadresse_herkunft) == (
            "fremd@example.com",
            False,
            "provider",
        )
        assert db.scalar(select(OidcVerknuepfung.email).where(OidcVerknuepfung.subject == "p-neu")) == "fremd@example.com"


def test_the_session_cookie_stays_strict(betreiber, sso):
    """Der Kern der Bauart: ``SameSite=strict`` an der Sitzung, nach dem Passwort wie nach dem Anbieter. Die Rueckkehr
    vom Anbieter kommt deshalb nur ueber das Durchreichen an die Sitzung."""
    anbieter_anlegen(betreiber, sso)
    verknuepfen(betreiber, sso)
    passwort = browser().post("/api/auth/anmelden", json={"benutzername": BETREIBER, "passwort": PASSWORT})
    anbieter = hin_und_zurueck(browser(), sso)
    for antwort in (passwort, anbieter):
        gesetzt = [kopf for kopf in antwort.headers.get_list("set-cookie") if kopf.startswith("nexmail_sitzung=")]
        assert len(gesetzt) == 1 and "samesite=strict" in gesetzt[0].lower(), gesetzt


def _link_zurueck(klient: TestClient, sso, slug: str = "sso", passwort: str = PASSWORT) -> str:
    """Das Verknuepfen gestartet; die Adresse, auf der der Anbieter den Browser zurueckschickt."""
    url = klient.post(f"/api/oidc/{slug}/link", json={"password": passwort}).json()["url"]
    pfad = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).path
    return f"{pfad}?{urlencode(sso.authorize(url))}"


def test_the_bounce_page_masks_quotes_and_only_bounces_from_another_site(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    zurueck = _link_zurueck(betreiber, sso)
    betreiber.cookies.delete("nexmail_sitzung")
    erst = betreiber.get(zurueck + "&x=a'b", headers={"Sec-Fetch-Site": "cross-site"})
    assert erst.status_code == 200
    assert "a'b" not in erst.text and "a&#x27;b" in erst.text, "Anfuehrungszeichen sind maskiert"
    # Von der eigenen Seite aus geht es nicht noch einmal im Kreis.
    dann = betreiber.get(zurueck, headers={"Sec-Fetch-Site": "same-origin"})
    assert dann.status_code == 303 and fehler_in(dann) == "oidc_link_mismatch"


def test_only_a_linking_bounces_a_sign_in_never_does(betreiber, sso):
    anbieter_anlegen(betreiber, sso)
    verknuepfen(betreiber, sso)
    klient = browser()
    antwort = hin_und_zurueck(klient, sso, **{"Sec-Fetch-Site": "cross-site"})
    assert antwort.status_code == 303 and urlsplit(ziel(antwort)).path == "/" and wer(klient) == BETREIBER


def test_a_half_session_does_not_count_for_a_linking(betreiber, sso):
    """Wer nur das Passwort geliefert hat (der zweite Faktor fehlt), darf nichts verknuepfen: Fuer die Rueckkehr ist
    er nicht angemeldet."""
    anbieter_anlegen(betreiber, sso)
    zurueck = _link_zurueck(betreiber, sso)
    with SessionLocal() as db:
        db.execute(text("UPDATE sitzung SET bestaetigt = 0"))
        db.commit()
    erst = betreiber.get(zurueck, headers={"Sec-Fetch-Site": "cross-site"})
    assert erst.status_code == 200 and 'http-equiv="refresh"' in erst.text
    dann = betreiber.get(zurueck, headers={"Sec-Fetch-Site": "same-origin"})
    assert fehler_in(dann) == "oidc_link_mismatch"
    with SessionLocal() as db:
        assert db.scalar(select(OidcVerknuepfung.id)) is None


def test_a_link_only_clears_the_old_rows_of_its_own_issuer(betreiber, sso):
    """Eine Zeile von 0.21 ohne Eintrag weicht einer neuen Verknuepfung nur, wenn Aussteller UND Kennung gleich sind.
    Dieselbe Kennung bei einem anderen Aussteller ist eine andere Person."""
    anbieter_anlegen(betreiber, sso)
    verknuepfung_wie_021(benutzer_id(BETREIBER), "https://anders.example.com", "person-1")
    verknuepfen(betreiber, sso)
    with SessionLocal() as db:
        zeilen = sorted((z.issuer, z.anbieter_id is None) for z in db.scalars(select(OidcVerknuepfung)))
    assert zeilen == sorted([("https://anders.example.com", True), (sso.issuer, False)])
    # Gleicher Aussteller, gleiche Kennung, noch ohne Eintrag: Die neue Zeile ersetzt sie.
    with SessionLocal() as db:
        db.execute(text("DELETE FROM oidc_verknuepfung"))
        db.commit()
    verknuepfung_wie_021(benutzer_id(BETREIBER), sso.issuer, "person-1")
    verknuepfen(betreiber, sso)
    with SessionLocal() as db:
        zeilen = [(z.issuer, z.anbieter_id is None) for z in db.scalars(select(OidcVerknuepfung))]
    assert zeilen == [(sso.issuer, False)]


def test_my_providers_mark_the_one_an_account_without_password_depends_on(betreiber, sso):
    """``only``: Die Seite „Sicherheit" sperrt „Loesen" fuer den einzigen Weg eines Kontos ohne Passwort."""
    anbieter_anlegen(betreiber, sso, auto_create=True)
    verknuepfen(betreiber, sso)
    zeile = {"slug": "sso", "label": "SSO", "managed": "", "linked": True}
    mit_passwort = {**zeile, "only": False, "confirm": "password", "confirm_label": ""}
    assert betreiber.get("/api/oidc/me").json() == [mit_passwort]
    sso.person = {"sub": "p-ohne", "preferred_username": "ohne"}
    klient = browser()
    hin_und_zurueck(klient, sso)
    assert wer(klient) == "ohne"
    ohne_passwort = {**zeile, "only": True, "confirm": "provider", "confirm_label": "SSO"}
    assert klient.get("/api/oidc/me").json() == [ohne_passwort]


# --- Frisch anmelden: die Absage nennt die Anbieter, der Start fragt neu, der Weg zurueck fuehrt auf die Seite ---------


def _sitzungen_altern(name: str) -> None:
    """Alle Sitzungen des Kontos sind sechs Minuten alt: nicht mehr frisch (hoechstens fuenf)."""
    from datetime import timedelta

    from app.models import Sitzung

    with SessionLocal() as db:
        for sitzung in db.scalars(select(Sitzung).join(Benutzer, Benutzer.id == Sitzung.benutzer_id).where(Benutzer.benutzername == name)):
            sitzung.angelegt = sitzung.angelegt - timedelta(minutes=6)
        db.commit()


def _frisch_beim_anbieter(klient: TestClient, fake, seite: str = "/settings/security", *, antwort: dict | None = None):
    """Der Knopf unter der Absage: hin mit ``fresh=1`` und ``next``, zurueck mit der Antwort des Anbieters."""
    beim_anbieter = ziel(klient.get("/api/oidc/sso/start", params={"fresh": "1", "next": seite}))
    frage = parse_qs(urlsplit(beim_anbieter).query)
    assert frage["prompt"] == ["login"] and "max_age" not in frage
    pfad = urlsplit(frage["redirect_uri"][0]).path
    zurueck = antwort and {**antwort, "state": frage["state"][0]} or fake.authorize(beim_anbieter)
    return klient.get(f"{pfad}?{urlencode(zurueck)}")


def test_an_account_without_a_password_is_led_to_its_provider_and_back(betreiber, sso, netz):
    anbieter_anlegen(betreiber, sso)
    anna = _anna_ohne_passwort(betreiber, sso)
    # Ein zweiter Anbieter, mit dem nur der Betreiber verknuepft ist: fuer anna kein Weg.
    verknuepfen(betreiber, _neuer_anbieter(betreiber, netz), "neu")
    _sitzungen_altern("anna")
    aendern = {"adresse": "neu@example.com", "passwort": ""}
    absage = anna.put("/api/auth/ich/kontaktadresse", json=aendern)
    assert (absage.status_code, absage.json()["detail"]) == (403, "fresh_sign_in_needed"), absage.text
    assert absage.json()["werte"]["providers"] == [{"slug": "sso", "label": "SSO"}]
    # Der gewoehnliche Start fragt nicht neu.
    assert "prompt" not in parse_qs(urlsplit(ziel(anna.get("/api/oidc/sso/start"))).query)
    assert ziel(_frisch_beim_anbieter(anna, sso)) == "/settings/security"
    assert wer(anna) == "anna"
    assert anna.put("/api/auth/ich/kontaktadresse", json=aendern).status_code == 200
    # Die Seite galt fuer diesen einen Weg.
    assert ziel(hin_und_zurueck(anna, sso)) == "/"
    # Ein abgeschalteter Anbieter ist keiner.
    _sitzungen_altern("anna")
    with SessionLocal() as db:
        eintrag = db.scalar(select(OidcAnbieter).where(OidcAnbieter.kuerzel == "sso"))
        eintrag.eingeschaltet = False
        db.commit()
    assert anna.put("/api/auth/ich/kontaktadresse", json=aendern).json()["werte"]["providers"] == []


def test_a_fresh_sign_in_that_fails_says_so_on_the_account_page(betreiber, sso):
    """Die Sitzung von vorher gilt noch: Auf der Anmeldeseite saehe den Fehler niemand."""
    anbieter_anlegen(betreiber, sso)
    anna = _anna_ohne_passwort(betreiber, sso)
    weg = ziel(_frisch_beim_anbieter(anna, sso, antwort={"error": "access_denied"}))
    assert weg.startswith("/konto/sicherheit?error=oidc_")
    assert wer(anna) == "anna"
    # Eine Seite aus einem Anlauf, der nie zurueckkam, gilt fuer den naechsten nicht.
    anna.get("/api/oidc/sso/start", params={"fresh": "1", "next": "/settings/profile"})
    assert ziel(hin_und_zurueck(anna, sso)) == "/"


def test_the_page_goes_along_through_the_second_step(betreiber, sso):
    _konto_ohne_passwort(betreiber, sso)
    anna = browser()
    weg = ziel(_frisch_beim_anbieter(anna, sso, "/settings/profile"))
    # Ueber http legt niemand einen Passkey an; dann ist das Konto verschont und gleich da.
    assert weg == "/settings/profile"
    assert betreiber.put("/api/einstellungen", json={"oeffentliche_adresse": ADRESSE, "zeitzone": "UTC", "adresse_bestaetigt": True}).status_code == 200
    anna = _https_browser()
    assert ziel(_frisch_beim_anbieter(anna, sso, "/settings/profile")) == "/anmelden?schritt=einrichten&weiter=%2Fsettings%2Fprofile"


@pytest.mark.parametrize("seite", ["//evil.example.org", "https://evil.example.org", "/settings/../api", "/settings/x?y=1", "/anmelden", "/settings/a\nb", "/settings/security\n", ""])
def test_only_a_page_of_the_own_settings_is_a_way_back(betreiber, sso, seite):
    anbieter_anlegen(betreiber, sso)
    anna = _anna_ohne_passwort(betreiber, sso)
    assert ziel(_frisch_beim_anbieter(anna, sso, seite)) == "/"
    # Auch nicht aus einem Cookie, das jemand anders gesetzt hat.
    beim_anbieter = ziel(anna.get("/api/oidc/sso/start"))
    pfad = urlsplit(parse_qs(urlsplit(beim_anbieter).query)["redirect_uri"][0]).path
    antwort = anna.get(f"{pfad}?{urlencode(sso.authorize(beim_anbieter))}", headers={"cookie": "; ".join(
        [f"{c.name}={c.value}" for c in anna.cookies.jar] + [f"nexmail_oidc_seite={quote(seite, safe='')}"])})
    assert ziel(antwort) == "/"
