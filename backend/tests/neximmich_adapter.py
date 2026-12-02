"""neximmich contract tests: nexmail's adapter (copied once from the module's template, now nexmail's file).

The contract tests in ``backend/tests/neximmich/`` run the module inside nexmail: its configuration and store
(``services/immich_store.py``: photos, "Für Mail" or the original, no people), its routes under ``/api/immich`` and
``/api/app/1/immich`` (a paired device), the right "Immich erlaubt" of konten 1.3.0, and a mailbox of the role as the
place a photo is taken into (a draft writes from one of its own mailboxes).

Taking hands the attachment to the page, which sends it with the draft like a file chosen at the paperclip
(``Sendewunsch.anlagen``, base64). ``holds`` goes that way: it builds the draft through ``_entwurf_bauen`` and
``verfassen.bauen``, the paperclip's way, and reads the attachment back out of the mail. The database is the one of
the test session (``tests/conftest.py`` empties it before every test).
"""

from __future__ import annotations

import base64
import email
import itertools
import re
from email import policy
from typing import Any

from immich_contract import StandardAdapter

ROLES = ("operator", "member", "other")
KENNWORT = "ein-langes-kennwort-fuer-immich"
_lauf = itertools.count()


class Adapter(StandardAdapter):
    package = "app.vendor.neximmich"
    prefix = "/api/immich"
    app_prefix: str | None = "/api/app/1/immich"
    hello: str | None = "/api/app/1/hello"

    def start(self) -> None:
        from app.db import SessionLocal
        from app.models import Benutzer, Konto
        from app.routers import verfassen
        from app.services import anmeldebremse
        from app.services import benutzer as benutzerdienst
        from app.services import immich_store

        immich_store.konfigurieren()
        anmeldebremse.zuruecksetzen()
        self.grenze = verfassen.MAX_ANHANG
        self.ids: dict[str, str] = {}
        self.postfaecher: dict[str, str] = {}
        self.namen: dict[str, str] = {}
        self.clients: list[Any] = []
        lauf = next(_lauf)
        with SessionLocal() as db:
            for rolle in ROLES:
                name = f"immich{lauf}{rolle}"
                person = Benutzer(benutzername=name, anzeigename=rolle.title(),
                                  passwort_hash=benutzerdienst.hashen(KENNWORT), ist_betreiber=rolle == "operator")
                db.add(person)
                db.flush()
                konto = Konto(benutzer_id=person.id, anzeigename="Privat", adresse=f"{rolle}@example.com",
                              imap_server="imap.example.com", imap_benutzer=rolle, smtp_server="smtp.example.com",
                              smtp_benutzer=rolle)
                db.add(konto)
                db.flush()
                self.ids[rolle] = person.id
                self.postfaecher[rolle] = konto.id
                self.namen[rolle] = name
            db.commit()

    def stop(self) -> None:
        from app.routers import verfassen

        verfassen.MAX_ANHANG = self.grenze
        for client in self.clients:
            client.close()

    def _neu(self) -> Any:
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app, base_url="http://testserver")
        self.clients.append(client)
        return client

    def client(self, role: str) -> Any:
        client = self._neu()
        if role in self.ids:
            antwort = client.post("/api/auth/anmelden", json={"benutzername": self.namen[role], "passwort": KENNWORT})
            assert antwort.status_code == 200, antwort.text
        return client

    def device(self, role: str) -> Any:
        browser = self.client(role)
        neu = browser.post("/api/app-kopplung", json={"adresse": "http://testserver"})
        assert neu.status_code in (200, 201), neu.text
        teile = re.search(r"pairing=([^&]+)&secret=([^&]+)", neu.json()["link"])
        assert teile is not None
        geraet = self._neu()
        schluessel = geraet.post(f"/api/app/1/pairing/{teile[1]}/key", headers={"X-Pairing-Secret": teile[2]},
                                 json={"device": "iPhone"})
        assert schluessel.status_code in (200, 201), schluessel.text
        geraet.headers["Authorization"] = f"Bearer {schluessel.json()['key']}"
        return geraet

    def set_right(self, role: str, allowed: bool) -> None:
        from app.db import SessionLocal
        from app.services.konten_store import KontenStore
        from app.vendor import nexkonten

        with SessionLocal() as db:
            nexkonten.manage.set_right(KontenStore(db), self.ids[role], "immich", allowed,
                                       actor_id=self.ids["operator"])
            db.commit()

    def set_limit_mb(self, megabytes: int) -> None:
        # nexmails Grenze ist fest, keine Einstellung des Betreibers (25 MB je Anhang, ``verfassen.MAX_ANHANG``, wie
        # für die Büroklammer); der Test verschiebt sie für seinen Lauf, ``stop`` stellt sie zurück.
        from app.routers import verfassen

        verfassen.MAX_ANHANG = megabytes * 1024 * 1024

    def target(self, role: str) -> dict[str, Any]:
        return {"konto_id": self.postfaecher[role]}

    def _anhang(self, role: str, target: dict[str, Any], answer: dict[str, Any]) -> Any:
        """Die Anlage, wie sie in der Mail steht, die der Entwurf mit ihr baut (der Weg der Büroklammer)."""
        from app.db import SessionLocal
        from app.models import Konto
        from app.routers.verfassen import Anlage, Sendewunsch, _entwurf_bauen
        from app.services import verfassen

        with SessionLocal() as db:
            konto = db.get(Konto, target["konto_id"])
            if konto is None or konto.benutzer_id != self.ids[role]:
                return None
            wunsch = Sendewunsch(konto_id=konto.id, an=["empfang@example.com"], betreff="Foto", text="Anbei.",
                                 anlagen=[Anlage(dateiname=answer["dateiname"], mime_typ=answer["mime_typ"],
                                                 inhalt_b64=answer["inhalt_b64"])])
            roh, _kennung = verfassen.bauen(_entwurf_bauen(konto, wunsch))
        mail = email.message_from_bytes(roh, policy=policy.default)
        teile = list(mail.iter_attachments())
        return teile[0] if len(teile) == 1 else None

    def holds(self, role: str, target: dict[str, Any], answer: dict[str, Any]) -> bool:
        teil = self._anhang(role, target, answer)
        if teil is None:
            return False
        inhalt = teil.get_payload(decode=True)
        return bool(inhalt) and inhalt == base64.b64decode(answer["inhalt_b64"]) and len(inhalt) == answer["groesse"]

    def kept_name(self, role: str, target: dict[str, Any], answer: dict[str, Any]) -> str | None:
        teil = self._anhang(role, target, answer)
        return teil.get_filename() if teil is not None else ""

    def stored_link(self, role: str) -> str:
        from app.db import SessionLocal
        from app.models import ImmichVerbindung

        with SessionLocal() as db:
            zeile = db.get(ImmichVerbindung, self.ids[role])
            return zeile.versiegelt if zeile is not None else ""
