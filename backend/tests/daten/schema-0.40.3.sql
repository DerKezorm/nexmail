-- Das Schema von nexmail 0.40.3, so wie init_db es in einem leeren Datenordner anlegt: sqlite_master ohne die
-- Tabellen von SQLite selbst und ohne die Schattentabellen des Volltextindex. Fuer tests/test_schemapflege.py,
-- nicht von Hand aendern.
CREATE TABLE absenderlogo (
	domain VARCHAR(253) NOT NULL, 
	inhalt BLOB, 
	typ VARCHAR(40) NOT NULL, 
	geholt_am DATETIME NOT NULL, 
	PRIMARY KEY (domain)
);
CREATE TABLE abwesenheitsantwort (
	id INTEGER NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	gesendet DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_abwesenheit_adresse UNIQUE (konto_id, adresse), 
	FOREIGN KEY(konto_id) REFERENCES konto (id) ON DELETE CASCADE
);
CREATE TABLE adressbuch (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	farbe INTEGER NOT NULL, 
	sichtbar BOOLEAN NOT NULL, 
	reihenfolge INTEGER NOT NULL, 
	ist_lokal BOOLEAN NOT NULL, 
	art VARCHAR(16) NOT NULL, 
	herkunft VARCHAR(120) NOT NULL, 
	url TEXT NOT NULL, 
	benutzer_name VARCHAR(320) NOT NULL, 
	passwort TEXT NOT NULL, 
	oauth_zugang_id VARCHAR(32), 
	ctag VARCHAR(255) NOT NULL, 
	sync_token TEXT NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_geprueft DATETIME, 
	letzter_fehler TEXT NOT NULL, 
	ueber VARCHAR(64) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	FOREIGN KEY(oauth_zugang_id) REFERENCES oauth_zugang (id) ON DELETE SET NULL
);
CREATE TABLE adresswechsel (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	schluessel_hash VARCHAR(128) NOT NULL, 
	laeuft_ab DATETIME NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE aenderung (
	seq INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, 
	benutzer_id VARCHAR(32) NOT NULL, 
	art VARCHAR(10) NOT NULL, 
	kennung VARCHAR(40) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	weg BOOLEAN NOT NULL, 
	zeit INTEGER NOT NULL
);
CREATE TABLE anhang (
	id INTEGER NOT NULL, 
	nachricht_id INTEGER NOT NULL, 
	teil_id VARCHAR(32) NOT NULL, 
	dateiname VARCHAR(400) NOT NULL, 
	mime VARCHAR(120) NOT NULL, 
	groesse INTEGER NOT NULL, 
	cid VARCHAR(300) NOT NULL, 
	blob_hash VARCHAR(64) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(nachricht_id) REFERENCES nachricht (id) ON DELETE CASCADE
);
CREATE TABLE api_schluessel (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(80) NOT NULL, 
	schluessel_hash VARCHAR(64) NOT NULL, 
	praefix VARCHAR(16) NOT NULL, 
	stufe VARCHAR(16) NOT NULL, 
	konten_json TEXT NOT NULL, 
	aufgaben BOOLEAN DEFAULT '0' NOT NULL, 
	schlagworte BOOLEAN DEFAULT '0' NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_benutzt DATETIME, 
	gesperrt DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE app_codes (
	code_hash VARCHAR(64) NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	state VARCHAR(200) NOT NULL, 
	challenge VARCHAR(200), 
	created_at DATETIME NOT NULL, 
	expires_at DATETIME NOT NULL, 
	used_at DATETIME, 
	PRIMARY KEY (code_hash), 
	FOREIGN KEY(account_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE app_gone_siblings (
	id INTEGER NOT NULL, 
	account_id VARCHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(account_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE app_kopplung (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	geheimnis_hash VARCHAR(64) NOT NULL, 
	code_hash VARCHAR(64) NOT NULL, 
	gilt_bis DATETIME NOT NULL, 
	abgeholt DATETIME, 
	geraet VARCHAR(200) NOT NULL, 
	geraet_id VARCHAR(32), 
	angelegt DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE aufgabe (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	nachricht_id INTEGER, 
	message_id VARCHAR(500) NOT NULL, 
	betreff TEXT NOT NULL, 
	von_name VARCHAR(320) NOT NULL, 
	von_adresse VARCHAR(320) NOT NULL, 
	mail_datum DATETIME, 
	erledigt DATETIME, 
	faellig DATETIME, 
	reihenfolge INTEGER NOT NULL, 
	angelegt DATETIME NOT NULL, 
	fern_art VARCHAR(20) DEFAULT '' NOT NULL, 
	verbindung_id VARCHAR(32), 
	fern_id VARCHAR(64) DEFAULT '' NOT NULL, 
	fern_url TEXT DEFAULT '' NOT NULL, 
	fern_liste VARCHAR(200) DEFAULT '' NOT NULL, 
	fern_geloescht BOOLEAN DEFAULT '0' NOT NULL, 
	nur_gesendet BOOLEAN DEFAULT '0' NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_aufgabe_mail UNIQUE (benutzer_id, message_id)
);
CREATE TABLE aufgabenverbindung (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	art VARCHAR(20) NOT NULL, 
	name VARCHAR(80) NOT NULL, 
	zugang TEXT NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_abgeglichen DATETIME, 
	letzter_fehler VARCHAR(80) NOT NULL, 
	nur_senden BOOLEAN DEFAULT '0' NOT NULL, 
	mit_text BOOLEAN DEFAULT '0' NOT NULL, 
	ohne TEXT DEFAULT '[]' NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE ausgang (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	stand VARCHAR(16) NOT NULL, 
	an_json TEXT NOT NULL, 
	betreff TEXT NOT NULL, 
	message_id VARCHAR(500) NOT NULL, 
	versuche INTEGER NOT NULL, 
	letzter_fehler TEXT NOT NULL, 
	senden_ab DATETIME, 
	angelegt DATETIME NOT NULL, 
	gesendet DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(konto_id) REFERENCES konto (id) ON DELETE CASCADE
);
CREATE TABLE benutzer (
	id VARCHAR(32) NOT NULL, 
	nummer INTEGER, 
	benutzername VARCHAR(64) NOT NULL, 
	anzeigename VARCHAR(120) NOT NULL, 
	passwort_hash TEXT NOT NULL, 
	ist_betreiber BOOLEAN NOT NULL, 
	kontaktadresse VARCHAR(320) NOT NULL, 
	kontaktadresse_zaehlt BOOLEAN DEFAULT '1' NOT NULL, 
	kontaktadresse_bewiesen BOOLEAN DEFAULT '0' NOT NULL, 
	kontaktadresse_herkunft VARCHAR(16) DEFAULT '' NOT NULL, 
	sprache VARCHAR(16) DEFAULT '' NOT NULL, 
	browser_sprache VARCHAR(16) DEFAULT '' NOT NULL, 
	neues_passwort VARCHAR(16) DEFAULT '' NOT NULL, 
	passkey_handle VARCHAR(128) DEFAULT '' NOT NULL, 
	geraete_schluessel VARCHAR(128) DEFAULT '' NOT NULL, 
	mail_neue_anmeldung BOOLEAN DEFAULT '1' NOT NULL, 
	fehlversuche INTEGER DEFAULT '0' NOT NULL, 
	gesperrt_bis DATETIME, 
	totp_wartend TEXT DEFAULT '' NOT NULL, 
	totp_wartend_bis DATETIME, 
	angebotene_adresse VARCHAR(320) DEFAULT '' NOT NULL, 
	angebotene_adresse_von VARCHAR(200) DEFAULT '' NOT NULL, 
	abgelehnte_adresse VARCHAR(320) DEFAULT '' NOT NULL, 
	passwort_geaendert DATETIME, 
	gesperrt_seit DATETIME, 
	geloescht_am DATETIME, 
	theme VARCHAR(8) DEFAULT '' NOT NULL, 
	ki_erlaubt BOOLEAN NOT NULL, 
	ki_aktiv BOOLEAN NOT NULL, 
	ki_fremde_post BOOLEAN DEFAULT '0' NOT NULL, 
	immich_erlaubt BOOLEAN DEFAULT '1' NOT NULL, 
	ki_url VARCHAR(500) NOT NULL, 
	ki_modell VARCHAR(200) NOT NULL, 
	ki_schluessel TEXT NOT NULL, 
	ki_api VARCHAR(16) DEFAULT 'openai' NOT NULL, 
	totp_geheimnis TEXT NOT NULL, 
	totp_bestaetigt BOOLEAN NOT NULL, 
	totp_letzter_schritt INTEGER NOT NULL, 
	aufraeumen_papierkorb_tage INTEGER NOT NULL, 
	aufraeumen_junk_tage INTEGER NOT NULL, 
	aufraeumen_zuletzt DATETIME, 
	bilder_immer_laden BOOLEAN NOT NULL, 
	absenderlogos_laden BOOLEAN NOT NULL, 
	aufgaben_standard VARCHAR(200) DEFAULT '' NOT NULL, 
	aufgaben_eigene BOOLEAN DEFAULT '1' NOT NULL, 
	push_termine BOOLEAN NOT NULL, 
	push_mail BOOLEAN NOT NULL, 
	push_mail_alle_ordner BOOLEAN NOT NULL, 
	wasneu_gesehen VARCHAR(32) NOT NULL, 
	push_mail_nur_ungelesen BOOLEAN NOT NULL, 
	push_mail_buendeln BOOLEAN NOT NULL, 
	push_ruhezeit BOOLEAN NOT NULL, 
	push_ruhezeit_von VARCHAR(5) NOT NULL, 
	push_ruhezeit_bis VARCHAR(5) NOT NULL, 
	profilbild BLOB, 
	profilbild_am DATETIME, 
	profilbild_herkunft VARCHAR(16) DEFAULT '' NOT NULL, 
	gruppen_reihenfolge TEXT NOT NULL, 
	favoriten TEXT DEFAULT '' NOT NULL, 
	ordnerklappen TEXT DEFAULT '' NOT NULL, 
	kalender_vorwahl TEXT DEFAULT '' NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE bildfreigabe (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_bildfreigabe_adresse UNIQUE (benutzer_id, adresse)
);
CREATE TABLE einladung (
	id VARCHAR(32) NOT NULL, 
	schluessel_hash VARCHAR(128) NOT NULL, 
	benutzername VARCHAR(64) NOT NULL, 
	anzeigename VARCHAR(120) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	gemailt BOOLEAN DEFAULT '1' NOT NULL, 
	angelegt DATETIME NOT NULL, 
	laeuft_ab DATETIME NOT NULL, 
	eingeloest DATETIME, 
	PRIMARY KEY (id)
);
CREATE TABLE einrichtung (
	id INTEGER NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE einstellung (
	schluessel VARCHAR(64) NOT NULL, 
	wert TEXT NOT NULL, 
	PRIMARY KEY (schluessel)
);
CREATE TABLE erinnerungszustellung (
	id INTEGER NOT NULL, 
	termin_id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	vorkommen DATETIME NOT NULL, 
	kanal VARCHAR(20) NOT NULL, 
	zugestellt DATETIME NOT NULL, 
	schlummert_bis DATETIME, 
	erledigt BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_erinnerung UNIQUE (termin_id, vorkommen, kanal), 
	FOREIGN KEY(termin_id) REFERENCES termin (id) ON DELETE CASCADE
);
CREATE TABLE frueherer_name (
	id INTEGER NOT NULL, 
	konto VARCHAR(32) NOT NULL, 
	benutzername VARCHAR(64) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE geheimnis (
	schluessel VARCHAR(64) NOT NULL, 
	wert TEXT NOT NULL, 
	PRIMARY KEY (schluessel)
);
CREATE TABLE immich_verbindung (
	benutzer_id VARCHAR(32) NOT NULL, 
	versiegelt TEXT NOT NULL, 
	PRIMARY KEY (benutzer_id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE kalender (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	farbe INTEGER NOT NULL, 
	sichtbar BOOLEAN NOT NULL, 
	reihenfolge INTEGER NOT NULL, 
	art VARCHAR(16) NOT NULL, 
	herkunft VARCHAR(120) NOT NULL, 
	url TEXT NOT NULL, 
	benutzer_name VARCHAR(320) NOT NULL, 
	passwort TEXT NOT NULL, 
	oauth_zugang_id VARCHAR(32), 
	ctag VARCHAR(255) NOT NULL, 
	sync_token TEXT NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_geprueft DATETIME, 
	letzter_fehler TEXT NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	FOREIGN KEY(oauth_zugang_id) REFERENCES oauth_zugang (id) ON DELETE SET NULL
);
CREATE TABLE ki_vorgang (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	zeitpunkt DATETIME NOT NULL, 
	modell VARCHAR(200) NOT NULL, 
	auftrag VARCHAR(40) NOT NULL, 
	ziel VARCHAR(40) NOT NULL, 
	rumpf TEXT NOT NULL, 
	rein INTEGER NOT NULL, 
	raus INTEGER NOT NULL, 
	fehler VARCHAR(60) NOT NULL, 
	fehler_werte TEXT NOT NULL, 
	form VARCHAR(8) DEFAULT '' NOT NULL, 
	an VARCHAR(255) DEFAULT '' NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE kontakt (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(320) NOT NULL, 
	vorname VARCHAR(160) NOT NULL, 
	nachname VARCHAR(160) NOT NULL, 
	spitzname VARCHAR(160) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	firma VARCHAR(320) NOT NULL, 
	abteilung VARCHAR(160) NOT NULL, 
	titel VARCHAR(160) NOT NULL, 
	telefon VARCHAR(120) NOT NULL, 
	geburtstag VARCHAR(32) NOT NULL, 
	webseite VARCHAR(320) NOT NULL, 
	notiz TEXT NOT NULL, 
	nummern TEXT NOT NULL, 
	adressen TEXT NOT NULL, 
	anschriften TEXT NOT NULL, 
	adressbuch_id VARCHAR(32), 
	uid VARCHAR(255) NOT NULL, 
	href TEXT NOT NULL, 
	etag VARCHAR(255) NOT NULL, 
	roh TEXT NOT NULL, 
	schmutzig BOOLEAN NOT NULL, 
	quelle VARCHAR(16) NOT NULL, 
	verwendet INTEGER NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(adressbuch_id) REFERENCES adressbuch (id) ON DELETE CASCADE
);
CREATE TABLE kontaktgruppe (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_kontaktgruppe_name UNIQUE (benutzer_id, name)
);
CREATE TABLE kontaktgruppe_mitglied (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	gruppe_id INTEGER NOT NULL, 
	kontakt_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_gruppe_mitglied UNIQUE (gruppe_id, kontakt_id)
);
CREATE TABLE konto (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	anzeigename VARCHAR(120) NOT NULL, 
	stoerung VARCHAR(20) NOT NULL, 
	absendername VARCHAR(120) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	abwesenheit_aktiv BOOLEAN NOT NULL, 
	abwesenheit_von VARCHAR(10) NOT NULL, 
	abwesenheit_bis VARCHAR(10) NOT NULL, 
	abwesenheit_betreff VARCHAR(300) NOT NULL, 
	abwesenheit_text TEXT NOT NULL, 
	imap_server VARCHAR(255) NOT NULL, 
	imap_port INTEGER NOT NULL, 
	imap_sicherheit VARCHAR(16) NOT NULL, 
	imap_benutzer VARCHAR(320) NOT NULL, 
	imap_passwort TEXT NOT NULL, 
	smtp_server VARCHAR(255) NOT NULL, 
	smtp_port INTEGER NOT NULL, 
	smtp_sicherheit VARCHAR(16) NOT NULL, 
	smtp_benutzer VARCHAR(320) NOT NULL, 
	smtp_passwort TEXT NOT NULL, 
	oauth_zugang_id VARCHAR(32), 
	tags VARCHAR(255) NOT NULL, 
	aliase TEXT NOT NULL, 
	farbe INTEGER NOT NULL, 
	farbton VARCHAR(10) DEFAULT '' NOT NULL, 
	symbol VARCHAR(40) DEFAULT '' NOT NULL, 
	reihenfolge INTEGER NOT NULL, 
	aktiv BOOLEAN NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_geprueft DATETIME, 
	letzter_fehler TEXT NOT NULL, 
	letzter_fehler_art VARCHAR(30) NOT NULL, 
	erstabgleich_durch BOOLEAN NOT NULL, 
	namensraum VARCHAR(100) DEFAULT '' NOT NULL, 
	idle_aktiv BOOLEAN DEFAULT '0' NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	FOREIGN KEY(oauth_zugang_id) REFERENCES oauth_zugang (id) ON DELETE SET NULL
);
CREATE TABLE mail_termin (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	message_id TEXT NOT NULL, 
	kalender VARCHAR(64) NOT NULL, 
	titel TEXT NOT NULL, 
	beginn DATETIME NOT NULL, 
	ganztaegig BOOLEAN NOT NULL, 
	link TEXT NOT NULL, 
	anfrage VARCHAR(40) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE mcp_anfrage (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	schluessel_id VARCHAR(32) NOT NULL, 
	schluessel_name VARCHAR(200) NOT NULL, 
	werkzeug VARCHAR(64) NOT NULL, 
	argumente TEXT NOT NULL, 
	pruefsumme VARCHAR(64) NOT NULL, 
	stand VARCHAR(16) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	laeuft_ab DATETIME NOT NULL, 
	entschieden_am DATETIME, 
	entschieden_von VARCHAR(200) NOT NULL, 
	ergebnis TEXT, 
	zusammenfassung TEXT NOT NULL, 
	gefaehrlich BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE mcp_code (
	code_hash VARCHAR(64) NOT NULL, 
	programm_id VARCHAR(80) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	adresse TEXT NOT NULL, 
	challenge VARCHAR(128) NOT NULL, 
	stufe VARCHAR(16) NOT NULL, 
	konten_json TEXT, 
	extras_json TEXT NOT NULL, 
	laeuft_ab DATETIME NOT NULL, 
	resource TEXT NOT NULL, 
	PRIMARY KEY (code_hash), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE mcp_programm (
	id VARCHAR(80) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	adressen_json TEXT NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_benutzt DATETIME, 
	PRIMARY KEY (id)
);
CREATE TABLE mcp_recht (
	schluessel_id VARCHAR(32) NOT NULL, 
	werkzeug VARCHAR(64) NOT NULL, 
	wert VARCHAR(8) NOT NULL, 
	PRIMARY KEY (schluessel_id, werkzeug)
);
CREATE TABLE mcp_schluessel (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	schluessel_hash VARCHAR(64) NOT NULL, 
	praefix VARCHAR(24) NOT NULL, 
	stufe VARCHAR(16) NOT NULL, 
	konten_json TEXT, 
	extras_json TEXT NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_benutzt DATETIME, 
	laeuft_ab DATETIME, 
	gesperrt DATETIME, 
	programm_id VARCHAR(80), 
	erneuerung_hash VARCHAR(64), 
	angemeldet_am DATETIME, 
	erneuert_am DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE mcp_verbraucht (
	nr INTEGER NOT NULL, 
	token_hash VARCHAR(64) NOT NULL, 
	schluessel_id VARCHAR(32) NOT NULL, 
	verbraucht_am DATETIME NOT NULL, 
	PRIMARY KEY (nr)
);
CREATE TABLE nachricht (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	ordner_id INTEGER NOT NULL, 
	uid INTEGER NOT NULL, 
	message_id VARCHAR(500) NOT NULL, 
	thread_key VARCHAR(500) NOT NULL, 
	referenzen TEXT NOT NULL, 
	betreff_kern VARCHAR(500) NOT NULL, 
	von_name VARCHAR(320) NOT NULL, 
	von_adresse VARCHAR(320) NOT NULL, 
	an_json TEXT NOT NULL, 
	kopie_json TEXT NOT NULL, 
	betreff TEXT NOT NULL, 
	datum DATETIME NOT NULL, 
	angekommen DATETIME, 
	groesse INTEGER NOT NULL, 
	gelesen BOOLEAN NOT NULL, 
	markiert BOOLEAN NOT NULL, 
	beantwortet BOOLEAN NOT NULL, 
	schlagworte TEXT NOT NULL, 
	hat_anhang BOOLEAN NOT NULL, 
	hat_kalender BOOLEAN NOT NULL, 
	wichtigkeit VARCHAR(10) NOT NULL, 
	pruefer VARCHAR(255) NOT NULL, 
	dmarc_bestanden BOOLEAN NOT NULL, 
	abbestellen TEXT DEFAULT '' NOT NULL, 
	abbestellt_am DATETIME, 
	anreisser TEXT NOT NULL, 
	koerper_text TEXT NOT NULL, 
	koerper_html TEXT NOT NULL, 
	geblockte_bilder INTEGER NOT NULL, 
	koerper_geholt DATETIME, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_nachricht_uid UNIQUE (ordner_id, uid), 
	FOREIGN KEY(konto_id) REFERENCES konto (id) ON DELETE CASCADE, 
	FOREIGN KEY(ordner_id) REFERENCES ordner (id) ON DELETE CASCADE
);
CREATE VIRTUAL TABLE nachricht_fts USING fts5(
        betreff, von_name, von_adresse, anreisser, koerper_text,
        content='nachricht',
        content_rowid='id',
        tokenize="unicode61 remove_diacritics 2"
    );
CREATE TABLE nextime_verbindung (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	zugang TEXT NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	version VARCHAR(40) NOT NULL, 
	zeitzone VARCHAR(64) NOT NULL, 
	sichtbar TEXT NOT NULL, 
	ohne TEXT DEFAULT '[]' NOT NULL, 
	angelegt DATETIME NOT NULL, 
	letzter_fehler VARCHAR(80) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (benutzer_id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE oauth_anbieter (
	id VARCHAR(32) NOT NULL, 
	art VARCHAR(20) NOT NULL, 
	client_id VARCHAR(300) NOT NULL, 
	client_secret TEXT NOT NULL, 
	mandant VARCHAR(120) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE oauth_zugang (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	art VARCHAR(20) NOT NULL, 
	adresse VARCHAR(320) NOT NULL, 
	refresh TEXT NOT NULL, 
	zugriff TEXT NOT NULL, 
	ablauf DATETIME, 
	bereich TEXT NOT NULL, 
	angelegt DATETIME NOT NULL, 
	letzter_fehler TEXT NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_oauth_zugang UNIQUE (benutzer_id, art, adresse), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE oidc_anbieter (
	id VARCHAR(32) NOT NULL, 
	nummer INTEGER, 
	kuerzel VARCHAR(40) NOT NULL, 
	anzeigename VARCHAR(120) NOT NULL, 
	issuer VARCHAR(500) NOT NULL, 
	client_id VARCHAR(300) NOT NULL, 
	client_secret TEXT NOT NULL, 
	client_secret_enc TEXT DEFAULT '' NOT NULL, 
	scopes VARCHAR(500) NOT NULL, 
	aktiv BOOLEAN NOT NULL, 
	eingeschaltet BOOLEAN, 
	auto_create BOOLEAN DEFAULT '0' NOT NULL, 
	trusts_second_factor BOOLEAN DEFAULT '1' NOT NULL, 
	managed VARCHAR(20) DEFAULT '' NOT NULL, 
	position INTEGER DEFAULT '0' NOT NULL, 
	redirect_path VARCHAR(300), 
	registered_redirect VARCHAR(500) DEFAULT '' NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE oidc_verknuepfung (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	anbieter_id VARCHAR(32), 
	issuer VARCHAR(255) NOT NULL, 
	subject VARCHAR(255) NOT NULL, 
	adresse_bestaetigt BOOLEAN DEFAULT '0' NOT NULL, 
	email VARCHAR(300) DEFAULT '' NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_benutzt DATETIME, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_oidc_identitaet UNIQUE (issuer, subject), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	FOREIGN KEY(anbieter_id) REFERENCES oidc_anbieter (id) ON DELETE CASCADE
);
CREATE TABLE ordner (
	id INTEGER NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	pfad VARCHAR(512) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	rolle VARCHAR(16) NOT NULL, 
	rolle_erkannt VARCHAR(16) NOT NULL, 
	rolle_von_hand VARCHAR(16) NOT NULL, 
	abonniert BOOLEAN NOT NULL, 
	waehlbar BOOLEAN NOT NULL, 
	uidvalidity INTEGER NOT NULL, 
	hoechste_uid INTEGER NOT NULL, 
	anzahl INTEGER NOT NULL, 
	ungelesen INTEGER NOT NULL, 
	wichtigkeit_nachgezogen BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_ordner_pfad UNIQUE (konto_id, pfad), 
	FOREIGN KEY(konto_id) REFERENCES konto (id) ON DELETE CASCADE
);
CREATE TABLE passkey (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	credential_id BLOB NOT NULL, 
	public_key BLOB NOT NULL, 
	sign_count INTEGER NOT NULL, 
	name VARCHAR(80) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	UNIQUE (credential_id)
);
CREATE TABLE post_ausgang (
	id INTEGER NOT NULL, 
	an VARCHAR(320) NOT NULL, 
	betreff VARCHAR(500) NOT NULL, 
	text TEXT NOT NULL, 
	html TEXT NOT NULL, 
	art VARCHAR(32) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	naechster DATETIME, 
	versuche INTEGER NOT NULL, 
	fehler VARCHAR(500) NOT NULL, 
	verschickt DATETIME, 
	kopfzeilen TEXT DEFAULT '' NOT NULL, 
	schluessel VARCHAR(200), 
	PRIMARY KEY (id), 
	UNIQUE (schluessel)
);
CREATE TABLE push_anmeldung (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	endpunkt TEXT NOT NULL, 
	p256dh VARCHAR(200) NOT NULL, 
	auth VARCHAR(64) NOT NULL, 
	geraet VARCHAR(120) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	zuletzt_erreicht DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	UNIQUE (endpunkt)
);
CREATE TABLE regel (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	aktiv BOOLEAN NOT NULL, 
	reihenfolge INTEGER NOT NULL, 
	verknuepfung VARCHAR(8) NOT NULL, 
	bedingungen_json TEXT NOT NULL, 
	aktionen_json TEXT NOT NULL, 
	stopp BOOLEAN NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE ruecksetzung (
	id VARCHAR(32) NOT NULL, 
	schluessel_hash VARCHAR(128) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	angelegt DATETIME NOT NULL, 
	laeuft_ab DATETIME NOT NULL, 
	eingeloest DATETIME, 
	herkunft VARCHAR(16) DEFAULT 'self' NOT NULL, 
	angelegt_von VARCHAR(32), 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE schlagwort (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	atom VARCHAR(100) NOT NULL, 
	farbe INTEGER NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_schlagwort_atom UNIQUE (benutzer_id, atom)
);
CREATE TABLE signatur (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	html TEXT NOT NULL, 
	standard BOOLEAN NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE sitzung (
	id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	token_hash VARCHAR(64) NOT NULL, 
	bestaetigt BOOLEAN NOT NULL, 
	geraet VARCHAR(200) NOT NULL, 
	adresse VARCHAR(64) NOT NULL, 
	art VARCHAR(10) DEFAULT 'browser' NOT NULL, 
	merken BOOLEAN DEFAULT '1' NOT NULL, 
	stufe VARCHAR(16) DEFAULT 'full' NOT NULL, 
	anbieter_geprueft BOOLEAN DEFAULT '0' NOT NULL, 
	push_ticket VARCHAR(1024) DEFAULT '' NOT NULL, 
	push_schluessel VARCHAR(64) DEFAULT '' NOT NULL, 
	geraet_art VARCHAR(16), 
	modell VARCHAR(64), 
	system VARCHAR(64), 
	app_version VARCHAR(32), 
	weg VARCHAR(16), 
	versteht TEXT, 
	mitteilungen TEXT, 
	angelegt DATETIME NOT NULL, 
	zuletzt_gesehen DATETIME NOT NULL, 
	gueltig_bis DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE termin (
	id INTEGER NOT NULL, 
	kalender_id VARCHAR(32) NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	uid VARCHAR(500) NOT NULL, 
	href TEXT NOT NULL, 
	etag VARCHAR(255) NOT NULL, 
	roh TEXT NOT NULL, 
	titel TEXT NOT NULL, 
	beschreibung TEXT NOT NULL, 
	ort TEXT NOT NULL, 
	beginn DATETIME NOT NULL, 
	ende DATETIME NOT NULL, 
	ganztaegig BOOLEAN NOT NULL, 
	zeitzone VARCHAR(64) NOT NULL, 
	rrule TEXT NOT NULL, 
	exdate TEXT NOT NULL, 
	recurrence_id VARCHAR(64) NOT NULL, 
	sequenz INTEGER NOT NULL, 
	erinnerung INTEGER NOT NULL, 
	organisator TEXT NOT NULL, 
	teilnehmer TEXT NOT NULL, 
	eingeladen_am DATETIME, 
	fremde_antworten TEXT NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	schmutzig BOOLEAN NOT NULL, 
	aus_einladung BOOLEAN NOT NULL, 
	angelegt DATETIME NOT NULL, 
	geaendert DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_termin_uid UNIQUE (kalender_id, uid, recurrence_id), 
	FOREIGN KEY(kalender_id) REFERENCES kalender (id) ON DELETE CASCADE
);
CREATE TABLE terminantwort (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	uid VARCHAR(500) NOT NULL, 
	antwort VARCHAR(16) NOT NULL, 
	gesendet DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_terminantwort_uid UNIQUE (benutzer_id, uid)
);
CREATE TABLE textvorlage (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	inhalt_html TEXT NOT NULL, 
	reihenfolge INTEGER NOT NULL, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id)
);
CREATE TABLE vb_codes (
	code_hash TEXT NOT NULL, 
	account_id TEXT, 
	partner TEXT, 
	partner_base TEXT, 
	redirect_uri TEXT, 
	challenge TEXT, 
	areas_granted TEXT, 
	expires_at TEXT, 
	PRIMARY KEY (code_hash)
);
CREATE TABLE vb_connections (
	id TEXT NOT NULL, 
	account_id TEXT NOT NULL, 
	partner TEXT NOT NULL, 
	partner_base TEXT NOT NULL, 
	partner_account TEXT NOT NULL, 
	uses TEXT NOT NULL, 
	grants TEXT NOT NULL, 
	areas_granted TEXT, 
	areas_used TEXT, 
	held TEXT NOT NULL, 
	issued_access_hash TEXT NOT NULL, 
	issued_refresh_hash TEXT NOT NULL, 
	issued_access_expires TEXT NOT NULL, 
	created_at TEXT NOT NULL, 
	used_at TEXT, 
	ok_at TEXT, 
	state TEXT NOT NULL, 
	stale_since TEXT, 
	problem TEXT, 
	partner_version TEXT DEFAULT '' NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (account_id, partner), 
	FOREIGN KEY(account_id) REFERENCES benutzer (id) ON DELETE CASCADE, 
	UNIQUE (issued_access_hash), 
	UNIQUE (issued_refresh_hash)
);
CREATE TABLE vb_pending (
	state_hash TEXT NOT NULL, 
	account_id TEXT, 
	partner TEXT, 
	partner_base TEXT, 
	verifier TEXT, 
	areas_granted TEXT, 
	created_at TEXT, 
	PRIMARY KEY (state_hash)
);
CREATE TABLE vb_spent (
	token_hash TEXT NOT NULL, 
	connection_id TEXT, 
	at INTEGER, 
	PRIMARY KEY (token_hash)
);
CREATE TABLE vb_waiting (
	id INTEGER NOT NULL, 
	account_id TEXT, 
	partner_base TEXT, 
	token TEXT, 
	since TEXT, 
	PRIMARY KEY (id)
);
CREATE TABLE wiederherstellungscode (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	code_hash VARCHAR(64) NOT NULL, 
	verbraucht DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(benutzer_id) REFERENCES benutzer (id) ON DELETE CASCADE
);
CREATE TABLE wiedervorlage (
	id INTEGER NOT NULL, 
	benutzer_id VARCHAR(32) NOT NULL, 
	konto_id VARCHAR(32) NOT NULL, 
	message_id VARCHAR(500) NOT NULL, 
	aufwachen DATETIME NOT NULL, 
	zurueck_pfad VARCHAR(512) NOT NULL, 
	betreff_abzug TEXT NOT NULL, 
	fehlversuche INTEGER NOT NULL, 
	naechster_versuch DATETIME, 
	angelegt DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_wiedervorlage_mail UNIQUE (benutzer_id, konto_id, message_id)
);
CREATE INDEX ix_abwesenheitsantwort_konto_id ON abwesenheitsantwort (konto_id);
CREATE INDEX ix_adressbuch_benutzer_id ON adressbuch (benutzer_id);
CREATE UNIQUE INDEX ix_adresswechsel_benutzer_id ON adresswechsel (benutzer_id);
CREATE UNIQUE INDEX ix_adresswechsel_schluessel_hash ON adresswechsel (schluessel_hash);
CREATE INDEX ix_aenderung_lauf ON aenderung (benutzer_id, seq);
CREATE INDEX ix_aenderung_ziel ON aenderung (art, kennung);
CREATE INDEX ix_anhang_blob_hash ON anhang (blob_hash);
CREATE INDEX ix_anhang_nachricht_id ON anhang (nachricht_id);
CREATE INDEX ix_api_schluessel_benutzer_id ON api_schluessel (benutzer_id);
CREATE UNIQUE INDEX ix_api_schluessel_schluessel_hash ON api_schluessel (schluessel_hash);
CREATE INDEX ix_app_codes_account_id ON app_codes (account_id);
CREATE INDEX ix_app_gone_siblings_account_id ON app_gone_siblings (account_id);
CREATE INDEX ix_app_kopplung_benutzer_id ON app_kopplung (benutzer_id);
CREATE INDEX ix_app_kopplung_code_hash ON app_kopplung (code_hash);
CREATE INDEX ix_aufgabe_benutzer_id ON aufgabe (benutzer_id);
CREATE INDEX ix_aufgabe_message_id ON aufgabe (message_id);
CREATE INDEX ix_aufgabenverbindung_benutzer_id ON aufgabenverbindung (benutzer_id);
CREATE INDEX ix_ausgang_benutzer_id ON ausgang (benutzer_id);
CREATE INDEX ix_ausgang_konto_id ON ausgang (konto_id);
CREATE INDEX ix_ausgang_stand ON ausgang (stand);
CREATE UNIQUE INDEX ix_benutzer_benutzername ON benutzer (benutzername);
CREATE UNIQUE INDEX ix_benutzer_nummer ON benutzer (nummer);
CREATE INDEX ix_bildfreigabe_benutzer_id ON bildfreigabe (benutzer_id);
CREATE UNIQUE INDEX ix_einladung_schluessel_hash ON einladung (schluessel_hash);
CREATE INDEX ix_erinnerungszustellung_benutzer_id ON erinnerungszustellung (benutzer_id);
CREATE INDEX ix_erinnerungszustellung_termin_id ON erinnerungszustellung (termin_id);
CREATE INDEX ix_frueherer_name_benutzername ON frueherer_name (benutzername);
CREATE INDEX ix_frueherer_name_konto ON frueherer_name (konto);
CREATE INDEX ix_kalender_benutzer_id ON kalender (benutzer_id);
CREATE INDEX ix_ki_vorgang_benutzer_id ON ki_vorgang (benutzer_id);
CREATE INDEX ix_ki_vorgang_zeitpunkt ON ki_vorgang (zeitpunkt);
CREATE INDEX ix_kontakt_adressbuch_id ON kontakt (adressbuch_id);
CREATE INDEX ix_kontakt_benutzer_id ON kontakt (benutzer_id);
CREATE INDEX ix_kontakt_name ON kontakt (benutzer_id, name);
CREATE INDEX ix_kontakt_uid ON kontakt (uid);
CREATE INDEX ix_kontaktgruppe_benutzer_id ON kontaktgruppe (benutzer_id);
CREATE INDEX ix_kontaktgruppe_mitglied_benutzer_id ON kontaktgruppe_mitglied (benutzer_id);
CREATE INDEX ix_kontaktgruppe_mitglied_gruppe_id ON kontaktgruppe_mitglied (gruppe_id);
CREATE INDEX ix_kontaktgruppe_mitglied_kontakt_id ON kontaktgruppe_mitglied (kontakt_id);
CREATE INDEX ix_konto_benutzer_id ON konto (benutzer_id);
CREATE INDEX ix_mail_termin_benutzer_id ON mail_termin (benutzer_id);
CREATE INDEX ix_mail_termin_mail ON mail_termin (benutzer_id, message_id);
CREATE INDEX ix_mcp_anfrage_benutzer_id ON mcp_anfrage (benutzer_id);
CREATE INDEX ix_mcp_anfrage_schluessel_id ON mcp_anfrage (schluessel_id);
CREATE INDEX ix_mcp_anfrage_stand ON mcp_anfrage (stand);
CREATE INDEX ix_mcp_schluessel_benutzer_id ON mcp_schluessel (benutzer_id);
CREATE INDEX ix_mcp_schluessel_erneuerung_hash ON mcp_schluessel (erneuerung_hash);
CREATE INDEX ix_mcp_schluessel_programm_id ON mcp_schluessel (programm_id);
CREATE UNIQUE INDEX ix_mcp_schluessel_schluessel_hash ON mcp_schluessel (schluessel_hash);
CREATE INDEX ix_mcp_verbraucht_schluessel_id ON mcp_verbraucht (schluessel_id);
CREATE UNIQUE INDEX ix_mcp_verbraucht_token_hash ON mcp_verbraucht (token_hash);
CREATE INDEX ix_nachricht_benutzer_id ON nachricht (benutzer_id);
CREATE INDEX ix_nachricht_betreff ON nachricht (konto_id, betreff_kern, datum);
CREATE INDEX ix_nachricht_betreff_kern ON nachricht (betreff_kern);
CREATE INDEX ix_nachricht_konto_id ON nachricht (konto_id);
CREATE INDEX ix_nachricht_liste ON nachricht (ordner_id, datum);
CREATE INDEX ix_nachricht_message_id ON nachricht (benutzer_id, message_id);
CREATE INDEX ix_nachricht_ordner_id ON nachricht (ordner_id);
CREATE INDEX ix_nachricht_strang ON nachricht (benutzer_id, thread_key);
CREATE INDEX ix_nachricht_thread_key ON nachricht (thread_key);
CREATE INDEX ix_nachricht_ungelesen ON nachricht (ordner_id) WHERE gelesen = 0;
CREATE INDEX ix_nachricht_von_adresse ON nachricht (von_adresse);
CREATE INDEX ix_nachricht_zaehlen ON nachricht (konto_id, ordner_id, gelesen);
CREATE INDEX ix_nachricht_zeitachse ON nachricht (benutzer_id, datum);
CREATE UNIQUE INDEX ix_oauth_anbieter_art ON oauth_anbieter (art);
CREATE INDEX ix_oauth_zugang_benutzer_id ON oauth_zugang (benutzer_id);
CREATE UNIQUE INDEX ix_oidc_anbieter_kuerzel ON oidc_anbieter (kuerzel);
CREATE UNIQUE INDEX ix_oidc_anbieter_nummer ON oidc_anbieter (nummer);
CREATE INDEX ix_oidc_verknuepfung_benutzer_id ON oidc_verknuepfung (benutzer_id);
CREATE INDEX ix_oidc_verknuepfung_issuer ON oidc_verknuepfung (issuer);
CREATE INDEX ix_ordner_konto_id ON ordner (konto_id);
CREATE INDEX ix_passkey_benutzer_id ON passkey (benutzer_id);
CREATE INDEX ix_post_ausgang_naechster ON post_ausgang (naechster);
CREATE INDEX ix_push_anmeldung_benutzer_id ON push_anmeldung (benutzer_id);
CREATE INDEX ix_regel_benutzer_id ON regel (benutzer_id);
CREATE INDEX ix_regel_reihenfolge ON regel (benutzer_id, reihenfolge);
CREATE INDEX ix_ruecksetzung_benutzer_id ON ruecksetzung (benutzer_id);
CREATE UNIQUE INDEX ix_ruecksetzung_schluessel_hash ON ruecksetzung (schluessel_hash);
CREATE INDEX ix_schlagwort_benutzer_id ON schlagwort (benutzer_id);
CREATE INDEX ix_signatur_benutzer_id ON signatur (benutzer_id);
CREATE INDEX ix_signatur_konto_id ON signatur (konto_id);
CREATE INDEX ix_sitzung_benutzer_id ON sitzung (benutzer_id);
CREATE UNIQUE INDEX ix_sitzung_token_hash ON sitzung (token_hash);
CREATE INDEX ix_termin_benutzer_id ON termin (benutzer_id);
CREATE INDEX ix_termin_fenster ON termin (kalender_id, beginn);
CREATE INDEX ix_termin_kalender_id ON termin (kalender_id);
CREATE INDEX ix_terminantwort_benutzer_id ON terminantwort (benutzer_id);
CREATE INDEX ix_textvorlage_benutzer_id ON textvorlage (benutzer_id);
CREATE INDEX ix_wiederherstellungscode_benutzer_id ON wiederherstellungscode (benutzer_id);
CREATE INDEX ix_wiederherstellungscode_code_hash ON wiederherstellungscode (code_hash);
CREATE INDEX ix_wiedervorlage_benutzer_id ON wiedervorlage (benutzer_id);
CREATE INDEX ix_wiedervorlage_konto_id ON wiedervorlage (konto_id);
CREATE INDEX ix_wiedervorlage_message_id ON wiedervorlage (message_id);
CREATE UNIQUE INDEX uq_benutzer_benutzername_klein ON benutzer (lower(benutzername));
CREATE UNIQUE INDEX uq_kontakt_adresse ON kontakt (benutzer_id, adresse) WHERE adresse <> '';
CREATE UNIQUE INDEX uq_oidc_anbieter_konto ON oidc_verknuepfung (anbieter_id, benutzer_id);
CREATE UNIQUE INDEX uq_oidc_anbieter_subject ON oidc_verknuepfung (anbieter_id, subject);
CREATE TRIGGER aenderung_nachricht_aend
    AFTER UPDATE OF gelesen, markiert, beantwortet, schlagworte, ordner_id, uid, wichtigkeit ON nachricht
    WHEN NEW.gelesen IS NOT OLD.gelesen OR NEW.markiert IS NOT OLD.markiert OR NEW.beantwortet IS NOT OLD.beantwortet OR NEW.schlagworte IS NOT OLD.schlagworte OR NEW.ordner_id IS NOT OLD.ordner_id OR NEW.uid IS NOT OLD.uid OR NEW.wichtigkeit IS NOT OLD.wichtigkeit BEGIN
        
        DELETE FROM aenderung WHERE art = 'nachricht' AND kennung = NEW.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        VALUES (NEW.benutzer_id, 'nachricht', NEW.id, NEW.konto_id, 0, CAST(strftime('%s', 'now') AS INTEGER));
    
    END;
CREATE TRIGGER aenderung_nachricht_neu AFTER INSERT ON nachricht BEGIN
        
        DELETE FROM aenderung WHERE art = 'nachricht' AND kennung = NEW.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        VALUES (NEW.benutzer_id, 'nachricht', NEW.id, NEW.konto_id, 0, CAST(strftime('%s', 'now') AS INTEGER));
    
    END;
CREATE TRIGGER aenderung_nachricht_weg AFTER DELETE ON nachricht BEGIN
        
        DELETE FROM aenderung WHERE art = 'nachricht' AND kennung = OLD.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        VALUES (OLD.benutzer_id, 'nachricht', OLD.id, OLD.konto_id, 1, CAST(strftime('%s', 'now') AS INTEGER));
    
    END;
CREATE TRIGGER aenderung_ordner_aend
    AFTER UPDATE OF pfad, name, rolle, waehlbar, abonniert ON ordner
    WHEN NEW.pfad IS NOT OLD.pfad OR NEW.name IS NOT OLD.name OR NEW.rolle IS NOT OLD.rolle OR NEW.waehlbar IS NOT OLD.waehlbar OR NEW.abonniert IS NOT OLD.abonniert BEGIN
        
        DELETE FROM aenderung WHERE art = 'ordner' AND kennung = NEW.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        SELECT k.benutzer_id, 'ordner', NEW.id, NEW.konto_id, 0, CAST(strftime('%s', 'now') AS INTEGER)
        FROM konto k WHERE k.id = NEW.konto_id;
    
    END;
CREATE TRIGGER aenderung_ordner_neu AFTER INSERT ON ordner BEGIN
        
        DELETE FROM aenderung WHERE art = 'ordner' AND kennung = NEW.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        SELECT k.benutzer_id, 'ordner', NEW.id, NEW.konto_id, 0, CAST(strftime('%s', 'now') AS INTEGER)
        FROM konto k WHERE k.id = NEW.konto_id;
    
    END;
CREATE TRIGGER aenderung_ordner_weg AFTER DELETE ON ordner BEGIN
        
        DELETE FROM aenderung WHERE art = 'ordner' AND kennung = OLD.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        SELECT k.benutzer_id, 'ordner', OLD.id, OLD.konto_id, 1, CAST(strftime('%s', 'now') AS INTEGER)
        FROM konto k WHERE k.id = OLD.konto_id;
    
    END;
CREATE TRIGGER aenderung_postfach_aend
    AFTER UPDATE OF anzeigename, adresse, farbe, aktiv, tags, stoerung ON konto
    WHEN NEW.anzeigename IS NOT OLD.anzeigename OR NEW.adresse IS NOT OLD.adresse OR NEW.farbe IS NOT OLD.farbe OR NEW.aktiv IS NOT OLD.aktiv OR NEW.tags IS NOT OLD.tags OR NEW.stoerung IS NOT OLD.stoerung BEGIN
        
        DELETE FROM aenderung WHERE art = 'postfach' AND kennung = NEW.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        VALUES (NEW.benutzer_id, 'postfach', NEW.id, NEW.id, 0, CAST(strftime('%s', 'now') AS INTEGER));
    
    END;
CREATE TRIGGER aenderung_postfach_neu AFTER INSERT ON konto BEGIN
        
        DELETE FROM aenderung WHERE art = 'postfach' AND kennung = NEW.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        VALUES (NEW.benutzer_id, 'postfach', NEW.id, NEW.id, 0, CAST(strftime('%s', 'now') AS INTEGER));
    
    END;
CREATE TRIGGER aenderung_postfach_weg AFTER DELETE ON konto BEGIN
        
        DELETE FROM aenderung WHERE art = 'postfach' AND kennung = OLD.id;
        INSERT INTO aenderung (benutzer_id, art, kennung, konto_id, weg, zeit)
        VALUES (OLD.benutzer_id, 'postfach', OLD.id, OLD.id, 1, CAST(strftime('%s', 'now') AS INTEGER));
    
    END;
CREATE TRIGGER nachricht_fts_aend
    AFTER UPDATE OF betreff, von_name, von_adresse, anreisser, koerper_text ON nachricht BEGIN
        INSERT INTO nachricht_fts(nachricht_fts, rowid, betreff, von_name, von_adresse, anreisser, koerper_text)
        VALUES ('delete', old.id, old.betreff, old.von_name, old.von_adresse, old.anreisser, old.koerper_text);
        INSERT INTO nachricht_fts(rowid, betreff, von_name, von_adresse, anreisser, koerper_text) VALUES (new.id, new.betreff, new.von_name, new.von_adresse, new.anreisser, new.koerper_text);
    END;
CREATE TRIGGER nachricht_fts_neu AFTER INSERT ON nachricht BEGIN
        INSERT INTO nachricht_fts(rowid, betreff, von_name, von_adresse, anreisser, koerper_text) VALUES (new.id, new.betreff, new.von_name, new.von_adresse, new.anreisser, new.koerper_text);
    END;
CREATE TRIGGER nachricht_fts_weg AFTER DELETE ON nachricht BEGIN
        INSERT INTO nachricht_fts(nachricht_fts, rowid, betreff, von_name, von_adresse, anreisser, koerper_text)
        VALUES ('delete', old.id, old.betreff, old.von_name, old.von_adresse, old.anreisser, old.koerper_text);
    END;
