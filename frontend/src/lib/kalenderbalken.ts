/* Mehrtägige Termine als ein Balken über ihre Tage (Issue #33).
 *
 * Bis 0.38 stand ein Termin vom 5. bis 7. im Monat dreimal da, als drei
 * gleiche Zeilen, und nichts sagte, dass es einer ist. Jetzt läuft er als ein
 * Balken durch die Woche; reicht er in die nächste, geht er dort weiter, mit
 * offener Kante.
 *
 * Dieselbe Regel wie nextime (`features/views/layout.ts`, `multiDay`, `bars`),
 * damit ein Termin in beiden Apps gleich aussieht: mehrtägig ist ein
 * ganztägiger Termin über mehr als einen Tag oder ein Termin mit Uhrzeit, der
 * 24 Stunden oder länger über mehrere Tage dauert. Ein Abend, der nach
 * Mitternacht endet („Kino 21:30–00:15“), ist es nicht: Er steht an beiden
 * Tagen als gewöhnliche Zeile.
 */
import { alsDatum, type TagVorkommen } from './kalendertage'

/** Erster und letzter Kalendertag als `JJJJ-MM-TT`, beide eingeschlossen. */
export function tageVon(e: TagVorkommen): { erster: string; letzter: string } {
  if (e.ganztaegig) {
    // ⚠️ Ganztägig ist ein Datum, das Ende ausschließend (siehe `imTag`).
    const erster = e.beginn.slice(0, 10)
    const ende = new Date(`${e.ende.slice(0, 10)}T12:00:00`)
    ende.setDate(ende.getDate() - 1)
    const letzter = alsDatum(ende)
    return { erster, letzter: letzter < erster ? erster : letzter }
  }
  const a = new Date(e.beginn)
  const b = new Date(e.ende)
  const erster = alsDatum(a)
  // Endet er um Mitternacht, endet er am Tag davor.
  const mitternacht = b > a && b.getHours() === 0 && b.getMinutes() === 0 && b.getSeconds() === 0
  const ende = new Date(b)
  if (mitternacht) ende.setDate(ende.getDate() - 1)
  const letzter = alsDatum(ende)
  return { erster, letzter: letzter < erster ? erster : letzter }
}

export function mehrtaegig(e: TagVorkommen): boolean {
  const { erster, letzter } = tageVon(e)
  if (letzter <= erster) return false
  return e.ganztaegig || Date.parse(e.ende) - Date.parse(e.beginn) >= 86_400_000
}

export interface Balken<T> {
  termin: T
  /** Spalten in `daten`, beide eingeschlossen. */
  von: number
  bis: number
  /** Die Zeile innerhalb der Woche, von oben. */
  bahn: number
  /** Fängt vor der Woche an bzw. hört nach ihr auf: Dort keine runde Ecke. */
  offenVorn: boolean
  offenHinten: boolean
}

/** Die Balken einer Woche (`daten` = ihre Tage als `JJJJ-MM-TT`), jeder in der
 *  obersten freien Bahn. Früher Beginnende zuerst, bei gleichem Beginn die
 *  längeren: So liegen die langen oben und laufen nicht im Zickzack. */
export function balkenDerWoche<T extends TagVorkommen & { titel: string }>(
  termine: readonly T[],
  daten: readonly string[],
): Balken<T>[] {
  const gefunden: Balken<T>[] = []
  const belegt: boolean[][] = []
  const mitTagen = termine.filter(mehrtaegig).map((termin) => ({ termin, ...tageVon(termin) }))
  mitTagen.sort(
    (a, b) =>
      a.erster.localeCompare(b.erster) || b.letzter.localeCompare(a.letzter) || a.termin.titel.localeCompare(b.termin.titel),
  )
  for (const { termin, erster, letzter } of mitTagen) {
    const von = daten.findIndex((d) => d >= erster)
    let bis = -1
    for (let i = daten.length - 1; i >= 0; i--)
      if (daten[i] <= letzter) {
        bis = i
        break
      }
    if (von < 0 || bis < von) continue
    let bahn = 0
    while (Array.from({ length: bis - von + 1 }, (_, s) => belegt[bahn]?.[von + s]).some(Boolean)) bahn++
    belegt[bahn] = belegt[bahn] ?? []
    for (let i = von; i <= bis; i++) belegt[bahn][i] = true
    gefunden.push({ termin, von, bis, bahn, offenVorn: erster < daten[von], offenHinten: letzter > daten[bis] })
  }
  return gefunden
}
