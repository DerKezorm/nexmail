/* Wo der eigene Text aufhört — die Grenze, an der der KI-Knopf abschneidet.
 *
 * ⚠️ **Was hier schiefgeht, geht nach draußen.** Schneidet die Funktion zu
 * spät, wandert fremde Post zu einem KI-Anbieter; schneidet sie zu früh,
 * fehlt dem Modell die Hälfte des eigenen Textes. Beide Richtungen haben
 * deshalb ihren Test.
 */
import { describe, expect, it } from 'vitest'
import { eigenesHtml, signaturTauschen, zitatBeginn } from './eigenerteil'

const SIGNATUR = '<p>Viele Grüße<br>Alex Bergmann<br>Musterfirma GmbH</p>'

describe('zitatBeginn', () => {
  it('findet das blockquote', () => {
    const html = '<p>Meine Antwort</p><blockquote><p>Alte Mail</p></blockquote>'
    expect(zitatBeginn(html)).toBe(html.indexOf('<blockquote'))
  })

  it('findet die Weiterleitungszeile', () => {
    const html = '<p>Schau mal</p><p>---------- Weitergeleitete Nachricht ----------</p>'
    expect(zitatBeginn(html)).toBe(html.indexOf('----------'))
  })

  it('nimmt die FRÜHERE der beiden Marken — in beiden Reihenfolgen', () => {
    /* ⚠️ **Beide Richtungen, und das ist keine Gründlichkeit, sondern Pflicht.**
       Der erste Anlauf prüfte nur den Fall, in dem die Weiterleitungszeile vor
       dem `blockquote` steht. Dort steht sie in der Liste an zweiter Stelle,
       überschreibt also am Ende ohnehin — und die Mutation „nimm die letzte
       statt der frühesten" lief glatt durch. Erst der umgekehrte Fall trennt
       die beiden Fassungen: eine Antwort auf eine weitergeleitete Mail, bei der
       das Zitat vorn steht und die Trennzeile darin.

       Prüffrage, die daraus folgt: Hängt mein Ergebnis an der Reihenfolge der
       Liste oder an der Stelle im Text? */
    const zitatZuerst =
      '<p>Meins</p><blockquote><p>---------- Weitergeleitete Nachricht ----------</p></blockquote>'
    expect(zitatBeginn(zitatZuerst)).toBe(zitatZuerst.indexOf('<blockquote'))

    const trennzeileZuerst =
      '<p>Meins</p><p>---------- Weitergeleitete Nachricht ----------</p><blockquote>fremd</blockquote>'
    expect(zitatBeginn(trennzeileZuerst)).toBe(trennzeileZuerst.indexOf('----------'))
  })

  it('gibt ohne Zitat die volle Länge', () => {
    const html = '<p>Nur ich</p>'
    expect(zitatBeginn(html)).toBe(html.length)
  })
})

describe('Kopfzeile des Zitats', () => {
  it.each([
    'Am 16.09.2026 um 14:58 schrieb Vera Beispiel:',
    'On 2026-09-16 14:58, Vera Beispiel wrote:',
  ])('gehört zum Zitat: %s', (kopf) => {
    const html = `<p>Mein Text</p><p>${kopf}</p><blockquote style="x"><p>Alt</p></blockquote>`
    expect(eigenesHtml(html)).toBe('<p>Mein Text</p>')
    expect(zitatBeginn(html)).toBe(html.indexOf(`<p>${kopf}`))
  })

  it('lässt eine leere Antwort leer', () => {
    const html = '<p></p><p>Am 16.09.2026 um 14:58 schrieb Vera:</p><blockquote>Alt</blockquote>'
    expect(eigenesHtml(html)).toBe('<p></p>')
  })

  it('nimmt einen eigenen Satz über dem Zitat nicht mit', () => {
    const html = '<p>Ich schrieb dir gestern, siehe unten:</p><blockquote>Alt</blockquote>'
    expect(zitatBeginn(html)).toBe(html.indexOf('<blockquote'))
  })

  it('lässt einen Absatz ohne Zitat in Ruhe', () => {
    const html = '<p>Am 16.09.2026 um 14:58 schrieb Vera:</p>'
    expect(zitatBeginn(html)).toBe(html.length)
  })

  it('sucht vor einer Weiterleitung keine Kopfzeile', () => {
    const html = '<p>Am 1.1. um 9:00 schrieb ich:</p><p>---------- Weitergeleitete Nachricht ----------</p>'
    expect(zitatBeginn(html)).toBe(html.indexOf('----------'))
  })
})

