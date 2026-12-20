/* Die Anfragen des Bausteins verbinden (andere nex-Apps) über nexmails `modulAnfrage`.
 *
 * ⚠️ **Der Baustein liest die Absage aus `detail` als Objekt** (`code`, `partner`, `app`, `fields`), wie der Server
 * sie schickt. `ModulFehler` trägt in `detail` aber nur die Kennung als Zeichenkette (73 Stellen in nexmail lesen sie
 * so) und das Objekt in `rohdetail`. Bis zum 20.12.2026 ging deshalb der Partner verloren: Nach „Ablehnen“ bei
 * nextasks kam man ohne `#nextasks` zurück, und keine Karte sagte, dass abgelehnt wurde. Wie `immichAnfrage`
 * reicht diese Hülle dem Baustein den Fehler in seiner Form. */
import { ApiFehler, modulAnfrage } from './client'
import type { VerbindenRequest } from '../vendor/nexverbinden'

/** Eine Absage in der Form, die der Baustein liest: `detail` ist das Objekt des Servers, sonst die Kennung. */
export class VerbindenFehler extends Error {
  constructor(
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(typeof detail === 'string' ? detail : String((detail as { code?: unknown } | null)?.code ?? 'fehler'))
  }
}

export function alsVerbindenFehler(fehler: unknown): unknown {
  if (!(fehler instanceof ApiFehler)) return fehler
  const roh = (fehler as { rohdetail?: unknown }).rohdetail
  return new VerbindenFehler(fehler.status, roh && typeof roh === 'object' ? roh : fehler.detail)
}

export const verbindenAnfrage: VerbindenRequest = async <T,>(pfad: string, init: Parameters<VerbindenRequest>[1] = {}) => {
  try {
    return await modulAnfrage<T>(pfad, { method: init?.method, body: init?.body })
  } catch (fehler) {
    throw alsVerbindenFehler(fehler)
  }
}
