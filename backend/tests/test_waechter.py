"""Der Wächter über alle Adressen.

⚠️ **Dieser Test ist der Grund, warum die Rechte eine Erlaubnisliste sind.**
Er läuft über die ganze Routentabelle. Wer eine Adresse hinzufügt und die
Abhängigkeit vergisst, bekommt hier einen roten Lauf — nicht irgendwann ein
Datenleck.

In Nexview hat genau so ein Test Seitentüren gefunden, an die niemand gedacht
hatte.
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute

from app.main import OEFFENTLICHE_PFADE, app
from conftest import anmelden, einrichten, zweiten_benutzer_anlegen


def _api_routen() -> list[APIRoute]:
    return [
        r
        for r in app.routes
        if isinstance(r, APIRoute) and r.path.startswith("/api")
    ]


def test_jede_adresse_ist_entschieden():
    """Jede Adresse ist entweder geschützt oder steht begründet auf der Liste."""
    # ⚠️ **Alle drei zaehlen als Schutz.** Beim ersten Lauf fehlte
    # ``angemeldete_sitzung``, und der Test meldete /api/auth/abmelden als
    # ungeschuetzt - obwohl es das nicht war. Ein Waechter, der falschen Alarm
    # schlaegt, wird abgeschaltet; deshalb steht die Liste hier vollstaendig.
    from app.deps import (
        angemeldet,
        angemeldete_sitzung,
        api_zugriff,
        einrichtende_sitzung,
        halbe_sitzung,
        nur_geraet,
    )

    # ``api_zugriff`` ist der vierte: ``/api/v1`` nimmt einen API-Schluessel
    # statt einer Sitzung. Er ist kein schwaecherer Schutz, sondern ein
    # anderer - und nur lesend, siehe routers/api_v1.py. ``nur_geraet`` ist der
    # fuenfte: ``/api/app/1`` nimmt nur ein Geraetetoken.
    # ``einrichtende_sitzung`` (konten 1.4.0): volle Sitzung oder die halbe, die nur einen zweiten Faktor einrichten
    # muss; nur an Liste und Hinzufuegen der Passkeys.
    geschuetzt = {angemeldet, angemeldete_sitzung, halbe_sitzung, api_zugriff, nur_geraet, einrichtende_sitzung}
    unentschieden: list[str] = []

    for route in _api_routen():
        abhaengigkeiten = {d.call for d in route.dependant.dependencies}
        # Verschachtelte Abhängigkeiten mitzählen: 'angemeldet' hängt selbst
        # an 'angemeldete_sitzung'.
        def sammeln(dep, gesehen=None):
            gesehen = gesehen or set()
            for unter in dep.dependencies:
                gesehen.add(unter.call)
                sammeln(unter, gesehen)
            return gesehen

        abhaengigkeiten |= sammeln(route.dependant)

        if abhaengigkeiten & geschuetzt:
            continue
        if route.path in OEFFENTLICHE_PFADE:
            continue
        unentschieden.append(f"{sorted(route.methods)} {route.path}")

    assert not unentschieden, (
        "Diese Adressen sind weder geschützt noch als öffentlich begründet:\n  "
        + "\n  ".join(unentschieden)
        + "\n\nEntweder Depends(angemeldet) setzen oder mit Begründung in "
        "OEFFENTLICHE_PFADE eintragen."
    )


def _alle_abhaengigkeiten(dependant, gesehen=None) -> set:
    gesehen = gesehen if gesehen is not None else set()
    for unter in dependant.dependencies:
        gesehen.add(unter.call)
        _alle_abhaengigkeiten(unter, gesehen)
    return gesehen


def test_die_flaeche_der_app_ist_zu_und_nur_sie_traegt_den_schutz():
    """⚠️ **Der eigene Schutz, ausdrücklich gezählt.** Ein Router, der ohne
    ``nur_geraet`` eingehängt wird, fiele sonst nur dem Cookie-Test auf, und eine
    Adresse draußen mit dieser Wache wäre im Browser plötzlich tot."""
    from app.deps import nur_geraet

    ohne = []
    draussen = []
    for route in _api_routen():
        auf_der_flaeche = route.path.startswith("/api/app/")
        hat_ihn = nur_geraet in _alle_abhaengigkeiten(route.dependant)
        if auf_der_flaeche and not hat_ihn and route.path not in OEFFENTLICHE_PFADE:
            ohne.append(route.path)
        if hat_ihn and not auf_der_flaeche:
            draussen.append(route.path)
    assert ohne == []
    assert draussen == []
    assert sum(1 for r in _api_routen() if r.path.startswith("/api/app/")) > 40


def test_oeffentlich_ist_auf_der_flaeche_nur_das_abholen():
    """Ohne Schlüssel nur das Abholen und die erste Frage ``hello`` (geraete 0.1.6), die nichts Persönliches nennt."""
    auf_der_flaeche = {p for p in OEFFENTLICHE_PFADE if p.startswith("/api/app/")}
    assert auf_der_flaeche == {
        "/api/app/1/hello",
        "/api/app/1/pairing/{pairing_id}/key",
        "/api/app/1/pairing/code",
    }


def test_jeder_eintrag_auf_der_liste_hat_einen_grund():
    """Ein „später" ohne Begründung altert zur Ausrede — hier genauso."""
    ohne_grund = [pfad for pfad, grund in OEFFENTLICHE_PFADE.items() if len(grund.strip()) < 30]
    assert not ohne_grund, f"Ohne brauchbare Begründung öffentlich: {ohne_grund}"


