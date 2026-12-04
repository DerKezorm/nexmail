/* Die Regeln des Auswahlmodus der schmalen Ansicht. */
import { describe, expect, it } from 'vitest'
import {
  istAllesWaehlen,
  alleUmschalten,
  fuersMehrBlatt,
  gelesenZiel,
  LANGDRUCK_MS,
  LANGDRUCK_TOLERANZ_PX,
  mitStrgUmschalten,
  sindAlleGewaehlt,
  zeilenart,
  zuWeitGewandert,
} from './auswahl'

describe('langer Druck', () => {
  it('liegt bei rund einer halben Sekunde', () => {
    /* ⚠️ Ein Band, keine Zahl: Deutlich kürzer feuert der Druck beim Rollen,
       deutlich länger fühlt er sich kaputt an. */
    expect(LANGDRUCK_MS).toBeGreaterThanOrEqual(350)
    expect(LANGDRUCK_MS).toBeLessThanOrEqual(600)
  })

  it('bricht ab, sobald der Finger über die Toleranz wandert', () => {
    expect(zuWeitGewandert(100, 100, 100 + LANGDRUCK_TOLERANZ_PX, 100)).toBe(false)
    expect(zuWeitGewandert(100, 100, 100 + LANGDRUCK_TOLERANZ_PX + 1, 100)).toBe(true)
    /* Beide Richtungen und beide Achsen — Rollen ist senkrecht, Wischen
       waagerecht, und ein Vorzeichen darf keinen Unterschied machen. */
    expect(zuWeitGewandert(100, 100, 100 - LANGDRUCK_TOLERANZ_PX - 1, 100)).toBe(true)
    expect(zuWeitGewandert(100, 100, 100, 100 + LANGDRUCK_TOLERANZ_PX + 1)).toBe(true)
    expect(zuWeitGewandert(100, 100, 100, 100 - LANGDRUCK_TOLERANZ_PX - 1)).toBe(true)
  })
})

describe('gelesenZiel', () => {
  it('macht eine ganz gelesene Auswahl ungelesen', () => {
    expect(gelesenZiel([{ gelesen: true }, { gelesen: true }])).toBe('ungelesen')
  })

  it('macht eine gemischte und eine ungelesene Auswahl gelesen', () => {
    /* ⚠️ Gemischt heißt gelesen, nicht ungelesen — Outlooks Entscheidung. */
    expect(gelesenZiel([{ gelesen: true }, { gelesen: false }])).toBe('gelesen')
    expect(gelesenZiel([{ gelesen: false }])).toBe('gelesen')
  })

  it('sagt bei leerer Auswahl gelesen, damit der Knopf nicht springt', () => {
    expect(gelesenZiel([])).toBe('gelesen')
  })
})

describe('Alle', () => {
  const sichtbare = ['1', '2', '3']

  it('nimmt alle hinein, solange eine fehlt', () => {
    expect(sindAlleGewaehlt(sichtbare, ['1', '3'])).toBe(false)
    expect(alleUmschalten(sichtbare, ['1', '3'])).toEqual(['1', '2', '3'])
    expect(alleUmschalten(sichtbare, [])).toEqual(['1', '2', '3'])
  })

  it('nimmt alle heraus, wenn schon alle drin sind', () => {
    expect(sindAlleGewaehlt(sichtbare, ['3', '2', '1'])).toBe(true)
    expect(alleUmschalten(sichtbare, ['3', '2', '1'])).toEqual([])
  })

  it('kennt bei leerer Liste kein Alle', () => {
    /* Sonst hieße der Knopf „Keine", obwohl es nichts zu nehmen gibt. */
    expect(sindAlleGewaehlt([], [])).toBe(false)
    expect(alleUmschalten([], [])).toEqual([])
  })

  it('zählt nur die sichtbaren, nicht alte Kennungen in der Auswahl', () => {
    expect(sindAlleGewaehlt(sichtbare, ['1', '2', '3', 'weg'])).toBe(true)
  })
})

