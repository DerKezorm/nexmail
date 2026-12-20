// @vitest-environment jsdom
/** Mein Konto › KI › Eingegangene Post (20.12.2026): „Das Bearbeiten eingegangener Mails hat der Betreiber nicht
 * freigegeben.“ stand unter dem Haken, auch wenn der Betreiber es freigegeben hatte. Er steht nur noch, solange der
 * Riegel zu ist, und folgt der Antwort nach dem Umlegen. */
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const uebersetzung = vi.hoisted(() => ({ t: (k: string) => k, i18n: { language: 'de' } }))
vi.mock('react-i18next', () => ({ useTranslation: () => uebersetzung }))

const holen = vi.fn()
vi.mock('../api/client', async (original) => ({
  ...(await original<typeof import('../api/client')>()),
  api: { holen: (p: string) => holen(p), aendern: vi.fn() },
  modulAnfrage: vi.fn(),
}))
// Die Bereiche des Moduls ki holen selbst; hier zählt nur nexmails eigene Karte darin.
vi.mock('../vendor/nexki', () => ({
  AiAccountArea: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  AiProviderArea: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}))

import { KiSeite } from './KiSeite'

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

async function zeigen(stand: { fremde_post: boolean; fremde_post_erlaubt: boolean }) {
  holen.mockResolvedValue(stand)
  await act(async () => root.render(<KiSeite />))
  for (let i = 0; i < 3; i++) await act(async () => await Promise.resolve())
  return box.textContent ?? ''
}

describe('Hinweis unter „Eingegangene Post“', () => {
  it('fehlt, wenn der Betreiber es freigegeben hat', async () => {
    const text = await zeigen({ fremde_post: true, fremde_post_erlaubt: true })
    expect(holen).toHaveBeenCalledWith('/api/ki')
    expect(text).toContain('ki.fremde_post_schalter')
    expect(text).not.toContain('ki.fremde_post_gesperrt')
  })

  it('steht, solange der Betreiber es nicht freigegeben hat', async () => {
    expect(await zeigen({ fremde_post: false, fremde_post_erlaubt: false })).toContain('ki.fremde_post_gesperrt')
  })
})
