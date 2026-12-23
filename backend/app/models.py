"""Die Tabellen von nexmail.

⚠️ **Jede Tabelle mit persoenlichen Daten traegt ``benutzer_id``** - auch
solange es nur einen Benutzer gibt. Mehrbenutzer ist zugesagt, und
nachtraeglich waere es ein Umbau durch jede Abfrage.

⚠️ **Zwei Sorten Primaerschluessel, mit Grund.** Was ein Geheimnis traegt
(``benutzer``, spaeter ``konto``), bekommt eine Zeichenkette aus ``uuid4`` -
sie steht **vor** dem Einfuegen fest und kann deshalb als Zusatzdaten in die
Verschluesselung wandern (siehe crypto.py). Alles, wovon es spaeter
Hunderttausende gibt (``nachricht``, ``ordner``), bekommt eine Zahl: 32
Zeichen je Zeile waeren dort messbarer Ballast.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def kennung_ist_eine_zahl(tabelle) -> bool:
    """Ein Primaerschluessel aus genau einer ganzzahligen Spalte, also SQLites ``rowid``."""
    spalten = list(tabelle.primary_key.columns)
    return len(spalten) == 1 and isinstance(spalten[0].type, Integer)


class Base(DeclarativeBase):
    """⚠️ **Jede ganzzahlige Kennung mit ``AUTOINCREMENT``, also nie zweimal** (20.12.2026).

    Ohne das vergibt SQLite nach dem Loeschen der hoechsten Zeile deren Kennung
    an die naechste neue. Im Alltag: Auf dem Telefon wird die juengste Mail
    geloescht, der Abgleich nimmt ihre Zeile weg, die naechste neue Mail traegt
    ihre Kennung. Ein Reiter mit veralteter Liste, die iPhone-App mit ihrem
    Stand, ein Dashboard oder ein MCP-Programm trifft dann ueber die alte
    Kennung die neue Mail. Dasselbe fuer Ordner, Aufgaben, Kontakte und alles,
    worauf eine andere Zeile ohne ``ON DELETE`` zeigt.

    Gesetzt wird es hier fuer jede Tabelle, nicht je Tabelle: Eine neue kann es
    so nicht vergessen. Bestehende Datenbanken baut ``umbau.nachruesten``
    einmal um. ``tests/test_kennungen.py`` prueft das Ergebnis in SQLite selbst.
    """

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        tabelle = cls.__dict__.get("__table__")
        if tabelle is not None and kennung_ist_eine_zahl(tabelle):
            tabelle.dialect_kwargs["sqlite_autoincrement"] = True


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UtcDateTime(TypeDecorator):
    """Zeitstempel, die auch nach dem Lesen eine Zeitzone haben.

    ⚠️ **SQLite speichert keine Zeitzone** - auch nicht bei
    ``DateTime(timezone=True)``. Beim Lesen kommt ein naiver Wert zurueck, und
    der erste Vergleich mit ``utcnow()`` scheitert mit "can't compare
    offset-naive and offset-aware datetimes". Genau daran ist der erste
    Testlauf hier gescheitert.

    Es an der Vergleichsstelle zu flicken waere falsch: Dann traefe es bei der
    naechsten Spalte wieder, und man haette zwei Sorten Zeitstempel im selben
    Programm. Der Typ nimmt alles in UTC entgegen und gibt alles in UTC
    zurueck - eine Stelle, ein Verhalten.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, wert, dialect):  # noqa: ARG002
        if wert is None:
            return None
        if wert.tzinfo is None:
            # Ein naiver Wert von aussen ist ein Fehler, aber kein Grund
            # abzustuerzen - er wird als UTC gelesen.
            return wert
        return wert.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, wert, dialect):  # noqa: ARG002
        if wert is None:
            return None
        return wert.replace(tzinfo=timezone.utc)


def neue_id() -> str:
    return uuid.uuid4().hex


def konto_drin():
    """Die Bedingung „das Konto ist nicht draussen“ fuer Abfragen (konten 1.1.0, E38): weder gesperrt noch geloescht.
    Solange es draussen ist, gehen keine Meldungen an es, und seine Postfaecher, Kalender, Adressbuecher und Todo-Apps
    werden nicht abgeglichen; die Abos und Verbindungen bleiben, damit es beim Zurueckholen ganz zurueckkommt."""
    return Benutzer.gesperrt_seit.is_(None) & Benutzer.geloescht_am.is_(None)


class Benutzer(Base):
    """Ein Mensch, der sich anmeldet.

    ⚠️ **``passwort_hash`` darf leer sein.** Das ist keine Nachlaessigkeit,
    sondern die Vorbereitung auf OIDC: Passwort ist *ein* Anmeldeweg, nicht
    *der*. Waere das Feld verpflichtend, waere reines OIDC spaeter ein Umbau
    am Kern statt einer Ergaenzung.
    """

    __tablename__ = "benutzer"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    #: Die Nummer, unter der das gemeinsame Anmeldemodul (``vendor/nexoidc``) das
    #: Konto kennt: Es rechnet mit ganzen Zahlen, nexmails Kennung ist eine
    #: Zeichenkette. Fest, sobald vergeben (sie reist im Anlauf-Cookie mit).
    #:
    #: ⚠️ **Ohne Vorgabe in der Tabelle, NULL erlaubt:** 0.21 legt nach einem
    #: Rueckweg weiter Konten an und kennt die Spalte nicht. Der Start vergibt
    #: die fehlenden Nummern (``services/oidc_wanderung``).
    nummer: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        unique=True,
        index=True,
        default=text("(SELECT COALESCE(MAX(nummer), 0) + 1 FROM benutzer)"),
    )
    benutzername: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    anzeigename: Mapped[str] = mapped_column(String(120), default="")

    #: Argon2id. Leer heisst: Dieser Benutzer meldet sich anders an.
    passwort_hash: Mapped[str] = mapped_column(Text, default="")

    #: ⚠️ Der Haken, nicht die Rolle. Er sagt nicht, was dieser Benutzer darf,
    #: sondern was **andere** mit ihm nicht duerfen. Er entsteht beim Anlegen
    #: des ersten Kontos - wer nexmail aufsetzt, muss dafuer nichts wissen.
    ist_betreiber: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Wohin ein Ruecksetz-Link geht, wenn dieser Mensch sein Passwort
    #: vergessen hat. **Nicht** eines seiner Postfaecher: Die Adresse fuer
    #: Kontosachen bleibt getrennt und wird ausdruecklich gesetzt.
    #:
    #: ⚠️ **Leer heisst: kein Weg zurueck.** Wer sie nie eintraegt, kommt nach
    #: einem vergessenen Passwort nicht mehr hinein — und merkt das erst im
    #: Ernstfall. Deshalb traegt eine Einladung sie gleich mit ein, und die
    #: Sicherheitsseite sagt deutlich, wenn keine dasteht.
    kontaktadresse: Mapped[str] = mapped_column(String(320), default="")
    #: Seit dem Kontenmodul (``vendor/nexkonten``) zwei Angaben zur Adresse: ob sie **zaehlt** (Anmelden mit der
    #: Adresse, Passwort vergessen, Mitteilungen) und ob sie **per Link bewiesen** ist.
    #:
    #: ⚠️ **Vorgabe in der Tabelle: zaehlt, nicht bewiesen.** Jede Adresse von vor dem Modul kam aus einer Einladung
    #: oder vom Menschen selbst; sie gilt weiter (Entwurf, „Bestand“ Regel 2). Die Vorgabe steht in der Tabelle,
    #: damit auch die Vorfassung nach einem Rueckweg Konten anlegen kann.
    kontaktadresse_zaehlt: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    kontaktadresse_bewiesen: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: ``""`` die eigene, ``provider`` eine, die einem Anmeldeanbieter folgt. nexmail uebernahm bisher nie eine.
    kontaktadresse_herkunft: Mapped[str] = mapped_column(String(16), default="", server_default="")
    #: Die Sprache des Kontos (``de``, ``en``), ``""`` heisst: die des Browsers. Reist mit auf jedes Geraet.
    sprache: Mapped[str] = mapped_column(String(16), default="", server_default="")
    #: konten 1.2.0: die Sprache des Browsers, mit dem das Konto zuletzt hereinkam (Einrichtung, Einladung, jede
    #: Anmeldung; ``profiles.note_browser_language``), ``""`` noch keine. Nur fuer die Mails, solange ``sprache`` leer
    #: ist („Wie der Browser“); die Wahl des Kontos aendert sie nie.
    browser_sprache: Mapped[str] = mapped_column(String(16), default="", server_default="")
    #: Nach einem neuen Passwort ueber einen Link: wer den Link machte (``self``, ``operator``, ``server``). Solange
    #: gesetzt, zeigt die Oberflaeche nach der Anmeldung „Diese Geraete haben noch Zugriff“; ``""`` nichts.
    neues_passwort: Mapped[str] = mapped_column(String(16), default="", server_default="")
    #: Teil 2 des Kontenmoduls. ``passkey_handle``: der zufaellige Nutzer-Handle fuer Passkeys (beim ersten gemacht);
    #: ``geraete_schluessel``: Zufallsschluessel fuer die Kennung bekannter Browser (neu bei neuem Passwort);
    #: ``mail_neue_anmeldung``: Mail „Neue Anmeldung“ bei einem neuen Browser (ab Werk an, je Person abschaltbar);
    #: ``fehlversuche``/``gesperrt_bis``: die Kontosperre (10 Fehlversuche, 15 Minuten), die nexmail vorher nicht hatte.
    passkey_handle: Mapped[str] = mapped_column(String(128), default="", server_default="")
    geraete_schluessel: Mapped[str] = mapped_column(String(128), default="", server_default="")
    mail_neue_anmeldung: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    fehlversuche: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    gesperrt_bis: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    #: konten 0.3.3. ``totp_wartend``/``totp_wartend_bis``: ein Authenticator, den das Modul halb eingerichtet hat
    #: (``factor.begin_totp``), versiegelt im Kontext ``benutzer:<id>:totp:wartend``, zehn Minuten; nie ein Faktor.
    #: ``angebotene_adresse``: die Adresse, die ein Anbieter einem Konto mit Passwort nur anbietet, ``""`` keine.
    totp_wartend: Mapped[str] = mapped_column(Text, default="", server_default="")
    totp_wartend_bis: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    angebotene_adresse: Mapped[str] = mapped_column(String(320), default="", server_default="")
    #: konten 0.3.4. ``angebotene_adresse_von``: der Name des Anbieters, der sie anbietet (wie auf seinem Knopf);
    #: ``abgelehnte_adresse``: die Adresse, zu der jemand „Nein, danke“ sagte, gilt dauerhaft (``""`` keine).
    angebotene_adresse_von: Mapped[str] = mapped_column(String(200), default="", server_default="")
    abgelehnte_adresse: Mapped[str] = mapped_column(String(320), default="", server_default="")
    #: konten 0.3.10. Wann das Passwort zuletzt gesetzt wurde (Sicherheit: „Zuletzt geändert am …“); leer bei Konten
    #: von vorher (dann „unbekannt“) und bei Konten ohne Passwort. Das Auffrischen des Hashes nach einer Anmeldung
    #: zaehlt nicht als Aenderung.
    passwort_geaendert: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    #: konten 1.1.0 (Bauplan „Einstellungen", Konten). ``gesperrt_seit``: vom Betreiber gesperrt (leer: nicht);
    #: ``geloescht_am``: geloescht, 30 Tage zurueckholbar, danach endgueltig weg (``manage.purge_due``);
    #: ``theme``: hell, dunkel oder wie das System, fuer das Konto auf allen Geraeten (leer: noch nicht gewaehlt, dann
    #: uebernimmt der Server einmal den Wert des Browsers, ``nexmail.modus``). Der Bestand bekommt alle drei leer.
    gesperrt_seit: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    geloescht_am: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    theme: Mapped[str] = mapped_column(String(8), default="", server_default="")

    # --- Der KI-Dienst dieses Menschen ---------------------------------- #
    #
    # ⚠️ **Je Benutzer, nicht je Installation.** Wer umformulieren lassen will,
    # bringt seinen eigenen Zugang mit — dann zahlt jeder seinen eigenen
    # Schluessel, und der Betreiber muss niemandem etwas vorgeben. Dieselbe
    # Ueberlegung wie beim OAuth-Zugang, der auch am Benutzer haengt.
    #
    # ⚠️ **Ab Werk aus.** nexmail blockt Zaehlpixel, liefert Schriften mit und
    # holt Bilder ueber den eigenen Server; hier geht Text nach draussen. Das
    # ist eine Entscheidung, die ein Mensch trifft, kein Vorgabewert.
    #: ⚠️ **Der Riegel des Betreibers JE BENUTZER**, nicht die Wahl des
    #: Benutzers selbst — die ist ``ki_aktiv`` darunter. Zwei Schlösser in
    #: Reihe: die Installation muss es erlauben, und dieses Konto auch.
    #:
    #: ⚠️ **Ab Werk erlaubt, anders als der Riegel der Installation.** Der ist
    #: der bewusste Akt; wer ihn aufsperrt, meint „meine Leute dürfen". Ihn
    #: aufzusperren und danach niemandem etwas zu erlauben wäre ein Schalter,
    #: der nichts tut — und niemand fände heraus, warum. Diese Spalte ist die
    #: **Ausnahmeliste**, nicht die Einladungsliste.
    ki_erlaubt: Mapped[bool] = mapped_column(Boolean, default=True)
    ki_aktiv: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Dürfen **eingegangene** Mails an den Dienst gehen (Zusammenfassen)?
    #: ⚠️ **Eine eigene Frage, ab Werk aus.** Ein Entwurf ist der eigene Text;
    #: eine eingegangene Mail hat jemand anderes geschrieben, und der hat nie
    #: zugestimmt, dass sie bei einem KI-Anbieter landet. Der Betreiber hat
    #: dafür zusätzlich einen eigenen Riegel (``kidienst.fremde_post_erlaubt``).
    ki_fremde_post: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: Das Recht „Immich erlaubt“ (konten 1.3.0, Modul immich): an für jedes Konto, bis der Betreiber es
    #: nimmt. Darüber steht der Schalter des Servers (``immich_allowed`` in den Einstellungen, ab Werk aus); ohne
    #: ihn nützt das Recht nichts (Bauplan B2).
    immich_erlaubt: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    #: Die Basisadresse, OpenAI-foermig. Mit Schraegstrich am Ende, damit
    #: ``urljoin`` daraus ``…/models`` und ``…/chat/completions`` macht.
    ki_url: Mapped[str] = mapped_column(String(500), default="")
    ki_modell: Mapped[str] = mapped_column(String(200), default="")
    #: Verschluesselt, Kontext ``benutzer:<id>:ki``. Er oeffnet ein fremdes
    #: Konto mit einer Rechnung daran — also ein Passwort.
    ki_schluessel: Mapped[str] = mapped_column(Text, default="")
    #: Modul ki 0.1.0: die Schnittstelle des eigenen Zugangs, ``openai`` (wie bisher jeder) oder ``messages``.
    ki_api: Mapped[str] = mapped_column(String(16), default="openai", server_default="openai")

    #: TOTP-Geheimnis, verschluesselt (Kontext ``benutzer:<id>:totp``).
    totp_geheimnis: Mapped[str] = mapped_column(Text, default="")
    totp_bestaetigt: Mapped[bool] = mapped_column(Boolean, default=False)

    #: ⚠️ Der zuletzt angenommene Zeitschritt. Ohne ihn gilt ein abgefangener
    #: Code noch dreissig Sekunden lang ein zweites Mal.
    totp_letzter_schritt: Mapped[int] = mapped_column(Integer, default=0)

    #: Aufbewahrung in Tagen fuer Papierkorb und Junk — 0 heisst: nie von
    #: selbst leeren. ⚠️ **Die Vorgabe ist aus, mit Absicht:** Ein Mail-Client,
    #: der ungefragt endgueltig loescht, macht genau den Schrecken, den ein
    #: Datenverlust macht. Wer es einschaltet, hat die Folge gelesen.
    aufraeumen_papierkorb_tage: Mapped[int] = mapped_column(Integer, default=0)
    aufraeumen_junk_tage: Mapped[int] = mapped_column(Integer, default=0)
    #: Wann die letzte Aufraeumrunde fuer diesen Benutzer lief — dasselbe
    #: Muster wie ``sicherung_zuletzt`` beim Sicherungs-Zeitplan, nur je
    #: Benutzer als Spalte statt als Einstellungs-Schluessel.
    aufraeumen_zuletzt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    #: „Bilder immer anzeigen" — der globale Schalter unter Darstellung.
    #: ⚠️ **Im Server, obwohl Darstellung sonst im Browser wohnt.** Das hier
    #: ist keine Frage des Bildschirms, sondern eine Entscheidung ueber die
    #: eigene Post: Wer sie am Arbeitsrechner still anders vorfaende als zu
    #: Hause, wuesste nie, warum ein Absender einmal Bescheid weiss und einmal
    #: nicht. Vorgabe aus — wer sie einschaltet, hat den Satz daneben gelesen.
    bilder_immer_laden: Mapped[bool] = mapped_column(Boolean, default=False)
    #: „Firmenlogos laden" — das Bildchen der Absenderdomain vor jeder Zeile
    #: (Diskussion #4). Holt der **Server**, einmal je Domain, siehe
    #: ``services/absenderbild.py``. Aus demselben Grund im Server wie der
    #: Schalter darueber, und aus demselben Grund ab Werk aus: nexmail funkt
    #: niemanden an, den der Mensch davor nicht angefunkt haben will.
    absenderlogos_laden: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Wohin „Zu Aufgabe machen" ohne weitere Wahl geht: leer heisst
    #: nexmails eigene Liste, sonst ``<verbindung>:<liste>``. ⚠️ **Zeigt das
    #: Ziel auf eine getrennte Verbindung, gilt wieder die eigene Liste** —
    #: ein Standard, der ins Leere zeigt, darf nicht jeden Handgriff scheitern
    #: lassen (``aufgabenziele.standard_von``).
    aufgaben_standard: Mapped[str] = mapped_column(
        String(200), default="", server_default=""
    )
    #: Ob nexmail eine eigene Aufgabenliste führt (MAIL-2 AC-16). Aus heißt:
    #: Aufgaben gehen nur noch in eine verbundene Todo-App, eigene Zeilen
    #: bleiben gespeichert, aber unsichtbar. ⚠️ **Ab Werk an**, und das Trennen
    #: der letzten Verbindung schaltet sie wieder an (EC-18): Sonst hätte
    #: „Zu Aufgabe machen" kein Ziel mehr.
    aufgaben_eigene: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")

    # --- Web Push --------------------------------------------------------- #
    #
    # ⚠️ **Wobei gemeldet wird, gehoert dem Benutzer; ob ueberhaupt, dem
    # Geraet.** Die Erlaubnis erteilt jeder Browser fuer sich, und sie steht
    # deshalb in ``PushAnmeldung``. Was eine Meldung ausloest, ist dagegen eine
    # Entscheidung ueber die eigene Post — wer sie am Telefon anders vorfaende
    # als am Rechner, wuesste nie, warum es einmal klingelt und einmal nicht.
    # Dieselbe Trennung wie bei ``bilder_immer_laden`` daneben.
    push_termine: Mapped[bool] = mapped_column(Boolean, default=True)
    push_mail: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Aus heisst: nur der Posteingang. ⚠️ **Das ist die Vorgabe, mit Absicht.**
    #: Was eine Regel ins Archiv geraeumt hat, hat der Benutzer weggeordnet;
    #: eine Meldung darueber macht die Regel wertlos.
    push_mail_alle_ordner: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Bis zu welcher Version dieses Konto das Fenster „Was ist neu“ gesehen
    #: hat. ⚠️ **Neue Konten starten auf der laufenden Version**
    #: (``benutzer.anlegen``, ``oidc_store.create_account``), sonst begrüßte
    #: eine frische Installation mit Neuigkeiten. Die Vorgabe leer gilt nur für
    #: Konten von vor dieser Spalte: Sie sehen den Banner nach dem Update.
    wasneu_gesehen: Mapped[str] = mapped_column(String(32), default="")
    #: Eine Mail, die auf einem anderen Geraet schon gelesen wurde, kommt beim
    #: Abgleich trotzdem als „neu" herein.
    push_mail_nur_ungelesen: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Eine Meldung je Abgleichrunde statt einer je Nachricht.
    push_mail_buendeln: Mapped[bool] = mapped_column(Boolean, default=True)

    #: ⚠️ **Als Text, nicht als Uhrzeit.** „Ab 22 Uhr Ruhe" ist eine Aussage
    #: ueber die Ortszeit des Betreibers, nicht ueber einen Zeitstempel — genau
    #: dieselbe Ueberlegung wie beim Zeitraum der Abwesenheitsnotiz.
    push_ruhezeit: Mapped[bool] = mapped_column(Boolean, default=False)
    push_ruhezeit_von: Mapped[str] = mapped_column(String(5), default="22:00")
    push_ruhezeit_bis: Mapped[str] = mapped_column(String(5), default="07:00")

    #: Das Profilbild (``services/profilbild.py``): ein quadratisches WebP,
    #: neu gezeichnet, ein paar Kilobyte. ⚠️ **In der Datenbank, nicht als
    #: Datei daneben:** So nimmt jede Sicherung es mit, und ein gelöschtes Konto
    #: nimmt es mit fort. ``deferred``, damit nicht jede Anfrage es mitlädt.
    profilbild: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    #: Wann es gesetzt wurde; steht in der Bildadresse (``?v=``), damit ein
    #: neues Bild eine neue Adresse hat und das alte nicht aus dem Speicher kommt.
    profilbild_am: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    #: ``""`` ein eigenes Bild (auch jedes von vor dem Kontenmodul), ``provider`` eines vom Anmeldeanbieter.
    profilbild_herkunft: Mapped[str] = mapped_column(String(16), default="", server_default="")

    #: Die Reihenfolge der Postfachgruppen-Reiter, als JSON-Liste der
    #: Schlagworte (klein geschrieben verglichen). Leer heißt: wie die
    #: Postfächer stehen. ⚠️ **Am Konto, nicht im Browser**, damit sie auf jedem
    #: Gerät gleich ist (22.11.2026).
    gruppen_reihenfolge: Mapped[str] = mapped_column(Text, default="")
    #: Die Favoriten der Ordnerspalte, als JSON-Liste von Ordnerkennungen
    #: (Zeichenketten), in der Reihenfolge der Anzeige (``routers/favoriten``).
    #: ⚠️ **Am Konto, nicht im Browser** (bis 0.35.3 in ``localStorage``),
    #: damit Browser und iPhone-App dieselben zeigen (29.11.2026).
    favoriten: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Was in der Ordnerspalte auf- und zugeklappt ist (``routers/ordnerklappen``), als JSON
    #: ``{"offen": [Ordnerkennungen], "zu": [Postfachkennungen]}``; leer heißt „noch nie gespeichert“.
    #: ⚠️ **Am Konto, nicht im Browser** (bis 0.39.1 in ``localStorage``): Ein Browser, der beim Schließen
    #: seine Website-Daten löscht, verlor sonst bei jeder Anmeldung den ganzen Baum (Issue #32, 04.12.2026).
    ordnerklappen: Mapped[str] = mapped_column(Text, default="", server_default="")

    #: Welcher Kalender zuletzt für Termine aus einem Postfach gewählt wurde,
    #: als JSON ``{"<konto_id>": "<kalender>"}`` (``nt:<id>`` für nextime).
    #: ⚠️ **Je Postfach**, weil geschäftliche und private Post in
    #: verschiedene Kalender gehören (MAIL-1 AC-5, 23.11.2026).
    kalender_vorwahl: Mapped[str] = mapped_column(Text, default="", server_default="")

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)

    sitzungen: Mapped[list["Sitzung"]] = relationship(
        back_populates="benutzer", cascade="all, delete-orphan"
    )
    push_anmeldungen: Mapped[list["PushAnmeldung"]] = relationship(
        back_populates="benutzer", cascade="all, delete-orphan"
    )
    codes: Mapped[list["Wiederherstellungscode"]] = relationship(
        back_populates="benutzer", cascade="all, delete-orphan"
    )
    oidc: Mapped[list["OidcVerknuepfung"]] = relationship(
        back_populates="benutzer", cascade="all, delete-orphan"
    )


