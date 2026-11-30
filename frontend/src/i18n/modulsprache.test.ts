// @vitest-environment jsdom
/* Issue #24 (30.11.2026): Eine Sprache des Betreibers erreicht auch die Module. Ihre Datei trägt unter `_module` die
   Wörter der Karten (Bausatz ui, geraete …); nach dem Umschalten nehmen die Module sie über `ownTexts`, und zurück auf
   eine eingebaute Sprache ohne Datei stehen wieder ihre eigenen Tabellen da. */
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'

import { NEXUI_TEXTS, ownTexts } from '../vendor/nexui'
import { DEVICE_TEXTS } from '../vendor/nexgeraete/geraete'
import { spracheHochfahren, spracheSetzen } from '.'

/** Der Weg zum ersten Text einer Tabelle („devices.title“). */
function ersterText(baum: unknown, weg: string[] = []): string[] {
  if (typeof baum === 'string') return weg
  for (const [schluessel, wert] of Object.entries(baum as Record<string, unknown>)) {
    const gefunden = ersterText(wert, [...weg, schluessel])
    if (gefunden.length) return gefunden
  }
  return []
}
const WEG = ersterText(DEVICE_TEXTS.en)
const bei = (baum: unknown): unknown => WEG.reduce<unknown>((hier, teil) => (hier as Record<string, unknown>)[teil], baum)
const geraete = WEG.reduceRight<unknown>((innen, teil) => ({ [teil]: innen }), 'Eerste')

const DATEI = {
  common: { close: 'Sluiten' },
  _module: { ui: { copy: 'Kopiëren' }, geraete },
}

beforeAll(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (pfad: string) => {
      if (pfad.endsWith('/api/locales')) {
        return new Response(JSON.stringify([{ code: 'nl', name: 'Nederlands', keys: 3, built_in: false, own: true }]), { status: 200 })
      }
      if (pfad.endsWith('/api/locales/nl')) return new Response(JSON.stringify(DATEI), { status: 200 })
      return new Response('{}', { status: 404 })
    }),
  )
})

afterAll(() => vi.unstubAllGlobals())

describe('eine Sprache des Betreibers in den Modulen', () => {
  it('reicht ihre Modulwörter weiter und nimmt sie beim Wechsel zurück', async () => {
    await spracheHochfahren()
    expect(ownTexts('ui', NEXUI_TEXTS.en)).toBe(NEXUI_TEXTS.en)

    await spracheSetzen('nl')
    expect(document.documentElement.lang).toBe('nl')
    expect(ownTexts('ui', NEXUI_TEXTS.en).copy).toBe('Kopiëren')
    expect(WEG.length).toBeGreaterThan(0)
    expect(bei(ownTexts('geraete', DEVICE_TEXTS.en))).toBe('Eerste')

    await spracheSetzen('de')
    expect(ownTexts('ui', NEXUI_TEXTS.de)).toBe(NEXUI_TEXTS.de)
  })
})
