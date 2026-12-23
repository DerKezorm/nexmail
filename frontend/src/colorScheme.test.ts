/**
 * Was der Browser selbst zeichnet (Kalender eines Datumsfelds, Rollbalken), folgt hell und dunkel nur, wenn die Seite
 * sagt, welches von beiden sie ist. Sie sagte es nie: Das Kalendersymbol stand schwarz auf der dunklen Fläche.
 */
import { describe, expect, it } from 'vitest'

// Erst zur Laufzeit geladen: Das TypeScript der Seite kennt keine Node-Typen. vitest läuft in frontend/.
const fsName = 'node:fs'
const fs = (await import(/* @vite-ignore */ fsName)) as { readFileSync: (file: string, encoding: string) => string }
const css = fs.readFileSync('src/styles/index.css', 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
const start = fs.readFileSync('src/Start.tsx', 'utf8')

/** Das letzte `color-scheme` aller Regeln mit genau diesem Selektor. */
function schema(selektor: string): string | undefined {
  let gefunden: string | undefined
  for (const regel of css.matchAll(/([^{};]+)\{([^{}]*)\}/g)) {
    if (regel[1].trim() !== selektor) continue
    gefunden = /(?:^|[;\s])color-scheme:\s*([^;]+);/.exec(regel[2])?.[1].trim() ?? gefunden
  }
  return gefunden
}

describe('Was der Browser selbst zeichnet', () => {
  it('ist ohne Attribut dunkel, wie die Oberfläche', () => expect(schema(':root')).toBe('dark'))
  it('ist hell, wenn die Oberfläche hell ist', () => expect(schema(":root[data-theme='light']")).toBe('light'))
  // Hängt die Oberfläche ihr Attribut eines Tages anders, gälten die zwei Regeln oben für nichts mehr.
  it('hängt am selben Attribut wie die Farben', () => expect(start).toContain("setAttribute('data-theme', 'light')"))
})
