/** Eine abgelehnte Einladung sah im Kalender aus wie eine zugestellte (20.12.2026). */
import type { TFunction } from 'i18next'
import { describe, expect, it } from 'vitest'

import { einladungsmeldung } from './versandgrund'

const t = ((k: string, w?: Record<string, unknown>) => `${k}${w ? JSON.stringify(w) : ''}`) as unknown as TFunction

describe('einladungsmeldung', () => {
  it('schweigt, wenn alles draußen ist, auch bei einem älteren Server', () => {
    expect(einladungsmeldung(t, { empfaenger: 1, stand: 'gesendet', fehler: '', fehler_art: '', fehler_werte: {} } as never)).toBe('')
    expect(einladungsmeldung(t, { empfaenger: 2 } as never)).toBe('')
  })

  it('nennt eine endgültige Ablehnung', () => {
    const satz = einladungsmeldung(t, {
      stand: 'gescheitert',
      fehler: 'niemand@example.com (550 5.1.1 User unknown)',
      fehler_art: 'empfaenger_abgelehnt',
      fehler_werte: { empfaenger: 'niemand@example.com (550 5.1.1 User unknown)' },
    })
    expect(satz).toContain('kalender.einladung_nicht_gesendet')
    expect(satz).toContain('ausgang.fehler_empfaenger_abgelehnt')
    expect(satz).toContain('niemand@example.com')
  })

  it('sagt, dass sie im Ausgang liegt, und dass nicht alle sie bekamen', () => {
    expect(einladungsmeldung(t, { stand: 'wartend', fehler: 'Verbindung weg' })).toContain('kalender.einladung_im_ausgang')
    const teilweise = einladungsmeldung(t, {
      stand: 'gesendet',
      fehler: 'x',
      fehler_art: 'teilweise_zugestellt',
      fehler_werte: { empfaenger: 'niemand@example.com' },
    })
    expect(teilweise).toContain('ausgang.fehler_teilweise_zugestellt')
    expect(teilweise).not.toContain('kalender.einladung_')
  })
})
