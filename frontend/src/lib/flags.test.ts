import { describe, expect, it } from 'vitest'
import { flagsAnwenden, zaehlerUebernehmen } from './flags'

const mails = [
  { id: '1', gelesen: false, markiert: false },
  { id: '2', gelesen: false, markiert: false },
  { id: '3', gelesen: false, markiert: true },
]

describe('flagsAnwenden', () => {
  it('setzt nur, was der Server gesetzt hat', () => {
    const neu = flagsAnwenden(mails, { gesetzt: [1, 3] }, { gelesen: true })
    expect(neu.map((n) => n.gelesen)).toEqual([true, false, true])
    expect(neu.map((n) => n.markiert)).toEqual([false, false, true])
  })

  it('lässt bei leerer Antwort alles stehen', () => {
    expect(flagsAnwenden(mails, { gesetzt: [] }, { gelesen: true })).toBe(mails)
  })

  it('kennt nur den Wunsch, keine anderen Felder', () => {
    const neu = flagsAnwenden(mails, { gesetzt: [3] }, { markiert: false })
    expect(neu[2]).toEqual({ id: '3', gelesen: false, markiert: false })
  })
})

describe('zaehlerUebernehmen', () => {
  const ordner = [
    { id: '10', ungelesen: 5 },
    { id: 11, ungelesen: 7 },
    { id: '12', ungelesen: 1 },
  ]

  it('nimmt die Zahl des Servers, nicht eine verschobene', () => {
    const neu = zaehlerUebernehmen(ordner, { ungelesen: { '10': 0, '11': 3 } })
    expect(neu.map((o) => o.ungelesen)).toEqual([0, 3, 1])
  })

  it('lässt ohne Zahlen alles stehen', () => {
    expect(zaehlerUebernehmen(ordner, { ungelesen: {} })).toBe(ordner)
  })
})
