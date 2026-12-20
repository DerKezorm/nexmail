// @vitest-environment jsdom
/** Issue #26 (01.12.2026), seit 02.12.2026 mit `SearchField` aus ui 1.5.0: Die Suche oben ist das Suchfeld des
 * Bausatzes. Was er selbst kann (X, Escape, Fokus), prüft `vendor/nexui/nexui.test.tsx`; hier steht, was nexmail
 * daran hängt: Strg+K und Strg+F springen hinein, die Wahl, wo gesucht wird, steht im Feld, und das X meldet den
 * leeren Wert an die Seite, die damit ihre Treffer zurücksetzt. */
import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }))

import { Kopfleiste, SUCHE_MAX } from './Kopfleiste'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let box: HTMLDivElement
let root: Root
let gemeldet: string[]

beforeEach(() => {
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  gemeldet = []
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
})

/** Wie `App`: Der Suchbegriff lebt außerhalb der Leiste. */
function Halter({ anfang, schmal = false }: { anfang: string; schmal?: boolean }) {
  const [suche, setSuche] = useState(anfang)
  return (
    <Kopfleiste
      suche={suche}
      aufSuche={(s) => {
        gemeldet.push(s)
        setSuche(s)
      }}
      bereich="ordner"
      aufBereich={() => {}}
      aufNeu={() => {}}
      ordnerOffen
      aufOrdnerOffen={() => {}}
      schmal={schmal}
      aufAbgleichen={() => {}}
      gleichtAb={false}
      lesemodus="rechts"
      aufLesemodus={() => {}}
    />
  )
}

function zeigen(anfang: string, schmal = false) {
  act(() => root.render(<Halter anfang={anfang} schmal={schmal} />))
  return box.querySelector<HTMLInputElement>('[data-part="search-field"] input')!
}

function taste(key: string) {
  const e = new KeyboardEvent('keydown', { key, ctrlKey: true, bubbles: true, cancelable: true })
  act(() => {
    document.body.dispatchEvent(e)
  })
  return e
}

describe('Suche in der Kopfleiste (SearchField)', () => {
  it('ist das Suchfeld des Bausatzes, klein, mit der Bereichswahl im Feld', () => {
    const feld = zeigen('')
    expect(feld).not.toBeNull()
    expect(feld.getAttribute('aria-label')).toBe('suche.platzhalter')
    const rahmen = box.querySelector('[data-part="search-field"]')!
    expect(rahmen.getAttribute('data-size')).toBe('sm')
    expect(rahmen.querySelector('select[aria-label="suche.bereich_label"]')).not.toBeNull()
  })

  it('nimmt nicht mehr Zeichen, als der Server sucht', () => {
    expect(zeigen('').maxLength).toBe(SUCHE_MAX)
  })

  it('Strg+K und Strg+F springen in die Suche und markieren den Text', () => {
    const feld = zeigen('rechnung')
    for (const k of ['k', 'f']) {
      act(() => feld.blur())
      expect(document.activeElement).not.toBe(feld)
      const e = taste(k)
      expect(e.defaultPrevented, k).toBe(true)
      expect(document.activeElement, k).toBe(feld)
      expect(feld.selectionStart, k).toBe(0)
      expect(feld.selectionEnd, k).toBe('rechnung'.length)
    }
  })

  it('das X leert die Suche, meldet den leeren Wert und lässt den Fokus im Feld, auch schmal', () => {
    for (const schmal of [false, true]) {
      gemeldet = []
      const feld = zeigen('rechnung', schmal)
      act(() => feld.focus())
      const kreuz = box.querySelector<HTMLButtonElement>('[data-part="search-clear"]')!
      expect(kreuz, String(schmal)).not.toBeNull()
      act(() => kreuz.click())
      expect(feld.value).toBe('')
      expect(gemeldet).toEqual([''])
      expect(document.activeElement).toBe(feld)
      act(() => root.render(<></>))
    }
  })
})
