// @vitest-environment jsdom
/** Die Pflichtseite der Anmeldung (`?schritt=einrichten`, konten 1.4.0, in allen Apps gleich): Verlangt der Betreiber
 * einen zweiten Faktor und hat das Konto keinen, zeigt ein Konto ohne Passwort den Kasten „Passkeys“ des Moduls mit
 * „Passkey hinzufügen“ statt der Authenticator-App; eines mit Passwort sieht beides. Die Codes eines ersten Passkeys
 * kommen, bevor die Seite weitergeht. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k, i18n: { language: 'de', resolvedLanguage: 'de', changeLanguage: async () => undefined } }),
}))

import { AnmeldePage } from './AnmeldePage'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const OPTIONS = { challenge: 'AQID', rp: { name: 'nexmail', id: 'localhost' }, user: { id: 'BAUG', name: 'kim', displayName: 'Kim' }, pubKeyCredParams: [] }

let box: HTMLDivElement
let root: Root
let gesendet: string[]

function server(einrichtung: Record<string, unknown>) {
  gesendet = []
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const adresse = String(input instanceof Request ? input.url : input)
    const methode = (init?.method ?? 'GET').toUpperCase()
    if (methode !== 'GET') gesendet.push(`${methode} ${adresse}`)
    if (adresse.endsWith('/api/auth/einrichtung')) return json(einrichtung)
    if (adresse.endsWith('/api/auth/passkeys') && methode === 'GET') {
      return json({ erlaubt: true, eingeschaltet: true, passkeys_can_add: true, grund: '', passkeys: [] })
    }
    if (adresse.endsWith('/api/auth/passkeys/start')) return json(OPTIONS)
    if (adresse.endsWith('/api/auth/passkeys')) return json({ uid: 'p1', name: 'Laptop', created_at: '2026-12-05T10:00:00Z', recovery_codes: ['aaaaa-bbbbb'] }, 201)
    if (adresse.endsWith('/api/oidc/anmeldeseite')) return json({ providers: [], password: true })
    if (adresse.endsWith('/api/auth/passkey')) return json({ an: false })
    return json({ detail: 'not_found' }, 404)
  })
}

const OHNE_PASSWORT = { geheimnis: '', otpauth: '', qr_svg: '', hat_kennwort: false, benutzername: 'kim' }
const MIT_PASSWORT = { geheimnis: 'AAAABBBBCCCCDDDD', otpauth: 'otpauth://totp/x', qr_svg: '<svg xmlns="http://www.w3.org/2000/svg"/>', hat_kennwort: true, benutzername: 'kim' }

beforeEach(() => {
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  window.history.replaceState(null, '', '/?schritt=einrichten')
  // Ein Browser, der Passkeys kann.
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
  Object.defineProperty(window, 'PublicKeyCredential', { value: function PublicKeyCredential() {}, configurable: true })
  const create = vi.fn(async () => ({
    id: 'cred',
    rawId: new Uint8Array([1, 2, 3]).buffer,
    type: 'public-key',
    response: { clientDataJSON: new Uint8Array([4]).buffer, attestationObject: new Uint8Array([5]).buffer, getTransports: () => ['internal'] },
    getClientExtensionResults: () => ({}),
    authenticatorAttachment: 'platform',
  }))
  Object.defineProperty(navigator, 'credentials', { value: { create, get: vi.fn() }, configurable: true })
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

async function zeigen(einrichtung: Record<string, unknown>, aufFertig = vi.fn()) {
  vi.stubGlobal('fetch', server(einrichtung))
  await act(async () => root.render(<AnmeldePage modus="dark" aufModus={() => undefined} aufFertig={aufFertig} aufVergessen={() => undefined} />))
  for (let i = 0; i < 4; i++) await act(async () => await new Promise((fertig) => setTimeout(fertig, 0)))
  return aufFertig
}

const byTest = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)

async function klicken(element: Element | null | undefined) {
  if (!element) throw new Error('nichts zum Klicken')
  await act(async () => (element as HTMLElement).click())
  for (let i = 0; i < 4; i++) await act(async () => await new Promise((fertig) => setTimeout(fertig, 0)))
}

describe('die Pflichtseite der Anmeldung', () => {
  it('zeigt einem Konto ohne Passwort den Passkey-Kasten statt der Authenticator-App', async () => {
    await zeigen(OHNE_PASSWORT)
    expect(document.body.textContent).toContain('account.factorPasskeyHere')
    expect(byTest('einrichten-passkey')).not.toBeNull()
    expect(byTest('passkeys')).not.toBeNull()
    expect(byTest('passkey-add')).not.toBeNull()
    expect(document.body.textContent).not.toContain('einrichtung.code_eingabe')
    expect(document.querySelector('input[autocomplete="one-time-code"]')).toBeNull()
  })

  it('zeigt einem Konto mit Passwort die App und daneben den Passkey-Kasten', async () => {
    await zeigen(MIT_PASSWORT)
    expect(document.querySelector('input[autocomplete="one-time-code"]')).not.toBeNull()
    expect(byTest('passkeys')).not.toBeNull()
    expect(byTest('passkey-add')).not.toBeNull()
  })

  it('geht nach dem ersten Passkey erst nach „Ich habe sie“ weiter', async () => {
    const aufFertig = await zeigen(OHNE_PASSWORT)
    await klicken(byTest('passkey-add'))
    const dialog = byTest('passkey-add-dialog') as HTMLElement
    expect(byTest('own-password')).toBeNull()
    await klicken([...dialog.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'account.passkeyAdd'))
    expect(gesendet.some((g) => g.endsWith('/api/auth/passkeys/start'))).toBe(true)
    expect(gesendet.some((g) => /POST .*\/api\/auth\/passkeys$/.test(g))).toBe(true)
    expect(byTest('recovery-codes')?.textContent).toContain('aaaaa-bbbbb')
    expect(aufFertig).not.toHaveBeenCalled()
    await klicken(byTest('recovery-codes-done'))
    expect(aufFertig).toHaveBeenCalledTimes(1)
  })
})

/** Die Pflichtseite nannte einen falschen Grund (20.12.2026): „Die Einrichtung wurde abgebrochen, bevor die App
 * eingerichtet war“, auch wenn nie eine begonnen hatte. Sie steht da, weil der Betreiber einen zweiten Faktor verlangt;
 * das sagt sie jetzt mit dem Satz des Moduls, wie die anderen Apps. */