def test_die_liste_beschreibt_vorhandene_adressen():
    """Eine Ausnahme für eine Adresse, die es nicht mehr gibt, ist ein Irrtum."""
    vorhandene = {r.path for r in _api_routen()}
    verwaist = sorted(set(OEFFENTLICHE_PFADE) - vorhandene)
    assert not verwaist, f"Diese Ausnahmen zeigen ins Leere: {verwaist}"


@pytest.mark.parametrize(
    "methode,pfad",
    [
        ("get", "/api/auth/ich"),
        ("get", "/api/sitzungen"),
        ("post", "/api/sitzungen/alle-beenden"),
        ("get", "/api/einstellungen"),
        ("put", "/api/einstellungen"),
        ("post", "/api/auth/abmelden"),
    ],
)
def test_ohne_anmeldung_kommt_nichts_heraus(klient, methode, pfad):
    einrichten(klient)
    klient.cookies.clear()
    # GET nimmt kein json= - der TestClient weist es mit TypeError ab.
    if methode in ("put", "post"):
        antwort = getattr(klient, methode)(pfad, json={})
    else:
        antwort = getattr(klient, methode)(pfad)
    assert antwort.status_code == 401, f"{pfad} antwortet ohne Anmeldung mit {antwort.status_code}."


def test_keine_adresse_gibt_daten_des_anderen_heraus(klient, zweiter_klient, db):
    """Die zweite Hälfte der Trennung: angemeldet, aber nicht berechtigt."""
    einrichten(klient)
    _, geheimnis2 = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis2)

    ich_eins = klient.get("/api/auth/ich").json()
    ich_zwei = zweiter_klient.get("/api/auth/ich").json()

    assert ich_eins["id"] != ich_zwei["id"]
    assert ich_eins["benutzername"] == "betreiber"
    assert ich_zwei["benutzername"] == "zweiter"

    # Der erste ist Betreiber, der zweite nicht - der Haken wird nicht vererbt.
    assert ich_eins["ist_betreiber"] is True
    assert ich_zwei["ist_betreiber"] is False


