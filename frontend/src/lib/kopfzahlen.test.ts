import { describe, expect, it } from 'vitest'

import type { Konto, Ordner } from '../daten/typen'
import { kopfzahlen } from './kopfzahlen'

const o = (id: string, kontoId: string, rolle: Ordner['rolle'], anzahl: number, ungelesen: number): Ordner => ({
  id, kontoId, pfad: id, name: id, rolle, anzahl, ungelesen,
})
const ORDNER = [o('1', 'a', 'posteingang', 250, 14), o('2', 'a', 'archiv', 900, 0), o('3', 'b', 'posteingang', 40, 3)]
const KONTEN = [
  { id: 'a', anzeigename: 'A', adresse: 'a@example.com', farbe: 1, tags: ['privat'] },
  { id: 'b', anzeigename: 'B', adresse: 'b@example.com', farbe: 2, tags: ['arbeit'] },
] as Konto[]
const grund = { ordner: ORDNER, konten: KONTEN, gruppe: '', filter: 'alle', schlagwortFilter: '', suche: false }

describe('kopfzahlen', () => {
  it('ein Ordner zählt, was der Server für ihn zählt, nicht die geladene Seite', () => {
    expect(kopfzahlen({ ...grund, ziel: { typ: 'ordner', id: '1' } })).toEqual({ anzahl: 250, ungelesen: 14 })
  })

  it('„Ungelesene“ zählt nur die ungelesenen', () => {
    expect(kopfzahlen({ ...grund, filter: 'ungelesen', ziel: { typ: 'ordner', id: '1' } })).toEqual({ anzahl: 14, ungelesen: 14 })
  })

  it('alle Posteingänge, auch nur die einer Gruppe', () => {
    expect(kopfzahlen({ ...grund, ziel: { typ: 'alle' } })).toEqual({ anzahl: 290, ungelesen: 17 })
    expect(kopfzahlen({ ...grund, gruppe: 'Arbeit', ziel: { typ: 'alle' } })).toEqual({ anzahl: 40, ungelesen: 3 })
    // Eine Gruppe ohne Postfach heißt alle, wie in der Liste selbst.
    expect(kopfzahlen({ ...grund, gruppe: 'weg', ziel: { typ: 'alle' } })).toEqual({ anzahl: 290, ungelesen: 17 })
  })

  it('wo der Server keine passende Zahl hat, zählt die Liste selbst', () => {
    expect(kopfzahlen({ ...grund, suche: true, ziel: { typ: 'ordner', id: '1' } })).toBeNull()
    expect(kopfzahlen({ ...grund, schlagwortFilter: '$label1', ziel: { typ: 'ordner', id: '1' } })).toBeNull()
    expect(kopfzahlen({ ...grund, ziel: { typ: 'markiert' } })).toBeNull()
  })
})
