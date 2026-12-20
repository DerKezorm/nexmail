"""Das Protokoll.

⚠️ **Ein Protokoll wird weitergegeben** — an einen Fehlerbericht, in ein Forum,
an jemanden, der beim Suchen hilft. In nexmail liegen aber Postfach-Passwörter,
fremde Adressen und der Inhalt fremder Post. Was hier durchrutscht, rutscht
weiter.
"""

from __future__ import annotations

import logging

import pytest

from app.services import protokoll


# --- Was nie in der Datei stehen darf -------------------------------------- #


@pytest.mark.parametrize(
    "zeile",
    [
        'A001 LOGIN contact@example.org "sehr-geheim"',
        "AUTH PLAIN AGNvbnRhY3QAZ2VoZWlt",
        "password=sehr-geheim",
        "Passwort: sehr-geheim",
        "token = abc123def",
    ],
)
def test_kein_passwort_kommt_durch(zeile):
    """⚠️ Der letzte Fangzaun. Richtig ist, es gar nicht erst zu schreiben."""
    sauber = protokoll.zensieren(zeile)

    assert "geheim" not in sauber, f"Passwort steht noch in der Zeile: {sauber}"
    assert "abc123def" not in sauber
    # Die Form ``name=wert`` schwärzt schon das Modul log (``…``); nexmail schwärzt den Rest (``***``).
    assert "***" in sauber or "…" in sauber


@pytest.mark.parametrize(
    "zeile",
    [
        "token abc123def",
        "Token: abc123def",
        '"secret": "abc123def"',
        "NEXMAIL_SETUP_TOKEN=abc123def",
        "client_secret=abc123def",
    ],
)
def test_auch_diese_formen_verlieren_ihren_wert(zeile):
    assert "abc123def" not in protokoll.zensieren(zeile)


@pytest.mark.parametrize(
    "zeile",
    [
        "Login failed with password 'Sommer!'",
        'the secret "Sommer!" was refused',
        "<password>Sommer!</password>",
        "token(Sommer!)",
        "password Sommer!",
        "password So1",
        "Passwort Sommer!, danach",
        "password - Sommer!",
        "token -> Sommer!",
    ],
)
def test_ein_wert_bleibt_ein_wert_auch_ohne_gleichheitszeichen(zeile):
    """Der Zaun steht für jede Form, die ein Programm schreibt: in Anführungszeichen, in einer Marke, in Klammern,
    und für jedes bloße Wort, das kein gewöhnliches ist, auch ein kurzes ohne sechs Zeichen."""
    sauber = protokoll.zensieren(zeile)

    assert "Sommer" not in sauber and "So1" not in sauber, sauber
    assert "***" in sauber


@pytest.mark.parametrize(
    "zeile",
    [
        "Todoist refused the token (HTTP 401).",
        "The password didn't match, try again.",
        "Username and Password not accepted.",
        "Das Kennwort wurde geändert.",
        "The Token-Endpunkt answered.",
    ],
)
def test_auch_diese_saetze_bleiben_ganz(zeile):
    assert protokoll.zensieren(zeile) == zeile


@pytest.mark.parametrize(
    "zeile",
    [
        "nexmail is not set up yet. Open it and give NEXMAIL_SETUP_TOKEN as the setup code.",
        "The token endpoint at 'https://id.example.com/token' refused the exchange (client_secret_basic).",
        "The password is wrong for this mailbox.",
        "A secret was stored for 2 providers.",
    ],
)
def test_ein_gewoehnlicher_satz_bleibt_ganz(zeile):
    """⚠️ **Der Zensor zerstückelte Sätze** (20.12.2026): Er nahm jedes Wort nach „token“, „secret“ oder „password“
    für einen Wert. Aus „give NEXMAIL_SETUP_TOKEN as the setup code“ wurde „… TOKEN *** the setup code“, und wer
    im Protokoll suchte, las nur noch Lücken."""
    assert protokoll.zensieren(zeile) == zeile


# --- Werte mit Leerzeichen, LOGIN in Anführungszeichen, Zugangsdaten in Adressen (20.12.2026) ------------------ #
#
# Bis dahin fiel nur das erste Wort eines Werts in Anführungszeichen hinter ``=`` oder ``:`` und hinter ``LOGIN``
# (``{"password": "*** horse battery"}``), und ``https://benutzer:wert@host/`` blieb ganz lesbar; CalDAV- und
# CardDAV-Fehler nennen Adressen.


