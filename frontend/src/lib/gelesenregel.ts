/* Die Regel „als gelesen markieren nach …" (Einstellung Darstellung).
 *
 * ⚠️ **Jeder Weg, eine Mail anzuzeigen, markiert gleich.** Bis 17.12.2026 hing
 * die Regel nur am Lesebereich des Hauptfensters. Das eigene Fenster
 * (`?nachricht=<id>`, `?mail=<Message-ID>`) zeigte die Mail, ließ sie aber
 * ungelesen — in nexmail und überall, wo der Stand ankommt. Aufgefallen an
 * einem Programm, das eine Mail aus seiner Liste genau so öffnet. Deshalb lebt die
 * Regel hier, und beide Stellen in `App.tsx` rufen sie auf
 * (`gelesenregel.test.tsx` hält das fest).
 */
import { useEffect, useRef, type RefObject } from 'react'

/** Wie lange eine offene Mail stehen muss, bis sie als gelesen gilt, in
 * Millisekunden — oder `null`, wenn nichts zu markieren ist. `gelesenNach` in
 * Sekunden: 0 heißt sofort, −1 nur von Hand. */
export function gelesenNachMs(
  nachricht: { id: string; gelesen: boolean } | null,
  gelesenNach: number,
  alsUngelesenGewollt: string | null = null,
): number | null {
  if (!nachricht || nachricht.gelesen) return null
  if (alsUngelesenGewollt === nachricht.id) return null
  // ⚠️ **−1 heißt: nur von Hand.** Wer das einstellt, will ausdrücklich,
  // dass Öffnen nichts verändert — dann darf auch keine Uhr laufen.
  if (gelesenNach < 0) return null
  return Math.max(0, gelesenNach) * 1000
}

/** Markiert die angezeigte Mail nach der eingestellten Zeit als gelesen.
 *
 * Wer weiterblättert, bevor die Zeit um ist, hat die Mail nicht gelesen —
 * dann wird auch nichts markiert. `alsUngelesenGewollt` trägt die Mail, die
 * jemand ausdrücklich auf ungelesen gesetzt hat, während sie offen ist; sie
 * bleibt ungelesen, bis eine andere Mail offen ist. */
export function useGelesenRegel(
  nachricht: { id: string; gelesen: boolean } | null,
  gelesenNach: number,
  markieren: (id: string) => void,
  alsUngelesenGewollt?: RefObject<string | null>,
) {
  const uhr = useRef<number | undefined>(undefined)
  useEffect(() => {
    window.clearTimeout(uhr.current)
    const ms = gelesenNachMs(nachricht, gelesenNach, alsUngelesenGewollt?.current ?? null)
    if (ms === null || !nachricht) return
    const id = nachricht.id
    uhr.current = window.setTimeout(() => markieren(id), ms)
    return () => window.clearTimeout(uhr.current)
  }, [nachricht, gelesenNach, markieren, alsUngelesenGewollt])
}
