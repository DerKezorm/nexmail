/* Wann eine Einladung ist, als ein Satz für die Karte im Lesebereich. */
import type { Einladung } from '../api/laden'

/** Beginn und Ende als ein Satz. Bei einem ganzen Tag ohne Uhrzeit. */
export function zeitraum(e: Pick<Einladung, 'beginn' | 'ende' | 'ganztaegig'>, sprache: string): string {
  if (!e.beginn) return ''
  if (e.ganztaegig) {
    const tag = new Date(`${e.beginn}T00:00:00`)
    const erster = tag.toLocaleDateString(sprache, { dateStyle: 'full' })
    /* ⚠️ **Das Ende eines ganzen Tages ist ausschließend** (RFC 5545): Ein
       Termin vom 10. bis 12. endet am 13. Nur der erste Tag verschwieg bis
       zum 20.12.2026 die übrigen. */
    if (!e.ende || e.ende.length !== 10) return erster
    const letzter = new Date(`${e.ende}T00:00:00`)
    letzter.setDate(letzter.getDate() - 1)
    if (letzter <= tag) return erster
    return `${erster} – ${letzter.toLocaleDateString(sprache, { dateStyle: 'full' })}`
  }
  const von = new Date(e.beginn)
  const lang = von.toLocaleString(sprache, { dateStyle: 'full', timeStyle: 'short' })
  if (!e.ende) return lang
  const bis = new Date(e.ende)
  // Am selben Tag reicht die Uhrzeit für das Ende.
  const gleicherTag = von.toDateString() === bis.toDateString()
  const ende = gleicherTag
    ? bis.toLocaleTimeString(sprache, { timeStyle: 'short' })
    : bis.toLocaleString(sprache, { dateStyle: 'full', timeStyle: 'short' })
  return `${lang} – ${ende}`
}
