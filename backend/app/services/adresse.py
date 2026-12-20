"""Die oeffentliche Adresse und der Vorbau (``NEXMAIL_URL_BASE``).

Gespeichert wird die Adresse so wie in 0.21: ohne Vorbau (``https://mail.example.org``). 0.21 hat den Vorbau beim Bauen
von Rueckleitadressen angehaengt, und ein Rueckweg auf 0.21 muss mit der gespeicherten Adresse weiter arbeiten, ohne
dass er doppelt dasteht. Das Anmeldemodul sieht die Adresse samt Vorbau, so wie man nexmail im Browser erreicht
(``https://mail.example.org/nexmail``); ``fuer_modul`` bildet sie zur Laufzeit, ``ohne_vorbau`` schneidet ihn beim
Speichern ab. Wer eine Adresse baut und den Vorbau noch einmal anhaengt, darf ihn nicht doppelt schreiben.
"""

from __future__ import annotations


def mit_vorbau(adresse: str, vorbau: str) -> str:
    """Die Adresse samt Vorbau, ohne Schraegstrich am Ende; endet sie schon darauf, bleibt sie, wie sie ist."""
    adresse = (adresse or "").rstrip("/")
    if not vorbau or adresse.endswith(vorbau):
        return adresse
    return adresse + vorbau


def ohne_vorbau(adresse: str, vorbau: str) -> str:
    """Die Adresse in der gespeicherten Form (wie 0.21): ohne Schraegstrich am Ende und ohne den Vorbau, wenn sie auf
    ihn endet. Alles andere bleibt, wie es eingegeben wurde."""
    adresse = (adresse or "").strip().rstrip("/")
    if vorbau and adresse.endswith(vorbau):
        adresse = adresse[: -len(vorbau)].rstrip("/")
    return adresse


def fuer_modul(gespeichert: str, vorbau: str) -> str:
    """Die gespeicherte Adresse, so wie das Anmeldemodul sie braucht (samt Vorbau); "" bleibt "" (dann gilt die
    Adresse der Anfrage)."""
    if not (gespeichert or "").strip():
        return ""
    return mit_vorbau(gespeichert.strip(), vorbau)


def rechner(adresse: str) -> str:
    """Nur der Rechnername einer eingegebenen Adresse, samt Port: ``https://anna:geheim@dav.example.org:8443/x`` →
    ``dav.example.org:8443``. Fuer alles, was eine Adresse anzeigt (``herkunft`` von Kalendern und Adressbuechern).

    ⚠️ **Nie Zugangsdaten** (20.12.2026): Bis dahin stand der Teil zwischen ``//`` und dem ersten ``/`` als Herkunft
    da, bei ``name:wert@rechner`` samt dem Passwort, in ``GET /api/kalender``, in den Einstellungen und im
    Trennen-Fenster. Was nach dem Abschneiden nicht wie ``rechner[:port]`` aussieht (etwa ein Passwort mit ``/``,
    das die Adresse zerreisst), wird leer statt halb gezeigt.
    """
    roh = (adresse or "").strip()
    teil = roh.split("//", 1)[1] if "//" in roh else roh
    for zeichen in "/?#":
        teil = teil.split(zeichen, 1)[0]
    teil = teil.rpartition("@")[2]
    if teil.startswith("["):
        # IPv6 in Klammern: ``[fd00::1]:5232``.
        ende = teil.find("]")
        port = teil[ende + 1:] if ende >= 0 else "x"
        return teil if ende >= 0 and (port == "" or (port[:1] == ":" and port[1:].isdigit())) else ""
    name, doppelpunkt, port = teil.partition(":")
    if doppelpunkt and not port.isdigit():
        return ""
    return teil


def ohne_zugang(adresse: str) -> str:
    """Die Adresse ohne ``name:wert@`` vor dem Rechner, sonst unveraendert; zum Anzeigen, nie zum Abrufen."""
    roh = (adresse or "").strip()
    if "//" not in roh:
        return rechner(roh) if "@" in roh.split("/", 1)[0] else roh
    vorne, rest = roh.split("//", 1)
    grenze = min((i for i in (rest.find(z) for z in "/?#") if i >= 0), default=len(rest))
    sauber = rechner(roh)
    if sauber == rest[:grenze]:
        return roh
    # Mit Zugangsdaten, oder ein Rechner, der keiner ist (ein Passwort mit ``/``): dann nichts nach ihm.
    return f"{vorne}//{sauber}{rest[grenze:]}" if sauber else vorne + "//"