@pytest.mark.parametrize(
    "zeile",
    [
        '{"password": "correct horse battery"}',
        'password="correct horse battery"',
        "Passwort: 'correct horse battery'",
        "secret = 'correct horse battery', next",
        '{"token":"correct horse battery"}',
        r'password="correct \" horse battery"',
    ],
)
def test_ein_wert_in_anfuehrungszeichen_verliert_jedes_wort(zeile):
    sauber = protokoll.zensieren(zeile)
    for wort in ("correct", "horse", "battery"):
        assert wort not in sauber, sauber
    assert "***" in sauber


@pytest.mark.parametrize(
    "zeile",
    [
        'A001 LOGIN anna@example.org "correct horse battery"',
        r'A001 LOGIN anna "correct \" horse battery"',
        'A001 LOGIN "anna b" "correct horse battery"',
        "A001 LOGIN anna correct",
    ],
)
def test_login_verliert_den_ganzen_wert(zeile):
    sauber = protokoll.zensieren(zeile)
    for wort in ("correct", "horse", "battery"):
        assert wort not in sauber, sauber
    assert "LOGIN" in sauber and "***" in sauber


# --- LOGIN nur als IMAP-Befehl (20.12.2026) ----------------------------------------------------------------- #
#
# Bis dahin griff die Regel ohne Rücksicht auf Groß und Klein: Aus „The login of anna@example.org failed.“ wurde
# „The login of *** failed.“ Sie trifft jetzt den Befehl: ``LOGIN`` groß geschrieben (mit oder ohne Marke davor), in
# jeder Schreibung nur hinter einer Marke wie ``a1``. So kann ein Anmeldebefehl ins Protokoll kommen: imaplib meldet
# ihn als ``> b'KDEM1 LOGIN …'``, auch noch einmal im Rückblick nach einem Abbruch (``print_log``); IMAPClient
# schwärzt beides selbst zu ``LOGIN **REDACTED**``, aber nur dort. Jede Form steht hier, als ob es das nicht täte.


@pytest.mark.parametrize(
    "zeile",
    [
        # imaplib: ``'> %r' % data``, die Marke aus vier Buchstaben und einer Zahl.
        """> b'KDEM1 LOGIN anna@example.org "correct horse battery"'""",
        "> b'KDEM1 LOGIN anna@example.org correct'",
        r"""> b'KDEM1 LOGIN anna@example.org "correct \\ horse battery"'""",
        # Ein ``"`` im Kennwort: imaplib schreibt ``\"``, und ``%r`` verdoppelt den Rückstrich.
        "> %r" % b'KDEM1 LOGIN anna@example.org "correct\\" horse battery"',
        # Ohne Marke, am Zeilenanfang und mitten in einer Zeile.
        'LOGIN anna@example.org "correct horse battery"',
        "IMAP said NO to LOGIN anna correct",
        # Kleingeschrieben oder gemischt, hinter einer Marke.
        "a1 login anna@example.org correct",
        'a001 Login "anna b" "correct horse battery"',
        "7 login anna correct",
        # Die Zahl als Marke gilt am Anfang jeder Zeile einer Meldung, nicht nur der ersten.
        "IMAP conversation follows\n7 login anna correct",
        "C: A1 login anna correct",
    ],
)
def test_jede_form_des_anmeldebefehls_verliert_den_wert(zeile):
    sauber = protokoll.zensieren(zeile)
    for wort in ("correct", "horse", "battery"):
        assert wort not in sauber, sauber
    assert "***" in sauber


def test_was_imapclient_schon_geschwaerzt_hat_bleibt_lesbar():
    zeile = "> b'KDEM1 LOGIN **REDACTED**"
    assert protokoll.zensieren(zeile) == zeile


@pytest.mark.parametrize(
    "zeile",
    [
        "The login of anna@example.org failed.",
        "Login of anna@example.org refused by the provider",
        "OIDC login for anna@example.org started at the provider",
        "A login link went to anna@example.org just now",
        "After 2 login attempts anna@example.org was slowed down",
        "Sign-in via login form for anna@example.org",
    ],
)
def test_ein_satz_mit_login_bleibt_ganz(zeile):
    assert protokoll.zensieren(zeile) == zeile


