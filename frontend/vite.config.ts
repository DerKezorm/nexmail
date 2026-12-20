/// <reference types="vitest/config" />
// ⚠️ Diese Zeile ist kein Beiwerk: Ohne sie kennt Vites
// ``UserConfigExport`` den Abschnitt ``test`` nicht, und ``npx tsc --noEmit``
// bricht ab — im automatischen Bau also, nicht hier.
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Port 5175: 5173 gehoert Nexviews Vite-Server, 5174 ist der Host-Port des
// spaeteren nexmail-Containers. So koennen alle drei gleichzeitig laufen.
//
// Der Proxy schickt /api an uvicorn. Ohne ihn liefe die Oberflaeche gegen
// eine andere Herkunft, und das Sitzungs-Cookie (SameSite=Strict) faehrt
// dann nicht mit - man sucht den Fehler dann in der Anmeldung statt in der
// Entwicklungsumgebung.
//
// 8010 und nicht 8000: Auf diesem Rechner haengt schon etwas auf 8000, und
// uvicorn scheitert dann beim Start mit einem Fehler, den man erst im
// Protokoll sieht. Im Container laeuft nexmail weiterhin auf 8000 - dort ist
// es allein.
/* ⚠️ **In der Entwicklungsumgebung gab es die Inhaltsregel gar nicht.**
 * Das Dokument liefert Vite, den `Content-Security-Policy`-Kopf setzt nur das
 * Backend — also traf er hier nie zu. Genau daran ist der Fehler
 * „Bilder anzeigen tut nichts" drei Fassungen lang vorbeigelaufen: Lokal
 * erschienen die Bilder, im Container nicht, und der abgeschottete Lesebereich
 * meldet den Verstoss nicht einmal in der Konsole.
 *
 * Nachgezogen wird **nur `img-src`**, und das mit Absicht: Die vollständige
 * Regel des Servers (`script-src 'self'`, kein `ws:` in `connect-src`) würde
 * Vites eigenes Nachladen abwürgen. Was hier steht, ist die eine Zeile, an der
 * sich Bilder entscheiden — der Rest wird im Container geprüft.
 */
const BILDREGEL = "img-src 'self' data: blob:"