describe('Pflichtseite für den zweiten Faktor', () => {
  it('nennt den Grund, den es gibt: der Betreiber verlangt ihn', async () => {
    await zeigen(MIT_PASSWORT)
    const text = document.body.textContent ?? ''
    expect(text).toContain('account.factorRequired')
    expect(text).not.toContain('faktor_fehlt_text')
  })
})

/** Aus dem Code-Schritt führte kein Weg zurück (20.12.2026); nur Neuladen half. */
describe('Code-Schritt', () => {
  it('führt zurück zur Anmeldung mit Name und Passwort', async () => {
    window.history.replaceState(null, '', '/?schritt=code')
    await zeigen(MIT_PASSWORT)
    expect(document.body.textContent).toContain('anmeldung.code_titel')
    const zurueck = [...document.querySelectorAll('button')].find((b) => b.textContent === 'anmeldung.zurueck_zur_anmeldung')
    expect(zurueck).toBeDefined()
    await act(async () => zurueck!.click())
    expect(document.body.textContent).toContain('anmeldung.titel')
    expect(document.body.textContent).not.toContain('anmeldung.code_titel')
    expect(window.location.search).toBe('')
  })

  it('kommt nach einer frischen Anmeldung auf die Seite zurück, von der sie ausging, und nur auf eine der Einstellungen', async () => {
    for (const [weiter, pfad] of [['/settings/security', '/settings/security'], ['//evil.example.org', '/'], ['/oauth/authorize', '/']]) {
      window.history.replaceState(null, '', `/anmelden?schritt=code&weiter=${encodeURIComponent(weiter)}`)
      act(() => root.unmount())
      root = createRoot(box)
      await zeigen(MIT_PASSWORT)
      expect(document.body.textContent).toContain('anmeldung.code_titel')
      expect(window.location.pathname + window.location.search).toBe(pfad)
    }
    window.history.replaceState(null, '', '/')
  })
})
