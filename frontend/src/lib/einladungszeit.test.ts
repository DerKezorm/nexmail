import { describe, expect, it } from 'vitest'
import { zeitraum } from './einladungszeit'

describe('zeitraum', () => {
  it('nennt bei einem mehrtägigen ganzen Tag den ersten und den letzten Tag', () => {
    const satz = zeitraum({ beginn: '2026-12-28', ende: '2026-12-31', ganztaegig: true }, 'de-DE')
    expect(satz).toBe('Montag, 28. Dezember 2026 – Mittwoch, 30. Dezember 2026')
  })

  it('nennt bei einem einzelnen ganzen Tag nur ihn', () => {
    expect(zeitraum({ beginn: '2026-12-28', ende: '2026-12-29', ganztaegig: true }, 'de-DE')).toBe(
      'Montag, 28. Dezember 2026',
    )
    expect(zeitraum({ beginn: '2026-12-28', ende: '', ganztaegig: true }, 'de-DE')).toBe(
      'Montag, 28. Dezember 2026',
    )
  })

  it('spricht die Sprache der Oberfläche', () => {
    expect(zeitraum({ beginn: '2026-12-28', ende: '2026-12-30', ganztaegig: true }, 'en-US')).toBe(
      'Monday, December 28, 2026 – Tuesday, December 29, 2026',
    )
  })
})