class Kennwortruecksetzung(Base):
    """Ein ausgesprochener Ruecksetz-Link, den noch niemand benutzt hat.

    ⚠️ **Der Schluessel liegt nur als Hash da.** Er steht in einer Mail und
    setzt ein Passwort — das ist ein Passwort, kein Datensatz-Merkmal.
    Dieselbe Regel wie bei der Einladung und den Wiederherstellungscodes.

    ⚠️ **Kurze Gueltigkeit, kuerzer als bei einer Einladung.** Eine Einladung
    wartet auf einen Menschen, der vielleicht erst am Wochenende Zeit hat. Ein
    Ruecksetz-Link entsteht, weil jemand **gerade jetzt** vor der Tuer steht.
    """

    #: ⚠️ **Nicht „kennwortruecksetzung".** Der Passwortzensor im Protokoll
    #: schwaerzt alles hinter „kennwort" — der Tabellenname stand beim Start
    #: als ``kennwort*****`` in der Schema-Zeile, und ein Protokoll, das einen
    #: Tabellennamen verbirgt, kostet bei der Fehlersuche Zeit.
    __tablename__ = "ruecksetzung"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    schluessel_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    laeuft_ab: Mapped[datetime] = mapped_column(UtcDateTime)
    #: Wann er benutzt wurde. ``None`` heisst: noch offen.
    eingeloest: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: Wer den Link machte: ``self`` (selbst angefordert, alle von vor dem Kontenmodul), ``operator`` (der Betreiber
    #: unter Konten, ``angelegt_von``) oder ``server`` (der Notfallbefehl im Container).
    herkunft: Mapped[str] = mapped_column(String(16), default="self", server_default="self")
    angelegt_von: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)


class FruehererName(Base):
    """Ein Benutzername, den ein Konto frueher trug, oder der eines endgueltig entfernten Kontos.

    ⚠️ **Fuer immer belegt** (Entwurf, Entscheidung „Alte Benutzernamen“): Niemand bekommt den Namen eines anderen
    und damit dessen Erwaehnungen oder Erinnerungen. Anmelden geht mit einem frueheren Namen nie.

    ⚠️ **Die Spalte heisst ``konto``, nicht ``benutzer_id``.** ``benutzer.entfernen`` leert jede Tabelle mit
    ``benutzer_id``; diese Zeilen muessen das Entfernen ueberleben (``konto`` wird dann ``""``).
    """

    __tablename__ = "frueherer_name"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    konto: Mapped[str] = mapped_column(String(32), default="", index=True)
    benutzername: Mapped[str] = mapped_column(String(64), index=True)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class PostAusgang(Base):
    """Eine Systemmail in der Outbox des Mailmoduls (``services/post_store``): sofort faellig, dann Versuche nach 1, 5,
    15, 60, 180 Minuten. ``naechster`` leer heisst aufgegeben (bleibt fuer die Seite des Betreibers stehen),
    ``verschickt`` gesetzt heisst draussen. Nur Systemmails, nie die Post der Menschen."""

    __tablename__ = "post_ausgang"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    an: Mapped[str] = mapped_column(String(320))
    betreff: Mapped[str] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text, default="")
    art: Mapped[str] = mapped_column(String(32), default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    naechster: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, index=True)
    versuche: Mapped[int] = mapped_column(Integer, default=0)
    fehler: Mapped[str] = mapped_column(String(500), default="")
    verschickt: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    #: post 1.1.0: die Kopfzeilen des Briefs (JSON, nur ``Content-Language`` und ``List-Unsubscribe``) und sein
    #: Schluessel (``daily:42:2026-11-25``): ein Brief mit einem Schluessel, den die Outbox schon hat, kommt nicht zweimal
    #: hinein. Zeilen von vorher: beide leer.
    kopfzeilen: Mapped[str] = mapped_column(Text, default="", server_default="")
    schluessel: Mapped[str | None] = mapped_column(String(200), nullable=True, default=None, unique=True)


class Passkey(Base):
    """Ein Passkey eines Kontos (Teil 2 des Kontenmoduls, wie in nexdiary und nexpaper). ``credential_id`` eindeutig."""

    __tablename__ = "passkey"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(80), default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)


class Einrichtung(Base):
    """Die Ersteinrichtung ist beansprucht (Kontenmodul, ``Store.claim_setup``): genau eine Zeile je Datenbank. Zwei
    Einrichtungen zugleich, auch aus zwei Prozessen, legen so nie zwei Betreiber an. Im Bestand leer (es gibt Konten,
    die Einrichtung ist ohnehin zu)."""

    __tablename__ = "einrichtung"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Adresswechsel(Base):
    """Eine neue Adresse, die auf ihren Bestaetigungslink wartet (nur mit Systempostausgang). Bis dahin gilt die
    bisherige. Der Schluessel liegt nur als Hash da, wie bei Einladung und Ruecksetz-Link."""

    __tablename__ = "adresswechsel"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), unique=True, index=True
    )
    adresse: Mapped[str] = mapped_column(String(320))
    schluessel_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    laeuft_ab: Mapped[datetime] = mapped_column(UtcDateTime)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Wiederherstellungscode(Base):
    """Der Weg zurueck, wenn das Telefon weg ist.

    Nur als Hash gespeichert. SHA-256 genuegt hier und Argon2 waere falsch
    am Platz: Diese Codes sind 128 Bit Zufall, es gibt nichts zu raten - der
    einzige Zweck des Hashes ist, dass ein gestohlener Datenbestand sie nicht
    verraet.
    """

    __tablename__ = "wiederherstellungscode"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64), index=True)
    verbraucht: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    benutzer: Mapped[Benutzer] = relationship(back_populates="codes")


class Sitzung(Base):
    """Eine Anmeldung.

    ⚠️ **Der Zustand liegt im Server, nicht im Token.** Ein JWT gilt bis zum
    Ablauf, egal was passiert; hier kostet jede Anfrage eine Abfrage und
    bringt dafuer, was zaehlt: "auf allen Geraeten abmelden" wirkt sofort.

    ⚠️ **Im Cookie steht ein Zufallswert, in der Datenbank sein Hash.** Wer die
    Datei liest, bekommt keine gueltigen Sitzungen in die Hand.
    """

    __tablename__ = "sitzung"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    #: ⚠️ Falsch, solange nur das Passwort stimmt. Eine unbestaetigte Sitzung
    #: darf ausschliesslich den zweiten Schritt aufrufen - sonst waere der
    #: zweite Faktor eine Zierde.
    bestaetigt: Mapped[bool] = mapped_column(Boolean, default=False)

    geraet: Mapped[str] = mapped_column(String(200), default="")
    adresse: Mapped[str] = mapped_column(String(64), default="")

    #: ``browser`` oder ``geraet`` (die iPhone-App).
    #: ⚠️ **Ein Gerät ist eine Sitzung, kein eigener Schlüssel.** So steht es
    #: von selbst in der Geräteliste, und „überall abmelden" und das Zurücksetzen
    #: des Passworts trennen es, ohne dass jemand daran denken muss. Die Art
    #: trennt die beiden Türen: Ein Cookie öffnet nur ``browser``, die
    #: Kopfzeile unter ``/api/app/1`` nur ``geraet`` (``deps._sitzung``).
    art: Mapped[str] = mapped_column(String(10), default="browser", server_default="browser")

    #: Wohin Meldungen an dieses Gerät gehen: das Ticket des Push-Relays und der
    #: öffentliche X25519-Schlüssel des Geräts. Leer heißt: keine Meldungen.
    #: ⚠️ **An der Sitzung, damit sie mit dem Gerät gehen.** Trennen, „überall
    #: abmelden" und das Zurücksetzen des Passworts löschen die Zeile.
    #: ⚠️ **Im Klartext, wie ``PushAnmeldung``.** Das Ticket ist ohne den Relay
    #: wertlos, der Schlüssel ohne das Gerät. Ins Protokoll gehört beides nicht,
    #: und eine Sicherung trägt keine Sitzungen (``sicherung._schlank_machen``).
    #: Teil 2 des Kontenmoduls: „Angemeldet bleiben“ (Bestand: ja, mit der Laufzeit von vorher), die Stufe (``full``,
    #: ``setup`` nur den Faktor einrichten, ``codes``), ob ein Anbieter den zweiten Faktor schon prueft.
    merken: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    stufe: Mapped[str] = mapped_column(String(16), default="full", server_default="full")
    anbieter_geprueft: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    push_ticket: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    push_schluessel: Mapped[str] = mapped_column(String(64), default="", server_default="")
    #: geraete 0.2.0 (G68): das Ticket des Push-Relays für die Widgets dieses Geräts (WidgetKit gibt ihnen ein eigenes)
    #: und die Prüfsumme dessen, was sie zeigen, seit sie zuletzt gehört haben (``services/widget_push.py``; leer:
    #: unbekannt). ⚠️ Spalten, keine eigene Tabelle: Eine neue Tabelle sichert beim Update erst die ganze Datenbank.
    widget_ticket: Mapped[str] = mapped_column(String(2000), default="", server_default="")
    widget_gezeigt: Mapped[str] = mapped_column(String(64), default="", server_default="")

    #: Gerätemodul geraete 0.1.0 (``services/geraete_store.py``), nur an Zeilen ``art = geraet`` und ergänzend: eine
    #: Zeile der Vorfassung behält überall ``NULL`` (Art ``ios``, Weg unbekannt, versteht die veröffentlichten Arten,
    #: alle Arten ab Werk). ``geraet_art`` ``ios``/``ipados``/``mac``; Modell, System, App-Version aus ``X-Nex-App``;
    #: ``weg`` ``qr``/``code``/``browser``/``icloud``; ``versteht`` und ``mitteilungen`` als JSON.
    geraet_art: Mapped[str | None] = mapped_column(String(16), default=None, nullable=True)
    modell: Mapped[str | None] = mapped_column(String(64), default=None, nullable=True)
    system: Mapped[str | None] = mapped_column(String(64), default=None, nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(32), default=None, nullable=True)
    weg: Mapped[str | None] = mapped_column(String(16), default=None, nullable=True)
    versteht: Mapped[str | None] = mapped_column(Text, default=None, nullable=True)
    mitteilungen: Mapped[str | None] = mapped_column(Text, default=None, nullable=True)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_gesehen: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    gueltig_bis: Mapped[datetime] = mapped_column(UtcDateTime)

    benutzer: Mapped[Benutzer] = relationship(back_populates="sitzungen")


class AppKopplung(Base):
    """Ein QR-Code oder kurzer Code, mit dem sich die iPhone-App verbindet.

    ⚠️ **Hier liegt kein Gerät und kein Schlüssel.** Der entsteht erst beim
    Abholen; ein ungescannter Code hinterlässt nichts, das etwas öffnet.
    Geheimnis und Code stehen nur als Hash in der Tabelle.
    """

    __tablename__ = "app_kopplung"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    geheimnis_hash: Mapped[str] = mapped_column(String(64))
    code_hash: Mapped[str] = mapped_column(String(64), index=True)
    gilt_bis: Mapped[datetime] = mapped_column(UtcDateTime)
    #: Gesetzt heißt: abgeholt. Eine Kopplung gilt für ein Gerät.
    abgeholt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    geraet: Mapped[str] = mapped_column(String(200), default="")
    #: geraete 0.1.0: die Tabelle der Kopplungen des Moduls (``Store.pairing``, G34 in nexmails Form). ``geraet_id``
    #: ist die Sitzung, die die Kopplung abholte, ``angelegt`` ihr Beginn; Zeilen der Vorfassung behalten ``NULL``.
    geraet_id: Mapped[str | None] = mapped_column(String(32), default=None, nullable=True)
    angelegt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None, nullable=True)


class AppCode(Base):
    """geraete 0.1.0 (G8, G34): der Einmalcode der Anmeldung im Browser (``/app-connect``), fünf Minuten, einmal, in
    nexnotes' Form (``app_codes``). Nur sein Hash steht hier; ``challenge`` ist die PKCE-Probe der App (S256)."""

    __tablename__ = "app_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True)
    state: Mapped[str] = mapped_column(String(200), default="")
    challenge: Mapped[str | None] = mapped_column(String(200), default=None, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None, nullable=True)


