/* Was in der Ordnerspalte auf- und zugeklappt ist, am Konto (`/api/ordnerklappen`, Issue #32 Runde 2).
 *
 * Bis 0.39.1 stand beides nur im `localStorage` des Browsers: die offenen
 * Ordner (`nexmail.ordner_offen`) und die zugeklappten Postfächer
 * (`nexmail.eingeklappt`). Gemeldet: Browser zu, wieder auf, neu angemeldet,
 * und der Baum war wieder zu. Ein Browser, der beim Schließen seine
 * Website-Daten löscht, nimmt den Speicher mit.
 *
 * Die beiden `useGemerkt`-Schlüssel bleiben der schnelle Ort, aus dem
 * Ordnerspalte und App lesen (kein Flackern beim Start, wenn der Browser sie
 * noch hat). Dieser Haken legt den Stand des Kontos darüber:
 *
 * - Beim Start fragt er den Server. Steht dort schon etwas, gilt das.
 * - ⚠️ **Steht dort noch nie etwas, geht der Stand des Browsers einmal
 *   hinauf**, damit niemand nach dem Update seinen Baum neu aufklappen muss.
 *   Darum unterscheidet der Server „noch nie gespeichert“ von „alles zu“.
 * - Danach geht jede Änderung sofort hinauf, ohne Aufschub: Ein Pfeil wird
 *   selten geklickt, und wer gleich danach den Browser schließt, soll den
 *   Klick nicht verlieren.
 * - Scheitert eine Anfrage, bleibt der Stand im Browser stehen; die nächste
 *   Änderung schickt ohnehin den ganzen Stand.
 */
import { useEffect, useRef } from 'react'

export interface Klappstand {
  /** Kennungen der Ordner, deren Unterordner zu sehen sind. */
  offen: string[]
  /** Kennungen der zugeklappten Postfächer. */
  zu: string[]
}

export interface Serverklappstand extends Klappstand {
  gespeichert: boolean
}

/** Was nach dem Start gilt, und ob der Browser-Stand hinaufgehen muss. */
export function beimStart(
  server: Serverklappstand,
  browser: Klappstand,
): { gilt: Klappstand; hinauf: boolean } {
  if (server.gespeichert) return { gilt: { offen: server.offen, zu: server.zu }, hinauf: false }
  return { gilt: browser, hinauf: true }
}

/** Gleicher Stand, egal in welcher Reihenfolge? Dann muss nichts hinaus. */
export function gleich(a: Klappstand, b: Klappstand): boolean {
  const menge = (l: string[]) => [...new Set(l)].sort().join('\u0000')
  return menge(a.offen) === menge(b.offen) && menge(a.zu) === menge(b.zu)
}

export interface Klappweg {
  holen(): Promise<Serverklappstand>
  schreiben(stand: Klappstand): Promise<Serverklappstand>
}

/** Den Stand des Kontos über die beiden gemerkten Werte legen und Änderungen hinaufschicken. */
export function useKlappzustandAmKonto(
  weg: Klappweg,
  offen: string[],
  setOffen: (wert: string[]) => void,
  zu: string[],
  setZu: (wert: string[]) => void,
): void {
  /** Der Stand, den der Server zuletzt kennt; `null`, solange der Start läuft. */
  const bekannt = useRef<Klappstand | null>(null)
  const jetzt = useRef<Klappstand>({ offen, zu })
  jetzt.current = { offen, zu }

  useEffect(() => {
    let vorbei = false
    weg
      .holen()
      .then(async (server) => {
        if (vorbei) return
        const { gilt, hinauf } = beimStart(server, jetzt.current)
        if (hinauf) {
          const geschrieben = await weg.schreiben(gilt)
          if (vorbei) return
          bekannt.current = { offen: geschrieben.offen, zu: geschrieben.zu }
          // Während des Hinaufschickens geklickt? Dann gleich den neuen Stand hinterher.
          if (!gleich(bekannt.current, jetzt.current)) {
            const nachgereicht = jetzt.current
            bekannt.current = nachgereicht
            weg.schreiben(nachgereicht).catch(() => undefined)
          }
          return
        }
        bekannt.current = gilt
        if (!gleich(gilt, jetzt.current)) {
          setOffen(gilt.offen)
          setZu(gilt.zu)
        }
      })
      .catch(() => {
        // Server nicht erreichbar: Es gilt der Browser, und die nächste Änderung versucht es wieder.
        if (!vorbei) bekannt.current = { offen: [], zu: [] }
      })
    return () => {
      vorbei = true
    }
    // Nur beim Start; `weg` und die Setzer sind stabil genug, ein neuer Weg hieße eine neue Anmeldung.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    const vorher = bekannt.current
    if (vorher === null) return
    const stand = { offen, zu }
    if (gleich(stand, vorher)) return
    bekannt.current = stand
    weg.schreiben(stand).catch(() => {
      // Bleibt im Browser; die nächste Änderung unterscheidet sich ohnehin und schickt den ganzen Stand.
    })
  }, [weg, offen, zu])
}