@pytest.mark.parametrize(
    ("zeile", "erwartet"),
    [
        ("CalDAV failed for https://anna:wert-1@dav.example.org/kal/", "CalDAV failed for https://***@dav.example.org/kal/"),
        ("http://anna:wert-1@dav.example.org", "http://***@dav.example.org"),
        ("imap://anna%40example.org:wert-1@mail.example.org:993/INBOX", "imap://***@mail.example.org:993/INBOX"),
        ("smtp://wert-1@mail.example.org", "smtp://***@mail.example.org"),
        ("PROPFIND caldav://anna:wert-1@dav.example.org/ answered 401", "PROPFIND caldav://***@dav.example.org/ answered 401"),
        ("https://schluessel-1@dav.example.org/", "https://***@dav.example.org/"),
    ],
)
def test_zugangsdaten_in_einer_adresse_werden_geschwaerzt(zeile, erwartet):
    assert protokoll.zensieren(zeile) == erwartet


@pytest.mark.parametrize(
    "zeile",
    [
        "CardDAV failed for https://dav.example.org/kalender/anna@example.org/ (HTTP 404).",
        "https://dav.example.org/x?u=anna@example.org",
        "Sent to anna@example.org from bert@example.org.",
        "Fetched https://example.org/feed.ics in 2 s.",
        "mailto:anna@example.org",
    ],
)
def test_adressen_ohne_zugangsdaten_bleiben_ganz(zeile):
    assert protokoll.zensieren(zeile) == zeile


def test_der_zensor_haengt_an_jedem_handler(tmp_path, monkeypatch):
    """Nicht nur die Funktion — der Filter muss auch wirklich hängen.

    ⚠️ **Geprüft werden ALLE Handler der Wurzel, nicht nur die eigenen.** Bis
    zum 03.09.2026 stand hier ``if getattr(h, "_nexmail", False)`` — und
    schloss damit ausgerechnet den undichten Handler von der Prüfung aus:
    ``logging.basicConfig`` in ``main.py`` hängte einen StreamHandler ohne
    Filter an dieselbe Wurzel, er lief **vor** unseren, und in ``docker logs``
    stand das Postfach-Passwort im Klartext. Der Test war grün, das Loch war
    offen. Ein Wächter, der sich seine Prüflinge selbst aussucht, ist keiner.
    """
    protokoll.einrichten()
    wurzel = logging.getLogger()

    # ⚠️ **Pytests eigene Handler zaehlen nicht mit.** ``LogCaptureHandler``
    # und ``_LiveLoggingNullHandler`` haengt der Testlauf selbst an die Wurzel;
    # sie sammeln fuer den Bericht und schreiben weder in eine Datei noch nach
    # ``docker logs``. Erkannt werden sie am **Modul** ihrer Klasse und nicht
    # am Namen: Ein Name laesst sich in einer neuen pytest-Fassung still
    # aendern, und dann pruefte dieser Test wieder nichts.
    ausgebende = [
        h for h in wurzel.handlers if not type(h).__module__.startswith("_pytest")
    ]

    # Seit dem Modul log heißen Marke und Filter wie dort: ``_nexlog`` und ``_ContextFilter`` (der schwärzt).
    assert any(getattr(h, "_nexlog", False) for h in ausgebende), (
        "Kein eigener Handler eingerichtet."
    )
    for handler in ausgebende:
        arten = {type(f).__name__ for f in handler.filters}
        assert "_ContextFilter" in arten, (
            f"{type(handler).__name__} hängt ohne Zensor an der Wurzel — "
            "dort käme ein Passwort durch."
        )


def test_ein_passwort_landet_nicht_in_der_datei():
    """Der Rundlauf: schreiben, lesen, nachsehen."""
    protokoll.einrichten()
    protokoll.leeren()

    logging.getLogger("nexmail.test").warning("A001 LOGIN wer@example.org %s", "streng-geheim")
    for handler in logging.getLogger().handlers:
        handler.flush()

    inhalt = protokoll.datei().read_text(encoding="utf-8", errors="replace")
    assert "streng-geheim" not in inhalt, "Das Passwort steht in der Protokolldatei."


def test_fremde_adressen_werden_gekuerzt():
    """⚠️ Mit wem der Betreiber schreibt, geht niemanden etwas an."""
    assert protokoll.adresse_kuerzen("anna.beispiel@example.org") == "a***@example.org"
    # Die Domäne bleibt: An ihr hängt fast jede Fehlersuche.
    assert protokoll.adresse_kuerzen("x@gmx.de").endswith("@gmx.de")
    assert protokoll.adresse_kuerzen("keine-adresse") == "***"


# --- Stufen ---------------------------------------------------------------- #


def test_die_vier_stufen_gibt_es():
    assert set(protokoll.STUFEN) == {"leise", "normal", "ausfuehrlich", "alles"}