class AppGoneSibling(Base):
    """geraete 0.1.5 (G33 neu): wann ein getrenntes Gerät angelegt wurde, das über iCloud kam (``weg = icloud``),
    damit die Grenze „Geschwister je Stunde“ es weiter zählt (``Store.sibling_times``), auch nach einem Neustart. Nur
    Konto und Zeitpunkt; ``geraete_store.aufraeumen`` nimmt Zeilen nach einem Tag. Vorlage ``app_gone_siblings``."""

    __tablename__ = "app_gone_siblings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)


class Aenderung(Base):
    """Was sich geändert hat, für den Offline-Speicher der App.

    ⚠️ **Geschrieben von SQLite-Triggern, nicht von Python**
    (``services/aenderungen.py``). Der Abgleich und die Aufräumwege schreiben
    per ``update()`` und ``delete()`` an der ORM-Schicht vorbei; ein Ereignis
    dort sähe die Hälfte nicht.

    ⚠️ **``AUTOINCREMENT``, also nie eine Nummer zweimal, und je Ziel eine
    Zeile.** SQLite hat genau einen Schreiber, deshalb steht keine kleinere
    Nummer nachträglich auf: Wer bis ``n`` gelesen hat, hat nichts verpasst.
    """

    __tablename__ = "aenderung"
    __table_args__ = (
        Index("ix_aenderung_ziel", "art", "kennung"),
        Index("ix_aenderung_lauf", "benutzer_id", "seq"),
        {"sqlite_autoincrement": True},
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    benutzer_id: Mapped[str] = mapped_column(String(32))
    #: ``nachricht``, ``ordner`` oder ``postfach``.
    art: Mapped[str] = mapped_column(String(10))
    kennung: Mapped[str] = mapped_column(String(40))
    konto_id: Mapped[str] = mapped_column(String(32), default="")
    weg: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Sekunden seit 1970: Was älter als die Frist ist, fällt beim Aufräumen.
    zeit: Mapped[int] = mapped_column(Integer, default=0)


class OidcVerknuepfung(Base):
    """Eine Identitaet bei einem Anbieter, verknuepft mit einem Konto.

    Die Tabelle ``oidc_links`` des Anmeldemoduls, unter dem Namen
    von 0.21: Die alte Fassung liest dieselbe Tabelle, und nach einem Rueckweg
    soll sie ihre Verknuepfungen dort finden.

    ⚠️ **Zugeordnet wird ueber ``(anbieter_id, subject)``, nie ueber die
    Mailadresse.** ``email`` steht nur zur Anzeige da. ``issuer`` ist das
    tatsaechliche ``iss`` des Tokens (bei Entra mit ``common`` der echte
    Mandant); 0.21 sucht daran, die neue Fassung am Anbieter.

    ⚠️ **``anbieter_id`` NULL heisst: von 0.21 angelegt.** Der Start ordnet
    solche Zeilen ihrem Anbieter ueber den Aussteller zu
    (``services/oidc_wanderung``); passt keiner, zaehlen sie nicht.
    """

    __tablename__ = "oidc_verknuepfung"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_oidc_identitaet"),
        Index("uq_oidc_anbieter_subject", "anbieter_id", "subject", unique=True),
        Index("uq_oidc_anbieter_konto", "anbieter_id", "benutzer_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    anbieter_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("oidc_anbieter.id", ondelete="CASCADE"), nullable=True, default=None
    )
    issuer: Mapped[str] = mapped_column(String(255), index=True)
    subject: Mapped[str] = mapped_column(String(255))
    #: Nur noch fuer 0.21, die sie schreibt; ausgewertet wird sie nirgends.
    adresse_bestaetigt: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: Die Adresse, die der Anbieter zuletzt nannte. Nur Anzeige.
    email: Mapped[str] = mapped_column(String(300), default="", server_default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_benutzt: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)

    benutzer: Mapped[Benutzer] = relationship(back_populates="oidc")


class Konto(Base):
    """Ein Postfach.

    ⚠️ **Der Primaerschluessel ist eine uuid4-Zeichenkette**, nicht eine Zahl.
    Er steht damit **vor** dem Einfuegen fest und kann als Zusatzdaten in die
    Verschluesselung der beiden Passwoerter wandern (``konto:<id>:imap_passwort``).
    Ohne das liesse sich ein verschluesseltes Passwort von einem Postfach auf
    ein anderes kopieren, und die Entschluesselung merkte nichts.

    ⚠️ **IMAP und SMTP haben getrennte Benutzernamen.** Bei den meisten
    Anbietern sind sie gleich - bei iCloud nicht: Apple will beim Posteingang
    nur den Namensteil und beim Postausgang die vollstaendige Adresse. Wer hier
    ein Feld spart, kann bei iCloud lesen aber nicht senden, und die
    Fehlermeldung ist in beiden Faellen dieselbe wie bei einem Tippfehler.
    """

    __tablename__ = "konto"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )

    #: ⚠️ **Zwei Namen, zwei Zwecke.** ``anzeigename`` steht in der
    #: Ordnerspalte und in den Listen - er darf „Privat" oder „Arbeit"
    #: heissen. ``absendername`` steht im ``From`` jeder Mail, die hinausgeht,
    #: und den liest der Empfaenger. Ein Feld fuer beides hiess: Wer sein
    #: Postfach in der Spalte „Arbeit" nennt, verschickte Post von „Arbeit".
    anzeigename: Mapped[str] = mapped_column(String(120))

    #: ⚠️ **Abgewiesene Zugangsdaten duerfen nicht stumm bleiben.** Der Takt
    #: versuchte es bis zum 02.09.2026 alle zwei Minuten neu, und niemand
    #: erfuhr davon - aufgefallen, als ein geaendertes iCloud-Passwort einfach
    #: keine neuen Mails mehr brachte. Hier steht 'anmeldung', sobald der
    #: Server die Anmeldung dreimal in Folge ablehnt (seit 0.36.3, siehe
    #: ``services/anmeldewache.py``), und wieder '', sobald sie gelingt. Die
    #: Oberflaeche macht daraus den roten Banner.
    stoerung: Mapped[str] = mapped_column(String(20), default="")
    #: Leer heisst: ``anzeigename`` nehmen. So bleibt es fuer alle, die vor
    #: dieser Trennung eingerichtet haben, wie es war.
    absendername: Mapped[str] = mapped_column(String(120), default="")
    adresse: Mapped[str] = mapped_column(String(320))

    # --- Abwesenheitsnotiz, je Postfach ---------------------------------- #
    #
    # ⚠️ **Je Postfach, nicht je Benutzer.** Die Antwort geht ueber dessen
    # Postausgang und mit dessen Adresse hinaus, und dienstlich schreibt man
    # kaum dasselbe wie privat.
    abwesenheit_aktiv: Mapped[bool] = mapped_column(Boolean, default=False)
    #: ⚠️ **Datum als Zeichenkette (``JJJJ-MM-TT``), nicht als Zeitstempel.**
    #: „Bis einschliesslich den 14." ist eine Aussage ueber einen KALENDERTAG
    #: in der Zeitzone des Betreibers, kein Zeitpunkt. Als UTC-Zeitstempel
    #: gespeichert waere die Notiz je nach Zeitzone einen halben Tag zu frueh
    #: oder zu spaet aus — genau die Sorte Fehler, die erst im Urlaub auffaellt.
    abwesenheit_von: Mapped[str] = mapped_column(String(10), default="")
    #: Leer heisst: laeuft, bis jemand den Schalter umlegt.
    abwesenheit_bis: Mapped[str] = mapped_column(String(10), default="")
    abwesenheit_betreff: Mapped[str] = mapped_column(String(300), default="")
    #: Reiner Text, kein HTML. Eine Abwesenheitsnotiz ist kurz und sachlich,
    #: und formatierte Post an Fremde, die niemand gegenliest, ist eine
    #: Fehlerquelle ohne Gewinn.
    abwesenheit_text: Mapped[str] = mapped_column(Text, default="")

    imap_server: Mapped[str] = mapped_column(String(255))
    imap_port: Mapped[int] = mapped_column(Integer, default=993)
    #: "ssl" oder "starttls"
    imap_sicherheit: Mapped[str] = mapped_column(String(16), default="ssl")
    imap_benutzer: Mapped[str] = mapped_column(String(320))
    imap_passwort: Mapped[str] = mapped_column(Text, default="")

    smtp_server: Mapped[str] = mapped_column(String(255))
    smtp_port: Mapped[int] = mapped_column(Integer, default=587)
    smtp_sicherheit: Mapped[str] = mapped_column(String(16), default="starttls")
    smtp_benutzer: Mapped[str] = mapped_column(String(320))
    smtp_passwort: Mapped[str] = mapped_column(Text, default="")

    #: Leer heisst Passwort. ⚠️ **Der Anmeldeweg gehoert ans Postfach, nicht an
    #: den Anbieter:** Dasselbe Google-Konto laesst sich mit App-Passwort ODER
    #: mit OAuth anbinden, und wer umstellt, soll nicht alles neu eintragen.
    oauth_zugang_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("oauth_zugang.id", ondelete="SET NULL"), default=None
    )

    #: 1 bis 6 - der Punkt in der Liste. Wird zugeteilt, nicht gewaehlt.
    #: Freie Schlagworte, kommagetrennt — „privat,verein".
    #:
    #: ⚠️ **Bewusst eine Spalte statt einer eigenen Tabelle.** Gefiltert wird
    #: in der Oberfläche über eine Handvoll Postfächer; es gibt keine Abfrage,
    #: die nach einem Schlagwort sucht. Eine Nebentabelle brächte hier einen
    #: Verbund und eine Migration und nichts sonst. Wer je nach Schlagwort
    #: suchen will, hat den Punkt erreicht, an dem sich die Tabelle lohnt.
    tags: Mapped[str] = mapped_column(String(255), default="")
    #: Zusaetzliche Absenderadressen als JSON — ``[{"adresse": …, "name": …}]``.
    #:
    #: ⚠️ **Eine Spalte, keine Nebentabelle** — dieselbe Ueberlegung wie oben
    #: bei ``tags``: eine Handvoll je Postfach, und keine Abfrage sucht danach.
    #: Beim Antworten wird in Python ueber die paar Adressen gegangen.
    aliase: Mapped[str] = mapped_column(Text, default="[]")
    farbe: Mapped[int] = mapped_column(Integer, default=1)
    #: Eine gewählte Farbe wie in nextasks: einer der elf Namen (``red`` …
    #: ``gray``) oder ``#rrggbb``. ⚠️ **Leer heißt: ``farbe``** (die sechs
    #: geprüften Töne, automatisch vergeben). ``farbe`` bleibt immer gesetzt,
    #: weil die iPhone-App sie liest (seit 24.11.2026, gewünscht: „Farbwahl wie
    #: nextasks“).
    farbton: Mapped[str] = mapped_column(String(10), default="", server_default="")
    #: Ein Symbol aus der Liste von nextasks (``briefcase``, ``house`` …).
    #: ⚠️ **Leer heißt: kein Symbol, der Punkt bleibt.**
    symbol: Mapped[str] = mapped_column(String(40), default="", server_default="")
    reihenfolge: Mapped[int] = mapped_column(Integer, default=0)
    aktiv: Mapped[bool] = mapped_column(Boolean, default=True)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_geprueft: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    letzter_fehler: Mapped[str] = mapped_column(Text, default="")
    #: ⚠️ **Die Kennung, nicht nur der Satz.** ``letzter_fehler`` traegt den
    #: deutschen Satz des Servers - die Oberflaeche zeigte ihn woertlich, auf
    #: Englisch blieb er deutsch, und das Abzeichen schnitt ihn nach 40
    #: Zeichen ab („abgewie"). Am 02.09.2026 aufgefallen. Der Server benennt
    #: (``Fehlerart``), die Oberflaeche uebersetzt - wie bei OIDC.
    letzter_fehler_art: Mapped[str] = mapped_column(String(30), default="")

    #: Ob dieses Postfach schon einmal vollstaendig abgeglichen wurde.
    #:
    #: ⚠️ **Nur fuer die Benachrichtigungen, und dort unentbehrlich.** Beim
    #: ersten Abgleich ist **jede** Mail neu; ein frisch eingerichtetes
    #: Postfach mit 8.000 Nachrichten meldete sonst „8.000 neue Nachrichten"
    #: — oder, ohne Buendelung, achttausendmal. Die erste Runde setzt die
    #: Marke und meldet nichts.
    #:
    #: ⚠️ **Bestehende Postfaecher fangen ebenfalls bei ``False`` an**, denn
    #: ``_fehlende_spalten`` legt die Spalte mit der Vorgabe an. Sie
    #: verschlucken damit **eine** Runde nach dem Update. Das ist der billige
    #: Fehler von beiden: Andersherum bekaeme jeder beim ersten Start nach dem
    #: Update eine Meldung ueber seinen halben Posteingang.
    erstabgleich_durch: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Der Präfix des persönlichen Namensraums (RFC 2342), wie der Server ihn
    #: nennt: meist leer, bei Dovecot mit ``INBOX.`` (Hetzner Webhosting) genau
    #: das. ⚠️ **Ein Ordner auf oberster Ebene heißt dort ``INBOX.Name``**;
    #: ein blosses ``Name`` weist der Server ab (Issue #12). Gesetzt bei jedem
    #: Lesen der Ordnerliste, leer heißt: keiner oder noch nicht gefragt.
    namensraum: Mapped[str] = mapped_column(String(100), default="", server_default="")

    #: Hält nexmail eine zweite Verbindung offen, um neue Post sofort zu sehen
    #: (IMAP IDLE, ``services/postfachwache.py``)?
    #: ⚠️ **Je Postfach und ab Werk aus.** Alles andere in nexmail kommt mit
    #: einer Verbindung je Postfach aus, und mancher Anbieter wirft darüber
    #: hinaus heraus. Das soll niemanden treffen, der es nicht eingeschaltet
    #: hat. Der Takt läuft in jedem Fall weiter.
    idle_aktiv: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    benutzer: Mapped[Benutzer] = relationship()
    ordner: Mapped[list["Ordner"]] = relationship(
        back_populates="konto", cascade="all, delete-orphan"
    )
    #: Nur zum Anzeigen: Die Kachel in den Einstellungen sagt damit, ob dieses
    #: Postfach ueber Google, ueber Microsoft oder ueber IMAP angebunden ist —
    #: und wie viele Kalender an derselben Zustimmung haengen.
    #: ``selectin``, damit die Kontenliste nicht je Postfach nachfragt.
    oauth_zugang: Mapped["OauthZugang | None"] = relationship(lazy="selectin")


