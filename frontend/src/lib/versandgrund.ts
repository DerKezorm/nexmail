/* Warum eine Nachricht nicht (an alle) hinausging, als Satz in der eingestellten Sprache.
 *
 * ⚠️ **Der Server benennt, die Oberfläche übersetzt, auch im Postausgang** (20.12.2026). Bis dahin stand dort
 * `str(Ausnahme)`, bei abgelehnten Empfängern ein rohes Python-Wörterbuch. Jetzt schickt der Server für die
 * Ablehnungen, die er kennt, eine Art (`fehler_art`) samt Werten; daraus wird `ausgang.fehler_<art>`. Ohne Art (ältere
 * Zeilen, Netzfehler) bleibt es beim Text des Servers, der für jede Gegenstelle lesbar ist. */
import type { TFunction } from 'i18next'

export interface Versandfehler {
  /** Der lesbare Text: `fehler` in der Antwort auf das Senden, `letzter_fehler` im Postausgang. */
  text: string
  fehler_art?: string
  fehler_werte?: Record<string, string>
}

export function versandgrund(t: TFunction, f: Versandfehler): string {
  if (!f.fehler_art) return f.text
  return t(`ausgang.fehler_${f.fehler_art}`, { ...(f.fehler_werte ?? {}), defaultValue: f.text })
}

/** Was der Kalender nach dem Verschicken einer Einladung sagt; `''`: alles draußen.
 *
 * ⚠️ **Eine abgelehnte Einladung sah aus wie eine zugestellte** (20.12.2026): Der Server lehnte einen Eingeladenen mit
 * 550 ab, die Mail blieb mit Warnung im Postausgang, und der Kalender sagte nichts. Jetzt dieselben Sätze wie im
 * Schreibfenster: nicht gesendet, liegt im Ausgang, oder gesendet, aber nicht an alle. */
export function einladungsmeldung(
  t: TFunction,
  stand: { stand?: string; fehler?: string; fehler_art?: string; fehler_werte?: Record<string, string> },
): string {
  if (!stand.fehler && !stand.fehler_art) return ''
  const grund = versandgrund(t, { text: stand.fehler ?? '', fehler_art: stand.fehler_art, fehler_werte: stand.fehler_werte })
  if (stand.stand === 'gescheitert') return t('kalender.einladung_nicht_gesendet', { grund })
  if (stand.stand === 'wartend') return t('kalender.einladung_im_ausgang', { grund })
  return grund
}