def test_tiefe_stufen_bekommen_immer_einen_ablauf(db):
    """⚠️ **Sonst überschreibt sie binnen eines Tages, was man behalten wollte.**

    Die Datei ist ein Ringpuffer, und niemand denkt daran, die Stufe
    zurückzustellen.
    """
    protokoll.einrichten()

    stand = protokoll.stufe_setzen(db, "alles", minuten=0)

    assert stand.stufe == "alles"
    assert stand.bis, "Eine tiefe Stufe ohne Ablauf — die bleibt für immer an."


def test_normal_braucht_keinen_ablauf(db):
    protokoll.einrichten()
    stand = protokoll.stufe_setzen(db, "normal", minuten=0)
    assert stand.bis is None


def test_eine_abgelaufene_stufe_faellt_zurueck(db):
    from datetime import datetime, timedelta, timezone

    from app.db import einstellung_schreiben

    protokoll.einrichten()
    protokoll.stufe_setzen(db, "alles", minuten=30)
    # Ablauf in die Vergangenheit legen.
    einstellung_schreiben(
        db,
        protokoll.SCHLUESSEL_BIS,
        (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
    )

    assert protokoll.ablauf_pruefen(db) is True
    assert protokoll.aktuelle_stufe() == "normal"


def test_eine_laufende_stufe_bleibt(db):
    protokoll.einrichten()
    protokoll.stufe_setzen(db, "ausfuehrlich", minuten=120)

    assert protokoll.ablauf_pruefen(db) is False
    assert protokoll.aktuelle_stufe() == "ausfuehrlich"


def test_unbekannte_stufe_wird_abgewiesen(db):
    protokoll.einrichten()
    with pytest.raises(ValueError):
        protokoll.stufe_setzen(db, "sehr-laut")


# --- Lesen ------------------------------------------------------------------ #


def test_die_stufe_beim_lesen_meint_diese_und_hoeher():
    """⚠️ Die häufigste Falle: Wer „WARNING" wählt, sucht die Fehler — und
    bekäme sie bei einem Gleichheitsvergleich nicht zu sehen."""
    protokoll.einrichten()
    protokoll.stufe_anwenden("normal")
    protokoll.leeren()

    logging.getLogger("nexmail.test").warning("Eine Warnung.")
    logging.getLogger("nexmail.test").error("Ein Fehler.")
    for handler in logging.getLogger().handlers:
        handler.flush()

    zeilen = protokoll.lesen(stufe="WARNING")
    stufen = {z.stufe for z in zeilen}
    assert "ERROR" in stufen, "Die Fehler fehlen — genau die, die gesucht werden."
    assert "WARNING" in stufen


def test_die_vorgangsnummer_steht_in_der_zeile():
    """⚠️ Der Unterschied zwischen „irgendwann heute" und „bei diesem Klick"."""
    protokoll.einrichten()
    protokoll.leeren()

    marke = protokoll.vorgang_beginnen("abc12345")
    try:
        protokoll.wer_setzen("betreiber")
        logging.getLogger("nexmail.test").warning("Etwas ist passiert.")
    finally:
        protokoll.vorgang_beenden(marke)
    for handler in logging.getLogger().handlers:
        handler.flush()

    zeilen = protokoll.lesen()
    passend = [z for z in zeilen if z.meldung == "Etwas ist passiert."]
    assert passend, "Die Zeile fehlt."
    assert passend[0].vorgang == "abc12345"
    assert passend[0].benutzer == "betreiber"


def test_der_filter_haengt_an_uvicorns_logger():
    """Der Filter nützt nur, wenn er an ``uvicorn.error`` hängt (dort schreibt uvicorn den zweiten Rückverfolg)."""
    from app.vendor.nexlog import handlers

    protokoll.einrichten()
    filter_arten = {type(f) for f in logging.getLogger("uvicorn.error").filters}
    assert handlers._NoDuplicateAsgiTraceback in filter_arten  # noqa: SLF001


def test_eine_anfrage_bekommt_eine_vorgangsnummer(klient):
    """Die Nummer geht auch zurück — die Oberfläche zeigt sie im Fehlerfall."""
    antwort = klient.get("/api/health")
    assert "x-nexmail-vorgang" in antwort.headers
    assert len(antwort.headers["x-nexmail-vorgang"]) == 8


def test_uvicorns_zweiter_rueckverfolg_faellt_weg():
    """⚠️ **Der Filter dafür griff vom ersten Tag an nie.**

    uvicorn schreibt `"Exception in ASGI application\n"` — mit Zeilenumbruch,
    er steht wörtlich in `uvicorn/protocols/http/h11_impl.py`. Verglichen wurde
    ohne. Gezählt am 03.09.2026 in `data-dev/logs`: 24 Blöcke, 2.462 Zeilen,
    179.873 Byte, also 15,1 Prozent der Datei.

    Es geht nicht um den Platz: Unsere eigene Zeile trägt die Vorgangsnummer
    und die Adresse, dieser Rückverfolg nicht. Zweimal dasselbe Ereignis, und
    nur eines davon lässt sich zuordnen.
    """
    from app.vendor.nexlog import handlers

    filter_ = handlers._NoDuplicateAsgiTraceback()  # noqa: SLF001 - genau das ist der Prüfling (seit dem Modul log)

    def zeile(text: str) -> logging.LogRecord:
        return logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, text, (), None)

    assert filter_.filter(zeile("Exception in ASGI application\n")) is False, (
        "So, wie uvicorn es wirklich schreibt — und genau das kam durch."
    )
    assert filter_.filter(zeile("Exception in ASGI application")) is False
    # Und die Gegenprobe: Alles andere bleibt stehen.
    assert filter_.filter(zeile("Something else entirely")) is True


