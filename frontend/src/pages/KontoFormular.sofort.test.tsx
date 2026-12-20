// @vitest-environment jsdom
/** „Neue Post sofort sehen“ ist ein Schalter wie jeder andere in den Einstellungen: eine Beschriftung mit Hinweis am
 * Haken, nicht Titel links und dieselbe Beschriftung noch einmal rechts. Die Zustandszeile bleibt darunter. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { KontoZeile } from '../api/client'

const uebersetzung = vi.hoisted(() => ({ t: (k: string) => k, i18n: { language: 'de' } }))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: { holen: vi.fn().mockResolvedValue([]), senden: vi.fn(), aendern: vi.fn() },
}))

import { KontoFormular } from './KontoFormular'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const BESTEHEND = {
  id: 'k1',
  anzeigename: 'Privat',
  absendername: '',
  adresse: 'anna@example.org',
  farbe: 1,
  aktiv: true,
  imap_server: 'imap.example.org',
  imap_port: 993,
  imap_sicherheit: 'ssl',
  imap_benutzer: 'anna',
  smtp_server: 'smtp.example.org',
  smtp_port: 465,
  smtp_sicherheit: 'ssl',
  smtp_benutzer: 'anna',
  zuletzt_geprueft: null,
  letzter_fehler: '',
  anzahl_ordner: 0,
  tags: [],
  idle_aktiv: true,
  idle_zustand: 'lauscht',
} as KontoZeile

let box: HTMLDivElement
let root: Root
beforeEach(() => {
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
})
afterEach(() => {
  act(() => root.unmount())
  box.remove()
})

describe('Schalter „Neue Post sofort sehen“', () => {
  it('nennt seine Beschriftung einmal, am Haken mit Hinweis, und zeigt den Zustand darunter', async () => {
    await act(async () =>
      root.render(<KontoFormular naechsteFarbe={1} aufAbbrechen={vi.fn()} aufAngelegt={vi.fn()} bestehend={BESTEHEND} aufUngespeichert={vi.fn()} />),
    )
    const vorkommen = [...box.querySelectorAll('*')].filter(
      (e) => [...e.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim() === 'konto.sofort'),
    )
    expect(vorkommen).toHaveLength(1)
    const beschriftung = vorkommen[0] as HTMLLabelElement
    expect(beschriftung.tagName).toBe('LABEL')
    const haken = document.getElementById(beschriftung.htmlFor) as HTMLInputElement
    expect(haken.type).toBe('checkbox')
    expect(haken.checked).toBe(true)
    expect(document.getElementById(haken.getAttribute('aria-describedby')!)?.textContent).toBe('konto.sofort_hinweis')
    expect(box.querySelector('[role="status"]')?.textContent).toBe('konto.sofort_lauscht')
  })
})
