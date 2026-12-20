# nexmail als ein einziger, schlanker Container.
#
# Zwei Stufen: erst wird die Oberflaeche gebaut, dann landen nur die fertigen
# Dateien im Abbild. Node und die node_modules bleiben draussen - im Betrieb
# liefert FastAPI die gebauten Dateien einfach mit aus.

# --- Stufe 1: Oberflaeche bauen ---------------------------------------------
#
# ⚠️ **`--platform=$BUILDPLATFORM` gehoert hierher, und es spart Stunden.**
# Das Abbild wird fuer amd64 *und* arm64 gebaut. Ohne diese Angabe baut Docker
# auch diese Stufe zweimal - die zweite davon unter Emulation, und ein "npm ci"
# unter emuliertem ARM ist absurd langsam.
#
# Noetig ist das nie: Aus dieser Stufe wandert unten ausschliesslich
# /build/dist weiter, und das ist HTML, CSS und JavaScript. Da steckt nichts
# Architekturabhaengiges drin.
FROM --platform=$BUILDPLATFORM node:22-alpine AS oberflaeche

WORKDIR /build

# Erst nur die Abhaengigkeitsdateien: Solange sie sich nicht aendern, nutzt
# Docker beim naechsten Bauen den Zwischenstand und spart die Minuten fuer
# "npm ci".
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build


# --- Stufe 2: Laufzeit -------------------------------------------------------
FROM python:3.13-slim

# PYTHONUNBUFFERED: Ausgaben landen sofort im Docker-Protokoll statt erst beim
# Beenden. PYTHONDONTWRITEBYTECODE: keine .pyc-Dateien im Abbild.
# PYTHONFAULTHANDLER (20.12.2026): Stuerzt der Prozess mit einem Signal ab
# (SIGSEGV, SIGABRT), schreibt Python die Rueckverfolgung aller Faeden ins
# Containerprotokoll. Bis dahin stand dort nur die letzte Zeile davor.
#
# ⚠️ NEXMAIL_CORS_ORIGINS=[] (20.12.2026): Die Vorgabe in config.py nennt den
# Vite-Server der Entwicklung (localhost:5175). Im Container liefert nexmail die
# Oberflaeche selbst aus, dort ist nichts "cross origin". Bis dahin nahm jedes
# Abbild diese zwei Herkuenfte trotzdem als erlaubt an: Eine fremde Seite auf
# Port 5175 desselben Rechners haette mit der Sitzung dessen lesen duerfen, der
# nexmail unter localhost aufruft. Wer die Variable selbst setzt, behaelt seinen
# Wert (docker run -e / compose environment gehen vor).
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONFAULTHANDLER=1 \
    NEXMAIL_DATA_DIR=/data \
    NEXMAIL_STATIC_DIR=/app/static \
    NEXMAIL_CORS_ORIGINS=[]

WORKDIR /app

# curl fuer den Healthcheck, gosu zum Ablegen der Administratorrechte beim
# Start. --no-install-recommends haelt das Abbild klein.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl gosu \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY --from=oberflaeche /build/dist ./static

# Der Benutzer, unter dem nexmail spaeter laeuft. Der Container startet zwar
# als Administrator, gibt die Rechte im Startskript aber sofort wieder ab -
# das ist noetig, um ein von aussen eingehaengtes Datenverzeichnis nutzbar zu
# machen.
RUN useradd --system --create-home --uid 1000 nexmail \
    && mkdir -p /data \
    && chown -R nexmail:nexmail /data /app

COPY docker/entrypoint.sh /entrypoint.sh
# Das sed entfernt Windows-Zeilenenden: Wer unter Windows auscheckt und baut,
# bekaeme sonst ein Skript, das Linux gar nicht erst startet.
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

VOLUME ["/data"]
# Nur eine Angabe fuer Werkzeuge, die sie auslesen - der tatsaechliche Port
# kommt aus NEXMAIL_PORT und wird im Startskript gesetzt.
EXPOSE 8000

# Der Healthcheck fragt genau das, was auch die Oberflaeche braucht. Ohne
# Anmeldung - er soll ja gerade dann antworten, wenn etwas nicht stimmt.
#
# ⚠️ **Zehn Minuten Anlauf, alle fuenf Sekunden gefragt** (20.12.2026). Ein
# Update kann beim ersten Start Tabellen umbauen (``umbau.nachruesten``), und
# solange antwortet nexmail nicht. Von selbst nimmt sich der Umbau hoechstens
# fuenf Minuten (``umbau.BUDGET_SEKUNDEN``); gemessen 1,5 s fuer 52.000 Mails,
# eine Minute fuer 500.000 auf SSD, acht bei 20 MB/s. Mit 20 s Anlauf hiesse
# das „unhealthy", und wer dann neu startet (oder ein Werkzeug, das das von
# selbst tut), bricht den Umbau ab. Ein gesunder Start ist trotzdem nach fuenf
# Sekunden „healthy": Der erste erfolgreiche Ruf beendet den Anlauf.
# ⚠️ ``--start-interval`` wirkt erst ab Docker 25; aeltere fragen auch im Anlauf
# alle 30 s. Und ein Container, der gar nicht hochkommt, gilt erst nach den zehn
# Minuten Anlauf als „unhealthy“.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10m --start-interval=5s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${NEXMAIL_PORT:-8000}/api/health" || exit 1

# ⚠️ **Ein Arbeitsprozess.** Die Datenbank ist SQLite, und der Abgleich der
# Postfaecher soll nicht mehrfach laufen - zwei Prozesse wuerden dasselbe
# Postfach gleichzeitig abfragen, und Apple wirft bei zu vielen gleichzeitigen
# IMAP-Verbindungen heraus.
ENTRYPOINT ["/entrypoint.sh"]
# Ohne "--port": den haengt das Startskript aus NEXMAIL_PORT an.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--workers", "1"]
