/* Der Wächter für den Unterpfad: Kennt ein Skript des Baus eine Adresse unter `/assets/` von der Wurzel aus?
 *
 *   node tools/adressen-pruefen.mjs        (nach `npm run build`)
 *
 * ⚠️ **Warum es das gibt** (20.12.2026). Unter einem Unterpfad (`NEXMAIL_URL_BASE=/nexmail`) holte der Browser die
 * CSS und die Vorab-Stücke einer nachgeladenen Seite von `/assets/…`, also von der Wurzel der Domain: 404, und die
 * Seite lud nicht. Ohne Unterpfad fällt das nie auf, und der Fehler stand in keinem Test. Seitdem baut Vite diese
 * Adressen aus `import.meta.url` (`renderBuiltUrl` in `vite.config.ts`). Bricht diese Prüfung ab, hat ein Update
 * von Vite oder eine neue Einstellung die absoluten Adressen zurückgebracht; dann dort nachsehen, nicht hier
 * lockern.
 *
 * Geprüft werden Zeichenketten in den Skripten, die mit `assets/` oder `/assets/` beginnen. Die `index.html` und die
 * Stilblätter dürfen sie tragen: Die biegt der Server um (`main._index_mit_vorbau`, `_css_mit_vorbau`).
 */

import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

const ordner = path.join(import.meta.dirname, '..', 'dist', 'assets')
let dateien
try {
  dateien = readdirSync(ordner).filter((name) => name.endsWith('.js'))
} catch {
  console.error(`No build found in ${ordner}. Run "npm run build" first.`)
  process.exit(2)
}
if (dateien.length === 0) {
  console.error(`No scripts in ${ordner}. Run "npm run build" first.`)
  process.exit(2)
}

const MUSTER = /["'`]\/?assets\/[^"'`]*/g
const funde = []
for (const name of dateien) {
  const inhalt = readFileSync(path.join(ordner, name), 'utf8')
  for (const treffer of inhalt.matchAll(MUSTER)) funde.push(`${name}: ${treffer[0].slice(0, 80)}`)
  // Vites Helfer fürs Vorab-Holen mit fester Basis: `function(e){return"/"+e}`.
  if (/return\s*["']\/["']\s*\+/.test(inhalt) && inhalt.includes('modulepreload')) {
    funde.push(`${name}: preload helper with the fixed base "/"`)
  }
}

if (funde.length > 0) {
  console.error('These scripts load files from the root of the domain and break under a sub-path:')
  for (const fund of funde.slice(0, 20)) console.error(`  ${fund}`)
  if (funde.length > 20) console.error(`  … and ${funde.length - 20} more`)
  process.exit(1)
}
console.log(`${dateien.length} scripts, none loads from the root of the domain.`)
