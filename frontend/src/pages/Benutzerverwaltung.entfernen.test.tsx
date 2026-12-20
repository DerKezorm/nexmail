// @vitest-environment jsdom
/** Konto löschen (20.12.2026): Die Rückfrage nannte die 30 Tage nicht, sondern zeigte den rohen Schlüssel
 * `account.askRemoveDays`. Den gibt es im Katalog des Moduls nur in Mehrzahlformen, und ohne `count` findet i18next
 * keine davon. Die Probe zeichnet das echte Fenster und schaut, ob die Zahl mitgeht. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// ⚠️ Eine feste Übersetzung, nicht je Zeichnen eine neue: `laden` hängt an `t`, und ein neues `t` lüde ohne Ende.
const uebersetzung = vi.hoisted(() => ({
  t: (k: string, w?: Record<string, unknown>) => (w && 'count' in w ? `${k}:${String(w.count)}` : k),
  i18n: { language: 'de' },
}))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

const holen = vi.fn()
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: { holen: (p: string) => holen(p), senden: vi.fn(), aendern: vi.fn(), loeschen: vi.fn() },
  modulAnfrage: vi.fn(() => Promise.resolve([])),
}))
// Die Karten anderer Module holen selbst; sie gehören nicht zur Probe.
vi.mock('../vendor/nexschluessel/AllKeysCard', () => ({ AllKeysCard: () => null }))
vi.mock('../vendor/nexgeraete', () => ({ AccountDevicesPart: () => null }))

import { Benutzerverwaltung } from './Benutzerverwaltung'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const ZEILE = {
  id: 'b2',
  benutzername: 'eva',
  anzeigename: 'Eva',
  ist_betreiber: false,
  zwei_faktor_aktiv: false,
  angelegt: '2026-12-01T10:00:00Z',
  postfaecher: 1,
  ki_erlaubt: false,
  nummer: 2,
  anbieter: [],
  kontaktadresse: 'eva@example.com',
  hat_kennwort: true,
}

let box: HTMLDivElement
let root: Root
let lage = { postausgang_da: true, adresse_da: true }
beforeEach(() => {
  lage = { postausgang_da: true, adresse_da: true }
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  holen.mockReset()
  holen.mockImplementation((pfad: string) => {
    if (pfad === '/api/benutzer') return Promise.resolve({ benutzer: [ZEILE], einladungen: [], ...lage })
    if (pfad.endsWith('/umfang')) return Promise.resolve({ postfaecher: 1, nachrichten: 12, kontakte: 0, regeln: 0, signaturen: 0 })
    return Promise.reject(new Error(pfad))
  })
})
afterEach(() => {
  act(() => root.unmount())
  box.remove()
})

async function warten() {
  for (let i = 0; i < 5; i++) await act(async () => await Promise.resolve())
}

function knopf(testId: string): HTMLElement {
  const gefunden = document.querySelector<HTMLElement>(`[data-testid="${testId}"]`)
  if (!gefunden) throw new Error(`kein ${testId}`)
  return gefunden
}

describe('Konto löschen', () => {
  it('nennt in der Rückfrage die Tage, in denen es zurückzuholen ist', async () => {
    act(() => root.render(<Benutzerverwaltung ich={null} />))
    await warten()
    act(() => knopf('verwalten').click())
    await warten()
    act(() => knopf('verwalten-account.remove').click())
    await warten()
    const text = document.body.textContent ?? ''
    expect(text).toContain('verwaltung.entfernen_zahlen')
    expect(text).toContain('account.askRemoveDays:30')
  })
})

/** Postausgang da, öffentliche Adresse nicht (20.12.2026): Keine Mail trug einen Link, und eine geänderte Adresse für
 * Kontosachen galt ohne Bestätigung; die Seite sagte es nicht. */
describe('Hinweise zur Post', () => {
  it.each([
    [{ postausgang_da: true, adresse_da: false }, ['verwaltung.keine_oeffentliche_adresse']],
    [{ postausgang_da: false, adresse_da: false }, ['verwaltung.kein_postausgang']],
    [{ postausgang_da: true, adresse_da: true }, []],
  ])('%o zeigt %o', async (stand, erwartet) => {
    lage = stand
    act(() => root.render(<Benutzerverwaltung ich={null} />))
    await warten()
    const text = document.body.textContent ?? ''
    for (const schluessel of ['verwaltung.keine_oeffentliche_adresse', 'verwaltung.kein_postausgang']) {
      expect(text.includes(schluessel), schluessel).toBe(erwartet.includes(schluessel))
    }
  })
})
