/**
 * Was der Listenkopf zählt („250 Nachrichten · 14 ungelesen“).
 *
 * ⚠️ **Die Zahlen des Ordners, nicht die der geladenen Seite** (20.12.2026).
 * Die Liste hält eine Seite (60 Zeilen); der Kopf zählte sie und sagte „60
 * Nachrichten · 10 ungelesen“, wo der Ordner 250 und 14 hatte, und der
 * Ordnerbaum daneben 14. Eine Zahl, eine Quelle: Die Zähler kommen vom
 * Server wie im Baum. Nur wo der Server keine passende Zahl hat (Suche,
 * Schlagwort, Markierte), zählt der Kopf weiter, was da ist.
 */
import type { Konto, Ordner } from '../daten/typen'

export interface Kopfzahlen {
  anzahl: number
  ungelesen: number
}

export function kopfzahlen(a: {
  ziel: { typ: string; id?: string }
  ordner: readonly Ordner[]
  konten: readonly Konto[]
  gruppe: string
  filter: string
  schlagwortFilter: string
  suche: boolean
}): Kopfzahlen | null {
  if (a.suche || a.schlagwortFilter || (a.filter !== 'alle' && a.filter !== 'ungelesen')) return null
  let gemeint: readonly Ordner[]
  if (a.ziel.typ === 'ordner') {
    gemeint = a.ordner.filter((o) => o.id === a.ziel.id)
  } else if (a.ziel.typ === 'alle') {
    // Dieselbe Gruppe wie `gefilterteKontoIds` in `App`: leer heißt alle.
    const g = a.gruppe.toLowerCase()
    const konten = g
      ? new Set(a.konten.filter((k) => (k.tags ?? []).some((w) => w.toLowerCase() === g)).map((k) => k.id))
      : null
    gemeint = a.ordner.filter((o) => o.rolle === 'posteingang' && (!konten || konten.size === 0 || konten.has(o.kontoId)))
  } else {
    return null
  }
  if (gemeint.length === 0) return null
  const ungelesen = gemeint.reduce((s, o) => s + o.ungelesen, 0)
  const anzahl = a.filter === 'ungelesen' ? ungelesen : gemeint.reduce((s, o) => s + o.anzahl, 0)
  return { anzahl, ungelesen }
}
