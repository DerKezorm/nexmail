// @vitest-environment jsdom
/** Eine einfache Rückfrage (Titel, Satz, Knöpfe) hat zwischen Satz und Knöpfen kein leeres Band: Der Satz steht im
 * Rumpf wie in `ConfirmDialog` der Schwester-Apps, und ein Fenster ohne Inhalt zeichnet keinen Rumpf. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k, i18n: { language: 'de' } }) }))

import { useNachfrage } from './Nachfrage'
import { Dialog } from '../ds'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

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

const leereBaender = () =>
  [...box.querySelectorAll('[role="dialog"] > div')].filter((d) => d.childNodes.length === 0 && !d.textContent?.trim())

describe('Rückfrage im eigenen Fenster', () => {
  it('zeigt Titel, Satz und Knöpfe ohne leeres Band dazwischen', async () => {
    let fragen: ReturnType<typeof useNachfrage>['fragen'] = () => Promise.resolve(null)
    function Probe() {
      const n = useNachfrage()
      fragen = n.fragen
      return n.fenster
    }
    await act(async () => root.render(<Probe />))
    await act(async () => {
      void fragen({ titel: 'Endgültig löschen?', text: 'Das lässt sich nicht rückgängig machen.', gefaehrlich: true })
    })

    const fenster = box.querySelector('[role="dialog"]')!
    const teile = [...fenster.children]
    expect(teile).toHaveLength(3)
    expect(teile[0].textContent).toBe('Endgültig löschen?')
    expect(teile[1].textContent).toBe('Das lässt sich nicht rückgängig machen.')
    expect(teile[2].querySelectorAll('button')).toHaveLength(2)
    expect(leereBaender()).toHaveLength(0)
  })

  it('zeichnet bei einem Fenster ohne Inhalt keinen Rumpf', async () => {
    await act(async () => root.render(<Dialog open title="Titel" footer={<button type="button">ok</button>}>{false}{null}</Dialog>))
    expect(box.querySelector('[role="dialog"]')!.children).toHaveLength(2)
    expect(leereBaender()).toHaveLength(0)
  })
})