describe('fuersMehrBlatt', () => {
  const menue = [
    { id: 'antworten' },
    { id: 'allen' },
    { id: 'weiter' },
    { id: 'anhang' },
    { id: 'drucken' },
    { id: 'gelesen' },
    { id: 'markieren' },
    { id: 'schlagwort' },
    { id: 'aufgabe' },
    { id: 'wiedervorlage' },
    { id: 'verschieben' },
    { id: 'archivieren' },
    { id: 'junk' },
    { id: 'regel', deaktiviert: true },
    { id: 'loeschen' },
  ]

  it('lässt weg, was die Leiste trägt, was nur einzeln geht und den Regel-Platzhalter', () => {
    expect(fuersMehrBlatt(menue).map((e) => e.id)).toEqual([
      'markieren',
      'schlagwort',
      'aufgabe',
      'wiedervorlage',
      'junk',
    ])
  })
})

describe('Strg+A', () => {
  const taste = (key: string, mehr: Partial<Record<'ctrlKey' | 'metaKey' | 'altKey' | 'shiftKey', boolean>> = {}) => ({
    key,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    ...mehr,
  })

  it('Strg+A und Cmd+A, auch mit Feststelltaste', () => {
    expect(istAllesWaehlen(taste('a', { ctrlKey: true }))).toBe(true)
    expect(istAllesWaehlen(taste('a', { metaKey: true }))).toBe(true)
    expect(istAllesWaehlen(taste('A', { ctrlKey: true }))).toBe(true)
  })

  it('nicht ohne Strg, nicht mit Alt (AltGr) und nicht mit Umschalt', () => {
    expect(istAllesWaehlen(taste('a'))).toBe(false)
    expect(istAllesWaehlen(taste('a', { ctrlKey: true, altKey: true }))).toBe(false)
    expect(istAllesWaehlen(taste('a', { ctrlKey: true, shiftKey: true }))).toBe(false)
    expect(istAllesWaehlen(taste('s', { ctrlKey: true }))).toBe(false)
  })
})

describe('mitStrgUmschalten (Issue #36)', () => {
  it('nimmt die offene Mail mit, sobald das Sammeln beginnt', () => {
    /* Der gemeldete Fall: A geklickt, B und C mit Strg dazu. */
    const nachB = mitStrgUmschalten([], 'a', 'b')
    expect(nachB).toEqual(['a', 'b'])
    expect(mitStrgUmschalten(nachB, 'a', 'c')).toEqual(['a', 'b', 'c'])
  })

  it('nimmt sie danach nicht noch einmal auf, wenn sie herausgenommen wurde', () => {
    const ohneA = mitStrgUmschalten(['a', 'b'], 'a', 'a')
    expect(ohneA).toEqual(['b'])
    expect(mitStrgUmschalten(ohneA, 'a', 'c')).toEqual(['b', 'c'])
  })

  it('ohne offene Mail beginnt die Auswahl mit der geklickten Zeile', () => {
    expect(mitStrgUmschalten([], null, 'b')).toEqual(['b'])
  })

  it('Strg-Klick auf die offene Mail allein lässt nichts gesammelt', () => {
    expect(mitStrgUmschalten([], 'a', 'a')).toEqual([])
  })

  it('nimmt eine gewählte Zeile wieder heraus', () => {
    expect(mitStrgUmschalten(['a', 'b', 'c'], 'a', 'b')).toEqual(['a', 'c'])
  })

  it('im Auswahlmodus der schmalen Ansicht kommt die gelesene Mail nicht mit', () => {
    expect(mitStrgUmschalten([], 'a', 'b', true)).toEqual(['b'])
  })
})

describe('zeilenart (Issue #36)', () => {
  it('ohne Sammeln ist die offene Mail die gewählte', () => {
    expect(zeilenart(true, false, false)).toBe('gewaehlt')
    expect(zeilenart(false, false, false)).toBe('frei')
  })

  it('in einer laufenden Auswahl sieht die offene Mail nur gewählt aus, wenn sie dazugehört', () => {
    expect(zeilenart(true, true, true)).toBe('gewaehlt')
    expect(zeilenart(true, false, true)).toBe('offen')
    expect(zeilenart(false, true, true)).toBe('mit')
    expect(zeilenart(false, false, true)).toBe('frei')
  })
})
