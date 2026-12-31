// @vitest-environment jsdom
/** Verlangt der Server von einem Konto ohne Passwort eine frische Anmeldung, steht unter dem Satz je Anbieter ein Knopf,
 * der hinführt und auf dieselbe Seite zurück: unter Sicherheit, im Profil und beim Verwalten eines Kontos. */
import i18next from 'i18next'
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const uebersetzung = vi.hoisted(() => ({
  t: (k: string, w?: Record<string, unknown>) => (w && 'name' in w ? `${k}:${String(w.name)}` : k),
  i18n: { language: 'de' },
}))
vi.mock('react-i18next', async (original) => ({
  ...(await original<typeof import('react-i18next')>()),
  useTranslation: () => uebersetzung,
}))

/** Jeder Aufruf des Servers: Lesen antwortet, wie der Test es sagt, jede Änderung wird abgelehnt. */
const holen = vi.fn()
vi.mock('../vendor/nexschluessel/AllKeysCard', () => ({ AllKeysCard: () => null }))
vi.mock('../vendor/nexgeraete', () => ({ AccountDevicesPart: () => null }))
vi.mock('../components/Oauthzugaenge', () => ({ Oauthzugaenge: () => null }))

import { ApiFehler, type Ich } from '../api/client'
import { GRUNDEINSTELLUNG, ressourcen } from '../i18n'
import { nochmalAnmelden } from '../lib/nochmalAnmelden'
import { Benutzerverwaltung } from './Benutzerverwaltung'
import { Profil } from './einstellungen/Profil'
import { Sicherheit } from './Sicherheit'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const WERTE = { providers: [{ slug: 'sso', label: 'Beispiel' }, { slug: 'neu/2', label: 'Zwei' }] }
const ABSAGE = new ApiFehler(403, 'fresh_sign_in_needed', undefined, WERTE)
const SATZ = 'Melde dich zuerst noch einmal bei deinem Anbieter an.'
const ICH = {
  id: 'b1', benutzername: 'anna', anzeigename: 'Anna', kontaktadresse: 'anna@example.com', hat_kennwort: false, ist_betreiber: true,
  zwei_faktor_aktiv: true, zweiter_faktor: 'active', offene_codes: 5, passkeys: 0,
} as unknown as Ich

let wurzel: Root
let kasten: HTMLDivElement
const hin = vi.fn()

beforeAll(async () => {
  await i18next.init({ ...GRUNDEINSTELLUNG, lng: 'de', resources: { de: { translation: await ressourcen('de') } } })
})
beforeEach(() => {
  hin.mockReset()
  holen.mockReset()
  holen.mockImplementation((p: string) => (p.includes('passkeys') ? { passkeys: [], erlaubt: false } : []))
  vi.stubGlobal('fetch', async (adresse: string, init?: RequestInit) =>
    (init?.method ?? 'GET') === 'GET'
      ? new Response(JSON.stringify(holen(String(adresse))), { status: 200 })
      : new Response(JSON.stringify({ detail: ABSAGE.detail, werte: WERTE }), { status: 403 }),
  )
  kasten = document.body.appendChild(document.createElement('div'))
  wurzel = createRoot(kasten)
})
afterEach(() => {
  act(() => wurzel.unmount())
  kasten.remove()
  vi.unstubAllGlobals()
})

const auf = (pathname: string) => vi.stubGlobal('location', { ...window.location, pathname, search: '', hash: '', assign: hin })
async function warten() {
  for (let i = 0; i < 4; i++) await act(async () => await new Promise((fertig) => setTimeout(fertig, 0)))
}
const zeigen = async (seite: ReactNode) => {
  await act(async () => wurzel.render(seite))
  await warten()
}
async function klicken(knopf: Element | null | undefined) {
  expect(knopf).toBeTruthy()
  await act(async () => (knopf as HTMLElement).click())
  await warten()
}
const nach = (testId: string) => document.querySelector(`[data-testid="${testId}"]`)
const wieder = () => nach('sign-in-again')
const fenster = () => [...document.querySelectorAll('[role="dialog"]')].at(-1)

