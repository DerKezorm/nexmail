// @vitest-environment jsdom
/** Issue #26 (01.12.2026): Ein Suchbegriff lässt sich mit einem X im Feld wieder entfernen. Das X steht da,
 * sobald Text im Feld steht; Klick und Escape leeren das Feld, der Fokus bleibt drin. */
import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }))

import de from '../i18n/de.json'
import en from '../i18n/en.json'
import { Suchfeld } from './Suchfeld'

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

/** Wie die Kopfleiste: Der Wert lebt außerhalb, das Feld meldet nur. */
function Halter({ anfang, schmal = false }: { anfang: string; schmal?: boolean }) {
  const [wert, setWert] = useState(anfang)
  return (
    <Suchfeld
      tasten
      ohneKuerzel={schmal}
      wert={wert}
      aufWert={(w) => {
        gemeldet.push(w)
        setWert(w)
      }}
      platzhalter="suche.platzhalter"
    />
  )
}

function zeigen(anfang: string, schmal = false) {
  act(() => root.render(<Halter anfang={anfang} schmal={schmal} />))
  return box.querySelector('input') as HTMLInputElement
}

const kreuz = () => box.querySelector<HTMLButtonElement>('button[aria-label="suche.leeren"]')

function tippen(feld: HTMLInputElement, text: string) {
  const setzen = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  act(() => {
    setzen.call(feld, text)
    feld.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

function escape(feld: HTMLInputElement) {
  const e = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
  act(() => {
    feld.dispatchEvent(e)
  })
  return e
}

describe('Suchfeld: X zum Leeren', () => {
  it('zeigt das X erst, wenn Text im Feld steht, und dann statt des Kürzels', () => {
    const feld = zeigen('')
    expect(kreuz()).toBeNull()
    expect(box.querySelector('kbd')).not.toBeNull()

    tippen(feld, 'rechnung')
    expect(kreuz()).not.toBeNull()
    expect(box.querySelector('kbd')).toBeNull()
  })

  it('leert per Klick das Feld, meldet den leeren Wert und lässt den Fokus im Feld', () => {
    const feld = zeigen('rechnung')
    act(() => feld.focus())
    // Wie im Browser: erst Mausdruck (darf den Fokus nicht nehmen), dann Klick.
    const druck = new MouseEvent('mousedown', { bubbles: true, cancelable: true })
    act(() => {
      kreuz()!.dispatchEvent(druck)
    })
    expect(druck.defaultPrevented).toBe(true)
    act(() => kreuz()!.click())

    expect(feld.value).toBe('')
    expect(gemeldet).toEqual([''])
    expect(document.activeElement).toBe(feld)
    expect(kreuz()).toBeNull()
  })

  it('holt den Fokus ins Feld zurück, wenn das X per Tastatur gedrückt wird', () => {
    const feld = zeigen('rechnung')
    // Mit Tab aufs X: Der Fokus steht auf dem Knopf, der gleich verschwindet.
    act(() => kreuz()!.focus())
    expect(document.activeElement).toBe(kreuz())
    act(() => kreuz()!.click())
    expect(feld.value).toBe('')
    expect(document.activeElement).toBe(feld)
  })

  it('leert mit Escape und reicht die Taste nicht an die Seite weiter', () => {
    const feld = zeigen('rechnung')
    act(() => feld.focus())
    const dahinter = vi.fn()
    document.addEventListener('keydown', dahinter)
    try {
      const e = escape(feld)
      expect(e.defaultPrevented).toBe(true)
      expect(dahinter).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('keydown', dahinter)
    }
    expect(feld.value).toBe('')
    expect(gemeldet).toEqual([''])
    expect(document.activeElement).toBe(feld)
  })

  it('lässt Escape bei leerem Feld durch', () => {
    const feld = zeigen('')
    const dahinter = vi.fn()
    document.addEventListener('keydown', dahinter)
    try {
      const e = escape(feld)
      expect(e.defaultPrevented).toBe(false)
      expect(dahinter).toHaveBeenCalledOnce()
    } finally {
      document.removeEventListener('keydown', dahinter)
    }
    expect(gemeldet).toEqual([])
  })

  it('hat das X auch im schmalen Layout (ohne Kürzel)', () => {
    const feld = zeigen('', true)
    expect(box.querySelector('kbd')).toBeNull()
    tippen(feld, 'a')
    expect(kreuz()).not.toBeNull()
    act(() => kreuz()!.click())
    expect(feld.value).toBe('')
  })

  it('beschriftet das X auf Deutsch und Englisch', () => {
    expect(de.suche.leeren).toBe('Suche leeren')
    expect(en.suche.leeren).toBe('Clear search')
  })
})
