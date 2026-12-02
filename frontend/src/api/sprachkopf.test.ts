// @vitest-environment jsdom
/* Die Oberfläche sagt dem Server, in welcher Sprache sie spricht (Issue #27).
 *
 * Ohne die Kopfzeile baut der Server Fehler des Verbindungstests und den Kopf
 * über Antworten nach der Sprache des Browsers, nicht nach der im Konto. */
import i18next from 'i18next'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { api, sprachkopf } from './client'

beforeAll(async () => {
  await i18next.init({ lng: 'en', resources: { en: { translation: {} }, de: { translation: {} } } })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('sprachkopf', () => {
  it('nennt die Sprache der Oberfläche', async () => {
    await i18next.changeLanguage('en')
    expect(sprachkopf()).toEqual({ 'x-nex-sprache': 'en' })
    await i18next.changeLanguage('de')
    expect(sprachkopf()).toEqual({ 'x-nex-sprache': 'de' })
  })

  it('fährt bei jeder Anfrage mit', async () => {
    await i18next.changeLanguage('en')
    const gesehen: Array<Record<string, string>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_ziel: string, init: RequestInit) => {
        gesehen.push(init.headers as Record<string, string>)
        return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } })
      }),
    )
    await api.holen('/api/konten')
    expect(gesehen[0]?.['x-nex-sprache']).toBe('en')
  })
})
