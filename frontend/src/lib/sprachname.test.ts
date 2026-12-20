import { afterEach, describe, expect, it, vi } from 'vitest'

import { mitSprachnamen, sprachenFetcher, sprachname } from './sprachname'

afterEach(() => vi.unstubAllGlobals())

describe('sprachname', () => {
  it('nennt eine Sprache in ihr selbst, mit großem Anfang', () => {
    expect(sprachname('fr')).toBe('Français')
    expect(sprachname('nl')).toBe('Nederlands')
  })

  it('bleibt beim Code, wenn der Browser die Sprache nicht kennt', () => {
    expect(sprachname('qaa')).toBe('qaa')
    expect(sprachname('kein code')).toBe('kein code')
  })
})

describe('mitSprachnamen', () => {
  it('ergänzt nur, wo die Datei keinen Namen nennt', () => {
    const liste = [
      { code: 'de', name: 'Deutsch', keys: 0, built_in: true, own: false },
      { code: 'fr', name: 'fr', keys: 3, built_in: false, own: true },
      { code: 'nl', name: 'Vlaams', keys: 5, built_in: false, own: true },
      { code: 'it', name: '', keys: 1, built_in: false, own: true },
    ]
    expect((mitSprachnamen(liste) as { name: string }[]).map((e) => e.name)).toEqual(['Deutsch', 'Français', 'Vlaams', 'Italiano'])
  })
})

describe('sprachenFetcher', () => {
  it('ergänzt die Liste und reicht alles andere unverändert durch', async () => {
    const liste = [{ code: 'fr', name: 'fr', keys: 3, built_in: false, own: true }]
    const roh = vi.fn(async (pfad: string) =>
      pfad.endsWith('/api/locales') ? new Response(JSON.stringify(liste), { status: 200 }) : new Response('{"x":"fr"}', { status: 200 }),
    )
    vi.stubGlobal('fetch', roh)
    const abruf = sprachenFetcher(() => '/basis', '/api/locales')

    const antwort = await abruf('/api/locales', { method: 'GET' })
    expect(await antwort.json()).toEqual([{ ...liste[0], name: 'Français' }])
    expect(roh.mock.calls[0][0]).toBe('/basis/api/locales')

    expect(await (await abruf('/api/locales/fr', { method: 'GET' })).json()).toEqual({ x: 'fr' })
  })
})
