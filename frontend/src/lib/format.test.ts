import { describe, expect, it } from 'vitest'

import { initialen } from './format'

describe('initialen', () => {
  it('überspringt Emoji und schneidet keines halb (20.12.2026)', () => {
    expect(initialen({ name: 'Kai 🚴 Reuter', adresse: 'kai@example.com' })).toBe('KR')
    expect(initialen({ name: '🎉 Party', adresse: 'p@example.com' })).toBe('PA')
    expect(initialen({ name: '🎉', adresse: 'p@example.com' })).toBe('?')
  })

  it('bleibt bei gewöhnlichen Namen und Adressen, wie es war', () => {
    expect(initialen({ name: 'Jörn Dreßler', adresse: 'j@example.com' })).toBe('JD')
    expect(initialen({ name: '', adresse: 'info@example.com' })).toBe('IE')
    expect(initialen({ name: 'Ödön', adresse: '' })).toBe('ÖD')
    expect(initialen({ name: '', adresse: '' })).toBe('?')
  })
})