# --- Der alte Weg /api/protokoll bleibt (seit dem Modul log) ------------------ #


def test_der_alte_weg_antwortet_in_seiner_alten_form(klient):
    """``/api/protokoll`` kennt weiter die deutschen Stufen und „0 Minuten" (heißt jetzt 30); der Download ist Text."""
    from conftest import einrichten

    einrichten(klient)
    stand = klient.get("/api/protokoll/stand")
    assert stand.status_code == 200, stand.text
    assert stand.json()["stufe"] == "normal"
    assert set(stand.json()["stufen"]) == {"leise", "normal", "ausfuehrlich", "alles"}

    gesetzt = klient.put("/api/protokoll/stufe", json={"stufe": "alles", "minuten": 0})
    assert gesetzt.status_code == 200, gesetzt.text
    assert gesetzt.json()["stufe"] == "alles"
    assert gesetzt.json()["bis"], "Eine tiefe Stufe ohne Ablauf über den alten Weg."
    # Derselbe Stand über den alten Weg und über den neuen des Moduls.
    assert klient.get("/api/protokoll/stand").json()["stufe"] == "alles"
    assert klient.get("/api/logs/level").json()["mode"] == "trace"

    assert klient.put("/api/protokoll/stufe", json={"stufe": "sehr-laut"}).status_code == 400

    logging.getLogger("nexmail.test").warning("Old route line.")
    zeilen = klient.get("/api/protokoll", params={"stufe": "WARNING"}).json()
    assert any(z["meldung"] == "Old route line." and z["stufe"] == "WARNING" for z in zeilen)

    text = klient.get("/api/protokoll/download")
    assert text.status_code == 200
    assert text.headers["content-type"].startswith("text/plain")
    assert "Old route line." in text.text

    assert klient.delete("/api/protokoll").status_code == 204
    assert klient.put("/api/protokoll/stufe", json={"stufe": "normal"}).json()["stufe"] == "normal"


def test_der_alte_weg_ist_nur_fuer_den_betreiber(klient, zweiter_klient, db):
    from conftest import anmelden, einrichten, zweiten_benutzer_anlegen

    einrichten(klient)
    _person, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    for methode, pfad in (("get", "/api/protokoll"), ("get", "/api/protokoll/stand"),
                          ("get", "/api/protokoll/download"), ("delete", "/api/protokoll"),
                          ("get", "/api/logs"), ("get", "/api/logs/download")):
        assert getattr(zweiter_klient, methode)(pfad).status_code == 403, pfad


@pytest.mark.parametrize("vorsilbe", ["nxm_", "nxa_"])
def test_nach_bearer_bleibt_nur_die_vorsilbe_eines_eigenen_schluessels(vorsilbe):
    """log 1.0.0 (b44deeb): nach „Bearer“ steht nexmails Vorsilbe, danach nichts vom Geheimnis; ein fremdes Token
    verschwindet ganz."""
    geheim = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd"
    zeile = protokoll.zensieren(f"Authorization: Bearer {vorsilbe}{geheim}")
    assert zeile == f"Authorization: Bearer {vorsilbe}…"
    assert geheim not in zeile
    fremd = protokoll.zensieren("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def")
    assert fremd == "Authorization: Bearer …"