describe('eigenesHtml', () => {
  it('schneidet das Zitat weg', () => {
    const html = `<p>Meine Antwort</p>${SIGNATUR}<blockquote><p>Alte Mail</p></blockquote>`
    const raus = eigenesHtml(html, SIGNATUR)
    expect(raus).toBe('<p>Meine Antwort</p>')
    expect(raus).not.toContain('Alte Mail')
  })

  it('schneidet die Signatur weg, auch wenn der Editor sie umgeschrieben hat', () => {
    /* ⚠️ **Der eigentliche Fall.** Tiptap normalisiert die Auszeichnung beim
       Laden — das HTML der Signatur steht danach nie mehr wörtlich im Inhalt.
       Wer wörtlich vergleicht, findet nichts und schickt Name und Firma mit. */
    const imEditor = '<p>Hallo,</p><p>hier die Zahlen.</p><p>Viele Grüße<br />Alex Bergmann<br />Musterfirma GmbH</p>'
    const raus = eigenesHtml(imEditor, SIGNATUR)
    expect(raus).toBe('<p>Hallo,</p><p>hier die Zahlen.</p>')
    expect(raus).not.toContain('Bergmann')
  })

  it('lässt den eigenen Text vollständig stehen', () => {
    const html = `<p>Erster Absatz</p><p>Zweiter Absatz</p>${SIGNATUR}`
    const raus = eigenesHtml(html, SIGNATUR)
    expect(raus).toContain('Erster Absatz')
    expect(raus).toContain('Zweiter Absatz')
  })

  it('behält die Signatur, wenn sie von Hand umgeschrieben wurde', () => {
    /* Dann ist sie selbst geschriebener Text. Der Mensch sieht sie im
       Gegenüber, bevor er übernimmt — schlimmer wäre, den Absatz stumm
       wegzuwerfen. */
    const html = '<p>Hallo</p><p>Beste Grüße aus Hamburg, Alex</p>'
    expect(eigenesHtml(html, SIGNATUR)).toContain('Beste Grüße aus Hamburg')
  })

  it('kommt ohne Signatur zurecht', () => {
    const html = '<p>Nur Text</p>'
    expect(eigenesHtml(html, '')).toBe('<p>Nur Text</p>')
    expect(eigenesHtml(html)).toBe('<p>Nur Text</p>')
  })

  it('lässt kein angebrochenes Element stehen', () => {
    /* ⚠️ Abgeschnitten wird am Anfang des Blocks, nicht mitten im Text: Ein
       offenes ``<p>`` ohne Inhalt käme als leerer Absatz im Vorschlag an. */
    const html = `<p>Text</p>${SIGNATUR}`
    const raus = eigenesHtml(html, SIGNATUR)
    expect(raus).toBe('<p>Text</p>')
    expect(raus.match(/</g)?.length).toBe(raus.match(/>/g)?.length)
  })

  it('erkennt die Signatur auch mit anderem Weißraum', () => {
    /* Der Editor setzt Umbrüche und Einrückungen, wie er mag. Verglichen wird
       deshalb über Wörter mit `\\s+` dazwischen, nicht über Zeichen. */
    const html = '<p>Hallo</p>\n  <p>Viele   Grüße<br>\n Alex Bergmann<br>Musterfirma GmbH</p>'
    expect(eigenesHtml(html, SIGNATUR)).not.toContain('Bergmann')
  })

  it('trifft nicht versehentlich einen Satz über der Signatur', () => {
    const html = '<p>Viele Grüße gehen auch an Ihr Team.</p><p>Das war es von mir.</p>'
    /* „Viele Grüße" allein darf nicht reichen — erst die Wortfolge samt Namen
       ist die Signatur. */
    expect(eigenesHtml(html, SIGNATUR)).toContain('Das war es von mir')
  })
})

