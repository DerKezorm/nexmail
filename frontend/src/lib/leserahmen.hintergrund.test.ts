// @vitest-environment jsdom
/* Issue #25: Hausfotos als Hintergrundbild drehen im umgekehrten Grund zurück.
 *
 * ⚠️ **Der Wähler muss genau das treffen, was der Server schreibt**
 * (`bereinigen.hintergruende_vermitteln`). Geprüft wird deshalb mit echtem
 * `matches` an einem so geschriebenen Element, nicht am Text der Regel. */
import { describe, expect, it } from 'vitest'
import { leseseite } from './leserahmen'
import type { Rahmenfarben } from './leserahmen'

const FARBEN: Rahmenfarben = {
  sans: 'TestSans',
  mono: 'TestMono',
  text: 'rgb(155, 166, 165)',
  stark: 'rgb(230, 240, 240)',
  akzent: 'rgb(0, 200, 140)',
  dunkel: true,
}

const VOM_SERVER =
  '<table><tbody><tr><td style="background-image:none;background-size:cover;' +
  'background-image:url(&quot;/api/bilder/MARKE&quot;)">Haus<img src="/api/bilder/X"></td>' +
  '<td style="background-color:#eee">leer</td></tr></tbody></table>'

describe('umgekehrter Grund und Hintergrundbilder', () => {
  it('dreht ein vermitteltes Hintergrundbild zurück und ein Bild darin nicht doppelt', () => {
    // ⚠️ In ein per `DOMParser` gebautes Dokument liest jsdom keine
    // Stilregeln ein (`sheet` bleibt leer) — deshalb ins laufende Dokument.
    document.documentElement.innerHTML = new DOMParser().parseFromString(
      leseseite(VOM_SERVER, 'umgekehrt', FARBEN),
      'text/html',
    ).documentElement.innerHTML
    const dokument = document
    const regeln = [...dokument.querySelectorAll('style')]
      .map((s) => s.sheet)
      .flatMap((blatt) => (blatt ? [...blatt.cssRules] : []))
      .filter((r): r is CSSStyleRule => 'selectorText' in r)
    const filterFuer = (el: Element) => {
      let wert = ''
      for (const r of regeln) if (el.matches(r.selectorText) && r.style.filter) wert = r.style.filter
      return wert
    }
    const [mitBild, ohneBild] = [...dokument.querySelectorAll('td')]
    expect(filterFuer(mitBild)).toContain('invert(1)')
    expect(filterFuer(ohneBild)).toBe('')
    expect(filterFuer(dokument.querySelector('img')!)).toBe('none')
  })
})