class Ordner(Base):
    """Ein Ordner im Postfach.

    ⚠️ **``uidvalidity`` ist keine Zierde.** Aendert der Server sie, ist die
    gesamte lokale Zuordnung von Nummern zu Nachrichten wertlos und der Ordner
    muss neu geholt werden. Das ist der Fall, den fast jeder Eigenbau
    uebersieht - deshalb steht die Spalte hier, bevor die erste Nachricht
    geholt wird.

    Zahl als Primaerschluessel: Hiervon gibt es spaeter viele, und es steckt
    kein Geheimnis darin.
    """

    __tablename__ = "ordner"
    __table_args__ = (UniqueConstraint("konto_id", "pfad", name="uq_ordner_pfad"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    konto_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("konto.id", ondelete="CASCADE"), index=True
    )

    #: Der Pfad, wie der Server ihn nennt - "INBOX", "Sent Messages", "Haus/Rechnungen".
    pfad: Mapped[str] = mapped_column(String(512))
    #: Was in der Oberflaeche steht - der letzte Teil des Pfades.
    name: Mapped[str] = mapped_column(String(255))
    #: posteingang | gesendet | entwuerfe | archiv | junk | papierkorb | eigen
    #:
    #: ⚠️ **Das ist die GELTENDE Rolle, und alle lesen nur sie.** Sie entsteht
    #: aus den beiden Spalten darunter (``konten.rollen_setzen``): Was ein
    #: Mensch zugewiesen hat, schlaegt die Erkennung.
    rolle: Mapped[str] = mapped_column(String(16), default="eigen")
    #: Was Server und Namensliste sagen. Wird bei jedem Ordnerlesen neu
    #: gesetzt. Leer heisst: Zeile von vor dieser Spalte, dann gilt ``rolle``.
    rolle_erkannt: Mapped[str] = mapped_column(String(16), default="")
    #: Was ein Mensch zugewiesen hat, ``eigen`` eingeschlossen („das ist KEIN
    #: Papierkorb"). Leer heisst: selbst erkennen. ⚠️ Das Ordnerlesen fasst
    #: diese Spalte nie an; sonst waere die Zuweisung nach dem naechsten
    #: angelegten Ordner wieder weg.
    rolle_von_hand: Mapped[str] = mapped_column(String(16), default="")

    abonniert: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Ob der Ordner Nachrichten aufnehmen kann. Manche Server haben reine
    #: Zwischenknoten ("\Noselect"), die nur Unterordner tragen.
    waehlbar: Mapped[bool] = mapped_column(Boolean, default=True)

    uidvalidity: Mapped[int] = mapped_column(Integer, default=0)
    hoechste_uid: Mapped[int] = mapped_column(Integer, default=0)
    anzahl: Mapped[int] = mapped_column(Integer, default=0)
    ungelesen: Mapped[int] = mapped_column(Integer, default=0)
    #: Ob die Wichtigkeit des Bestands einmal nachgezogen wurde. Die Spalte
    #: ``wichtigkeit`` kam nach den ersten Abgleichen dazu — alle Zeilen davor
    #: standen auf „normal", waehrend identische neue Mails ihr „!" bekamen.
    #: Der Abgleich holt die Kopfzeilen dafuer **einmal** fuer die juengsten
    #: Nachrichten nach (dasselbe Fenster wie die Flags) und setzt dann diesen
    #: Merker; aeltere heilt das Oeffnen der Mail.
    wichtigkeit_nachgezogen: Mapped[bool] = mapped_column(Boolean, default=False)

    konto: Mapped[Konto] = relationship(back_populates="ordner")


class Nachricht(Base):
    """Eine Nachricht.

    ⚠️ **Kopfdaten immer, Texte auf Abruf.** ``koerper_text`` und
    ``koerper_html`` sind leer, bis jemand die Nachricht oeffnet. Wer beim
    ersten Abgleich alles holt, wartet bei vierzigtausend Mails Stunden und
    hat danach Gigabyte auf der Platte - gemessen sind Kopfdaten rund fuenf
    Kilobyte je Nachricht, bereinigtes HTML von Newslettern gern das
    Zwanzigfache.

    ⚠️ **``uid`` gilt nur zusammen mit der ``uidvalidity`` des Ordners.**
    Aendert der Server sie, ist die Zuordnung wertlos - siehe Ordner.
    """

    __tablename__ = "nachricht"
    __table_args__ = (
        UniqueConstraint("ordner_id", "uid", name="uq_nachricht_uid"),
        Index("ix_nachricht_liste", "ordner_id", "datum"),
        # ⚠️ Teilindex fuer die Ungelesen-Zaehler. Gemessen: ohne ihn 12,8 ms
        # je Ordner, mit ihm 0,05 ms - bei 120 Ordnern der Unterschied
        # zwischen fluessig und sekundenlang blockiert.
        Index("ix_nachricht_ungelesen", "ordner_id", sqlite_where=text("gelesen = 0")),
        # ⚠️ **Der Ordnerbaum, und der Teilindex darueber traegt ihn
        # nicht.** ``routers/konten.py`` zaehlt je Postfach Gesamtzahl UND
        # Ungelesene in einer Gruppenabfrage, eingeschraenkt auf ``konto_id``.
        # Damit ist ``ix_nachricht_ungelesen`` aussen vor (er steht allein auf
        # ``ordner_id``), und SQLite laeuft ueber ``ix_nachricht_konto_id`` samt
        # einem TEMP B-TREE fuer die Gruppierung. Gemessen am 03.09.2026 bei
        # 250.000 Nachrichten: 373,6 ms fuer den ganzen Baum. Mit diesem
        # Deckindex 36,1 ms, Plan ``SEARCH ... USING COVERING INDEX``, und die
        # Datenbank waechst um 6,1 Prozent.
        #
        # ⚠️ **Die reine Ungelesen-Zaehlung ueber ``ordner_id`` (5,6 ms) war eine
        # andere Abfrage.** Die Gesamtzahl kam spaeter dazu und hat den Teilindex
        # ausgeschlossen.
        # Der Baum wird nach jedem Handgriff geholt, nicht nur beim Start.
        Index("ix_nachricht_zaehlen", "konto_id", "ordner_id", "gelesen"),
        # ⚠️ **Die Ansicht, die jeder nach der Anmeldung zuerst sieht.**
        # „Alle Posteingaenge" schraenkt auf ``benutzer_id`` ein und sortiert
        # nach ``datum``; ``ix_nachricht_liste`` ist ``(ordner_id, datum)`` und
        # taugt nur fuer EINEN Ordner. Ohne diesen Index sortiert SQLite den
        # ganzen Bestand des Benutzers, um 60 Zeilen zu zeigen: gemessen
        # 1.145 ms bei 250.000 Nachrichten, mit ihm 0,7 ms. Er traegt auch den
        # Merkpunkt beim Weiterblaettern und den Filter „markiert" ueber alle
        # Postfaecher.
        Index("ix_nachricht_zeitachse", "benutzer_id", "datum"),
        # ⚠️ **Aufgaben und Wiedervorlage finden ihre Mail hierueber.**
        # Beide zeigen mit der ``message_id`` auf die Nachricht, weil eine
        # Zeilennummer den naechsten Abgleich nicht ueberlebt (siehe Aufgabe).
        # Auf ``nachricht`` hatte die Spalte keinen Index, also wurde je Eintrag
        # der halbe Bestand abgesucht: gemessen 180 ms je Aufgabe bei 250.000
        # Nachrichten, bei zwanzig Aufgaben 3,5 s. Der teuerste Fall ist die
        # verwaiste Aufgabe, weil dann alles abgesucht wird, ohne etwas zu
        # finden.
        Index("ix_nachricht_message_id", "benutzer_id", "message_id"),
        # ⚠️ **Die Strangzuordnung beim Abgleich, je geholter Mail eine Frage**
        # (``services/straenge.py``, Issue #9). Seit es ``ix_nachricht_zeitachse``
        # gibt, nahm SQLite ihn auch für den Rückfall über den Betreff, weil er
        # ``ORDER BY datum`` trägt: ``datum >= Mail - 30 Tage`` hat kein oberes
        # Ende, also las es beim Nachholen alter Post fast den ganzen Bestand
        # des Benutzers, je Mail. Gemessen bei 20.000 Nachrichten: 14,7 ms statt
        # 0,4 ms, linear mit dem Bestand. Die Antwortkette suchte über
        # ``thread_key`` ohne passenden Index und kostete 16,8 ms. nexmail ruft
        # nie ``ANALYZE`` auf; ohne Statistik nimmt SQLite den Index mit den
        # meisten Gleichheiten, und das sind diese beiden.
        Index("ix_nachricht_betreff", "konto_id", "betreff_kern", "datum"),
        Index("ix_nachricht_strang", "benutzer_id", "thread_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    konto_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("konto.id", ondelete="CASCADE"), index=True
    )
    ordner_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ordner.id", ondelete="CASCADE"), index=True
    )

    uid: Mapped[int] = mapped_column(Integer)
    message_id: Mapped[str] = mapped_column(String(500), default="")
    #: Woran zwei Nachrichten als zusammengehoerig erkannt werden. Wird
    #: mitgeschrieben, obwohl v1 flach anzeigt - spaeter waere es eine
    #: Wanderung ueber Hunderttausende Zeilen.
    thread_key: Mapped[str] = mapped_column(String(500), default="", index=True)
    #: ``References`` und ``In-Reply-To``, durch Leerzeichen getrennt.
    #: Gebraucht, um Straenge nachtraeglich neu aufbauen zu koennen — ohne die
    #: Kopfzeilen muesste dafuer jede Mail neu vom Server geholt werden.
    referenzen: Mapped[str] = mapped_column(Text, default="")
    #: Der Betreff ohne „Re:", „AW:", „Fwd:" — klein geschrieben. Der Rueckfall,
    #: wenn eine Mail keine Antwortkette mitbringt.
    betreff_kern: Mapped[str] = mapped_column(String(500), default="", index=True)

    von_name: Mapped[str] = mapped_column(String(320), default="")
    von_adresse: Mapped[str] = mapped_column(String(320), default="", index=True)
    an_json: Mapped[str] = mapped_column(Text, default="[]")
    kopie_json: Mapped[str] = mapped_column(Text, default="[]")

    betreff: Mapped[str] = mapped_column(Text, default="")
    datum: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: Wann diese Zeile in diesen Ordner gekommen ist — beim Abgleich gesetzt.
    #: ⚠️ **Das ist die Verweildauer-Uhr des Aufraeumens.** ``datum`` ist das
    #: Absendedatum aus der ``Date``-Kopfzeile; wer den Papierkorb daran
    #: bemisst, loescht eine heute weggeworfene Januar-Mail sofort und
    #: endgueltig. Verschieben legt beim naechsten Abgleich eine neue Zeile an
    #: (siehe ``handeln.verschieben``) — die Uhr startet damit von selbst neu.
    #: Zeilen von vor dieser Spalte fuellt der Start einmalig auf „jetzt"
    #: (``main.lebenslauf``), die Rueckholfrist beginnt fuer sie also neu —
    #: die sichere Richtung.
    angekommen: Mapped[datetime | None] = mapped_column(UtcDateTime, default=utcnow)
    groesse: Mapped[int] = mapped_column(Integer, default=0)

    gelesen: Mapped[bool] = mapped_column(Boolean, default=False)
    markiert: Mapped[bool] = mapped_column(Boolean, default=False)
    beantwortet: Mapped[bool] = mapped_column(Boolean, default=False)
    #: JSON-Liste der Schlagwort-Atome (IMAP-Keywords) dieser Nachricht.
    #: ⚠️ **Die Wahrheit liegt auf dem Server** — hier steht nur, was der
    #: Abgleich zuletzt gesehen hat. Gesetzt und entfernt wird deshalb immer
    #: erst per STORE beim Anbieter, dann hier (siehe services/schlagworte.py).
    schlagworte: Mapped[str] = mapped_column(Text, default="[]")
    hat_anhang: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Traegt die Mail einen ``text/calendar``-Teil? Aus ``BODYSTRUCTURE``
    #: abgelesen, ohne den Koerper zu holen.
    #:
    #: ⚠️ **Ohne diese Spalte muesste der Abgleich jede Mail herunterladen**,
    #: nur um nachzusehen, ob eine Antwort auf eine Einladung darin steckt.
    hat_kalender: Mapped[bool] = mapped_column(Boolean, default=False)
    #: ``hoch`` | ``normal`` | ``niedrig`` — beim Abgleich aus den Kopfzeilen
    #: ``Importance`` und ``X-Priority`` gedeutet, weil Absender mal die eine,
    #: mal die andere schreiben. Gespeichert wird das Ergebnis, nicht die
    #: Kopfzeile: Die Liste soll nicht bei jeder Zeile deuten muessen.
    wichtigkeit: Mapped[str] = mapped_column(String(10), default="normal")

    #: Die Absenderpruefung des empfangenden Servers, aus der **obersten**
    #: ``Authentication-Results``-Zeile (``services/absenderpruefung.py``):
    #: wer geprueft hat (``authserv-id``) und ob DMARC fuer die Absenderdomain
    #: bestanden ist. Daran haengt das Markenlogo (BIMI): Eine gefaelschte
    #: Mail bekommt nie das Logo der Firma, deren Namen sie traegt.
    #: ⚠️ **Leer bei allem, was vor 0.20.0 abgeglichen wurde.** Diese Mails
    #: bekommen kein Logo; nachgeholt wird die Zeile nicht.
    pruefer: Mapped[str] = mapped_column(String(255), default="")
    dmarc_bestanden: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Wie man sich von dieser Liste abmeldet, als JSON aus ``List-Unsubscribe``
    #: (``services/abbestellen.py``). Leer heißt: keine Angabe.
    #: ⚠️ **Gesetzt beim Holen des Körpers**, nicht beim Abgleich: Gebraucht
    #: wird es nur an einer offenen Mail. Schon früher geöffnete Mails bekommen
    #: es nicht nachträglich; das hieße, beim Öffnen wieder den Mailserver zu
    #: fragen, und der nächste Newsletter trägt es ohnehin.
    abbestellen: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Wann die Abmeldung hinausging. Ein zweites Mal wird nicht gefragt.
    abbestellt_am: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    anreisser: Mapped[str] = mapped_column(Text, default="")
    koerper_text: Mapped[str] = mapped_column(Text, default="")
    #: Bereits bereinigt und mit ausgeklinkten Bildern.
    koerper_html: Mapped[str] = mapped_column(Text, default="")
    #: Wie viele Bilder ausgeklinkt wurden - die Oberflaeche zeigt danach den
    #: Hinweis, und ohne diese Zahl muesste sie im HTML suchen.
    geblockte_bilder: Mapped[int] = mapped_column(Integer, default=0)
    koerper_geholt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    ordner: Mapped["Ordner"] = relationship()
    anhaenge: Mapped[list["Anhang"]] = relationship(
        back_populates="nachricht", cascade="all, delete-orphan"
    )


class Anhang(Base):
    """Ein Anhang.

    ⚠️ **Der Inhalt liegt auf der Platte, nicht in der Datenbank** - unter
    ``/data/blobs/<sha256>``. Nach Pruefsumme benannt: Dieselbe Datei in zehn
    Mails liegt einmal da. Und eine SQLite-Datei, die Anhaenge traegt, ist
    nicht mehr zu sichern.
    """

    __tablename__ = "anhang"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nachricht_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("nachricht.id", ondelete="CASCADE"), index=True
    )

    teil_id: Mapped[str] = mapped_column(String(32), default="1")
    dateiname: Mapped[str] = mapped_column(String(400), default="")
    mime: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    groesse: Mapped[int] = mapped_column(Integer, default=0)
    #: Bei Inline-Bildern der Wert aus Content-ID.
    cid: Mapped[str] = mapped_column(String(300), default="")
    #: Leer, solange der Inhalt noch nicht auf der Platte liegt.
    blob_hash: Mapped[str] = mapped_column(String(64), default="", index=True)

    nachricht: Mapped[Nachricht] = relationship(back_populates="anhaenge")


class Ausgang(Base):
    """Eine Nachricht, die hinaus soll.

    ⚠️ **Die Warteschlange ueberlebt einen Neustart.** Ohne sie waere eine
    Mail, die beim Senden auf einen Netzwackler trifft, einfach weg - und der
    Absender merkt es erst, wenn jemand nachfragt. Die fertigen Bytes liegen
    unter ``/data/ausgang/<id>.eml``, nicht in der Datenbank: Ein Anhang von
    zehn Megabyte hat in einer SQLite-Datei nichts verloren.
    """

    __tablename__ = "ausgang"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    konto_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("konto.id", ondelete="CASCADE"), index=True
    )

    #: wartet | unterwegs | gesendet | gescheitert
    stand: Mapped[str] = mapped_column(String(16), default="wartet", index=True)

    an_json: Mapped[str] = mapped_column(Text, default="[]")
    betreff: Mapped[str] = mapped_column(Text, default="")
    message_id: Mapped[str] = mapped_column(String(500), default="")

    versuche: Mapped[int] = mapped_column(Integer, default=0)
    letzter_fehler: Mapped[str] = mapped_column(Text, default="")

    #: Fruehestens ab wann gesendet wird, in UTC. Leer heisst: sofort.
    #: ⚠️ Der Zeitpunkt haelt den Eintrag nur zurueck, er stoesst nichts an -
    #: hinausgeschoben wird er von den faelligen Laeufen der Warteschlange.
    senden_ab: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    gesendet: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    konto: Mapped["Konto"] = relationship()


class Einstellung(Base):
    """Was der Betreiber in der Oberflaeche pflegt.

    Schluessel-Wert statt Spalten: Eine neue Einstellung soll keine
    Schemaaenderung sein. Werte sind Text; wer eine Zahl will, wandelt sie
    beim Lesen um.
    """

    __tablename__ = "einstellung"

    schluessel: Mapped[str] = mapped_column(String(64), primary_key=True)
    wert: Mapped[str] = mapped_column(Text, default="")


class Geheimnis(Base):
    """Interne Schluessel - derzeit genau einer: der verpackte DEK.

    Bewusst eine eigene Tabelle und nicht ``einstellung``: Was hier steht,
    gehoert nicht dem Betreiber und darf nie in einer Einstellungsseite
    auftauchen.
    """

    __tablename__ = "geheimnis"

    schluessel: Mapped[str] = mapped_column(String(64), primary_key=True)
    wert: Mapped[str] = mapped_column(Text)


