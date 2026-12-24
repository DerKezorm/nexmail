// @vitest-environment jsdom
/** Server › Mail › Google und Microsoft (Issue 38): Eine Rückkehr-Adresse steht nur dann zum Kopieren da, wenn der
 * Anbieter sie annimmt. Vorher zeigte die Karte ohne öffentliche Adresse den blossen Pfad an, und Google wies ihn ab. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const uebersetzung = vi.hoisted(() => ({
  t: (k: string, werte?: Record<string, string>) => (werte?.adresse ? `${k}(${werte.adresse})` : k),
  i18n: { language: 'de', exists: () => true },
}))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

const holen = vi.fn()
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: { holen: (p: string) => holen(p), aendern: vi.fn(), loeschen: vi.fn() },
}))

import { OauthVerwaltung } from './OauthVerwaltung'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let box: HTMLDivElement
let root: Root
beforeEach(() => {
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  holen.mockReset()
})
afterEach(() => {
  act(() => root.unmount())
  box.remove()
})

async function zeigen(rueckkehr: string, rueckkehr_fehler: string) {
  holen.mockResolvedValue([
    { art: 'google', name: 'Google', eingerichtet: true, client_id: 'x', mandant: 'common', rueckkehr, rueckkehr_fehler },
  ])
  await act(async () => root.render(<OauthVerwaltung />))
  for (let i = 0; i < 3; i++) await act(async () => await Promise.resolve())
  // Die Kopierzeile ist ein Feld: Was dort steht, ist sein Wert, nicht der Text der Seite.
  return { text: box.textContent ?? '', felder: [...box.querySelectorAll('input')].map((f) => f.value) }
}

const GUT = 'https://mail.example.com/api/mailoauth/google/zurueck'
const HTTP = 'http://10.0.0.5:5174/api/mailoauth/google/zurueck'

describe('Rückkehr-Adresse beim Anbieter', () => {
  it('steht zum Kopieren da, wenn sie taugt', async () => {
    const { text, felder } = await zeigen(GUT, '')
    expect(felder).toContain(GUT)
    expect(text).not.toContain('oauth.rueckkehr_fehlt')
    expect(text).not.toContain('oauth.rueckkehr_abgelehnt')
  })

  it('fehlt mit Hinweis, solange keine öffentliche Adresse eingetragen ist', async () => {
    const { text, felder } = await zeigen('', 'oauth_adresse_fehlt')
    expect(text).toContain('oauth.rueckkehr_fehlt')
    expect(text).toContain('oauth.adresse_fehlt')
    expect(felder.some((f) => f.includes('/api/mailoauth/'))).toBe(false)
    expect(text).not.toContain('oauth.rueckkehr_abgelehnt')
  })

  it('wird benannt statt angeboten, wenn Google sie ablehnt', async () => {
    const { text, felder } = await zeigen(HTTP, 'oauth_adresse_google')
    expect(text).toContain(`oauth.adresse_google(${HTTP})`)
    expect(text).toContain('oauth.rueckkehr_abgelehnt')
    expect(felder).not.toContain(HTTP)
  })
})
