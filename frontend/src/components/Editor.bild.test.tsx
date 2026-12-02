// @vitest-environment jsdom
/**
 * Der Bild-Knopf der Leiste (Bauplan B31): Mit verbundenem Immich ist er ein Menü („Bild von deinem Gerät …“,
 * „Aus Immich …“), ohne bleibt er die Dateiwahl von vorher. Mit dem echten Editor (Tiptap), nicht mit einer Attrappe.
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k, i18n: { language: 'de' } }) }))

import { Editor } from './Editor'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let root: Root
let ort: HTMLDivElement

beforeEach(() => {
  ort = document.createElement('div')
  document.body.appendChild(ort)
  root = createRoot(ort)
})

afterEach(() => {
  act(() => root.unmount())
  ort.remove()
})

async function zeigen(aufImmich?: () => void): Promise<void> {
  await act(async () => {
    root.render(<Editor inhalt="<p>Hallo</p>" aufAendern={() => undefined} aufBild={async () => ''} aufImmich={aufImmich} />)
  })
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0))
  })
}

const bildKnopf = () => document.querySelector<HTMLButtonElement>('button[aria-label="format.bild"]')!
const eintraege = () => [...document.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent)

describe('der Bild-Knopf der Leiste', () => {
  it('bleibt ohne Immich die Dateiwahl, ohne Menü', async () => {
    await zeigen()
    expect(bildKnopf()).toBeTruthy()
    expect(bildKnopf().getAttribute('aria-haspopup')).toBeNull()
    const geklickt = vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => undefined)
    await act(async () => bildKnopf().click())
    expect(geklickt).toHaveBeenCalledTimes(1)
    geklickt.mockRestore()
    expect(eintraege()).toEqual([])
  })

  it('ist mit Immich ein Menü, und „Aus Immich …“ öffnet den Dialog', async () => {
    const aufImmich = vi.fn()
    await zeigen(aufImmich)
    expect(bildKnopf().getAttribute('aria-haspopup')).toBe('menu')
    await act(async () => bildKnopf().click())
    expect(bildKnopf().getAttribute('aria-expanded')).toBe('true')
    expect(eintraege()).toEqual(['format.bild_geraet', 'verfassen.aus_immich'])
    const immich = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')][1]
    await act(async () => immich.click())
    expect(aufImmich).toHaveBeenCalledTimes(1)
    expect(eintraege()).toEqual([])
  })
})
