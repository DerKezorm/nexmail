import i18next from 'i18next'
import { beforeAll, describe, expect, it } from 'vitest'

import { GRUNDEINSTELLUNG, ressourcen } from '../i18n'
import { versandgrund } from './versandgrund'

const i18n = i18next.createInstance()

beforeAll(async () => {
  await i18n.init({
    resources: { de: { translation: await ressourcen('de') }, en: { translation: await ressourcen('en') } },
    lng: 'de',
    ...GRUNDEINSTELLUNG,
  })
})

const ABGELEHNT = 'niemand@example.com (550 5.1.1 User unknown)'

describe('versandgrund', () => {
  for (const sprache of ['de', 'en']) {
    it(`${sprache}: jede Art ist ein Satz mit ihren Werten`, async () => {
      await i18n.changeLanguage(sprache)
      for (const [art, werte] of [
        ['empfaenger_abgelehnt', { empfaenger: ABGELEHNT }],
        ['empfaenger_voruebergehend', { empfaenger: ABGELEHNT }],
        ['teilweise_zugestellt', { empfaenger: ABGELEHNT }],
        ['versand_abgelehnt', { antwort: '552 5.3.4 too big' }],
        ['versand_voruebergehend', { antwort: '451 4.3.0 later' }],
      ] as const) {
        const satz = versandgrund(i18n.t, { text: 'roh', fehler_art: art, fehler_werte: werte })
        expect(satz).not.toBe('roh')
        expect(satz).not.toContain('ausgang.')
        expect(satz).not.toContain('{{')
        for (const wert of Object.values(werte)) expect(satz).toContain(wert)
      }
    })
  }

  it('ohne Art bleibt es beim Text des Servers', () => {
    expect(versandgrund(i18n.t, { text: 'Connection refused' })).toBe('Connection refused')
  })

  it('eine unbekannte Art zeigt den Text statt eines rohen Schlüssels', () => {
    expect(versandgrund(i18n.t, { text: 'x@example.com (550 nope)', fehler_art: 'gibt_es_nicht' })).toBe(
      'x@example.com (550 nope)',
    )
  })
})