def test_keine_route_wird_mit_fehlenden_abhaengigkeiten_aufgerufen():
    """Eine Routenfunktion, die eine andere direkt aufruft, muss alle ihre
    Parameter selbst mitgeben: FastAPI fuellt sie nur bei einer Anfrage.

    ⚠️ **Warum es den Test gibt:** ``ich`` bekam mit 0.10.0 einen zweiten
    Parameter (``db``); ``kontaktadresse_setzen`` rief ``ich(person)`` weiter
    auf, und jedes Speichern der Adresse endete bis 0.22.0 mit einem 500. Kein
    Test fuehrte die Route aus. Der Wächter liest den Quelltext aller Router:
    gleiche Datei oder ``from .x import route``.
    """
    import ast
    from pathlib import Path

    wurzel = Path(__file__).resolve().parent.parent / "app" / "routers"
    methoden = {"get", "post", "put", "patch", "delete", "websocket", "api_route"}
    baeume = {p.stem: ast.parse(p.read_text(encoding="utf-8")) for p in wurzel.glob("*.py")}

    def ist_route(f) -> bool:
        return any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and d.func.attr in methoden
            for d in f.decorator_list
        )

    routen: dict[str, dict[str, ast.arguments]] = {}
    for name, baum in baeume.items():
        for f in baum.body:
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and ist_route(f):
                routen.setdefault(name, {})[f.name] = f.args

    fehler: list[str] = []
    for name, baum in baeume.items():
        sichtbar = dict(routen.get(name, {}))
        for n in ast.walk(baum):
            if isinstance(n, ast.ImportFrom) and n.module and n.level:
                quelle = n.module.split(".")[-1]
                for alias in n.names:
                    if alias.name in routen.get(quelle, {}):
                        sichtbar[alias.asname or alias.name] = routen[quelle][alias.name]
        for n in ast.walk(baum):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)):
                continue
            a = sichtbar.get(n.func.id)
            if a is None:
                continue
            positional = a.posonlyargs + a.args
            pflicht = [x.arg for x in positional[: len(positional) - len(a.defaults)]]
            gegeben = {x.arg for x in positional[: len(n.args)]} | {
                k.arg for k in n.keywords
            }
            fehlt = [p for p in pflicht if p not in gegeben]
            if fehlt:
                fehler.append(f"{name}.py:{n.lineno} {n.func.id}() ohne {fehlt}")

    assert not fehler, fehler


# --- Betreiber-Sachen -------------------------------------------------------------------------------------------------
#
# ⚠️ **Warum der Wächter oben das nicht sieht** (20.12.2026): Er kennt nur zwei Stufen, „irgendeine Sitzung“ und
# „öffentlich“. ``AngemeldeterBenutzer`` zählt als Schutz, ob die Route einem Benutzer gehört oder der ganzen
# Installation. So standen Erstellen, Prüfen und Einspielen einer Sicherung unter ``/api/sicherung`` seit 0.1.0 (damals
# ein einziger Benutzer) für jeden Benutzer offen, während ihr Zwilling ``/api/server/storage`` den Betreiber verlangt.
# Die Tests unten fragen deshalb wie ein Angreifer: als gewöhnlicher Benutzer, über die echte Route, und werten die
# Antwort, nicht die Abhängigkeiten (ein Baustein darf seinen Betreiber-Riegel nennen, wie er will).

#: Alles unter diesen Anfängen gehört der Installation, nicht einem Benutzer: nur der Betreiber.
BETREIBER_BEREICHE = (
    "/api/server/",
    "/api/sicherung/",
    "/api/protokoll",
    "/api/logs",
    "/api/benutzer",
    "/api/oidc/admin/",
    "/api/connections/admin/",
    "/api/connections/mcp/admin",
    "/api/connect/admin",
    "/api/einstellungen/postausgang",
    "/api/einstellungen/eigenes-netz",
    "/api/einstellungen/webhook-mailtext",
    "/api/suche/index-neu-bauen",
)

