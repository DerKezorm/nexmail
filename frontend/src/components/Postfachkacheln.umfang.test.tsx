// @vitest-environment jsdom
/** Postfach entfernen (20.12.2026): Die Zahlen stehen vor der Rückfrage, und nur, was es gibt. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (k: string, w?: Record<string, unknown>) => (w && 'count' in w ? `${k}:${String(w.count)}` : k),
    i18n: { language: 'de' },
  }),
}))

const holen = vi.fn()
const loeschen = vi.fn()
vi.mock('../api/client', () => ({ api: { holen: (p: string) => holen(p), loeschen: (p: string) => loeschen(p) } }))

import { Postfachkacheln, umfangZeilen } from './Postfachkacheln'
import type { KontoZeile } from '../api/client'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const t = (k: string, w?: Record<string, unknown>) => `${k}:${String(w?.count)}`

describe('umfangZeilen', () => {
  it('nennt nur, was es gibt, in fester Reihenfolge', () => {
    expect(umfangZeilen({ nachrichten: 3002, ordner: 9, entwuerfe: 0, ausgang: 1, regeln: 2, signaturen: 0 }, t)).toEqual([
      'konto.umfang_nachrichten:3002',
      'konto.umfang_ordner:9',
      'konto.umfang_ausgang:1',
      'konto.umfang_regeln:2',
    ])
  })
})

let box: HTMLDivElement
let root: Root
beforeEach(() => {
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  holen.mockReset()
  loeschen.mockReset()
})
afterEach(() => {
  act(() => root.unmount())
  box.remove()
})

const konto = { id: 'k1', anzeigename: 'Privat', adresse: 'ich@example.org' } as unknown as KontoZeile

async function entfernenKlicken() {
  act(() => root.render(<Postfachkacheln konten={[konto]} aufHinzufuegen={() => {}} aufBearbeiten={() => {}} aufNeuLaden={() => {}} />))
  const knopf = [...box.querySelectorAll('button')].find((b) => b.textContent?.includes('einstellungen.entfernen'))!
  await act(async () => {
    knopf.click()
    await Promise.resolve()
  })
}

describe('Postfach entfernen', () => {
  it('holt die Zahlen und zeigt sie in der Rückfrage, bevor etwas gelöscht wird', async () => {
    holen.mockResolvedValue({ nachrichten: 12, ordner: 4, entwuerfe: 1, ausgang: 0, regeln: 1, signaturen: 0 })
    await entfernenKlicken()
    expect(holen).toHaveBeenCalledWith('/api/konten/k1/umfang')
    const text = document.body.textContent ?? ''
    expect(text).toContain('konto.entfernen_umfang')
    expect(text).toContain('konto.umfang_nachrichten:12')
    expect(text).toContain('konto.umfang_regeln:1')
    expect(text).not.toContain('konto.umfang_ausgang')
    expect(loeschen).not.toHaveBeenCalled()
  })

  it('fragt auch, wenn die Zahlen nicht kommen', async () => {
    holen.mockRejectedValue(new Error('weg'))
    await entfernenKlicken()
    expect(document.body.textContent).toContain('konto.entfernen_sicher')
    expect(loeschen).not.toHaveBeenCalled()
  })
})