class Adressbuch(Base):
    """Ein Adressbuch — lokal oder bei einem Anbieter.

    ⚠️ **Ein Buch ist keine Gruppe.** Gruppen (``Kontaktgruppe``) sind quer:
    Ein Mensch kann in „Familie" und in „Verein" stehen. Ein Buch ist, **wo er
    liegt** — davon genau eines. Wer beides vermengt, macht „löschen"
    mehrdeutig: mal lokal, mal beim Anbieter, und man sieht es dem Eintrag
    nicht an.

    ⚠️ **CardDAV-förmig von Anfang an**, dasselbe Muster wie ``Kalender``:
    ``art`` leer heisst „lebt nur hier". Sonst trägt die Zeile Adresse,
    Zugangsdaten und ``ctag``. So wird aus „diesem Buch eine Adresse geben"
    später eine Zeile und keine Umstellung.

    ⚠️ **Jeder Benutzer hat mindestens eines**, angelegt beim Start
    (``buecher_nachgetragen``). Ein Kontakt ohne Buch waere ein Kontakt, den
    die Spalte links nicht zeigen kann.
    """

    __tablename__ = "adressbuch"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    farbe: Mapped[int] = mapped_column(Integer, default=1)
    sichtbar: Mapped[bool] = mapped_column(Boolean, default=True)
    reihenfolge: Mapped[int] = mapped_column(Integer, default=0)
    #: ⚠️ **Das eine Buch, das nicht wegkann.** Es haelt die Kontakte, die nur
    #: hier leben, und die aufgeschnappten. Ohne es haette ein geloeschtes
    #: Buch heimatlose Kontakte hinterlassen.
    ist_lokal: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Leer = lebt nur hier. Sonst ``carddav``.
    art: Mapped[str] = mapped_column(String(16), default="")
    herkunft: Mapped[str] = mapped_column(String(120), default="")
    url: Mapped[str] = mapped_column(Text, default="")
    benutzer_name: Mapped[str] = mapped_column(String(320), default="")
    passwort: Mapped[str] = mapped_column(Text, default="")
    oauth_zugang_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("oauth_zugang.id", ondelete="SET NULL"), default=None
    )
    ctag: Mapped[str] = mapped_column(String(255), default="")
    sync_token: Mapped[str] = mapped_column(Text, default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_geprueft: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: ⚠️ **Je Buch, nicht als Banner.** Bei vier verbundenen Buechern sagt
    #: „Abgleich fehlgeschlagen" oben nicht, welches klemmt. Dieselbe Lehre
    #: wie beim Kalender.
    letzter_fehler: Mapped[str] = mapped_column(Text, default="")
    #: Ein Buch von nexfolk, per „Verbinden“ geholt (Modul verbinden, V18): das Konto der Verbindung. Angemeldet wird
    #: dann mit ihrem Token statt mit Benutzer und Passwort. Leer: Zugang wie bisher.
    ueber: Mapped[str] = mapped_column(String(64), default="")


class Kontakt(Base):
    """Ein Eintrag im Adressbuch.

    ⚠️ **Die Adresse ist der Schluessel, nicht der Name, wenn es eine gibt.**
    Menschen heissen mehrfach gleich und aendern ihren Namen; die Adresse ist
    das, woran eine Mail haengt. Deshalb ist sie je Benutzer eindeutig - sonst
    sammelt das Einsammeln aus Gesendet denselben Menschen zehnmal ein.

    ⚠️ **Seit dem 05.09.2026 darf sie fehlen.** Mit CardDAV ist nexmail der
    zweite Client einer Kontaktliste, und eine Kontaktliste hat Menschen ohne
    E-Mail-Adresse: die Nummer der Werkstatt, die Oma ohne Postfach. Leer
    heisst „keine", wie ueberall in diesem Modell. Die Eindeutigkeit gilt nur
    fuer gefuellte Adressen (Teilindex ``uq_kontakt_adresse``); anschreiben
    lassen sich solche Eintraege nicht, Vorschlaege und Gruppen lassen sie aus.
    Wenigstens Name, Adresse, Nummer oder Firma muss ein Kontakt tragen, sonst
    steht eine leere Zeile im Buch, die niemand wiederfindet.

    ``quelle`` unterscheidet, was von Hand gepflegt wurde und was nexmail
    selbst aufgeschnappt hat. Ohne diese Spalte kann man Aufgeschnapptes nie
    wieder in einem Zug loswerden - und ein Adressbuch, das man nicht
    aufraeumen kann, benutzt niemand.
    """

    __tablename__ = "kontakt"
    __table_args__ = (
        # ⚠️ **Ein Teilindex, keine Tabellenbedingung.** SQLite kann eine
        # Tabellenbedingung nie mehr loeschen, einen Index schon. Die alte
        # ``UNIQUE (benutzer_id, adresse)`` hebt ``db._kontakt_umbauen`` beim
        # Start in diesen Index; leere Adressen bleiben draussen.
        Index(
            "uq_kontakt_adresse",
            "benutzer_id",
            "adresse",
            unique=True,
            sqlite_where=text("adresse <> ''"),
        ),
        Index("ix_kontakt_name", "benutzer_id", "name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)

    #: Der Anzeigename (``FN``): „Vorname Nachname", bei einem Firmen-Kontakt
    #: die Firma. Abgeleitet, nicht eingegeben — die Maske fragt seit dem
    #: Felder-Schritt (11.09.2026) Vor- und Nachname getrennt, wie Apple.
    name: Mapped[str] = mapped_column(String(320), default="")
    vorname: Mapped[str] = mapped_column(String(160), default="")
    nachname: Mapped[str] = mapped_column(String(160), default="")
    spitzname: Mapped[str] = mapped_column(String(160), default="")
    #: Immer kleingeschrieben abgelegt. Mail-Adressen sind im Domaenenteil
    #: ohnehin gleichbedeutend, und ein Adressbuch mit "Max@" und "max@"
    #: nebeneinander ist kaputt. Leer heisst: keine.
    #: ⚠️ **Die bevorzugte aus ``adressen``**, abgeleitet beim Schreiben. Die
    #: Spalte bleibt, weil Eindeutigkeit, Vorschlaege und Gruppen an ihr
    #: haengen; die Liste traegt alle mit Art und Beschriftung.
    adresse: Mapped[str] = mapped_column(String(320), default="")
    firma: Mapped[str] = mapped_column(String(320), default="")
    abteilung: Mapped[str] = mapped_column(String(160), default="")
    #: Die Position („Leitung"), vCard ``TITLE``.
    titel: Mapped[str] = mapped_column(String(160), default="")
    #: Die bevorzugte aus ``nummern``, abgeleitet wie ``adresse``.
    telefon: Mapped[str] = mapped_column(String(120), default="")
    #: ``JJJJ-MM-TT``; ohne Jahr ``--MM-TT``, wie Apple es haelt. Text, nicht
    #: Datum: Ein Geburtstag ist ein Kalendertag ohne Zone.
    geburtstag: Mapped[str] = mapped_column(String(32), default="")
    webseite: Mapped[str] = mapped_column(String(320), default="")
    notiz: Mapped[str] = mapped_column(Text, default="")
    #: --- Die Listen, als JSON ------------------------------------------- #
    #: Je Eintrag Nummer/Adresse, ``art`` (cell, home, work, …), eigene
    #: ``beschriftung`` und ``bevorzugt``; Anschriften mit ihren sieben
    #: Teilen. Eine Spalte, keine Nebentabelle — dieselbe Ueberlegung wie bei
    #: ``konto.aliase``: eine Handvoll je Kontakt, gesucht wird mit LIKE ueber
    #: den Text, und Kontakte sind Hunderte, nicht Hunderttausende.
    nummern: Mapped[str] = mapped_column(Text, default="[]")
    adressen: Mapped[str] = mapped_column(Text, default="[]")
    anschriften: Mapped[str] = mapped_column(Text, default="[]")

    #: ``hand`` oder ``gesammelt``.
    #: In welchem Buch er liegt. ⚠️ **Nie leer** — ``buecher_nachgetragen``
    #: sorgt beim Start dafuer, und neue Kontakte bekommen das lokale Buch.
    adressbuch_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("adressbuch.id", ondelete="CASCADE"), index=True, default=None
    )

    #: --- Was von einem Anbieter kommt ------------------------------------ #
    #: Die Kennung der Karte beim Anbieter.
    uid: Mapped[str] = mapped_column(String(255), default="", index=True)
    #: Der Pfad der Karte. Verglichen wird ueber ``carddav.ortsschluessel`` —
    #: dieselbe Falle wie bei Google und ``%40`` im Kalender.
    href: Mapped[str] = mapped_column(Text, default="")
    etag: Mapped[str] = mapped_column(String(255), default="")
    #: ⚠️ **Die Rückfahrkarte, und sie ist kein Beiwerk.** Eine vCard von
    #: iCloud traegt Foto, Geburtstag, mehrere Anschriften und ein Dutzend
    #: ``X-APPLE-…``. nexmail kennt acht Felder. Wer beim Zurueckschreiben nur
    #: die ausgibt, die er kennt, loescht dem Besitzer den Rest — und merkt es
    #: erst, wenn das Foto weg ist. Dieselbe Ueberlegung wie ``termin.roh``
    #: und wie mboxrd bei der Post: Das Format muss verlustfrei durch nexmail
    #: hindurchgehen.
    roh: Mapped[str] = mapped_column(Text, default="")
    #: Wartet auf das Hochschieben. Bleibt in Lieferung 1 immer False —
    #: geschrieben wird noch nicht.
    schmutzig: Mapped[bool] = mapped_column(Boolean, default=False)

    quelle: Mapped[str] = mapped_column(String(16), default="hand")
    #: Wie oft an diese Adresse geschrieben wurde - die Reihenfolge der
    #: Vorschlaege beim Tippen haengt daran.
    verwendet: Mapped[int] = mapped_column(Integer, default=0)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Kontaktgruppe(Base):
    """Ein Verteiler im Adressbuch - ein Eingabehelfer, kein Mailbegriff.

    Wer eine Gruppe beim Adressieren auswaehlt, bekommt ihre Mitglieder als
    einzelne Empfaenger eingesetzt. In der Mail selbst stehen nur die
    Einzeladressen; der Server, der Empfaenger und jedes andere Programm
    sehen von der Gruppe nichts.

    ⚠️ **Loeschen einer Gruppe loescht keine Kontakte** - nur die
    Zuordnungen. Die Gruppe besitzt ihre Mitglieder nicht, sie zeigt auf sie.
    """

    __tablename__ = "kontaktgruppe"
    #: Exakt-gleiche Namen faengt schon die Datenbank; gleich bis auf
    #: Gross/klein prueft der Dienst - dieselbe Regel wie bei den
    #: Postfach-Schlagworten: "Privat" und "privat" waeren zwei Eintraege,
    #: die gleich aussehen und Verschiedenes meinen.
    __table_args__ = (UniqueConstraint("benutzer_id", "name", name="uq_kontaktgruppe_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(200))
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class KontaktgruppeMitglied(Base):
    """Die Zuordnung Kontakt zu Gruppe - ein Kontakt darf in mehreren stehen.

    ⚠️ **``benutzer_id`` steht hier bewusst noch einmal**, obwohl sie ueber
    die Gruppe herleitbar waere: ``benutzer.entfernen`` leert jede Tabelle
    mit dieser Spalte ueber die Modelle - eine Tabelle ohne sie bliebe beim
    Loeschen eines Benutzers liegen. Siehe den Kopf dieser Datei.
    """

    __tablename__ = "kontaktgruppe_mitglied"
    __table_args__ = (
        # Zweimal eintragen ist ein Verklicken, kein zweites Mitglied.
        UniqueConstraint("gruppe_id", "kontakt_id", name="uq_gruppe_mitglied"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    gruppe_id: Mapped[int] = mapped_column(Integer, index=True)
    kontakt_id: Mapped[int] = mapped_column(Integer, index=True)


class Regel(Base):
    """Eine Regel: Wenn etwas zutrifft, tu etwas.

    ⚠️ **Die Reihenfolge ist Teil der Bedeutung.** Regeln laufen von oben nach
    unten; eine Regel mit ``stopp`` beendet den Lauf. Ohne feste Reihenfolge
    haengt das Ergebnis davon ab, wie die Datenbank die Zeilen zurueckgibt -
    und das aendert sich, ohne dass jemand etwas anfasst.

    Bedingungen und Aktionen stehen als JSON. Das ist bewusst: Eine neue
    Bedingungsart soll keine Schemaaenderung sein, und die Zahl der Regeln
    liegt bei einer Handvoll je Benutzer, nicht bei Tausenden.
    """

    __tablename__ = "regel"
    __table_args__ = (Index("ix_regel_reihenfolge", "benutzer_id", "reihenfolge"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    #: Leer heisst: gilt fuer alle Postfaecher dieses Benutzers.
    konto_id: Mapped[str] = mapped_column(String(32), default="")

    name: Mapped[str] = mapped_column(String(200), default="")
    aktiv: Mapped[bool] = mapped_column(Boolean, default=True)
    reihenfolge: Mapped[int] = mapped_column(Integer, default=0)

    #: "und" oder "oder" - wie die Bedingungen zusammenhaengen.
    verknuepfung: Mapped[str] = mapped_column(String(8), default="und")
    #: [{"feld": "von", "vergleich": "enthaelt", "wert": "…"}, …]
    bedingungen_json: Mapped[str] = mapped_column(Text, default="[]")
    #: [{"art": "verschieben", "wert": "12"}, …]
    aktionen_json: Mapped[str] = mapped_column(Text, default="[]")

    #: ⚠️ Nach dieser Regel keine weiteren mehr. Ohne das laeuft eine
    #: Nachricht durch alle Regeln und wird von der letzten wieder
    #: weggeschoben - der haeufigste Grund fuer "meine Regeln tun nichts".
    stopp: Mapped[bool] = mapped_column(Boolean, default=False)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Signatur(Base):
    """Ein Textbaustein unter der eigenen Post.

    ⚠️ **Je Postfach, nicht je Benutzer.** Wer geschaeftlich und privat aus
    derselben Anwendung schreibt, will nicht die Firmenanschrift unter der
    Mail an die Familie.
    """

    __tablename__ = "signatur"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    #: Leer heisst: fuer jedes Postfach ohne eigene Signatur.
    konto_id: Mapped[str] = mapped_column(String(32), default="", index=True)

    name: Mapped[str] = mapped_column(String(200), default="")
    #: Bereits bereinigt - dieselbe Bereinigung wie beim Senden.
    html: Mapped[str] = mapped_column(Text, default="")
    #: Wird bei einer neuen Nachricht von selbst eingesetzt.
    standard: Mapped[bool] = mapped_column(Boolean, default=False)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Textvorlage(Base):
    """Ein wiederkehrender Antwortbaustein fuer das Verfassen-Fenster.

    ⚠️ **Der Name ist je Benutzer einmalig** — er ist das, was im
    Vorlagen-Menue steht. Zwei gleichnamige Eintraege saehen dort identisch
    aus, und welcher eingefuegt wird, entschiede der Zufall.

    ⚠️ **Der Inhalt ist bereits bereinigt** — dieselbe Bereinigung wie beim
    Senden, wie bei den Signaturen. Er landet wortwoertlich im Editor und
    geht von dort denselben Weg hinaus wie jede Mail.
    """

    __tablename__ = "textvorlage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)

    name: Mapped[str] = mapped_column(String(200), default="")
    inhalt_html: Mapped[str] = mapped_column(Text, default="")
    #: Die Reihenfolge im Vorlagen-Menue — zum Ziehen, wie bei den Aufgaben.
    reihenfolge: Mapped[int] = mapped_column(Integer, default=0)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Einladung(Base):
    """Eine ausgesprochene Einladung, die noch niemand angenommen hat.

    ⚠️ **Der Schluessel liegt nur als Hash da.** Er steht in einer Mail und
    oeffnet ein Konto — das ist ein Passwort, kein Datensatz-Merkmal. Wer die
    Datenbank liest, darf damit nichts anfangen koennen. Dieselbe Regel wie
    bei den Wiederherstellungscodes.

    ⚠️ **Seit dem Kontenmodul legt der Betreiber keinen Benutzernamen mehr fest**; ``benutzername`` bleibt dann
    leer, und der Eingeladene waehlt ihn selbst. Offene Einladungen von vorher behalten ihren Namen als Vorbelegung
    (Entwurf, „Bestand“ Regel 7). ``adresse`` ist freiwillig geworden.
    """

    __tablename__ = "einladung"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    schluessel_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    benutzername: Mapped[str] = mapped_column(String(64), default="")
    anzeigename: Mapped[str] = mapped_column(String(120), default="")
    #: Wohin die Einladung ging; leer, wenn der Betreiber den Link selbst weitergibt.
    adresse: Mapped[str] = mapped_column(String(320), default="")
    #: Ob der Link per Mail an ``adresse`` ging: Wer ihn dort oeffnet, hat die Adresse bewiesen
    #: (``accept_invite(..., proven=True)``). ⚠️ **Vorgabe in der Tabelle: ja**, denn vor dem Kontenmodul ging jede
    #: Einladung per Mail hinaus (Adresse und Versand waren Pflicht).
    gemailt: Mapped[bool] = mapped_column(Boolean, default=False, server_default="1")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    laeuft_ab: Mapped[datetime] = mapped_column(UtcDateTime)
    #: Gesetzt heisst: angenommen. Die Zeile bleibt als Spur stehen.
    eingeloest: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)


class Aufgabe(Base):
    """Eine Mail, die noch etwas von einem will.

    ⚠️ **Die Aufgabe zeigt auf die Mail, sie kopiert sie nicht.** Trotzdem
    stehen hier Betreff und Absender: als
    **Abzug** fuer den Fall, dass die Mail verschwindet. Eine Aufgabe, die dann
    nur noch „(nicht mehr da)" heisst, ist wertlos; man weiss nicht einmal
    mehr, worum es ging.

    ⚠️ **Wiedergefunden wird ueber ``message_id``, nicht ueber ``nachricht_id``.**
    Wer eine Mail vom Telefon aus in einen anderen Ordner schiebt, bekommt beim
    naechsten Abgleich eine **neue** Zeile mit neuer Kennung und neuer UID —
    die alte ist weg. Ueber die Zeilennummer waere die Aufgabe damit verwaist,
    obwohl die Mail zwei Ordner weiter liegt. Die ``Message-ID`` vergibt der
    absendende Server, und sie bleibt.
    """

    __tablename__ = "aufgabe"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    #: Das Postfach, aus dem die Mail stammt — fuer den farbigen Punkt.
    konto_id: Mapped[str] = mapped_column(String(32), default="")

    #: Die Zeile, wie sie beim Anlegen hiess. Kann veralten.
    nachricht_id: Mapped[int | None] = mapped_column(Integer, default=None)
    #: Der bestaendige Weg zurueck zur Mail.
    message_id: Mapped[str] = mapped_column(String(500), default="", index=True)

    #: Abzug fuer den Fall, dass die Mail nicht mehr da ist.
    betreff: Mapped[str] = mapped_column(Text, default="")
    von_name: Mapped[str] = mapped_column(String(320), default="")
    von_adresse: Mapped[str] = mapped_column(String(320), default="")
    mail_datum: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    #: Gesetzt heisst: abgehakt. Die Zeile bleibt stehen.
    erledigt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: Faelligkeit, ohne Uhrzeit gedacht. Leer heisst: kein Datum.
    faellig: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: Von Hand gezogen. Klein steht oben.
    reihenfolge: Mapped[int] = mapped_column(Integer, default=0)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)

    # --- Wenn eine Todo-App die Aufgabe verwaltet ------------------------- #
    #
    # ⚠️ **Dann gehört der Haken der Todo-App.** ``erledigt`` und ``faellig``
    # sind hier nur ihr letzter bekannter Stand, nachgezogen im Abgleich
    # (``aufgabenziele.abgleichen``). Abhaken in nexmail geht erst zur App und
    # schreibt hier nur, was sie angenommen hat.
    #: Leer heisst: nexmails eigene Aufgabe. Sonst ``todoist`` usw. Bleibt
    #: stehen, wenn die Verbindung getrennt wird — die Aufgabe liegt ja noch
    #: dort, und der Link fuehrt weiter hin.
    fern_art: Mapped[str] = mapped_column(String(20), default="", server_default="")
    #: Die Verbindung, ueber die abgeglichen wird. ``None`` nach dem Trennen.
    verbindung_id: Mapped[str | None] = mapped_column(String(32), default=None)
    #: Die Kennung bei der Todo-App.
    fern_id: Mapped[str] = mapped_column(String(64), default="", server_default="")
    fern_url: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Der Name der Liste (des Projekts) beim Anlegen — nur zum Anzeigen.
    fern_liste: Mapped[str] = mapped_column(String(200), default="", server_default="")
    #: ⚠️ **In der App geloescht.** Die Zeile bleibt mit ihrem Abzug stehen und
    #: sagt es, aus demselben Grund wie die verwaiste Mail: Lautlos
    #: verschwinden waere genau dann falsch, wenn man sie sucht.
    fern_geloescht: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: ⚠️ **Nur gesendet, nicht gefuehrt** (Webhook mit „Nur senden"). Die
    #: Zeile steht nicht in der Liste und zaehlt nicht als offen; sie haelt nur
    #: fest, dass diese Mail schon hinausging, damit ein zweiter Klick kein
    #: zweites ``task.created`` ausloest.
    nur_gesendet: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    __table_args__ = (
        # ⚠️ Dieselbe Mail nicht zweimal in der Liste. Ohne das entstehen
        # Doppel, sobald jemand den Menuepunkt zweimal trifft — und abhaken
        # muss man dann beide.
        #
        # ⚠️ **Ein Teilindex, keine Tabellenbedingung** (20.12.2026), wie bei
        # ``kontakt``: Mails ohne ``Message-ID`` gibt es, und die alte
        # ``UNIQUE (benutzer_id, message_id)`` liess je Benutzer genau EINE
        # Aufgabe aus einer solchen zu; die zweite gab 500. Dieselbe Mail ohne
        # Kennung erkennt ``aufgaben.vorhandene`` an der Zeile. Bestehende
        # Tabellen hebt der Umbau beim Start (``umbau``, ``db._aufgabe_umbauen``).
        Index(
            "uq_aufgabe_mail",
            "benutzer_id",
            "message_id",
            unique=True,
            sqlite_where=text("message_id <> ''"),
        ),
    )


class Aufgabenverbindung(Base):
    """Eine verbundene Todo-App eines Benutzers — Todoist, spaeter weitere.

    ⚠️ **Je Benutzer, nicht je Installation**, wie der KI-Dienst: Jeder bringt
    seinen eigenen Zugang mit, und der Betreiber muss nichts vorgeben.

    ⚠️ **Mehrere Zeilen je Benutzer, wie bei den Kalendern.** Zwei
    Todoist-Konten oder Todoist neben einer anderen App sind gewollt; die
    Listen (Projekte) holt nexmail live, gespeichert wird nur der Zugang.

    ⚠️ **Der Zugang ist ein Passwort** und liegt verschluesselt, Kontext
    ``aufgabenverbindung:<id>:zugang``. Er geht nie zurueck an die Oberflaeche.
    """

    __tablename__ = "aufgabenverbindung"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    #: ``todoist`` | ``nextasks`` | ``webhook``
    art: Mapped[str] = mapped_column(String(20))
    #: Zum Wiedererkennen, wenn es zwei derselben Art gibt („Todoist Arbeit").
    name: Mapped[str] = mapped_column(String(80), default="")
    zugang: Mapped[str] = mapped_column(Text, default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_abgeglichen: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: ⚠️ **Eine Kennung, kein Satz**, und sichtbar in den Einstellungen: Ein
    #: zurueckgezogener Token sieht sonst aus wie eine Todo-App, die nichts
    #: mehr meldet.
    letzter_fehler: Mapped[str] = mapped_column(String(80), default="")
    #: Nur Webhook: ``task.created`` senden und hier keine Aufgabe fuehren
    #: (``Aufgabe.nur_gesendet``). Fuer Empfaenger, in denen die Aufgabe lebt.
    nur_senden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: Nur Webhook: den Text der Mail mitschicken. ⚠️ Gilt nur, solange der
    #: Betreiber es erlaubt (``webhook.SCHALTER_TEXT``); gefragt wird bei jedem
    #: Senden.
    mit_text: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: Nur nextasks: welche Listen nexmail NICHT nimmt, JSON-Liste der
    #: Kennungen (MAIL-2 AC-9). ⚠️ **Die Abgewählten, nicht die Gewählten**,
    #: wie ``NextimeVerbindung.ohne``: Eine in nextasks neu angelegte Liste ist
    #: so von selbst dabei.
    ohne: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")


class NextimeVerbindung(Base):
    """Die Verbindung eines Benutzers zu seinem nextime (MAIL-1).

    ⚠️ **Höchstens eine je Benutzer.** nextime führt alle Kalender eines
    Menschen zusammen; zwei davon gegeneinander zu stellen wäre genau die
    Zersplitterung, die die Verbindung beenden soll.

    ⚠️ **Nichts von nextime wird hier kopiert.** Kalender und Termine holt
    nexmail bei jedem Blick live; gespeichert wird nur, was nexmail selbst
    entscheidet: der Haken je Kalender (``sichtbar``) und der Zugang.

    ⚠️ **Der Zugang ist ein Passwort** und liegt verschlüsselt, Kontext
    ``nextime_verbindung:<id>:zugang``. Er geht nie zurück an die Oberfläche.
    """

    __tablename__ = "nextime_verbindung"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), unique=True
    )
    zugang: Mapped[str] = mapped_column(Text, default="")
    #: Wie nextime das Konto nennt (``display_name`` aus ``/me``).
    name: Mapped[str] = mapped_column(String(200), default="")
    #: Die Fassung von nextime beim letzten Prüfen.
    version: Mapped[str] = mapped_column(String(40), default="")
    #: Die Zeitzone des nextime-Kontos. Neue Termine ohne eigene Zone gehen in
    #: dieser hinaus, damit „jeden Montag um 9" auch nach der Zeitumstellung
    #: um 9 ist.
    zeitzone: Mapped[str] = mapped_column(String(64), default="")
    #: Die Haken je nextime-Kalender, JSON ``{"<id>": true|false}``. ⚠️ **Nur
    #: in nexmail**: Ein- und Ausblenden hier ändert in nextime nichts. Fehlt
    #: ein Kalender, gilt, was nextime sagt (``hidden``).
    sichtbar: Mapped[str] = mapped_column(Text, default="{}")
    #: Welche nextime-Kalender nexmail NICHT nimmt, JSON-Liste der Kennungen.
    #: ⚠️ **Die Ausgeschlossenen, nicht die Gewählten**: Ein Kalender, der in
    #: nextime neu dazukommt, erscheint so von selbst (Entscheidung 23.11.2026,
    #: „anfangs alle gewählt"). Nicht gewählte erscheinen nirgends in nexmail.
    ohne: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: ⚠️ **Eine Kennung, kein Satz**, sichtbar unter „Verbindungen".
    letzter_fehler: Mapped[str] = mapped_column(String(80), default="")


class MailTermin(Base):
    """Ein Termin, der aus einer Mail gemacht wurde (MAIL-1 AC-17).

    ⚠️ **Über die Message-ID, nicht die Zeilennummer**: Verschiebt jemand die
    Mail, bekommt sie eine neue Zeile, und der Hinweis „daraus entstand ein
    Termin" wäre weg. Dieselbe Regel wie beim Link aus einer Aufgabe.

    ⚠️ **Mehrere je Mail sind gewollt**: Eine Mail nennt oft zwei Termine.
    """

    __tablename__ = "mail_termin"
    __table_args__ = (Index("ix_mail_termin_mail", "benutzer_id", "message_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    message_id: Mapped[str] = mapped_column(Text)
    #: ``nt:<id>`` für nextime, sonst die Kennung des eigenen Kalenders.
    kalender: Mapped[str] = mapped_column(String(64), default="")
    titel: Mapped[str] = mapped_column(Text, default="")
    beginn: Mapped[datetime] = mapped_column(UtcDateTime)
    ganztaegig: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Der Sprung in nextime (``web_url``); leer bei eigenen Kalendern.
    link: Mapped[str] = mapped_column(Text, default="")
    #: Der Schlüssel des Fensters, aus dem er kam: Ein Doppelklick schickt
    #: denselben zweimal und legt dann nichts Zweites an (EC-15).
    anfrage: Mapped[str] = mapped_column(String(40), default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Wiedervorlage(Base):
    """Eine weggelegte Mail, die zu einem Zeitpunkt wieder auffallen soll.

    Die Mail selbst liegt in einem **echten** IMAP-Ordner „Wiedervorlage" auf
    dem Mailserver — sie bleibt damit von jedem Client aus sichtbar, nichts
    verschwindet in einer Nur-nexmail-Logik. Diese Tabelle traegt nur den
    Merker: wann sie zurueckkommt und wohin.

    ⚠️ **Wiedergefunden wird ueber die ``Message-ID``, nie ueber die
    Zeilennummer** — dieselbe Begruendung wie bei den Aufgaben: Das Weglegen
    selbst ist ein Verschieben, die lokale Zeile stirbt dabei, und beim
    Aufwachen liegt die Mail unter einer neuen UID. Die ``Message-ID``
    vergibt der absendende Server, und sie bleibt.

    ⚠️ **Zweimal weggelegt ersetzt den Eintrag** (neues Aufwachen), erzeugt
    keinen zweiten — die Eindeutigkeit unten haelt dagegen.
    """

    __tablename__ = "wiedervorlage"
    __table_args__ = (
        UniqueConstraint("benutzer_id", "konto_id", "message_id", name="uq_wiedervorlage_mail"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    konto_id: Mapped[str] = mapped_column(String(32), index=True)

    #: Der bestaendige Weg zurueck zur Mail.
    message_id: Mapped[str] = mapped_column(String(500), index=True)
    #: Wann die Mail zurueckkommt — UTC, wie jeder Zeitstempel hier.
    aufwachen: Mapped[datetime] = mapped_column(UtcDateTime)
    #: Woher sie kam — dorthin geht sie beim Aufwachen zurueck.
    zurueck_pfad: Mapped[str] = mapped_column(String(512))
    #: Abzug des Betreffs — damit die Liste der wartenden Eintraege etwas
    #: sagt, auch wenn die Mail gerade in keiner lokalen Zeile steht.
    betreff_abzug: Mapped[str] = mapped_column(Text, default="")
    #: Wie oft das Aufwecken hintereinander gescheitert ist — steuert den
    #: wachsenden Abstand bis zum naechsten Versuch (services/wiedervorlage).
    fehlversuche: Mapped[int] = mapped_column(Integer, default=0)
    #: Vor diesem Zeitpunkt wird nicht erneut aufgeweckt. Leer heisst: sofort,
    #: sobald ``aufwachen`` erreicht ist.
    naechster_versuch: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Schlagwort(Base):
    """Ein Schlagwort fuer einzelne Mails — als IMAP-Keyword gespeichert.

    ⚠️ **Das Atom lebt auf dem Mailserver, der Name nur hier.** ``atom`` ist
    das IMAP-Keyword (nur ``A-Za-z0-9_-``), das an jeder markierten Mail
    haengt und damit nexmail ueberlebt: Thunderbird und das Telefon sehen es
    auch. ``name`` ist die Anzeige und darf Umlaute tragen; Umbenennen
    aendert nur ihn — das Atom steht ja auf fremden Servern.

    ⚠️ **Eindeutig je Benutzer, ohne Ruecksicht auf Gross/klein.** IMAP
    vergleicht Keywords ohne Gross/klein (RFC 3501); „Arbeit" und „ARBEIT"
    sind auf dem Server dasselbe Flag. Zwei Definitionen dafuer waeren zwei
    Zeilen fuer eine Wahrheit. Die Datenbank sichert die exakte Form, der
    Dienst vergleicht klein (services/schlagworte.py) — dasselbe Muster wie
    bei den Postfach-Schlagworten und den Kontaktgruppen.

    ``farbe`` ist eine der sechs geprueften Postfachfarben (1..6) — keine
    eigene Palette, siehe frontend/src/lib/farben.ts.
    """

    __tablename__ = "schlagwort"
    __table_args__ = (UniqueConstraint("benutzer_id", "atom", name="uq_schlagwort_atom"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)

    #: Was in der Oberflaeche steht.
    name: Mapped[str] = mapped_column(String(100))
    #: Das IMAP-Keyword. Nur ``A-Za-z0-9_-``.
    atom: Mapped[str] = mapped_column(String(100))
    #: 1 bis 6 — dieselben Toene wie die Postfachfarben.
    farbe: Mapped[int] = mapped_column(Integer, default=1)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class OidcAnbieter(Base):
    """Ein Anmelde-Anbieter nach OpenID Connect — vom Betreiber eingerichtet.

    Aus nexmails Sicht ist ein Anbieter drei Werte: Adresse, Client-ID,
    Geheimnis. Ob dahinter Keycloak, Authentik, Authelia oder Pocket ID steht,
    ist dem Code egal — das ist der Sinn der Norm, und deshalb gibt es hier
    **keine** Anbieter-Sonderfaelle.

    ⚠️ **Ab Werk ist diese Tabelle leer, und dann aendert sich nichts.** Keine
    Knoepfe auf der Anmeldeseite, keine offenen Adressen — eine Installation,
    deren Betreiber nie einen Anbieter einrichtet, weiss von OIDC nichts.

    Die Tabelle ``oidc_providers`` des Anmeldemoduls unter dem
    Namen von 0.21, denn die alte Fassung liest dieselbe Tabelle. Die
    Python-Namen der neuen Spalten folgen dem Modul, die alten bleiben, wie
    sie waren (``kuerzel`` = ``slug``, ``anzeigename`` = ``label``).

    ⚠️ **Jede neue Spalte hat eine Vorgabe in der Tabelle** oder darf NULL
    sein: 0.21 legt nach einem Rueckweg weiter Eintraege an und kennt sie
    nicht. ``redirect_path`` bleibt dabei NULL, daran erkennt der Start einen
    Eintrag der alten Fassung.

    ⚠️ **``aktiv`` ist, was 0.21 sieht**: an nur, wenn der Eintrag an ist UND
    der Anbieter den zweiten Faktor selbst prueft (``eingeschaltet`` und
    ``trusts_second_factor``). 0.21 fragt nach dem Anbieter nie nach dem Code;
    ein Eintrag, dem die neue Fassung den Faktor nicht glaubt, laesst dort
    deshalb niemanden herein.
    """

    __tablename__ = "oidc_anbieter"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    #: Die Kennung im Anmeldemodul (ganze Zahl), wie ``Benutzer.nummer``.
    nummer: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        unique=True,
        index=True,
        default=text("(SELECT COALESCE(MAX(nummer), 0) + 1 FROM oidc_anbieter)"),
    )
    #: Kurzname, Teil der Rueckleitadresse (``slug``). Fest, sobald angelegt.
    kuerzel: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    #: Was auf dem Knopf steht (``label``).
    anzeigename: Mapped[str] = mapped_column(String(120))
    #: Der Aussteller, so geschrieben, wie er gespeichert wurde.
    issuer: Mapped[str] = mapped_column(String(500))
    client_id: Mapped[str] = mapped_column(String(300))
    #: Fuer 0.21: verschluesselt mit dem Kontext ``oidc:<id>:geheimnis``.
    #: Gelesen wird ``client_secret_enc``; der Start uebernimmt, was 0.21 hier
    #: geaendert hat.
    client_secret: Mapped[str] = mapped_column(Text, default="")
    #: Das Geheimnis mit dem Kontext des Moduls (``oidc-provider:<nummer>``).
    client_secret_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    #: Leerzeichengetrennt.
    scopes: Mapped[str] = mapped_column(String(500), default="openid profile email")
    #: Was 0.21 als „eingeschaltet" liest, siehe oben.
    aktiv: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Ob der Eintrag an ist (``enabled``). NULL: von 0.21 angelegt, dann gilt
    #: ``aktiv``.
    eingeschaltet: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    #: „Neue Personen bekommen ein Konto", ab Werk aus.
    auto_create: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: „Der Anbieter prueft den zweiten Faktor selbst", ab Werk an.
    trusts_second_factor: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    #: "" von Hand, "authentik" vom authentik-Knopf.
    managed: Mapped[str] = mapped_column(String(20), default="", server_default="")
    #: Reihenfolge der Knoepfe.
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: Rueckleitpfad, den der Anbieter kennt; "" der Standard
    #: ``/api/oidc/<kuerzel>/callback``. NULL: von 0.21 angelegt.
    redirect_path: Mapped[str | None] = mapped_column(String(300), nullable=True, default=None)
    #: Die Rueckleitadresse, die der authentik-Knopf zuletzt eingetragen hat.
    registered_redirect: Mapped[str] = mapped_column(String(500), default="", server_default="")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Absenderlogo(Base):
    """Das Bildchen einer Absenderdomain, einmal geholt, fuer alle Benutzer.

    ⚠️ **Je Domain, nicht je Benutzer.** Was ``dkb.de`` als Symbol zeigt, ist
    fuer jeden dasselbe, und ein zweiter Abruf verriete der Domain nur ein
    zweites Mal, dass hier jemand Post von ihr bekommt.

    ⚠️ **Auch „nichts gefunden" steht hier** (``inhalt`` leer). Sonst fragte
    jede Liste mit derselben Rechnung wieder bei einer Domain an, die kein
    Symbol hat, und das waeren bei 60 Zeilen 60 vergebliche Abrufe je Blick.

    Ein Zwischenspeicher, kein Bestand: Die schlanke Sicherung laesst ihn weg.
    """

    __tablename__ = "absenderlogo"

    domain: Mapped[str] = mapped_column(String(253), primary_key=True)
    inhalt: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    typ: Mapped[str] = mapped_column(String(40), default="")
    geholt_am: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Bildfreigabe(Base):
    """„Von diesem Absender immer laden" — wie in Thunderbird.

    ⚠️ **Die volle Adresse, nicht die Domain.** Eine Domain-Freigabe waere bequemer (Newsletter wechseln oft zwischen
    ``news@``, ``info@`` und ``no-reply@``), aber ein Klick gaebe dann auch
    jeder kuenftigen Werbemail derselben Firma frei — und der Klick faellt in
    dem Moment, in dem man eine bestimmte Mail sehen will, nicht in dem, in
    dem man ueber eine Firma entscheidet.

    ⚠️ **Die Absenderadresse ist faelschbar, und das ist hier in Ordnung.**
    Wer sie faelscht, erreicht genau eins: dass seine Bilder geladen werden,
    also dass er erfaehrt, wann die Mail geoeffnet wurde. Dasselbe erreicht er
    mit einer Mail, auf deren Balken jemand klickt. Es ist kein Zugang zu
    irgendetwas.

    Eindeutig je Benutzer, ohne Ruecksicht auf Gross/klein — Mailadressen
    werden ueberall in nexmail klein verglichen.
    """

    __tablename__ = "bildfreigabe"
    __table_args__ = (
        UniqueConstraint("benutzer_id", "adresse", name="uq_bildfreigabe_adresse"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)

    #: Klein geschrieben abgelegt — verglichen wird nie mit Gross/klein.
    adresse: Mapped[str] = mapped_column(String(320))
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Abwesenheitsantwort(Base):
    """Wem die Abwesenheitsnotiz schon geschickt wurde.

    ⚠️ **Diese Tabelle IST der Schleifenschutz**, nicht sein Beiwerk. „Je
    Absender einmal" muss irgendwo stehen, und wenn es ohnehin dasteht, soll
    der Betreiber es auch sehen duerfen: Eine Schleife erkennt man an dieser
    Liste, bevor sie peinlich wird.

    ⚠️ **Beim Einschalten wird geleert.** „Einmal" gilt je Abwesenheit, nicht
    je Lebenszeit des Postfachs — sonst bekaeme beim naechsten Urlaub niemand
    mehr eine Notiz, der beim vorigen schon eine hatte.
    """

    __tablename__ = "abwesenheitsantwort"
    __table_args__ = (
        UniqueConstraint("konto_id", "adresse", name="uq_abwesenheit_adresse"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    konto_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("konto.id", ondelete="CASCADE"), index=True
    )
    #: Klein geschrieben abgelegt — verglichen wird nie mit Gross/klein.
    adresse: Mapped[str] = mapped_column(String(320))
    gesendet: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Terminantwort(Base):
    """Wie auf eine Termin-Einladung geantwortet wurde.

    ⚠️ **Das ist kein Kalender.** Hier steht nur, was nexmail dem Einladenden
    gesagt hat — damit die Einladung beim zweiten Oeffnen nicht aussieht wie
    beim ersten und man nicht zweimal antwortet. Der Termin selbst liegt
    nirgends; dafuer braucht es weiterhin ein Kalenderprogramm.

    Der Schluessel ist die ``UID`` aus der Einladung, nicht die Nachricht: Eine
    aktualisierte Einladung kommt als **neue** Mail mit derselben UID, und die
    fruehere Antwort gehoert weiter dazu.
    """

    __tablename__ = "terminantwort"
    __table_args__ = (UniqueConstraint("benutzer_id", "uid", name="uq_terminantwort_uid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    #: Die ``UID`` des Termins aus der ``.ics``.
    uid: Mapped[str] = mapped_column(String(500))
    #: ``zusage`` | ``vorbehalt`` | ``absage``
    antwort: Mapped[str] = mapped_column(String(16))
    gesendet: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)



class Kalender(Base):
    """Ein Kalender — entweder nexmails eigener oder eine Gegenstelle.

    ⚠️ **CalDAV-foermig von Anfang an.** ``art`` leer heisst: Er lebt nur hier.
    Sonst traegt er Adresse, Zugangsdaten und ``ctag``. So wird aus „diesem
    Kalender eine Adresse geben" spaeter eine Zeile und keine Umstellung —
    dasselbe Muster wie „fuer OIDC vorbereitet" in Stufe 0.

    ⚠️ **Der Primaerschluessel ist eine uuid4-Zeichenkette**, nicht eine Zahl —
    genau wie beim Postfach, und aus demselben Grund: Er steht vor dem
    Einfuegen fest und wandert als Zusatzdaten in die Verschluesselung des
    Passworts (``kalender:<id>:passwort``). Ohne das liesse sich ein
    verschluesseltes Passwort von einem Kalender auf einen anderen kopieren.

    ⚠️ **Ein CalDAV-Zugang ergibt MEHRERE Zeilen hier, nicht eine.** Eine
    Apple-ID liefert „Privat", „Arbeit", „Geburtstage" — jeder davon ist ein
    eigener Kalender mit eigener Adresse, eigener Farbe und eigenem Haken. Die
    Zugangsdaten stehen deshalb an jeder Zeile; sie zu teilen hiesse, eine
    zweite Tabelle einzufuehren, und ein geloeschter Kalender riesse dann die
    anderen mit.
    """

    __tablename__ = "kalender"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )

    name: Mapped[str] = mapped_column(String(120))
    #: 1 bis 6 — dieselbe gepruefte Palette wie beim Postfach-Punkt.
    farbe: Mapped[int] = mapped_column(Integer, default=1)
    #: Der Haken in der Spalte. ⚠️ Ein unsichtbarer Kalender wird trotzdem
    #: abgeglichen — sonst waere „kurz ausblenden" ein stiller Datenverlust.
    sichtbar: Mapped[bool] = mapped_column(Boolean, default=True)
    reihenfolge: Mapped[int] = mapped_column(Integer, default=0)

    #: "" (nur hier) | "caldav" | "ics"
    art: Mapped[str] = mapped_column(String(16), default="")
    #: Was in der Oberflaeche als Herkunft dasteht — „iCloud", „Nextcloud".
    herkunft: Mapped[str] = mapped_column(String(120), default="")
    #: Die Adresse der Sammlung (CalDAV) bzw. der Datei (ICS).
    url: Mapped[str] = mapped_column(Text, default="")
    benutzer_name: Mapped[str] = mapped_column(String(320), default="")
    passwort: Mapped[str] = mapped_column(Text, default="")
    #: Gesetzt heisst: angemeldet wird mit einem Zugriffstoken statt mit dem
    #: Passwort. Derselbe Zugang wie beim Postfach — eine Zustimmung reicht.
    oauth_zugang_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("oauth_zugang.id", ondelete="SET NULL"), default=None
    )

    #: ⚠️ **Das Sammel-ETag der Sammlung.** Aendert es sich nicht, hat sich in
    #: dem Kalender nichts getan — dann spart der Abgleich den ganzen Abruf.
    #: Bei einem Postfach macht das die ``UIDNEXT``; hier ist es der ``ctag``.
    ctag: Mapped[str] = mapped_column(String(255), default="")
    #: RFC 6578, wenn der Server es kann: nur das Geaenderte holen.
    sync_token: Mapped[str] = mapped_column(Text, default="")

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_geprueft: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    letzter_fehler: Mapped[str] = mapped_column(Text, default="")

    termine: Mapped[list["Termin"]] = relationship(
        back_populates="kalender", cascade="all, delete-orphan"
    )

    @property
    def nur_lesen(self) -> bool:
        """⚠️ **Gilt nur fuer ICS-Abos, und dort liegt es am Format:** Ein
        veroeffentlichter Link bietet keinen Weg zurueck. In CalDAV schreibt
        nexmail sehr wohl."""
        return self.art == "ics"


class Termin(Base):
    """Ein Termin. Eine Reihe steht **einmal** hier, nicht als viele Zeilen.

    ⚠️ **``roh`` ist kein Beiwerk, sondern die Rueckfahrkarte.** Darin steht
    das ``VEVENT``, wie es kam — samt allem, was nexmail nicht versteht:
    Teilnehmer, Erinnerungen, ``X-APPLE-…``. Wer beim Zurueckschreiben nur die
    Felder ausgibt, die er kennt, loescht dem Besitzer stillschweigend seine
    Alarme und die halbe Teilnehmerliste. Geschrieben wird deshalb **auf dem
    Original**, nicht daneben. Dieselbe Ueberlegung wie bei mboxrd: Das Format
    muss verlustfrei durch nexmail hindurchgehen.

    ⚠️ **``uid`` ist der Schluessel des Termins, ``href`` der seiner Datei.**
    Auf dem Server liegt jeder Termin als eigene ``.ics`` unter einer Adresse;
    die UID steht drin. Beides wird gebraucht: die UID, um denselben Termin
    wiederzuerkennen, die Adresse, um ihn zu ueberschreiben.

    ⚠️ **``etag`` ist der Konfliktschutz.** Beim Schreiben faehrt es als
    ``If-Match`` mit. Antwortet der Server 412, hat jemand denselben Termin
    woanders geaendert — dann wird gefragt, nicht ueberschrieben.
    """

    __tablename__ = "termin"
    __table_args__ = (
        UniqueConstraint("kalender_id", "uid", "recurrence_id", name="uq_termin_uid"),
        Index("ix_termin_fenster", "kalender_id", "beginn"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kalender_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("kalender.id", ondelete="CASCADE"), index=True
    )
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)

    uid: Mapped[str] = mapped_column(String(500))
    #: Die Adresse der ``.ics`` auf dem Server. Leer bei einem eigenen Kalender.
    href: Mapped[str] = mapped_column(Text, default="")
    etag: Mapped[str] = mapped_column(String(255), default="")
    #: Das ganze ``VEVENT``, wie es kam. Siehe oben.
    roh: Mapped[str] = mapped_column(Text, default="")

    titel: Mapped[str] = mapped_column(Text, default="")
    beschreibung: Mapped[str] = mapped_column(Text, default="")
    ort: Mapped[str] = mapped_column(Text, default="")

    beginn: Mapped[datetime] = mapped_column(UtcDateTime)
    ende: Mapped[datetime] = mapped_column(UtcDateTime)
    ganztaegig: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Die Zone, in der die Reihe gerechnet wird. ⚠️ **Nicht die des
    #: Betreibers**, sondern die des Termins: „jeden Montag um 9" heisst neun
    #: Uhr dort, wo der Termin hingehoert.
    zeitzone: Mapped[str] = mapped_column(String(64), default="UTC")

    rrule: Mapped[str] = mapped_column(Text, default="")
    #: Die abgesagten Einzeltermine einer Reihe, kommagetrennt als ISO.
    exdate: Mapped[str] = mapped_column(Text, default="")
    #: Gesetzt heisst: Diese Zeile ueberschreibt EIN Vorkommen der Reihe mit
    #: derselben ``uid`` — „der Montag naechste Woche faellt auf 10 Uhr".
    recurrence_id: Mapped[str] = mapped_column(String(64), default="")

    sequenz: Mapped[int] = mapped_column(Integer, default=0)

    #: Minuten vor dem Beginn, **-1 heisst keine**. Kommt aus dem ersten
    #: relativen ``VALARM`` des Termins und geht als solcher wieder hinaus.
    #:
    #: ⚠️ **Der Alarm gehoert zum Termin, nicht zur Anzeige.** Er faehrt ueber
    #: CalDAV mit; wer ihn hier einstellt, wird auch auf dem Telefon erinnert.
    #: Umgekehrt zeigt nexmail einen Alarm an, den jemand anders gesetzt hat.
    erinnerung: Mapped[int] = mapped_column(Integer, default=-1)

    #: Organisator und Teilnehmer als JSON — **nur zum Anzeigen**.
    #:
    #: ⚠️ **Sie stehen nicht in ``EIGENE``.** Beim Zurueckschreiben bleiben sie
    #: unangetastet in ``roh``; nexmail liest sie, aendert sie aber nicht. Wer
    #: sie aendern koennte, muesste auch einladen koennen — und dazu gehoert
    #: der ganze Rueckkanal (``METHOD:REPLY``, ``SEQUENCE``, ``CANCEL``).
    organisator: Mapped[str] = mapped_column(Text, default="")
    teilnehmer: Mapped[str] = mapped_column(Text, default="")
    #: Wann zuletzt eine Einladung zu diesem Termin hinausging.
    #:
    #: ⚠️ **Daran haengt die ``SEQUENCE``.** Die erste Einladung geht mit der
    #: Nummer hinaus, die der Termin hat; jede weitere zaehlt hoch. Ohne das
    #: Hochzaehlen halten Outlook und Google die zweite Einladung fuer eine
    #: Wiederholung der ersten und zeigen die Aenderung gar nicht an — mit
    #: Hochzaehlen bei JEDEM Versand waere dagegen schon die erste eine
    #: „Aktualisierung" eines Termins, den niemand kennt.
    eingeladen_am: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: Antworten, die zu diesem Termin kamen, aber von einer **nicht
    #: eingeladenen** Adresse. JSON-Liste aus ``adresse``, ``antwort``, ``am``.
    #:
    #: ⚠️ **Nur wer eingeladen wurde, kann antworten** — sonst traegt sich ein
    #: Fremder in eine Teilnehmerliste ein, indem er eine Antwort schickt.
    #: Aber lautlos verwerfen ist auch falsch: Am 04.09.2026 antwortete
    #: Outlook unter der eigenen Absenderidentitaet statt unter der
    #: eingeladenen Adresse, und von aussen sah es aus, als sei der Rueckkanal
    #: kaputt. Was hier steht, zeigt die Oberflaeche am Termin; entscheiden
    #: muss ein Mensch.
    fremde_antworten: Mapped[str] = mapped_column(Text, default="[]")
    #: ``CONFIRMED`` | ``TENTATIVE`` | ``CANCELLED``
    status: Mapped[str] = mapped_column(String(16), default="CONFIRMED")

    #: ⚠️ **Hier geaendert, dort noch nicht angekommen.** Solange das steht,
    #: darf der Abgleich die Zeile nicht mit der Serverfassung ueberbuegeln.
    schmutzig: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Aus einer Mail uebernommen. Die Karte im Lesebereich sagt es dann, und
    #: der Termin weiss, dass eine Aenderung hier den Einladenden nicht
    #: erreicht.
    aus_einladung: Mapped[bool] = mapped_column(Boolean, default=False)

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    geaendert: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)

    kalender: Mapped[Kalender] = relationship(back_populates="termine")


class OauthAnbieter(Base):
    """Die App-Anmeldung, die der Betreiber bei Google oder Microsoft anlegt.

    ⚠️ **nexmail kann kein Geheimnis mitliefern.** Das Repo ist oeffentlich;
    ein eingebauter Client-Schluessel stuende darin, und Google wie Microsoft
    ziehen ihn zurueck, sobald sie ihn finden. Jeder Betreiber legt deshalb
    seine eigene App an.

    ⚠️ **Ab Werk ist diese Tabelle leer, und dann aendert sich nichts.** Wer nie
    einen Anbieter eintraegt, sieht in der Postfach-Einrichtung keinen Knopf
    dafuer.
    """

    __tablename__ = "oauth_anbieter"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    #: ``google`` oder ``microsoft`` — mehr kennt nexmail nicht, und das ist
    #: Absicht: Die Endpunkte und Bereiche stehen im Code, nicht in der
    #: Datenbank. Wer sie eintippen liesse, baut eine Fehlerquelle ohne Gewinn.
    art: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    client_id: Mapped[str] = mapped_column(String(300))
    client_secret: Mapped[str] = mapped_column(Text, default="")
    #: Nur Microsoft: ``common`` (jeder), ``organizations``, oder eine
    #: Mandanten-Kennung. ⚠️ Wer hier den falschen Wert setzt, bekommt eine
    #: Fehlermeldung erst auf der Anmeldeseite von Microsoft.
    mandant: Mapped[str] = mapped_column(String(120), default="common")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Erinnerungszustellung(Base):
    """Dass diese Erinnerung schon herausgegangen ist.

    ⚠️ **Der Schluessel traegt den Kanal.** Heute gibt es genau einen („in der
    App"); die Zeile ist trotzdem je Kanal eindeutig, damit ein zweiter Kanal
    spaeter zustellen darf, obwohl der erste es schon getan hat. Ohne das
    muesste man beim ersten Web-Push umbauen — dieselbe Vorsorge wie „fuer OIDC
    vorbereitet" in Stufe 0.

    ⚠️ **Und je VORKOMMEN, nicht je Termin.** Eine woechentliche Besprechung
    erinnerte sonst genau einmal.
    """

    __tablename__ = "erinnerungszustellung"
    __table_args__ = (
        UniqueConstraint("termin_id", "vorkommen", "kanal", name="uq_erinnerung"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    termin_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("termin.id", ondelete="CASCADE"), index=True
    )
    benutzer_id: Mapped[str] = mapped_column(String(32), index=True)
    #: Der Beginn genau dieses Vorkommens.
    vorkommen: Mapped[datetime] = mapped_column(UtcDateTime)
    #: 'app' — spaeter 'push', 'mail', 'webhook'.
    kanal: Mapped[str] = mapped_column(String(20), default="app")

    zugestellt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: Gesetzt heisst: nicht vor diesem Zeitpunkt wieder zeigen.
    schlummert_bis: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: Weggeklickt. ⚠️ Die Zeile bleibt stehen — geloescht kaeme die
    #: Erinnerung beim naechsten Abruf sofort wieder.
    erledigt: Mapped[bool] = mapped_column(Boolean, default=False)


class KiVorgang(Base):
    """Was bei einem Handgriff wirklich zum KI-Dienst hinausging.

    ⚠️ **Der Zweck ist Nachprüfbarkeit, nicht Buchhaltung.** nexmail sagt an
    mehreren Stellen zu, dass Zitat und Signatur **nicht** mitgehen und dass der
    Entwurf als Text und nicht als Anweisung geschickt wird. Solche Zusagen sind
    ohne Beleg nur Behauptungen. Hier steht der Rumpf wörtlich, wie er
    abgeschickt wurde — wer nachsehen will, muss niemandem glauben.

    ⚠️ **Und es ist die Abwehr gegen versteckten Text.** Weiß auf Weiß,
    Schriftgröße 1, ein HTML-Kommentar: Wer fremden Text in seinen Entwurf
    einfügt, nimmt so etwas mit, ohne es im Editor zu sehen. In dieser Liste
    ist es sichtbar.

    ⚠️ **Der Rumpf liegt verschlüsselt**, mit dem Datenschlüssel und dem
    Kontext ``benutzer:<id>:ki-vorgang`` — dieselbe Behandlung wie ein
    Postfach-Passwort. Er enthält den Text einer Mail, und eine zweite,
    dauerhafte Kopie davon im Klartext wäre schlechter als gar keine Liste.
    Der Preis steht dabei: **durchsuchen lässt sich das nicht.** AES-GCM salzt
    jeden Vorgang, ein ``LIKE`` findet nichts. Gelesen wird die Liste ohnehin am Stück und in der Reihenfolge der Zeit.

    ⚠️ **Der Schlüssel des Dienstes steht NIE darin.** Er ist eine Kopfzeile,
    kein Teil des Rumpfes — und was hier gespeichert wird, ist genau der Rumpf.
    """

    __tablename__ = "ki_vorgang"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    #: ⚠️ Zusammen mit ``benutzer_id``, denn beides wird immer zusammen
    #: gebraucht: die eigene Liste, neueste zuerst, und das Aufräumen nach Alter.
    zeitpunkt: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    #: Welches Modell gefragt wurde — es steht in der Zeile, weil es sich
    #: ändern darf und die Liste sonst nicht mehr zu deuten wäre.
    modell: Mapped[str] = mapped_column(String(200), default="")
    auftrag: Mapped[str] = mapped_column(String(40), default="")
    #: Ton oder Zielsprache, je nach Auftrag.
    ziel: Mapped[str] = mapped_column(String(40), default="")
    #: Der vollstaendige Rumpf als JSON, verschluesselt.
    rumpf: Mapped[str] = mapped_column(Text, default="")
    #: ⚠️ **Nicht „token" im Spaltennamen.** Die Protokollzensur schwaerzt
    #: alles nach diesem Wort; eine Zeile „806 token*** in" hat am 04.09.2026
    #: schon einmal eine Messung unlesbar gemacht.
    rein: Mapped[int] = mapped_column(Integer, default=0)
    raus: Mapped[int] = mapped_column(Integer, default=0)
    #: Leer heisst: hat geklappt. Sonst die Kennung des Fehlers.
    #: ⚠️ **Auch ein Fehlschlag steht in der Liste.** Der Text ging trotzdem
    #: hinaus; eine Liste, die nur die gelungenen zeigt, beantwortet die Frage
    #: „was hat mein Rechner verschickt" falsch.
    fehler: Mapped[str] = mapped_column(String(60), default="")
    #: Die Werte zur Kennung (``code``, ``gesagt``, ``sekunden``) als JSON,
    #: verschlüsselt wie der Rumpf. ⚠️ **Ohne sie zeigte die Liste den Satz mit
    #: rohem Platzhalter** („mit {{code}} geantwortet"). Verschlüsselt, weil
    #: ``gesagt`` fremder Text ist und Teile des Entwurfs wiederholen kann.
    fehler_werte: Mapped[str] = mapped_column(Text, default="")
    #: Modul ki 0.1.0: ``modul`` fuer Zeilen, die das Modul schrieb (``rumpf`` dann System und Text als JSON,
    #: versiegelt mit ``benutzer:<id>:ki:events``, leer bei einem automatischen Auftrag); leer fuer Zeilen von
    #: vorher (Rumpf der Anfrage, Kontext ``benutzer:<id>:ki-vorgang``). Beide bleiben lesbar.
    form: Mapped[str] = mapped_column(String(8), default="", server_default="")
    #: Wohin es ging: der Rechner im Internet oder ``local`` (nur Zeilen des Moduls).
    an: Mapped[str] = mapped_column(String(255), default="", server_default="")


class PushAnmeldung(Base):
    """Ein Browser, der Meldungen annimmt.

    ⚠️ **Je Geraet eine Zeile, nicht je Benutzer.** Die Erlaubnis erteilt der
    Browser, und er gibt dafuer eine Adresse beim Push-Dienst seines
    Herstellers heraus (Mozilla, Google, Apple). Wer sich an drei Geraeten
    anmeldet, steht dreimal hier — und wer die Browserdaten loescht, faellt
    beim naechsten Zustellversuch mit 404 oder 410 heraus.

    ⚠️ **Diese drei Felder liegen im Klartext, anders als jedes Passwort.**
    Das ist eine Entscheidung, keine Nachlaessigkeit:

    * Der Browser haendigt sie **jeder Seite dieser Herkunft** aus und baut sie
      auf Wunsch jederzeit neu. Sie sind kein Geheimnis, das nexmail huetet.
    * Ein Abonnement, das mit ``applicationServerKey`` entstanden ist, nimmt
      **nur** Meldungen an, die mit unserem VAPID-Schluessel unterschrieben
      sind. Ohne den privaten Teil ist die Zeile wertlos — und **der** liegt
      verschluesselt (``push.SCHLUESSEL``, Kontext ``push-vapid``).
    * Verschluesselt liessen sie sich nicht eindeutig halten: AES-GCM salzt
      jeden Vorgang, derselbe Endpunkt saehe zweimal verschieden aus, und der
      eindeutige Index waere wirkungslos.

    Wer das je aendert, aendert damit auch den Index.
    """

    __tablename__ = "push_anmeldung"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    #: Die Adresse beim Push-Dienst. Eindeutig: Derselbe Browser, der sich ein
    #: zweites Mal anmeldet, bekommt dieselbe zurueck und soll keine zweite
    #: Zeile erzeugen.
    endpunkt: Mapped[str] = mapped_column(Text, unique=True)
    #: Der oeffentliche Schluessel des Browsers (P-256, base64url).
    p256dh: Mapped[str] = mapped_column(String(200))
    #: Das gemeinsame Geheimnis fuer die Ableitung (base64url).
    auth: Mapped[str] = mapped_column(String(64))

    #: „Firefox, Windows" — aus dem User-Agent, nur zum Wiedererkennen in der
    #: Liste. ⚠️ Nicht zur Unterscheidung: Zwei gleiche Browser auf demselben
    #: Rechner heissen gleich, und getrennt werden sie am Endpunkt.
    geraet: Mapped[str] = mapped_column(String(120), default="")

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: Wann zuletzt wirklich etwas ankam. ⚠️ Das ist nicht „zuletzt benutzt":
    #: Ein Geraet, das monatelang nichts zu melden bekam, ist trotzdem gesund.
    zuletzt_erreicht: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    benutzer: Mapped["Benutzer"] = relationship(back_populates="push_anmeldungen")


class OauthZugang(Base):
    """Eine erteilte Erlaubnis — ein Google- oder Microsoft-Konto.

    ⚠️ **Eine Erlaubnis, mehrere Nutzungen.** Wer sein Google-Konto einmal
    freigibt, soll nicht fuer den Kalender ein zweites Mal durch dieselbe
    Zustimmung laufen. Postfach und Kalender zeigen deshalb beide hierher.

    ⚠️ **Das Auffrischungs-Token ist das eigentliche Geheimnis.** Es oeffnet
    das Postfach dauerhaft und liegt deshalb verschluesselt (Kontext
    ``oauth:<id>:refresh``). Das kurzlebige Zugriffstoken ebenso — es waere
    sonst der eine Klartext-Schluessel in einer Datenbank voller Chiffren.
    """

    __tablename__ = "oauth_zugang"
    __table_args__ = (
        UniqueConstraint("benutzer_id", "art", "adresse", name="uq_oauth_zugang"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    art: Mapped[str] = mapped_column(String(20))
    #: Die Adresse des freigegebenen Kontos — sie steht in der Oberflaeche.
    adresse: Mapped[str] = mapped_column(String(320), default="")

    refresh: Mapped[str] = mapped_column(Text, default="")
    zugriff: Mapped[str] = mapped_column(Text, default="")
    #: Wann das Zugriffstoken ablaeuft. ⚠️ **Mit Vorlauf erneuern**, nicht erst
    #: beim Ablauf: Zwischen Pruefung und IMAP-Anmeldung liegen Sekunden, und
    #: ein abgelaufenes Token sieht aus wie ein falsches Passwort.
    ablauf: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: Was zugestanden wurde — zum Nachsehen, wenn etwas fehlt.
    bereich: Mapped[str] = mapped_column(Text, default="")

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: Gesetzt, wenn die Erlaubnis nicht mehr gilt (widerrufen, Passwort
    #: geaendert, sieben Tage im Testbetrieb). ⚠️ **Das muss man sehen**, sonst
    #: sieht ein toter Zugang aus wie ein kaputter Mailserver.
    letzter_fehler: Mapped[str] = mapped_column(Text, default="")

    #: Die Kalender, die ueber diese Zustimmung laufen. Nur zum Zaehlen —
    #: geloescht wird ueber die Dienste, damit die Reihenfolge stimmt.
    kalender: Mapped[list["Kalender"]] = relationship(lazy="selectin", viewonly=True)


class ApiSchluessel(Base):
    """Ein Schluessel, mit dem eine andere Anwendung lesend hineinsieht.

    Gedacht fuer Dashboards wie nexdeck: die Zahl der ungelesenen Mails, und
    auf Wunsch Betreff und Absender der neuesten.

    ⚠️ **Der Schluessel liegt nur als Hash da.** Er oeffnet Postfaecher, also
    ist er ein Passwort. Er wird genau einmal angezeigt, beim Anlegen; wer ihn
    verliert, legt einen neuen an. SHA-256 statt Argon2 wie bei den
    Sitzungen: 256 Bit Zufall lassen sich nicht erraten, und ein langsamer
    Hash kostete jede einzelne Abfrage eines Dashboards.

    ⚠️ **Die Postfaecher stehen am Schluessel, nicht im Widget.** Was ein
    Schluessel sehen darf, entscheidet der Mensch, dem die Postfaecher
    gehoeren. Ein Dashboard, das mehr anfragt, bekommt nicht mehr.

    ⚠️ **Die Stufe ist die zweite Grenze.** ``anzahl`` gibt nur Zahlen heraus,
    ``betreff`` dazu Absender und Betreff. Den Text einer Mail gibt es ueber
    diesen Weg gar nicht: Ein Dashboard haengt oft an einem Bildschirm, den
    jeder im Raum sieht.
    """

    __tablename__ = "api_schluessel"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    #: Wozu der Schluessel dient, z. B. „nexdeck im Flur". Nur zum
    #: Wiedererkennen in der Liste.
    name: Mapped[str] = mapped_column(String(80))
    schluessel_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    #: Die ersten Zeichen des Schluessels, damit man ihn in der Liste dem
    #: Eintrag im Dashboard zuordnen kann. Zu kurz, um etwas zu verraten.
    praefix: Mapped[str] = mapped_column(String(16))
    #: ``anzahl`` | ``betreff``
    stufe: Mapped[str] = mapped_column(String(16), default="anzahl")
    #: JSON-Liste der Postfach-Kennungen. ⚠️ **Gelesen wird immer im Schnitt
    #: mit den Postfaechern des Besitzers**: Ein entferntes Postfach faellt so
    #: von selbst heraus, und eine fremde Kennung findet nie etwas.
    konten_json: Mapped[str] = mapped_column(Text, default="[]")
    #: ⚠️ **Der eine schreibende Weg:** Aufgaben abhaken und wieder oeffnen
    #: (``POST /api/v1/tasks/{id}/complete``), fuer den Empfaenger eines
    #: Webhooks. Nur Aufgaben aus den Postfaechern am Schluessel; Mails liest
    #: der Schluessel damit nicht mehr als vorher.
    aufgaben: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    #: Schlagworte an der Mail einer Aufgabe setzen und nehmen
    #: (``POST /api/v1/tasks/{id}/tags/{tag}``), und die Liste der Schlagworte
    #: lesen. Ein eigenes Haekchen neben ``aufgaben`` (Issue #17): Wer nur
    #: abhaken soll, schreibt damit nicht auch auf den Mailserver.
    schlagworte: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: ⚠️ Nicht bei jeder Abfrage geschrieben, sondern hoechstens einmal je
    #: Minute: Ein Dashboard fragt alle paar Sekunden, und jede Abfrage wuerde
    #: sonst zum Schreibvorgang.
    zuletzt_benutzt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    #: schluessel 1.0.0: vom Betreiber gesperrt seit (leer: nicht). Bis zum Entsperren abgewiesen, die Zeile bleibt.
    #: ⚠️ Eine aeltere Fassung liest die Spalte nicht: dort wirkte ein gesperrter Schluessel wieder.
    gesperrt: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)


# --- KI-Werkzeuge (MCP, Modul mcp 1.1.0) -------------------------------------------------------------------------- #
#
# ⚠️ **Eigene Tabellen, nicht ``api_schluessel``.** Eine aeltere nexmail-Fassung (Rueckweg) liest ``api_schluessel``
# und naehme eine Zeile eines MCP-Schluessels oder Programms dort als API-Schluessel; die Tabellen hier sieht sie gar
# nicht. Vorlage: ``bauplaene/mcp/tests-fuer-apps/reference/app.py``. Nur SHA-256 von Schluesseln, Codes und Token.


class McpSchluessel(Base):
    """Ein MCP-Schluessel von Hand (``nxk_…``) oder der Zugang eines verbundenen Programms (OAuth, ``programm_id``)."""

    __tablename__ = "mcp_schluessel"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=neue_id)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    #: Der Schluessel von Hand, bei einem Programm sein aktuelles Zugriffstoken.
    schluessel_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    praefix: Mapped[str] = mapped_column(String(24))
    #: ``read`` | ``draft`` | ``write``
    stufe: Mapped[str] = mapped_column(String(16), default="read")
    #: JSON-Liste der Postfach-Kennungen; leer (NULL) nur bei einem Programm, das alle bekam.
    konten_json: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    #: Die Extras (``{"mailtext": true}``), ab Werk aus.
    extras_json: Mapped[str] = mapped_column(Text, default="{}")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_benutzt: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    laeuft_ab: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    gesperrt: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    #: Nur bei einem Programm: seine Kennung, der Hash seines Erneuerungstokens, die letzte Zustimmung und Erneuerung.
    programm_id: Mapped[str | None] = mapped_column(String(80), nullable=True, default=None, index=True)
    erneuerung_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None, index=True)
    angemeldet_am: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    erneuert_am: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)


class McpProgramm(Base):
    """Ein Programm, das sich selbst angemeldet hat (RFC 7591): oeffentlich, mit PKCE."""

    __tablename__ = "mcp_programm"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    adressen_json: Mapped[str] = mapped_column(Text, default="[]")
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    zuletzt_benutzt: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)


class McpCode(Base):
    """Ein Code der Zustimmungsseite: einmal, zehn Minuten."""

    __tablename__ = "mcp_code"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    programm_id: Mapped[str] = mapped_column(String(80))
    benutzer_id: Mapped[str] = mapped_column(String(32), ForeignKey("benutzer.id", ondelete="CASCADE"))
    adresse: Mapped[str] = mapped_column(Text)
    challenge: Mapped[str] = mapped_column(String(128))
    stufe: Mapped[str] = mapped_column(String(16))
    konten_json: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    extras_json: Mapped[str] = mapped_column(Text, default="{}")
    laeuft_ab: Mapped[datetime] = mapped_column(UtcDateTime)
    resource: Mapped[str] = mapped_column(Text, default="")


class McpVerbraucht(Base):
    """Verbrauchte Codes und Erneuerungstokens eines Programms (die letzten 20): wieder gebracht, endet es."""

    __tablename__ = "mcp_verbraucht"

    nr: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    schluessel_id: Mapped[str] = mapped_column(String(32), index=True)
    verbraucht_am: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class McpRecht(Base):
    """Das eigene Recht eines Schluessels an einem Werkzeug, nur wo es von der Vorgabe abweicht."""

    __tablename__ = "mcp_recht"

    schluessel_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    werkzeug: Mapped[str] = mapped_column(String(64), primary_key=True)
    wert: Mapped[str] = mapped_column(String(8))


class McpAnfrage(Base):
    """Ein Aufruf, der auf das Ja des Kontos wartet (Recht „fragen“), mit festen Argumenten.

    ⚠️ **Kein Fremdschluessel auf den Schluessel**: Wird er widerrufen, bleibt die Rueckfrage und scheitert beim
    Erlauben („no longer possible“), statt still zu verschwinden."""

    __tablename__ = "mcp_anfrage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), index=True
    )
    schluessel_id: Mapped[str] = mapped_column(String(32), index=True)
    schluessel_name: Mapped[str] = mapped_column(String(200), default="")
    werkzeug: Mapped[str] = mapped_column(String(64))
    argumente: Mapped[str] = mapped_column(Text)
    pruefsumme: Mapped[str] = mapped_column(String(64))
    stand: Mapped[str] = mapped_column(String(16), index=True)
    angelegt: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    laeuft_ab: Mapped[datetime] = mapped_column(UtcDateTime)
    entschieden_am: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    entschieden_von: Mapped[str] = mapped_column(String(200), default="")
    ergebnis: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    zusammenfassung: Mapped[str] = mapped_column(Text, default="")
    gefaehrlich: Mapped[bool] = mapped_column(Boolean, default=False)


# --- Andere nex-Apps verbinden (Modul verbinden 0.1.1) ------------------------------------------------------------ #
#
# Die Tabellen des Moduls in seiner Vorlage (``verbinden_partner.SCHEMA``), als ORM-Tabellen, damit Schemapflege,
# Sicherung und Tests sie kennen. Die alten Verbindungen (``aufgabenverbindung``, ``nextime_verbindung``) bleiben, wie
# sie sind; das Modul liest sie nur (``Store.legacy``).


class VbVerbindung(Base):
    __tablename__ = "vb_connections"
    __table_args__ = (UniqueConstraint("account_id", "partner"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[str] = mapped_column(Text, ForeignKey("benutzer.id", ondelete="CASCADE"))
    partner: Mapped[str] = mapped_column(Text)
    partner_base: Mapped[str] = mapped_column(Text)
    partner_account: Mapped[str] = mapped_column(Text)
    uses: Mapped[str] = mapped_column(Text)
    grants: Mapped[str] = mapped_column(Text)
    areas_granted: Mapped[str | None] = mapped_column(Text, nullable=True)
    areas_used: Mapped[str | None] = mapped_column(Text, nullable=True)
    held: Mapped[str] = mapped_column(Text)
    issued_access_hash: Mapped[str] = mapped_column(Text, unique=True)
    issued_refresh_hash: Mapped[str] = mapped_column(Text, unique=True)
    issued_access_expires: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    used_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    ok_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(Text)
    stale_since: Mapped[str | None] = mapped_column(Text, nullable=True)
    problem: Mapped[str | None] = mapped_column(Text, nullable=True)
    partner_version: Mapped[str] = mapped_column(Text, default="", server_default="")


class VbAnlauf(Base):
    __tablename__ = "vb_pending"

    state_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    partner: Mapped[str | None] = mapped_column(Text, nullable=True)
    partner_base: Mapped[str | None] = mapped_column(Text, nullable=True)
    verifier: Mapped[str | None] = mapped_column(Text, nullable=True)
    areas_granted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class VbCode(Base):
    __tablename__ = "vb_codes"

    code_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    partner: Mapped[str | None] = mapped_column(Text, nullable=True)
    partner_base: Mapped[str | None] = mapped_column(Text, nullable=True)
    redirect_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    challenge: Mapped[str | None] = mapped_column(Text, nullable=True)
    areas_granted: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class VbVerbraucht(Base):
    __tablename__ = "vb_spent"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    connection_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[int | None] = mapped_column(Integer, nullable=True)


class VbWartend(Base):
    __tablename__ = "vb_waiting"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    partner_base: Mapped[str | None] = mapped_column(Text, nullable=True)
    token: Mapped[str | None] = mapped_column(Text, nullable=True)
    since: Mapped[str | None] = mapped_column(Text, nullable=True)


class ImmichVerbindung(Base):
    """Die Verbindung einer Person zu Immich (Modul immich, ``services/immich_store.py``): ihr eigener Schlüssel aus
    Immich, versiegelt im Zusammenhang ihres Kontos (ein Wert, der für ein Konto versiegelt ist, geht für ein anderes
    nie auf). Die Adresse gehört dem Betreiber (Einstellung ``immich_address``), nicht der Person.

    ⚠️ **Mit ``benutzer_id``**, damit ``benutzer.entfernen`` sie mitnimmt wie jede Tabelle eines Kontos."""

    __tablename__ = "immich_verbindung"

    benutzer_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("benutzer.id", ondelete="CASCADE"), primary_key=True
    )
    versiegelt: Mapped[str] = mapped_column(Text, default="")
