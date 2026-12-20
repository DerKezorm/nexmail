// @vitest-environment jsdom
/** Kalender (20.12.2026): Lehnte der Server eine Handlung ab (einen Kalender ein- oder ausblenden, einen Termin
 * verschieben), stand die Meldung nur einen Augenblick: Danach lädt der Kalender die Termine neu, und das Laden leerte
 * jeden Fehler. Sie bleibt jetzt, bis man sie schließt oder etwas Neues tut; ein Ladefehler geht mit dem nächsten
 * gelungenen Laden. */
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const uebersetzung = vi.hoisted(() => ({
  t: (k: string) => k,
  i18n: { language: 'de', exists: () => false },
}))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

const laden = vi.hoisted(() => ({
  eigeneKalender: vi.fn(),
  nextimeKalender: vi.fn(),
  termineMitNextime: vi.fn(),
  kalenderAendern: vi.fn(),
  kontenLaden: vi.fn(),
}))
vi.mock('../api/laden', async (original) => ({
  ...(await original<typeof import('../api/laden')>()),
  ...laden,
}))

import { ApiFehler } from '../api/client'
import type { KalenderZeile } from '../api/laden'
import type { Ansichtsrahmen } from '../components/Ansichtsleiste'
import { KalenderPage } from './KalenderPage'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const PRIVAT: KalenderZeile = {
  id: '1', name: 'Privat', farbe: 1, sichtbar: true, art: 'caldav', herkunft: 'dav.example.org', nurLesen: false,
  letzterFehler: '',
}

const rahmen: Ansichtsrahmen = {
  schmal: false,
  kopf: () => null,
  spalte: (inhalt: ReactNode) => <aside>{inhalt}</aside>,
  zeigen: () => undefined,
}

let box: HTMLDivElement
let root: Root
beforeEach(() => {
  window.matchMedia = ((q: string) => ({
    matches: false, media: q, addEventListener: () => undefined, removeEventListener: () => undefined,
  })) as unknown as typeof window.matchMedia
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  laden.eigeneKalender.mockImplementation(async () => [{ ...PRIVAT }])
  laden.nextimeKalender.mockResolvedValue([])
  laden.termineMitNextime.mockResolvedValue({ termine: [], nextimeFehler: null })
  laden.kontenLaden.mockResolvedValue([])
  laden.kalenderAendern.mockRejectedValue(new ApiFehler(502, 'caldav_abgelehnt'))
})
afterEach(() => {
  act(() => root.unmount())
  box.remove()
  vi.clearAllMocks()
})

async function ruhe() {
  for (let i = 0; i < 6; i++) await act(async () => await Promise.resolve())
}

function meldungen(): string[] {
  return [...box.querySelectorAll('[role="alert"]')].map((e) => e.textContent ?? '')
}

describe('Fehlermeldung im Kalender', () => {
  it('bleibt nach dem Neuladen stehen, bis man sie schließt', async () => {
    await act(async () => root.render(<KalenderPage rahmen={rahmen} />))
    await ruhe()
    const geladen = laden.termineMitNextime.mock.calls.length
    expect(geladen).toBeGreaterThan(0)

    const haken = box.querySelector<HTMLElement>('[role="checkbox"], input[type="checkbox"]')
    expect(haken).not.toBeNull()
    await act(async () => haken!.click())
    await ruhe()

    expect(laden.kalenderAendern).toHaveBeenCalledWith('1', { sichtbar: false })
    // Erst neu geladen, dann gezählt: Genau das Laden hat die Meldung bisher weggenommen.
    expect(laden.termineMitNextime.mock.calls.length).toBeGreaterThan(geladen)
    expect(meldungen().join(' ')).toContain('kalender.fehler_allgemein')

    const schliessen = [...box.querySelectorAll('[role="alert"] button')].find((b) => b.textContent === 'aktion.schliessen')
    expect(schliessen).toBeDefined()
    await act(async () => (schliessen as HTMLElement).click())
    expect(meldungen()).toEqual([])
  })

  it('ein Ladefehler geht mit dem nächsten gelungenen Laden', async () => {
    laden.termineMitNextime.mockRejectedValueOnce(new ApiFehler(500, 'x'))
    await act(async () => root.render(<KalenderPage rahmen={rahmen} />))
    await ruhe()
    expect(meldungen().join(' ')).toContain('kalender.fehler_allgemein')

    // Aus- und wieder einblenden, beides gelingt; das zweite lädt die Termine neu, und das Laden gelingt jetzt.
    laden.kalenderAendern.mockResolvedValue({})
    for (let i = 0; i < 2; i++) {
      await act(async () => box.querySelector<HTMLElement>('[role="checkbox"], input[type="checkbox"]')!.click())
      await ruhe()
    }
    expect(laden.termineMitNextime).toHaveBeenCalledTimes(2)
    expect(meldungen()).toEqual([])
  })

  it('ein Ladefehler geht auch, wenn danach kein Kalender mehr zu sehen ist', async () => {
    laden.termineMitNextime.mockRejectedValueOnce(new ApiFehler(500, 'x'))
    await act(async () => root.render(<KalenderPage rahmen={rahmen} />))
    await ruhe()
    expect(meldungen().join(' ')).toContain('kalender.fehler_allgemein')

    // Den einzigen Kalender ausblenden: Es gibt nichts mehr zu laden, also auch keinen Ladefehler mehr.
    laden.kalenderAendern.mockResolvedValue({})
    await act(async () => box.querySelector<HTMLElement>('[role="checkbox"], input[type="checkbox"]')!.click())
    await ruhe()
    expect(laden.kalenderAendern).toHaveBeenCalledWith('1', { sichtbar: false })
    expect(laden.termineMitNextime).toHaveBeenCalledTimes(1)
    expect(meldungen()).toEqual([])
  })
})
