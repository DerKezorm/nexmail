import { describe, expect, it } from 'vitest'
import { balkenDerWoche, mehrtaegig, tageVon } from './kalenderbalken'

// Woche vom Montag, 30.11., bis Sonntag, 06.12.2026.
const woche = ['2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-05', '2026-12-06']
const ganz = (titel: string, von: string, bisAusschliesslich: string) => ({
  titel,
  ganztaegig: true,
  beginn: `${von}T00:00:00Z`,
  ende: `${bisAusschliesslich}T00:00:00Z`,
})
// Ortszeit ohne Zone: so wie der Browser sie liest.
const mitZeit = (titel: string, beginn: string, ende: string) => ({ titel, ganztaegig: false, beginn, ende })

describe('kalenderbalken (Issue #33)', () => {
  it('ein ganztägiger Termin vom 5. bis 7. hat drei Tage, das Ende zählt nicht', () => {
    expect(tageVon(ganz('Urlaub', '2026-12-05', '2026-12-08'))).toEqual({ erster: '2026-12-05', letzter: '2026-12-07' })
    expect(mehrtaegig(ganz('Urlaub', '2026-12-05', '2026-12-08'))).toBe(true)
  })

  it('ein ganztägiger Termin über einen Tag ist kein Balken', () => {
    expect(mehrtaegig(ganz('Feiertag', '2026-12-03', '2026-12-04'))).toBe(false)
  })

  it('ein Abend über Mitternacht ist kein Balken, 24 Stunden über zwei Tage schon', () => {
    expect(mehrtaegig(mitZeit('Kino', '2026-12-04T21:30:00', '2026-12-05T00:15:00'))).toBe(false)
    expect(mehrtaegig(mitZeit('Messe', '2026-12-02T09:00:00', '2026-12-04T17:00:00'))).toBe(true)
  })

  it('ein Termin, der um Mitternacht endet, endet am Tag davor', () => {
    expect(tageVon(mitZeit('Schicht', '2026-12-01T00:00:00', '2026-12-03T00:00:00'))).toEqual({
      erster: '2026-12-01',
      letzter: '2026-12-02',
    })
  })

  it('der Balken reicht über seine Tage, ein zweiter darüber bekommt die nächste Bahn', () => {
    const balken = balkenDerWoche(
      [ganz('Kurz', '2026-12-02', '2026-12-04'), ganz('Lang', '2026-12-01', '2026-12-06')],
      woche,
    )
    expect(balken.map((b) => [b.termin.titel, b.von, b.bis, b.bahn])).toEqual([
      ['Lang', 1, 5, 0],
      ['Kurz', 2, 3, 1],
    ])
  })

  it('wer sich nicht überschneidet, teilt sich eine Bahn', () => {
    const balken = balkenDerWoche(
      [ganz('A', '2026-11-30', '2026-12-02'), ganz('B', '2026-12-03', '2026-12-05')],
      woche,
    )
    expect(balken.map((b) => b.bahn)).toEqual([0, 0])
  })

  it('über die Woche hinaus: offene Kanten, abgeschnitten auf die Woche', () => {
    const [b] = balkenDerWoche([ganz('Reise', '2026-11-28', '2026-12-09')], woche)
    expect([b.von, b.bis, b.offenVorn, b.offenHinten]).toEqual([0, 6, true, true])
  })

  it('Termine eines Tages und ganz außerhalb der Woche bekommen keinen Balken', () => {
    expect(
      balkenDerWoche([ganz('Ein Tag', '2026-12-02', '2026-12-03'), ganz('Später', '2026-12-10', '2026-12-12')], woche),
    ).toEqual([])
  })
})
