// @vitest-environment jsdom
/** Ohne Postfach (20.12.2026): Die Liste sagt es und führt zum Hinzufügen, schmal wie breit. Bis dahin stand dort
 * „Nichts hier“ ohne Weg weiter, und nur breit ein kleines Abzeichen im Kopf. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k, i18n: { language: 'de' } }),
}))

import { Nachrichtenliste } from './Nachrichtenliste'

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

function zeigen(ohnePostfach: boolean, aufPostfachHinzufuegen?: () => void) {
  act(() =>
    root.render(
      <Nachrichtenliste
        nachrichten={[]}
        konten={[]}
        gewaehlt={null}
        mehrfach={[]}
        aufWahl={() => {}}
        postfachZeigen={false}
        titel="Posteingang"
        aufKontext={() => {}}
        ohnePostfach={ohnePostfach}
        aufPostfachHinzufuegen={aufPostfachHinzufuegen}
      />,
    ),
  )
}

describe('Liste ohne Postfach', () => {
  it('sagt es und führt mit einem Knopf zum Hinzufügen', () => {
    const hin = vi.fn()
    zeigen(true, hin)
    expect(box.textContent).toContain('konto.kein_postfach')
    expect(box.textContent).toContain('konto.kein_postfach_text')
    const knopf = [...box.querySelectorAll('button')].find((b) => b.textContent?.includes('konto.hinzufuegen'))
    expect(knopf).toBeTruthy()
    act(() => knopf!.click())
    expect(hin).toHaveBeenCalledTimes(1)
  })

  it('zeigt mit Postfach den gewohnten leeren Ordner', () => {
    zeigen(false, vi.fn())
    expect(box.textContent).toContain('liste.leer_titel')
    expect(box.textContent).not.toContain('konto.kein_postfach')
  })
})
