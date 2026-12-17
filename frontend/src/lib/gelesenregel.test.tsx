// @vitest-environment jsdom
/** „Als gelesen markieren nach …" gilt auf jedem Weg, eine Mail anzuzeigen (17.12.2026).
 *
 * Gemeldet: Eine ungelesene Mail, die über `?nachricht=<id>` in einem eigenen
 * Fenster aufgeht (so öffnen andere Programme Mails aus ihrer Liste, ebenso der Knopf
 * „In eigenem Fenster öffnen"), blieb ungelesen. Die Regel hing nur am
 * Lesebereich des Hauptfensters. */
import { act, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { gelesenNachMs, useGelesenRegel } from './gelesenregel'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const APP = Object.values(
  import.meta.glob('../App.tsx', { query: '?raw', eager: true, import: 'default' }) as Record<string, string>,
)[0]

type N = { id: string; gelesen: boolean }

let box: HTMLDivElement
let root: Root
const markiert: string[] = []

function Probe({ n, nach, gewollt }: { n: N | null; nach: number; gewollt?: { current: string | null } }) {
  useGelesenRegel(n, nach, (id) => markiert.push(id), gewollt)
  useEffect(() => {})
  return null
}

function zeigen(n: N | null, nach = 2, gewollt?: { current: string | null }) {
  act(() => root.render(<Probe n={n} nach={nach} gewollt={gewollt} />))
}

beforeEach(() => {
  vi.useFakeTimers()
  markiert.length = 0
  box = document.createElement('div')
  root = createRoot(box)
})

afterEach(() => {
  act(() => root.unmount())
  vi.useRealTimers()
})

describe('gelesenNachMs', () => {
  it('rechnet Sekunden in Millisekunden, 0 heißt sofort', () => {
    expect(gelesenNachMs({ id: '1', gelesen: false }, 2)).toBe(2000)
    expect(gelesenNachMs({ id: '1', gelesen: false }, 0)).toBe(0)
  })
  it('markiert nichts: keine Mail, schon gelesen, nur von Hand, ausdrücklich ungelesen', () => {
    expect(gelesenNachMs(null, 2)).toBeNull()
    expect(gelesenNachMs({ id: '1', gelesen: true }, 2)).toBeNull()
    expect(gelesenNachMs({ id: '1', gelesen: false }, -1)).toBeNull()
    expect(gelesenNachMs({ id: '1', gelesen: false }, 2, '1')).toBeNull()
    expect(gelesenNachMs({ id: '2', gelesen: false }, 2, '1')).toBe(2000)
  })
})

describe('useGelesenRegel', () => {
  it('markiert eine offene ungelesene Mail nach der eingestellten Zeit', () => {
    zeigen({ id: '7', gelesen: false }, 2)
    act(() => vi.advanceTimersByTime(1999))
    expect(markiert).toEqual([])
    act(() => vi.advanceTimersByTime(1))
    expect(markiert).toEqual(['7'])
  })

  it('„Sofort beim Öffnen" markiert gleich', () => {
    zeigen({ id: '7', gelesen: false }, 0)
    act(() => vi.advanceTimersByTime(0))
    expect(markiert).toEqual(['7'])
  })

  it('„Nur von Hand" markiert nie', () => {
    zeigen({ id: '7', gelesen: false }, -1)
    act(() => vi.advanceTimersByTime(60_000))
    expect(markiert).toEqual([])
  })

  it('wer vor Ablauf weiterblättert, hat die erste Mail nicht gelesen', () => {
    zeigen({ id: '7', gelesen: false }, 2)
    act(() => vi.advanceTimersByTime(1000))
    zeigen({ id: '8', gelesen: false }, 2)
    act(() => vi.advanceTimersByTime(2000))
    expect(markiert).toEqual(['8'])
  })

  it('wer die Mail vor Ablauf schließt, hat sie nicht gelesen', () => {
    zeigen({ id: '7', gelesen: false }, 2)
    act(() => vi.advanceTimersByTime(1000))
    act(() => root.render(<></>))
    act(() => vi.advanceTimersByTime(5000))
    expect(markiert).toEqual([])
  })

  it('eine ausdrücklich auf ungelesen gesetzte Mail bleibt ungelesen', () => {
    zeigen({ id: '7', gelesen: false }, 0, { current: '7' })
    act(() => vi.advanceTimersByTime(5000))
    expect(markiert).toEqual([])
  })

  it('eine Mail, die erst nach dem Laden kommt (eigenes Fenster), wird markiert', () => {
    zeigen(null, 2)
    act(() => vi.advanceTimersByTime(5000))
    zeigen({ id: '9', gelesen: false }, 2)
    act(() => vi.advanceTimersByTime(2000))
    expect(markiert).toEqual(['9'])
  })
})

describe('App.tsx: jeder Lesebereich hat die Regel', () => {
  it('das Hauptfenster (offene Mail) und das eigene Fenster (?nachricht=, ?mail=)', () => {
    expect(APP).toMatch(/useGelesenRegel\(\s*offene\b/)
    expect(APP).toMatch(/useGelesenRegel\(\s*soloNachricht\b/)
  })
  it('die Zeit kommt in beiden aus derselben Einstellung', () => {
    const aufrufe = APP.match(/useGelesenRegel\([^)]*\)/g) ?? []
    expect(aufrufe.length).toBe(2)
    for (const a of aufrufe) expect(a).toContain('gelesenNach')
  })
})
