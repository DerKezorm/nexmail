/* Die Favoriten der Ordnerspalte, am Konto gespeichert (`/api/favoriten`).
 *
 * Bis 0.35.3 hielt jeder Browser sie selbst in `localStorage`
 * (`nexmail.favoriten`). Seitdem gilt die Liste des Kontos, damit Browser und
 * iPhone-App dieselben zeigen.
 *
 * ⚠️ **Die Browser-Liste wandert genau einmal hinauf**, und nur, wenn die des
 * Kontos noch leer ist: Ein zweiter Browser mit einer älteren Liste soll die
 * schon gepflegte nicht überschreiben. Danach verschwindet der Schlüssel und
 * eine Marke bleibt stehen. Ohne Marke käme die alte Liste wieder hoch, sobald
 * jemand alle Favoriten abwählt (dann ist die des Kontos ja wieder leer). Die
 * Entscheidung steckt in `uebernahmeListe`, der Ablauf in `favoritenLaden`;
 * beides ohne React, damit es sich ohne Browser prüfen lässt. */

/** Der alte Schlüssel der Browser-Liste. */
export const FAVORITEN_SCHLUESSEL = 'nexmail.favoriten'
/** Steht er, ist die Browser-Liste erledigt (hochgeladen oder verworfen). */
export const UEBERNOMMEN_MARKE = 'nexmail.favoriten.uebernommen'

export interface Favoritenspeicher {
  lesen(schluessel: string): string | null
  setzen(schluessel: string, wert: string): void
  entfernen(schluessel: string): void
}

/** Was im Browser steht: eine JSON-Liste von Kennungen. Kaputtes zählt als leer. */
export function browserListe(roh: string | null): string[] {
  if (!roh) return []
  try {
    const wert: unknown = JSON.parse(roh)
    return Array.isArray(wert)
      ? wert.filter((k): k is string => typeof k === 'string' && k.trim() !== '')
      : []
  } catch {
    return []
  }
}

/** Die Liste, die einmal hinaufgeht, oder `null`, wenn nichts zu tun ist. */
export function uebernahmeListe(
  server: string[],
  browser: string[],
  schonUebernommen: boolean,
): string[] | null {
  if (schonUebernommen || server.length > 0 || browser.length === 0) return null
  return [...new Set(browser)]
}

/** Stern an oder aus: hinten anhängen bzw. herausnehmen, sonst bleibt die Reihenfolge. */
export function favoritUmschalten(liste: string[], id: string): string[] {
  return liste.includes(id) ? liste.filter((k) => k !== id) : [...liste, id]
}

/** Beim Start: die Liste des Kontos holen und, falls nötig, die des Browsers
 *  einmal hochladen. Scheitert das Hochladen, bleibt der Browser-Schlüssel
 *  stehen, und der nächste Start versucht es wieder. */
export async function favoritenLaden(
  holen: () => Promise<string[]>,
  hochladen: (liste: string[]) => Promise<string[]>,
  speicher: Favoritenspeicher,
): Promise<string[]> {
  const server = await holen()
  const roh = speicher.lesen(FAVORITEN_SCHLUESSEL)
  const marke = speicher.lesen(UEBERNOMMEN_MARKE) !== null
  const zuLaden = uebernahmeListe(server, browserListe(roh), marke)
  const ergebnis = zuLaden ? await hochladen(zuLaden) : server
  if (!marke) {
    if (roh !== null) speicher.entfernen(FAVORITEN_SCHLUESSEL)
    speicher.setzen(UEBERNOMMEN_MARKE, '1')
  }
  return ergebnis
}

/** `localStorage`, der im privaten Modus oder bei vollem Speicher nichts wirft. */
export const browserSpeicher: Favoritenspeicher = {
  lesen: (k) => {
    try {
      return localStorage.getItem(k)
    } catch {
      return null
    }
  },
  setzen: (k, v) => {
    try {
      localStorage.setItem(k, v)
    } catch {
      // Ohne Speicher keine Marke; dann wird beim nächsten Start nur wieder gefragt.
    }
  },
  entfernen: (k) => {
    try {
      localStorage.removeItem(k)
    } catch {
      // wie oben
    }
  },
}
