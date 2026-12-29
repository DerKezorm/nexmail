// @vitest-environment jsdom
/** Der Kasten „Anmeldeanbieter“ kommt aus dem Anmeldemodul (oidc 1.4.0, `MyProviders`); hier nur, was nexmail ihm
 * reicht: die drei Wege des Servers, das leere Passwort eines Kontos ohne eins, der Satz zu einer Absage. */
import i18next from 'i18next'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const t = (k: string) => k
vi.mock('react-i18next', async (original) => ({
  ...(await original<typeof import('react-i18next')>()),
  useTranslation: () => ({ t, i18n: { language: 'de' } }),
}))

const holen = vi.fn()
const senden = vi.fn()
const loeschen = vi.fn()

vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: {
    holen: (...a: unknown[]) => holen(...a),
    senden: (...a: unknown[]) => senden(...a),
    loeschen: (...a: unknown[]) => loeschen(...a),
  },
}))

import { ApiFehler, type Ich } from '../api/client'
import { GRUNDEINSTELLUNG, ressourcen } from '../i18n'
import { Sicherheit } from './Sicherheit'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const zeile = (slug: string, mehr: object = {}) => ({
  slug, label: slug.toUpperCase(), managed: '', linked: false, only: false, confirm: 'provider', confirm_label: 'ALT', ...mehr,
})

/* Den Satz zu einer Absage holt `servermeldung` aus dem Katalog der App, nicht aus dem `t` der Seite. */
beforeAll(async () => {
  await i18next.init({ ...GRUNDEINSTELLUNG, lng: 'de', resources: { de: { translation: await ressourcen('de') } } })
})

let wurzel: Root
let behaelter: HTMLDivElement
let zeilen: object[]

beforeEach(() => {
  for (const f of [holen, senden, loeschen]) f.mockReset()
  holen.mockImplementation(async (pfad: string) => (pfad === '/api/oidc/me' ? zeilen : pfad.includes('passkeys') ? { passkeys: [], erlaubt: false } : []))
  loeschen.mockResolvedValue(undefined)
  behaelter = document.body.appendChild(document.createElement('div'))
  wurzel = createRoot(behaelter)
})

afterEach(() => {
  act(() => wurzel.unmount())
  behaelter.remove()
})

async function zeigen() {
  await act(async () => {
    wurzel.render(<Sicherheit ich={{ benutzername: 'anna', hat_kennwort: false } as Ich} />)
  })
}

async function druecken(wo: ParentNode, text: string) {
  const knopf = [...wo.querySelectorAll('button')].find((b) => b.textContent?.includes(text))
  if (!knopf) throw new Error(`kein Knopf ${text}`)
  await act(async () => knopf.click())
}

const fenster = () => document.querySelector('[role="dialog"]') as HTMLElement

describe('Anmeldeanbieter unter Sicherheit', () => {
  it('schickt für ein Konto ohne Passwort ein leeres und sagt eine Absage in Worten', async () => {
    zeilen = [zeile('alt', { linked: true, only: true }), zeile('neu/2')]
    senden.mockRejectedValue(new ApiFehler(409, 'oidc_confirm_unavailable'))
    await zeigen()
    await druecken(behaelter, 'oidc.account.link')
    expect(fenster().querySelector('input')).toBeNull()
    await druecken(fenster(), 'oidc.account.link')
    expect(senden.mock.calls).toEqual([['/api/oidc/neu%2F2/link', { password: '' }]])
    expect(fenster().textContent).toContain('keinen aktiven Anbieter, der bestätigen könnte')
    expect(holen.mock.calls.filter(([pfad]) => pfad === '/api/oidc/me')).toHaveLength(1)
  })

  it('löst über den Weg des Servers und lädt die Liste neu', async () => {
    zeilen = [zeile('alt', { linked: true }), zeile('neu', { linked: true })]
    await zeigen()
    await druecken(behaelter, 'oidc.account.unlink')
    expect(loeschen.mock.calls).toEqual([['/api/oidc/alt/link']])
    expect(holen.mock.calls.filter(([pfad]) => pfad === '/api/oidc/me')).toHaveLength(2)
  })
})
