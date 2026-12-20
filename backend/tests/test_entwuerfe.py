"""Entwürfe im Postfach.

⚠️ **Der teure Fall ist nicht „wird gespeichert", sondern „wird ersetzt".** Wer
an einer Mail zehnmal weiterschreibt, hat sonst zehn Fassungen im Ordner und
weiß nicht, welche die aktuelle ist. Und nach dem Senden muss der Entwurf
verschwinden, sonst steht dieselbe Nachricht zweimal im Postfach.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import Nachricht, Ordner
from app.services import abgleich, entwuerfe, verfassen
from test_abgleich import FalscherServer, konto  # noqa: F401 - Fixture


def _entwurf(betreff: str = "Angefangen", an: list[str] | None = None) -> verfassen.Entwurf:
    return verfassen.Entwurf(
        von_name="Ich",
        von_adresse="ich@example.org",
        an=an if an is not None else [],
        kopie=[],
        blindkopie=[],
        betreff=betreff,
        html="<p>halb fertig</p>",
        text="halb fertig",
        anlagen=[],
        in_reply_to="",
        references=[],
    )


@pytest.fixture
def entwurfsordner(db, konto, monkeypatch):  # noqa: F811
    """Ein Postfach mit Entwurfsordner und einem Server, der wirklich ablegt."""
    db.add(Ordner(konto_id=konto.id, pfad="Drafts", name="Drafts", rolle="entwuerfe"))
    db.commit()
    db.refresh(konto)

    server = FalscherServer()
    server.anlegen("Drafts")
    server.kennzeichen: list = []
    server.geloescht: list = []

    def append(pfad, roh, flags, zeitpunkt):  # noqa: ARG001
        server.kennzeichen.append(list(flags))
        # ⚠️ Der Doppelgänger muss die Nachricht wirklich behalten - sonst
        # prüft der Abgleich danach gegen einen leeren Ordner, und der Test
        # besteht hohl.
        neue = max((u for u, _ in server.ordner["Drafts"]["nachrichten"].items()), default=0) + 1
        server.einwerfen(pfad, neue, "Angefangen", gelesen=True, roh=roh)

    def add_flags(uids, flags):
        if any(b"Deleted" in f for f in flags):
            server.geloescht.extend(uids)

    def uid_expunge(uids):
        for u in uids:
            server.ordner["Drafts"]["nachrichten"].pop(u, None)

    server.append = append
    server.add_flags = add_flags
    server.uid_expunge = uid_expunge
    monkeypatch.setattr(entwuerfe.imapdienst, "verbinden", lambda *a, **k: server)
    return konto, server


def _im_ordner(db, konto) -> list[Nachricht]:  # noqa: F811
    ordner = (
        db.execute(select(Ordner).where(Ordner.konto_id == konto.id, Ordner.rolle == "entwuerfe"))
        .scalars()
        .one()
    )
    return db.execute(select(Nachricht).where(Nachricht.ordner_id == ordner.id)).scalars().all()


def test_entwurf_landet_im_postfach(db, entwurfsordner):
    """Nicht im Browser — beim Anbieter, sonst ist er auf dem Telefon nicht da."""
    konto, server = entwurfsordner

    uid = entwuerfe.ablegen(db, konto, _entwurf())

    assert uid > 0
    assert len(_im_ordner(db, konto)) == 1
    assert len(server.kennzeichen) == 1


def test_entwurf_wird_als_entwurf_gekennzeichnet(db, entwurfsordner):
    r"""⚠️ Ohne ``\Draft`` bietet kein anderer Client das Weiterschreiben an."""
    konto, server = entwurfsordner

    entwuerfe.ablegen(db, konto, _entwurf())

    gesetzt = b" ".join(server.kennzeichen[0])
    assert b"Draft" in gesetzt


def test_zweites_speichern_ersetzt_statt_zu_haeufen(db, entwurfsordner):
    """⚠️ **Der eigentliche Test.**

    Wer an einer Mail weiterschreibt, will eine Fassung im Ordner sehen, nicht
    zehn. Ohne das Wegwerfen der alten Fassung wächst der Entwurfsordner mit
    jedem Tastendruck-Intervall.
    """
    konto, _ = entwurfsordner

    erste = entwuerfe.ablegen(db, konto, _entwurf("Erster Wurf"))
    entwuerfe.ablegen(db, konto, _entwurf("Zweiter Wurf"), ersetzt_uid=erste)

    liegen = _im_ordner(db, konto)
    assert len(liegen) == 1, f"Es liegen {len(liegen)} Fassungen im Entwurfsordner statt einer."


def test_ein_entwurf_braucht_keinen_empfaenger(db, entwurfsordner):
    """Genau das unterscheidet ihn von einer Mail — man fängt oft beim Text an."""
    konto, _ = entwurfsordner

    entwuerfe.ablegen(db, konto, _entwurf(an=[]))

    assert len(_im_ordner(db, konto)) == 1


def test_wegwerfen_raeumt_ihn_ab(db, entwurfsordner):
    """Nach dem Senden muss er weg — sonst steht die Mail zweimal im Postfach."""
    konto, _ = entwurfsordner

    uid = entwuerfe.ablegen(db, konto, _entwurf())
    entwuerfe.wegwerfen(db, konto, uid)

    assert _im_ordner(db, konto) == []


def test_ohne_entwurfsordner_kommt_ein_lesbarer_satz(db, konto, monkeypatch):  # noqa: F811
    """Kein Absturz, sondern eine Anweisung — der Betreiber ist nicht der Entwickler."""
    monkeypatch.setattr(entwuerfe.imapdienst, "verbinden", lambda *a, **k: FalscherServer())

    with pytest.raises(entwuerfe.EntwurfFehler) as fehler:
        entwuerfe.ablegen(db, konto, _entwurf())

    assert "kein_entwurfsordner" == str(fehler.value)


def test_eine_gescheiterte_aufraeumung_kostet_nicht_den_text(db, entwurfsordner):
    """⚠️ Die neue Fassung liegt schon auf dem Server, wenn die alte wegfällt.

    Bricht das Wegwerfen ab, ist eine Fassung zu viel da — ärgerlich. Wer hier
    durchreicht, nimmt dem Betreiber stattdessen den gerade geschriebenen Text.
    """
    konto, server = entwurfsordner
    erste = entwuerfe.ablegen(db, konto, _entwurf("Erster Wurf"))

    def bockig(uids, flags):  # noqa: ARG001
        raise RuntimeError("Der Server mag gerade nicht.")

    server.add_flags = bockig

    # Kein Fehler nach außen, und die neue Fassung ist da.
    entwuerfe.ablegen(db, konto, _entwurf("Zweiter Wurf"), ersetzt_uid=erste)
    assert len(_im_ordner(db, konto)) == 2


def _neu_nummerieren(server, fremd_uid: int) -> None:
    """Der Anbieter nummeriert den Entwurfsordner neu (neue UIDVALIDITY).

    Unter der alten UID der Fassung liegt danach eine andere Mail, etwa ein
    Entwurf, den man mit einem anderen Programm angefangen hat.
    """
    alte = list(server.ordner["Drafts"]["nachrichten"].values())
    server.ordner["Drafts"]["uidvalidity"] = 200
    server.ordner["Drafts"]["nachrichten"] = {}
    server.einwerfen("Drafts", fremd_uid, "Fremder Entwurf", gelesen=True)
    for i, eintrag in enumerate(alte, start=fremd_uid + 1):
        server.ordner["Drafts"]["nachrichten"][i] = eintrag


def test_neue_uidvalidity_loescht_keine_fremde_mail(db, entwurfsordner):
    """⚠️ Die UID aus dem Browser gilt nur unter ihrer UIDVALIDITY (20.12.2026).

    Nummeriert der Server den Ordner neu, bevor nexmail ihn wieder abgeglichen
    hat, meint die gemerkte UID eine andere Mail. Wer sie trotzdem löscht,
    nimmt dem Betreiber endgültig etwas Fremdes.
    """
    konto, server = entwurfsordner
    erste = entwuerfe.ablegen(db, konto, _entwurf("Erster Wurf"))
    _neu_nummerieren(server, fremd_uid=erste)

    entwuerfe.ablegen(db, konto, _entwurf("Zweiter Wurf"), ersetzt_uid=erste)

    betreffs = [e["betreff"] for e in server.ordner["Drafts"]["nachrichten"].values()]
    assert "Fremder Entwurf" in betreffs, "Eine fremde Mail wurde endgültig gelöscht."
    assert erste not in server.geloescht


def test_neue_uidvalidity_nach_dem_abgleich_ueber_die_route(klient, db, entwurfsordner):
    """Das Fenster stand offen, der Takt hat den neu nummerierten Ordner schon geholt.

    Dann kennt auch nexmails Datenbank die alte UID wieder, nur als andere
    Mail. Was hier schützt, ist die UIDVALIDITY, die die Oberfläche mit der
    UID bekam und wieder mitschickt; derselbe Weg wie im Browser.
    """
    konto, server = entwurfsordner
    antwort = klient.post(
        "/api/verfassen/entwurf", json={"konto_id": konto.id, "an": [], "betreff": "Erster Wurf"}
    )
    assert antwort.status_code == 200
    erste, gueltigkeit = antwort.json()["uid"], antwort.json()["uidvalidity"]
    assert gueltigkeit == 100
    _neu_nummerieren(server, fremd_uid=erste)
    ordner = db.scalars(
        select(Ordner).where(Ordner.konto_id == konto.id, Ordner.rolle == "entwuerfe")
    ).one()
    abgleich.ordner_abgleichen(server, db, konto, ordner)
    db.commit()

    antwort = klient.post(
        "/api/verfassen/entwurf",
        json={
            "konto_id": konto.id,
            "an": [],
            "betreff": "Zweiter Wurf",
            "entwurf_uid": erste,
            "entwurf_uidvalidity": gueltigkeit,
        },
    )
    assert antwort.status_code == 200
    assert antwort.json()["uidvalidity"] == 200
    antwort = klient.delete(
        f"/api/verfassen/entwurf/{erste}?konto_id={konto.id}&uidvalidity={gueltigkeit}"
    )
    assert antwort.status_code == 204

    betreffs = [e["betreff"] for e in server.ordner["Drafts"]["nachrichten"].values()]
    assert "Fremder Entwurf" in betreffs, "Eine fremde Mail wurde endgültig gelöscht."
    assert erste not in server.geloescht


def test_mit_passender_uidvalidity_wird_ersetzt(klient, db, entwurfsordner):
    """Kontrollfall: Stimmt die UIDVALIDITY, räumt das Speichern weiter auf."""
    konto, server = entwurfsordner
    erste = klient.post(
        "/api/verfassen/entwurf", json={"konto_id": konto.id, "an": [], "betreff": "Erster Wurf"}
    ).json()
    antwort = klient.post(
        "/api/verfassen/entwurf",
        json={
            "konto_id": konto.id,
            "an": [],
            "betreff": "Zweiter Wurf",
            "entwurf_uid": erste["uid"],
            "entwurf_uidvalidity": erste["uidvalidity"],
        },
    )
    assert antwort.status_code == 200
    assert len(_im_ordner(db, konto)) == 1
    assert erste["uid"] in server.geloescht


def test_eine_unbekannte_uid_wird_nicht_geloescht(db, entwurfsordner):
    """Nur was nexmail in diesem Ordner kennt, wirft es als alte Fassung weg."""
    konto, server = entwurfsordner
    entwuerfe.ablegen(db, konto, _entwurf("Erster Wurf"))
    server.einwerfen("Drafts", 50, "Von anderswo", gelesen=True)

    entwuerfe.wegwerfen(db, konto, 50)

    assert 50 in server.ordner["Drafts"]["nachrichten"]
