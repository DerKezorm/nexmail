/* Gelesen und markiert für eine Auswahl: was die Antwort des Servers an der
 * Anzeige ändert.
 *
 * ⚠️ **Ein Aufruf für die ganze Auswahl** (20.12.2026). Bis dahin rief die
 * Oberfläche `/flags` je Mail, und jeder Aufruf meldete sich neu beim Postfach
 * an: 50 Mails markieren dauerte 3 bis 22 s. Jetzt kommt eine Antwort, und sie
 * sagt Kennung für Kennung, was gesetzt ist, und je Ordner die gezählte Zahl
 * der Ungelesenen (eine Zahl, eine Quelle: der Server zählt).
 */

export interface Flagwunsch {
  gelesen?: boolean
  markiert?: boolean
}

export interface Flagstand {
  /** Kennungen, die jetzt so stehen wie gewünscht. */
  gesetzt: number[]
  /** Kennungen, deren Postfach nicht mitmachte oder die es nicht mehr gibt. */
  nicht_gesetzt: number[]
  /** Ordner-Kennung zu ihrer Zahl der Ungelesenen, vom Server gezählt. */
  ungelesen: Record<string, number>
}

/** Den Wunsch an genau die Mails legen, die der Server gesetzt hat. */
export function flagsAnwenden<T extends { id: string }>(
  alle: T[],
  stand: Pick<Flagstand, 'gesetzt'>,
  wunsch: Flagwunsch,
): T[] {
  const gesetzt = new Set(stand.gesetzt.map(String))
  if (gesetzt.size === 0) return alle
  return alle.map((n) => (gesetzt.has(n.id) ? { ...n, ...wunsch } : n))
}

/** Die Zähler der Ordner aus der Antwort übernehmen; andere bleiben, wie sie sind. */
export function zaehlerUebernehmen<O extends { id: string | number; ungelesen: number }>(
  ordner: O[],
  stand: Pick<Flagstand, 'ungelesen'>,
): O[] {
  const zahlen = stand.ungelesen ?? {}
  if (Object.keys(zahlen).length === 0) return ordner
  return ordner.map((o) =>
    String(o.id) in zahlen ? { ...o, ungelesen: zahlen[String(o.id)] } : o,
  )
}