export default defineConfig({
  plugins: [react(), tailwindcss()],

  /* Die schnelle Ebene neben den Oberflaechen-Tests.
   *
   * ⚠️ **Sie ersetzt keinen Browser-Test.** jsdom haette keinen einzigen der
   * Fehler gefunden, die aus dem Betrieb gemeldet wurden - ueberlaufende
   * Beschriftung, abgeschnittener Auswahlwert, weisse Auswahlliste auf
   * schwarzem Grund, ein Kontextmenue ohne Wirkung. Das steht so im Kopf von
   * ``playwright.config.ts`` und bleibt richtig.
   *
   * ⚠️ **Sie steht daneben, fuer das, was ein Browser gar nicht besser
   * weiss.** Ein fehlender Uebersetzungsschluessel ist ein Textvergleich; ihn
   * im Browser zu suchen heisst, jede Ansicht einmal zu oeffnen. Am 03.09.2026
   * standen vier rohe Schluessel auf der Verwaltungsseite, und der vorhandene
   * Browser-Waechter kam nie in den Reiter, in dem sie stehen.
   *
   * ⚠️ **``environment: node``, kein jsdom.** Was hier geprueft wird,
   * braucht kein Dokument: Sprachdateien, reine Rechenfunktionen, die
   * Uebereinstimmung zweier Listen. Ein jsdom waere ein weiteres Paket in der
   * Lieferkette, das nichts traegt. Wer spaeter ein Bauteil zeichnen will,
   * holt es dann - und begruendet es dann.
   *
   * Die eine Ausnahme: ``lib/translatedPage.test.tsx`` (jsdom per Kopfzeile in
   * der Datei, nur dort). Sie muss React gegen ein Dokument zeichnen lassen,
   * das ein Uebersetzer umgebaut hat; ohne DOM gibt es nichts zu pruefen.
   */
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts', 'src/**/*.test.tsx'],
    /* ⚠️ **Feste Zeitzone, sonst misst `ziehen.test.ts` nichts.** Der teuerste
     * Fall beim Ziehen eines Termins ist die Zeitumstellung — und in UTC, wie
     * das Fliessband laeuft, gibt es sie nicht. Die Probe liefe durch, ohne
     * etwas zu pruefen. `ziehen.test.ts` weist als Erstes nach, dass die Zone
     * wirklich gilt; ohne diesen Nachweis waere die Zeile hier nur Zierde. */
    env: { TZ: 'Europe/Berlin' },
    // Die Oberflaechen-Tests laufen mit Playwright, nicht hier - sonst
    // versucht Vitest sie zu starten und scheitert an fehlendem Browser.
    exclude: ['node_modules/**', 'tests/**', 'dist/**'],
  },

  build: {
    /* Das Manifest ist die Zutatenliste des Baus: welches Stueck haengt fest
     * am Einstieg, welches wird nur bei Bedarf geholt. Ohne es muss ein
     * Gewichtswaechter raten, welche Datei wozu gehoert. Es landet in
     * ``dist/.vite/`` und wird nie ausgeliefert. */
    manifest: true,
    rollupOptions: {
      output: {
        /* ⚠️ **Das aendert am ERSTEN Besuch nichts** — dieselben Bytes,
         * nur anders verpackt. Es hilft beim zweiten: Das Geruest aus React,
         * i18next und dem Editor aendert sich nur, wenn eine Fremdbibliothek
         * erneuert wird, also selten. Nach einem nexmail-Update holt der
         * Browser deshalb nur den Anwendungsteil neu.
         *
         * Gemessen am 03.09.2026: ein einziges Stueck von 1.089,93 kB, davon
         * 380,5 kB Editor (tiptap und ProseMirror), 197,3 kB React, 58,8 kB
         * Kalenderseite, 43,9 kB i18next. Jede Zeile Anwendungscode machte
         * bisher alles davon ungueltig.
         *
         * ⚠️ **Der Editor haengt seit dem 04.09.2026 nicht mehr am Einstieg.**
         * ``lazy()`` in ``App.tsx`` holt ihn erst auf Klick; dieser Block
         * bestimmt nur noch, in welche Datei die Fremdbibliotheken wandern.
         * Der erste Besuch faellt damit von 1074 auf 528 kB.
         */
        manualChunks(id: string) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('@tiptap') || id.includes('prosemirror')) return 'editor'
          if (id.includes('i18next')) return 'sprachen'
          return 'geruest'
        },
      },
    },
  },

  /* ⚠️ **Nachgeladene Stücke kennen den Unterpfad nicht von selbst** (20.12.2026). Vite schreibt in den Bau, von wo
   * ein Stück vorab geholt wird (`modulepreload`, die CSS einer Seite), und zwar mit der Basis `/`: unter
   * `https://example.com/nexmail/` holte der Browser `/assets/KalenderPage-….css` von der Wurzel der Domain, bekam
   * 404, und die Seite lud nicht. Die `index.html` und die CSS biegt der Server um (`main._index_mit_vorbau`,
   * `_css_mit_vorbau`); in den Skripten geht das nicht, ohne sie umzuschreiben.
   *
   * `relative: true` lässt Vite die Adresse in den Skripten aus `import.meta.url` bauen, also neben dem Stück, das
   * fragt. Das gilt mit und ohne Unterpfad, und der Bau bleibt einer für alle. HTML und CSS bleiben absolut (der
   * Server kennt sie). Wächter: `tools/adressen-pruefen.mjs`. */
  experimental: {
    renderBuiltUrl(_datei, { hostType }) {
      return hostType === 'js' ? { relative: true } : undefined
    },
  },

  server: {
    port: 5175,
    strictPort: true,
    headers: {
      'Content-Security-Policy': BILDREGEL,
    },
    proxy: {
      /* ⚠️ **Umstellbar über ``NEXMAIL_API``.** Ohne das misst ein
         Oberflächenlauf immer den Server, der gerade auf 8010 hängt — und
         wenn der von gestern ist, meldet der Lauf einen Fehler, den der Code
         längst nicht mehr hat. Genau das ist am 04.09.2026 passiert: Ein
         Server im Stand 0.6.0 schickte noch fertige deutsche Sätze, und der
         Wächter dagegen sah aus, als wäre er kaputt. */
      '/api': {
        target: loadEnv('', '.', 'NEXMAIL_').NEXMAIL_API || 'http://127.0.0.1:8010',
        changeOrigin: false,
      },
    },
  },
})
