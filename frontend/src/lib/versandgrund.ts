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