#: Alte Wege, die die Oberfläche nicht mehr ruft, die aber am Server hängen, mit ihrem neuen Zwilling aus einem
#: Baustein. Der alte Weg verlangt dasselbe Recht wie der neue. Ein Text statt eines Zwillings heißt: kein Zwilling,
#: der Weg steht für sich (mit Grund), und gewöhnliche Benutzer dürfen ihn.
ALTE_WEGE: dict[tuple[str, str], tuple[str, str] | str] = {
    ("POST", "/api/sicherung/erstellen"): ("POST", "/api/server/storage/backups/{name}/download"),
    ("POST", "/api/sicherung/pruefen"): ("POST", "/api/server/storage/backups/{name}/check"),
    ("POST", "/api/sicherung/einspielen"): ("POST", "/api/server/storage/backups/{name}/restore"),
    ("GET", "/api/sicherung/liste"): ("GET", "/api/server/storage/backups"),
    ("POST", "/api/sicherung/liste"): ("POST", "/api/server/storage/backups"),
    ("DELETE", "/api/sicherung/liste/{name}"): ("DELETE", "/api/server/storage/backups/{name}"),
    ("POST", "/api/sicherung/liste/{name}/archiv"): ("POST", "/api/server/storage/backups/{name}/download"),
    ("PUT", "/api/sicherung/zeitplan"): ("PUT", "/api/server/storage/backups/schedule"),
    ("GET", "/api/apischluessel"): ("GET", "/api/connections/keys"),
    ("POST", "/api/apischluessel"): ("POST", "/api/connections/keys"),
    ("PUT", "/api/apischluessel/{schluessel_id}"): ("PATCH", "/api/connections/keys/{key}"),
    ("DELETE", "/api/apischluessel/{schluessel_id}"): ("DELETE", "/api/connections/keys/{key}"),
    ("GET", "/api/apischluessel/erlaubt"): "Nur ein Ja oder Nein: ob der Betreiber Schlüssel erlaubt.",
    ("PUT", "/api/apischluessel/erlaubt"): ("PUT", "/api/connections/interfaces"),
    ("POST", "/api/app-kopplung"): ("POST", "/api/app-pairing"),
    ("GET", "/api/app-kopplung/erlaubt"): "Nur ein Ja oder Nein: ob der Betreiber die iPhone-App erlaubt.",
    ("PUT", "/api/app-kopplung/erlaubt"): ("PUT", "/api/connections/interfaces"),
    ("GET", "/api/app-kopplung/geraete"): ("GET", "/api/app-devices"),
    ("GET", "/api/app-kopplung/{kennung}"): ("GET", "/api/app-pairing/{pairing_id}"),
    ("DELETE", "/api/app-kopplung/{kennung}"): ("DELETE", "/api/app-pairing/{pairing_id}"),
    ("GET", "/api/ueber"): ("GET", "/api/about/updates"),
    ("POST", "/api/ueber/pruefen"): ("POST", "/api/about/updates/check"),
    ("PUT", "/api/ueber/pruefen"): ("PUT", "/api/about/updates"),
    ("GET", "/api/protokoll"): ("GET", "/api/logs"),
    ("DELETE", "/api/protokoll"): ("DELETE", "/api/logs"),
    ("GET", "/api/protokoll/stand"): ("GET", "/api/logs/level"),
    ("PUT", "/api/protokoll/stufe"): ("PUT", "/api/logs/level"),
    ("GET", "/api/protokoll/download"): ("GET", "/api/logs/download"),
    ("GET", "/api/einstellungen/postausgang"): ("GET", "/api/server/mail"),
    ("PUT", "/api/einstellungen/postausgang"): ("PUT", "/api/server/mail"),
    ("POST", "/api/einstellungen/postausgang/probe"): ("POST", "/api/server/mail/test"),
    ("GET", "/api/oidc/admin/anmeldung"): ("GET", "/api/server/sign-in"),
    ("PUT", "/api/oidc/admin/anmeldung"): ("PUT", "/api/server/sign-in"),
    ("POST", "/api/auth/ich/wasneu-gesehen"): ("POST", "/api/whats-new/seen"),
    ("POST", "/api/ki/modelle"): ("POST", "/api/me/ai/models"),
    ("POST", "/api/benutzer/{benutzer_id}/betreiber"): ("PUT", "/api/benutzer/{benutzer_id}/rolle"),
}

#: Wo die alten Wege liegen. Eine neue Route darunter muss in ``ALTE_WEGE``, sonst prüft sie niemand.
ALTE_ANFAENGE = (
    "/api/sicherung/",
    "/api/apischluessel",
    "/api/app-kopplung",
    "/api/ueber",
    "/api/protokoll",
    "/api/einstellungen/postausgang",
    "/api/oidc/admin/anmeldung",
    "/api/auth/ich/wasneu-gesehen",
    "/api/ki/modelle",
    "/api/benutzer/{benutzer_id}/betreiber",
)


def _routen_unter(anfaenge: tuple[str, ...]) -> list[tuple[str, str]]:
    return sorted(
        (methode, r.path)
        for r in _api_routen()
        if r.path.startswith(anfaenge)
        for methode in r.methods - {"HEAD"}
    )


def _fragen(klient, methode: str, pfad: str):
    """Die Route aufrufen wie ein neugieriger Benutzer: Platzhalter mit ``1``, leerer Rumpf. Der Riegel des
    Betreibers greift vor der Prüfung des Rumpfs (FastAPI löst die Abhängigkeiten zuerst), also genügt das."""
    import re

    adresse = re.sub(r"\{[^}]+\}", "1", pfad)
    if methode in ("POST", "PUT", "PATCH"):
        return klient.request(methode, adresse, json={})
    return klient.request(methode, adresse)


