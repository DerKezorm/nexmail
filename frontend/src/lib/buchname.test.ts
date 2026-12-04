import { describe, expect, it } from 'vitest'
import de from '../i18n/de.json'
import en from '../i18n/en.json'
import { buchName, LOKAL_NAME } from './buchname'

const t = (schluessel: string) => `[${schluessel}]`

describe('buchName', () => {
  it('übersetzt das lokale Buch mit dem Namen vom Server (Issue #31)', () => {
    expect(buchName({ name: LOKAL_NAME, ist_lokal: true }, t)).toBe('[kontakte.buch_lokal_name]')
  })

  it('lässt ein umbenanntes lokales Buch, wie es heißt', () => {
    expect(buchName({ name: 'Familie', ist_lokal: true }, t)).toBe('Familie')
  })

  it('lässt ein verbundenes Buch mit demselben Namen, wie es heißt', () => {
    expect(buchName({ name: LOKAL_NAME, ist_lokal: false }, t)).toBe(LOKAL_NAME)
  })

  it('die deutsche Übersetzung ist der Name vom Server, die englische nicht', () => {
    expect(de.kontakte.buch_lokal_name).toBe(LOKAL_NAME)
    expect(en.kontakte.buch_lokal_name).toBe('My contacts')
  })
})