async function fuehrt(wo: Element | null | undefined, seite: string) {
  expect(wo?.contains(wieder())).toBe(true)
  expect(wo?.textContent).toContain(SATZ)
  const knoepfe = [...wieder()!.querySelectorAll('button')]
  expect(knoepfe.map((k) => k.textContent?.trim())).toEqual(['oidc.login.button:Beispiel', 'oidc.login.button:Zwei'])
  expect(hin).not.toHaveBeenCalled()
  await klicken(knoepfe[1])
  expect(hin.mock.calls).toEqual([[`/api/oidc/neu%2F2/start?fresh=1${seite}`]])
}

describe('der Knopf zu einer frischen Anmeldung', () => {
  it.each(['totp-remove', 'recovery-codes-new'])('steht unter Sicherheit im Fenster (%s)', async (oeffner) => {
    auf('/settings/security')
    await zeigen(<Sicherheit ich={ICH} />)
    await klicken(nach(oeffner))
    expect(wieder()).toBeNull()
    await klicken(fenster()?.querySelector('button[type="submit"]'))
    await fuehrt(fenster(), '&next=%2Fsettings%2Fsecurity')
  })

  it('steht unter Sicherheit im Fenster eines neuen Passkeys', async () => {
    auf('/settings/security')
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
    vi.stubGlobal('PublicKeyCredential', class {})
    Object.defineProperty(navigator, 'credentials', { value: { create: vi.fn(), get: vi.fn() }, configurable: true })
    holen.mockImplementation((p: string) => (p.includes('passkeys') ? { passkeys: [], erlaubt: true, eingeschaltet: true, passkeys_can_add: true } : []))
    await zeigen(<Sicherheit ich={ICH} />)
    await klicken(nach('passkey-add'))
    await klicken(fenster()?.querySelector('button[type="submit"]'))
    await fuehrt(fenster(), '&next=%2Fsettings%2Fsecurity')
    Object.defineProperty(navigator, 'credentials', { value: undefined, configurable: true })
  })

  it('steht im Profil unter dem Satz', async () => {
    auf('/settings/profile')
    await zeigen(<Profil ich={ICH} aufAbmelden={() => undefined} />)
    const adresse = kasten.querySelector<HTMLInputElement>('input[type="email"]')!
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(adresse, 'neu@example.com')
    await act(async () => void adresse.dispatchEvent(new Event('input', { bubbles: true })))
    await act(async () => adresse.form!.requestSubmit())
    await warten()
    if (fenster()) await klicken(fenster()!.querySelector('button[type="submit"]'))
    await fuehrt(kasten, '&next=%2Fsettings%2Fprofile')
  })

  it('steht beim Verwalten eines Kontos in der Rückfrage', async () => {
    auf('/settings/accounts')
    const zeile = {
      id: 'b2', benutzername: 'eva', anzeigename: 'Eva', ist_betreiber: false, zwei_faktor_aktiv: false, angelegt: '2026-12-01T10:00:00Z',
      postfaecher: 1, ki_erlaubt: false, nummer: 2, anbieter: [], kontaktadresse: 'eva@example.com', hat_kennwort: true,
    }
    holen.mockImplementation((p: string) => (p === '/api/benutzer' ? { benutzer: [zeile], einladungen: [], postausgang_da: true, adresse_da: true } : []))
    await zeigen(<Benutzerverwaltung ich={ICH} />)
    await klicken(nach('verwalten'))
    await klicken(nach('verwalten-account.makeOperator'))
    await klicken(fenster()?.querySelector('button[type="submit"]'))
    expect(fenster()!.querySelectorAll('[role="alert"]').length).toBe(1)
    await fuehrt(fenster(), '&next=%2Fsettings%2Faccounts')
  })

  it('nennt nur Seiten der Einstellungen als Rückweg und gehört nur zu dieser Absage', () => {
    auf('/')
    nochmalAnmelden(ABSAGE, uebersetzung.t)[0].go()
    expect(hin.mock.calls).toEqual([['/api/oidc/sso/start?fresh=1']])
    expect(nochmalAnmelden(new ApiFehler(409, 'oidc_only', undefined, WERTE), uebersetzung.t)).toEqual([])
    expect(nochmalAnmelden(new ApiFehler(403, 'fresh_sign_in_needed'), uebersetzung.t)).toEqual([])
    expect(nochmalAnmelden(new Error('x'), uebersetzung.t)).toEqual([])
  })
})