def _nur_betreiber(antwort) -> bool:
    """Die Absage „nur der Betreiber“ (``deps.nur_betreiber`` und die Riegel der Bausteine), nicht irgendein 403
    (die KI kann für einen Benutzer gesperrt sein, das ist etwas anderes)."""
    if antwort.status_code != 403:
        return False
    try:
        detail = antwort.json().get("detail")
    except ValueError:
        return False
    if isinstance(detail, dict):
        detail = detail.get("code")
    return detail == "nur_betreiber"


@pytest.fixture
def gewoehnlicher(klient, zweiter_klient, db):
    """Der Betreiber richtet ein, der zweite Browser gehört einem gewöhnlichen Benutzer."""
    einrichten(klient)
    _, geheimnis = zweiten_benutzer_anlegen(db)
    anmelden(zweiter_klient, "zweiter", "auch-geheim-456", geheimnis)
    return zweiter_klient


def test_jeder_alte_weg_ist_mit_seinem_zwilling_verzeichnet():
    """Vollständig in beide Richtungen: kein alter Weg ohne Eintrag, kein Eintrag ohne Route, und jeder Zwilling
    gibt es wirklich."""
    vorhanden = set(_routen_unter(("/api",)))
    alte = {weg for weg in _routen_unter(ALTE_ANFAENGE) if weg[1] not in OEFFENTLICHE_PFADE}
    assert alte - set(ALTE_WEGE) == set(), "Alte Wege ohne Eintrag in ALTE_WEGE"
    assert set(ALTE_WEGE) - alte == set(), "Einträge in ALTE_WEGE ohne Route"
    zwillinge = {z for z in ALTE_WEGE.values() if isinstance(z, tuple)}
    assert zwillinge - vorhanden == set(), "Zwillinge, die es nicht gibt"
    assert all(len(z) >= 30 for z in ALTE_WEGE.values() if isinstance(z, str))


def test_ein_alter_weg_verlangt_dasselbe_recht_wie_sein_zwilling(gewoehnlicher):
    """Als gewöhnlicher Benutzer: Sagt der neue Weg „nur der Betreiber“, sagt es der alte auch, und umgekehrt."""
    abweichend = []
    for (methode, pfad), zwilling in ALTE_WEGE.items():
        alt = _nur_betreiber(_fragen(gewoehnlicher, methode, pfad))
        neu = _nur_betreiber(_fragen(gewoehnlicher, *zwilling)) if isinstance(zwilling, tuple) else False
        if alt != neu:
            abweichend.append(f"{methode} {pfad}: nur Betreiber {alt}, Zwilling {zwilling}: {neu}")
    assert abweichend == []


def test_was_der_installation_gehoert_erreicht_nur_der_betreiber(gewoehnlicher):
    """Jede Route in einem Betreiber-Bereich weist einen gewöhnlichen Benutzer ab, auch eine, die morgen dazukommt.
    Ausgenommen ist nur, was vor der Einrichtung ohne Konto gehen muss (``OEFFENTLICHE_PFADE``, mit Grund); das
    antwortet nach der Einrichtung jedem mit 404 (``test_konten_routen.py``)."""
    wege = [w for w in _routen_unter(BETREIBER_BEREICHE) if w[1] not in OEFFENTLICHE_PFADE]
    assert len(wege) > 60
    offen = [f"{m} {p}" for m, p in wege if not _nur_betreiber(_fragen(gewoehnlicher, m, p))]
    assert offen == []


@pytest.mark.parametrize("pfad", ["/openapi.json", "/api/openapi.json", "/docs", "/redoc"])
def test_keine_schnittstellenbeschreibung_ohne_anmeldung(klient, pfad):
    """FastAPIs eingebaute Beschreibung bleibt aus, auch ohne Anmeldung.

    ⚠️ **Der Wächter oben sieht sie nicht**, er läuft nur über ``/api``. Bis
    zum 11.10.2026 lieferte ``/openapi.json`` jedem die ganze Routentabelle samt
    Docstrings und Fassung. Was dort jetzt antwortet, ist höchstens die
    Oberfläche, nie die Beschreibung.
    """
    antwort = klient.get(pfad)
    assert '"openapi"' not in antwort.text
    assert '"paths"' not in antwort.text