describe('signaturTauschen (Issue #24)', () => {
  const PRIVAT = '<p>Grüße<br>Alex</p>'
  const ZITAT = '<p>Am 1. Mai schrieb Kim:</p><blockquote><p>Kurz: Viele Grüße Alex Bergmann Musterfirma GmbH</p></blockquote>'

  it('ersetzt die Signatur einer neuen Mail', () => {
    const html = `<p>Hallo</p>${SIGNATUR}`
    expect(signaturTauschen(html, SIGNATUR, PRIVAT)).toBe(`<p>Hallo</p>${PRIVAT}`)
  })

  it('findet sie auch so, wie der Editor sie umgeschrieben hat', () => {
    const imEditor = '<p>Hallo</p><p>Viele Grüße<br>Alex Bergmann<br>Musterfirma GmbH</p>'
    expect(signaturTauschen(imEditor, SIGNATUR, PRIVAT)).toBe(`<p>Hallo</p>${PRIVAT}`)
  })

  it('nimmt mehrere Absätze und Auszeichnung ganz mit', () => {
    const alt = '<p><strong>Alex Bergmann</strong></p><p>Musterfirma <em>GmbH</em></p>'
    const html = `<p>Text</p>${alt}`
    expect(signaturTauschen(html, alt, PRIVAT)).toBe(`<p>Text</p>${PRIVAT}`)
  })

  it('lässt das Zitat in Ruhe, auch wenn dort dieselbe Signatur steht', () => {
    const html = `<p></p>${SIGNATUR}<p></p>${ZITAT}`
    expect(signaturTauschen(html, SIGNATUR, PRIVAT)).toBe(`<p></p>${PRIVAT}<p></p>${ZITAT}`)
  })

  it('entfernt die Signatur, wenn das neue Postfach keine hat', () => {
    expect(signaturTauschen(`<p>Hallo</p>${SIGNATUR}`, SIGNATUR, '')).toBe('<p>Hallo</p>')
  })

  it('setzt eine ein, wo vorher keine war — ans Ende einer neuen Mail', () => {
    expect(signaturTauschen('<p>Hallo</p>', '', PRIVAT)).toBe(`<p>Hallo</p>${PRIVAT}`)
  })

  it('setzt eine ein, wo vorher keine war — zwischen die Leerzeilen vor dem Zitat', () => {
    /* Die Vorlage einer Antwort ohne Signatur: zwei Leerzeilen, dann das Zitat. */
    const html = `<p></p><p></p>${ZITAT}`
    expect(signaturTauschen(html, '', PRIVAT)).toBe(`<p></p>${PRIVAT}<p></p>${ZITAT}`)
  })

  it('lässt eine umgeschriebene Signatur stehen und setzt keine zweite dazu', () => {
    const html = '<p>Hallo</p><p>Viele Grüße<br>Alex Bergmann<br>Mobil 0170 123</p>'
    expect(signaturTauschen(html, SIGNATUR, PRIVAT)).toBeNull()
  })

  it('verliert keine Zeile, die jemand an die Signatur angehängt hat', () => {
    /* Im selben Absatz: Der Schnitt ginge mitten durch ihn, also gar keiner. */
    const html = '<p>Hallo</p><p>Viele Grüße<br>Alex Bergmann<br>Musterfirma GmbH<br>Mobil 0170 123</p>'
    expect(signaturTauschen(html, SIGNATUR, PRIVAT)).toBeNull()
  })

  it('vergleicht die ganze Signatur, nicht nur ihren Anfang', () => {
    /* ⚠️ Mit den ersten sechs Wörtern allein (wie in `eigenesHtml`) wäre der
       erste Absatz ersetzt worden und die von Hand geänderte Anschrift stünde
       verwaist unter der neuen Signatur. */
    const alt = '<p>Viele Grüße Alex Bergmann Musterfirma GmbH</p><p>Hauptstraße 5</p>'
    const html = '<p>Hallo</p><p>Viele Grüße Alex Bergmann Musterfirma GmbH</p><p>Hauptstraße 7</p>'
    expect(signaturTauschen(html, alt, PRIVAT)).toBeNull()
  })

  it('schneidet nicht mitten durch einen Absatz mit eigenem Text', () => {
    const alt = '<p>Alex Bergmann</p>'
    const html = '<p>Danke! <em>Alex Bergmann</em></p>'
    expect(signaturTauschen(html, alt, PRIVAT)).toBeNull()
  })

  it('ändert nichts, wenn beide leer sind', () => {
    expect(signaturTauschen('<p>Hallo</p>', '', '')).toBe('<p>Hallo</p>')
  })
})
