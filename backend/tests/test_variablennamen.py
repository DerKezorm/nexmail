"""Jede Umgebungsvariable, die irgendwo genannt wird, gibt es auch.

⚠️ Bis 0.22.2 nannten das Hinweisfenster beim Einschalten des zweiten Faktors,
die Protokollzeile beim Start und ein Docstring den Notausgang
``NEXMAIL_2FA_AUS``. Die Variable heißt ``NEXMAIL_ZWEI_FAKTOR_AUS``. Wer
ausgesperrt war und der Meldung folgte, blieb ausgesperrt. Ebenso nannte die
Protokollzeile des Takts ``NEXMAIL_TAKT`` statt ``NEXMAIL_TAKT_SEKUNDEN``.
"""

from __future__ import annotations

import pathlib
import re

from app.config import Settings

WURZEL = pathlib.Path(__file__).resolve().parent.parent.parent
NAME = re.compile(r"\bNEXMAIL_([A-Z0-9_]+)\b")

# Keine Einstellungen des Servers: der Vite-Dev-Server liest NEXMAIL_API, das Startskript des Containers NEXMAIL_PORT.
NICHT_DER_SERVER = {"API", "PORT"}


def _quellen() -> list[pathlib.Path]:
    dateien = [WURZEL / "README.md", WURZEL / "docker-compose.yml"]
    dateien += sorted((WURZEL / "frontend" / "src" / "i18n").glob("*.json"))
    dateien += sorted((WURZEL / "backend" / "app").rglob("*.py"))
    return [d for d in dateien if "vendor" not in d.parts]


def test_every_named_variable_is_a_setting() -> None:
    felder = {f.upper() for f in Settings.model_fields}
    fremd = []
    for datei in _quellen():
        for zeile_nr, zeile in enumerate(datei.read_text(encoding="utf-8").splitlines(), 1):
            for name in NAME.findall(zeile):
                if name in felder or name in NICHT_DER_SERVER:
                    continue
                fremd.append(f"{datei.relative_to(WURZEL)}:{zeile_nr}: NEXMAIL_{name}")
    assert not fremd, "Variablen, die es nicht gibt:\n" + "\n".join(fremd)


def test_the_check_reads_the_message_of_the_emergency_exit() -> None:
    """Bodenschwelle: Der Wächter muss die Sprachdateien wirklich lesen."""
    texte = "".join(
        d.read_text(encoding="utf-8") for d in _quellen() if d.suffix == ".json"
    )
    assert "NEXMAIL_ZWEI_FAKTOR_AUS" in texte


# --- Die Tabelle im README (20.12.2026) --------------------------------------------------------------------- #
#
# Bis dahin gab es keine: ``NEXMAIL_ZWEI_FAKTOR_MINUTEN``, ``NEXMAIL_CORS_ORIGINS``, die Stundengrenzen und
# ``NEXMAIL_DATA_DIR`` standen nur in ``config.py`` oder im Fliesstext, ``NEXMAIL_PORT`` nur im Startskript.

#: Nicht fuer Betreiber: setzt das Abbild selbst (``Dockerfile``), wer es aendert, bekommt keine Oberflaeche.
NICHT_IN_DER_TABELLE = {"STATIC_DIR"}
#: Keine Einstellung des Servers, aber eine des Containers: liest ``docker/entrypoint.sh``.
NUR_IM_CONTAINER = {"PORT"}
ZEILE = re.compile(r"^\|\s*`NEXMAIL_([A-Z0-9_]+)`(?:\s*,\s*`NEXMAIL_([A-Z0-9_]+)`)?\s*\|\s*([^|]+?)\s*\|\s*(.+?)\s*\|$")


def _tabelle() -> dict[str, tuple[str, str]]:
    zeilen = {}
    for zeile in (WURZEL / "README.md").read_text(encoding="utf-8").splitlines():
        treffer = ZEILE.match(zeile)
        if treffer:
            for name in filter(None, treffer.group(1, 2)):
                zeilen[name] = (treffer.group(3), treffer.group(4))
    return zeilen


def test_every_setting_has_a_row_with_a_default_in_the_readme() -> None:
    tabelle = _tabelle()
    felder = {f.upper() for f in Settings.model_fields} - NICHT_IN_DER_TABELLE
    fehlen = sorted(felder - tabelle.keys())
    assert not fehlen, "In der Tabelle des README fehlen: " + ", ".join(f"NEXMAIL_{n}" for n in fehlen)
    ohne = sorted(n for n, (vorgabe, sinn) in tabelle.items() if not vorgabe.strip() or not sinn.strip())
    assert not ohne, "Ohne Vorgabe oder Bedeutung: " + ", ".join(ohne)


def test_the_readme_table_names_only_what_there_is() -> None:
    felder = {f.upper() for f in Settings.model_fields}
    fremd = sorted(_tabelle().keys() - felder - NUR_IM_CONTAINER)
    assert not fremd, fremd


def test_every_variable_of_the_compose_file_is_in_the_readme_table() -> None:
    compose = set(NAME.findall((WURZEL / "docker-compose.yml").read_text(encoding="utf-8")))
    entrypoint = set(NAME.findall((WURZEL / "docker" / "entrypoint.sh").read_text(encoding="utf-8")))
    fehlen = sorted((compose | entrypoint) - _tabelle().keys())
    assert not fehlen, fehlen
