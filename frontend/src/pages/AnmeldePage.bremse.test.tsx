// @vitest-environment jsdom
/** Die Bremse der Anmeldung nennt die Wartezeit mit Mehrzahl (20.12.2026): Bei `Retry-After: 1` stand „Warte 1
 * Sekunden“. Die Zahl geht jetzt als `count`, und der Katalog hat beide Formen. */
import i18next from 'i18next'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import de from '../i18n/de.json'
import en from '../i18n/en.json'

const uebersetzung = vi.hoisted(() => ({
  t: (k: string, w?: Record<string, unknown>) => (w && 'count' in w ? `${k}:${String(w.count)}` : k),
  i18n: { language: 'de', resolvedLanguage: 'de', changeLanguage: async () => undefined },
}))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

import { AnmeldePage } from './AnmeldePage'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let box: HTMLDivElement
let root: Root

beforeEach(() => {
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  window.history.replaceState(null, '', '/')
  const json = (body: unknown, status = 200, kopf: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...kopf } })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const adresse = String(input instanceof Request ? input.url : input)
      if (adresse.endsWith('/api/oidc/anmeldeseite')) return json({ providers: [], password: true })
      if (adresse.endsWith('/api/auth/anmelden')) return json({ detail: 'zu_viele_versuche' }, 429, { 'Retry-After': '1' })
      return json({ detail: 'not_found' }, 404)
    }),
  )
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  vi.unstubAllGlobals()
})

async function ruhen() {
  for (let i = 0; i < 4; i++) await act(async () => await new Promise((fertig) => setTimeout(fertig, 0)))
}

describe('Bremse der Anmeldung', () => {
  it('gibt die Wartezeit als Zahl für die Mehrzahl weiter', async () => {
    await act(async () => root.render(<AnmeldePage modus="light" aufModus={() => undefined} aufFertig={vi.fn()} aufVergessen={() => undefined} />))
    await ruhen()
    const felder = box.querySelectorAll('input')
    const setzen = (feld: HTMLInputElement, wert: string) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(feld, wert)
      feld.dispatchEvent(new Event('input', { bubbles: true }))
    }
    act(() => {
      setzen(felder[0] as HTMLInputElement, 'kim')
      setzen(felder[1] as HTMLInputElement, 'falsch')
    })
    await act(async () => box.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
    await ruhen()
    expect(box.textContent).toContain('anmeldung.zu_viele:1')
  })

  it('sagt „1 Sekunde“ und „2 Sekunden“, auf Deutsch wie auf Englisch', async () => {
    const sprachen = i18next.createInstance()
    await sprachen.init({ resources: { de: { translation: de }, en: { translation: en } }, lng: 'de', interpolation: { escapeValue: false } })
    expect(sprachen.t('anmeldung.zu_viele', { count: 1 })).toBe('Zu viele Versuche. Warte 1 Sekunde.')
    expect(sprachen.t('anmeldung.zu_viele', { count: 2 })).toBe('Zu viele Versuche. Warte 2 Sekunden.')
    expect(sprachen.t('anmeldung.zu_viele', { count: 1, lng: 'en' })).toBe('Too many attempts. Wait 1 second.')
  })
})
