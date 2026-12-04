import { describe, expect, it } from 'vitest'
import { allesUmschalten, elternKarte, istSichtbar, mitKindern, nachkommen, umschalten } from './ordnerklappen'

// Ein Baum wie bei Gmail (Trenner „/“): Kunden › A › Projekt 1, Kunden › B.
const liste = [
  { id: '1', pfad: 'INBOX' },
  { id: '2', pfad: 'Kunden' },
  { id: '3', pfad: 'Kunden/A' },
  { id: '4', pfad: 'Kunden/A/Projekt 1' },
  { id: '5', pfad: 'Kunden/B' },
  { id: '6', pfad: 'Archiv' },
]
const eltern = elternKarte(liste)

describe('ordnerklappen (Issue #32)', () => {
  it('kennt die Ordner mit Unterordnern', () => {
    expect([...mitKindern(eltern)].sort()).toEqual(['2', '3'])
  })

  it('findet alles unter einem Ordner, beliebig tief', () => {
    expect(nachkommen('2', eltern).sort()).toEqual(['3', '4', '5'])
    expect(nachkommen('6', eltern)).toEqual([])
  })

  it('startet zugeklappt: nur die oberste Ebene ist zu sehen', () => {
    const zuSehen = liste.filter((o) => istSichtbar(o.id, eltern, new Set())).map((o) => o.id)
    expect(zuSehen).toEqual(['1', '2', '6'])
  })

  it('ein offener Ordner zeigt nur seine Kinder, nicht die Enkel', () => {
    const offen = new Set(umschalten([], '2', eltern))
    const zuSehen = liste.filter((o) => istSichtbar(o.id, eltern, offen)).map((o) => o.id)
    expect(zuSehen).toEqual(['1', '2', '3', '5', '6'])
  })

  it('ein Enkel bleibt verborgen, solange ein Vorfahre zu ist', () => {
    expect(istSichtbar('4', eltern, new Set(['3']))).toBe(false)
  })

  it('Alt-Klick klappt den ganzen Zweig auf und wieder zu', () => {
    const auf = umschalten([], '2', eltern, true)
    expect(auf.sort()).toEqual(['2', '3'])
    expect(umschalten(auf, '2', eltern, true)).toEqual([])
  })

  it('ein gewöhnlicher Klick lässt offene Unterordner offen', () => {
    expect(umschalten(['2', '3'], '2', eltern)).toEqual(['3'])
  })

  it('alle zu und alle auf betreffen nur Ordner mit Unterordnern dieses Postfachs', () => {
    expect(allesUmschalten(['x'], liste, true).sort()).toEqual(['2', '3', 'x'])
    expect(allesUmschalten(['2', '3', 'x'], liste, false)).toEqual(['x'])
  })

  it('bei Dovecot mit Namensraum INBOX. liegen die Ordner nicht unter dem Posteingang', () => {
    const dovecot = [
      { id: 'a', pfad: 'INBOX', namensraum: 'INBOX.' },
      { id: 'b', pfad: 'INBOX.Kunden', namensraum: 'INBOX.' },
      { id: 'c', pfad: 'INBOX.Kunden.A', namensraum: 'INBOX.' },
    ]
    const karte = elternKarte(dovecot)
    expect(karte.get('b')).toBeUndefined()
    expect(karte.get('c')).toBe('b')
  })
})
