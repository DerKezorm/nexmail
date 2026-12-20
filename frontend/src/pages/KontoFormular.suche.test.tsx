// @vitest-environment jsdom
/** Postfach bearbeiten (20.12.2026): Beim Öffnen von „Bearbeiten“ lief sofort die Anbietersuche, weil die Adresse
 * vorbelegt ist. Die Mailadresse ging so an den Webserver ihrer Domäne, und bei einem Fund standen die von Hand
 * eingetragenen Serverdaten überschrieben da, ohne dass jemand die Adresse angefasst hatte. Gesucht wird beim
 * Bearbeiten erst, wenn die Adresse wirklich geändert wird; beim neuen Postfach wie bisher. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { KontoZeile, Vorschlag } from '../api/client'

const uebersetzung = vi.hoisted(() => ({ t: (k: string) => k, i18n: { language: 'de' } }))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

const holen = vi.fn()
const senden = vi.fn()
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: { holen: (p: string) => holen(p), senden: (p: string, k: unknown) => senden(p, k), aendern: vi.fn() },
}))

import { KontoFormular } from './KontoFormular'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const GEFUNDEN: Vorschlag = {
  gefunden: true,
  quelle: 'autoconfig',
  anbietername: 'Beispiel',
  app_passwort_noetig: false,
  app_passwort_wo: '',
  imap: { server: 'imap.gefunden.example', port: 993, sicherheit: 'ssl', benutzer: 'anna@example.org' },
  smtp: { server: 'smtp.gefunden.example', port: 465, sicherheit: 'ssl', benutzer: 'anna@example.org' },
}

const BESTEHEND = {
  id: 'k1',
  anzeigename: 'Privat',
  absendername: '',
  adresse: 'anna@example.org',
  farbe: 1,
  aktiv: true,
  imap_server: 'imap.eigen.example',
  imap_port: 1993,
  imap_sicherheit: 'starttls',
  imap_benutzer: 'anna-eigen',
  smtp_server: 'smtp.eigen.example',
  smtp_port: 2587,
  smtp_sicherheit: 'starttls',
  smtp_benutzer: 'anna-eigen',
  zuletzt_geprueft: null,
  letzter_fehler: '',
  anzahl_ordner: 0,
  tags: [],
} as KontoZeile

let box: HTMLDivElement
let root: Root
beforeEach(() => {
  vi.useFakeTimers()
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  holen.mockReset().mockResolvedValue([])
  senden.mockReset().mockResolvedValue(GEFUNDEN)
})
afterEach(() => {
  act(() => root.unmount())
  box.remove()
  vi.useRealTimers()
})

const gesucht = () => senden.mock.calls.filter(([pfad]) => pfad === '/api/konten/vorschlag').length

async function warten() {
  // Länger als die 500 ms Ruhe vor der Suche, dann die Antwort durchlassen.
  await act(async () => {
    vi.advanceTimersByTime(800)
  })
  for (let i = 0; i < 3; i++) await act(async () => await Promise.resolve())
}

async function oeffnen(bestehend: KontoZeile | null, aufUngespeichert = vi.fn()) {
  await act(async () =>
    root.render(
      <KontoFormular naechsteFarbe={1} aufAbbrechen={vi.fn()} aufAngelegt={vi.fn()} bestehend={bestehend} aufUngespeichert={aufUngespeichert} />,
    ),
  )
  await warten()
}

async function adresseTippen(wert: string) {
  const feld = box.querySelector<HTMLInputElement>('input[autocomplete="email"]')!
  const setzer = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  await act(async () => {
    setzer.call(feld, wert)
    feld.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await warten()
}

async function serverdatenZeigen(): Promise<string[]> {
  const knopf = [...box.querySelectorAll('button')].find((b) => b.textContent?.includes('konto.serverdaten_zeigen'))
  if (knopf) await act(async () => knopf.click())
  return [...box.querySelectorAll('input')].map((i) => i.value)
}

describe('Anbietersuche im Postfach-Formular', () => {
  it('sucht beim Öffnen von „Bearbeiten“ nicht und lässt die Serverdaten stehen', async () => {
    const aufUngespeichert = vi.fn()
    await oeffnen(BESTEHEND, aufUngespeichert)

    expect(gesucht()).toBe(0)
    const werte = await serverdatenZeigen()
    expect(werte).toContain('imap.eigen.example')
    expect(werte).toContain('smtp.eigen.example')
    expect(werte).toContain('anna-eigen')
    expect(werte).not.toContain('imap.gefunden.example')
    // Nichts angefasst heißt auch: keine Rückfrage beim Schließen.
    expect(aufUngespeichert).not.toHaveBeenCalledWith(true)
  })

  it('sucht beim Bearbeiten, sobald die Adresse wirklich geändert wird', async () => {
    await oeffnen(BESTEHEND)
    await adresseTippen('anna@example.net')

    expect(senden).toHaveBeenCalledWith('/api/konten/vorschlag', { adresse: 'anna@example.net' })
    expect(await serverdatenZeigen()).toContain('imap.gefunden.example')
  })

  it('sucht beim neuen Postfach wie bisher, sobald die Adresse vollständig ist', async () => {
    await oeffnen(null)
    expect(gesucht()).toBe(0)
    await adresseTippen('anna@example.org')

    expect(senden).toHaveBeenCalledWith('/api/konten/vorschlag', { adresse: 'anna@example.org' })
    expect(await serverdatenZeigen()).toContain('imap.gefunden.example')
  })
})
