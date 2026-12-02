/* Wo der selbst geschriebene Teil eines Entwurfs aufhört.
 *
 * Zwei Stellen brauchen diese Antwort, und sie brauchen sie in verschiedenen
 * Formen: die Anhang-Erinnerung als schlichten Text (`lib/anhang.ts`), der
 * KI-Knopf als HTML (`components/KiFenster.tsx`). Die **Marken** dürfen
 * deshalb nur einmal dastehen — zwei Listen, die auseinanderlaufen, hiessen:
 * Die Erinnerung liest ein Zitat mit, das die KI nicht sieht, oder umgekehrt.
 *
 * ⚠️ **Ohne Browser.** Die schnelle Prüfebene läuft mit `environment: 'node'`;
 * `document.createElement` wäre dort nicht da. Dieselbe Trennung wie bei
 * `lib/lesegrund.ts`, `lib/pushlage.ts` und `lib/ziehen.ts`.
 */

/** Woran Zitat und Weiterleitung im Editor-HTML zu erkennen sind.
 *
 *  Beide baut der Server (`services/verfassen.py`): das Zitat als
 *  ``<blockquote>`` hinter seiner „Am … schrieb …"-Zeile, die Weiterleitung
 *  mit dieser Trennzeile, in der Sprache der Oberfläche (`_KOEPFE`, seit
 *  Issue #27 auch englisch). Der eigene Text steht immer **davor**. */
export const ZITAT_MARKEN = [
  '<blockquote',
  '---------- Weitergeleitete Nachricht ----------',
  '---------- Forwarded message ----------',
]

/** Die „Am … schrieb …:"-Zeile, die der Server vor das Zitat setzt. */
const ZITAT_KOPF = /^(Am .+ schrieb .+|On .+ wrote):$/

/** Wo die Zeile über dem Zitat beginnt, falls dort seine Kopfzeile steht.
 *
 *  ⚠️ **Sie gehört zum Zitat.** Sonst zählte sie als eigener Text: Der Dienst
 *  bekäme sie zum Umformulieren, und „Übernehmen" nähme sie aus der Antwort. */
function kopfzeileDavor(html: string, zitat: number): number {
  const anfang = html.lastIndexOf('<p', zitat)
  if (anfang === -1) return zitat
  const zeile = html.slice(anfang, zitat).replace(/<[^>]*>/g, '').trim()
  return ZITAT_KOPF.test(zeile) ? anfang : zitat
}

/** Wo im HTML das Zitat beginnt — oder die Länge, wenn keines da ist. */
export function zitatBeginn(html: string): number {
  let schnitt = html.length
  for (const marke of ZITAT_MARKEN) {
    const stelle = html.indexOf(marke)
    if (stelle !== -1 && stelle < schnitt) schnitt = stelle
  }
  return html.startsWith('<blockquote', schnitt) ? kopfzeileDavor(html, schnitt) : schnitt
}

/** Der Text ohne Auszeichnung, dazu die Stelle jedes Zeichens im HTML.
 *
 *  ⚠️ **Entitäten werden NICHT aufgelöst.** Sie bleiben als `&nbsp;` stehen,
 *  denn jedes aufgelöste Zeichen verschöbe die Karte gegen das HTML — und die
 *  Karte ist der ganze Zweck. Verglichen wird ohnehin mit einem Text, der
 *  durch dieselbe Funktion ging. */
function textMitKarte(html: string): { text: string; karte: number[] } {
  let text = ''
  const karte: number[] = []
  let imTag = false
  for (let i = 0; i < html.length; i += 1) {
    const zeichen = html[i]
    if (zeichen === '<') {
      imTag = true
      /* ⚠️ **Ein Tag ist eine Wortgrenze.** Ohne dieses Leerzeichen wird aus
         ``Grüße<br>Alex`` das Wort „GrüßeAlex" — und die Signatur ist dann nur
         noch zu finden, wenn ihre Auszeichnung zufällig genauso steht wie
         beim Einsetzen. Genau das tut sie nach dem Editor nicht mehr.
         Die Karte zeigt für das eingefügte Zeichen auf das ``<``, also auf den
         Anfang des Tags — abgeschnitten wird dort ohnehin. */
      if (text && !/\s$/.test(text)) {
        text += ' '
        karte.push(i)
      }
      continue
    }
    if (zeichen === '>') {
      imTag = false
      continue
    }
    if (imTag) continue
    text += zeichen
    karte.push(i)
  }
  return { text, karte }
}

const SONDERZEICHEN = /[.*+?^${}()|[\]\\]/g

/** Wie viele Wörter der Signatur zum Wiedererkennen genügen.
 *
 *  ⚠️ **Nicht die ganze Signatur.** Der Editor normalisiert die Auszeichnung
 *  beim Laden; wer wörtlich sucht, findet nichts. Sechs Wörter treffen eine
 *  Signatur und nicht versehentlich einen Satz darüber. */
const SIGNATUR_WOERTER = 6

/** Der selbst geschriebene Teil, als HTML.
 *
 *  Zitat und Signatur fallen weg. ⚠️ **Beides ist eine Entscheidung, keine
 *  Sparsamkeit:** Das Zitat ist fremde Post, die niemand zu einem KI-Anbieter
 *  geschickt hat; und eine umgeschriebene Signatur trägt einen Namen und eine
 *  Anschrift, die dort nichts verloren haben.
 *
 *  Findet sich die Signatur nicht wieder — weil jemand sie von Hand
 *  umgeschrieben hat —, bleibt sie stehen. Das ist dann selbst geschriebener
 *  Text, und der Mensch sieht ihn im Gegenüber vor dem Übernehmen. */
export function eigenesHtml(html: string, signaturHtml = ''): string {
  const eigen = html.slice(0, zitatBeginn(html))

  const worte = textMitKarte(signaturHtml).text.trim().split(/\s+/).filter(Boolean)
  if (worte.length === 0) return eigen.trim()

  const muster = new RegExp(
    worte
      .slice(0, SIGNATUR_WOERTER)
      .map((w) => w.replace(SONDERZEICHEN, '\\$&'))
      .join('\\s+'),
    'i',
  )
  const { text, karte } = textMitKarte(eigen)
  const treffer = muster.exec(text)
  if (!treffer) return eigen.trim()

  const imHtml = karte[treffer.index] ?? eigen.length
  /* Zurück bis zum Anfang des Blocks, in dem die Signatur steht — sonst bliebe
     ein angebrochenes ``<p>`` ohne Inhalt stehen. */
  const blockAnfang = eigen.lastIndexOf('<', imHtml)
  return eigen.slice(0, blockAnfang === -1 ? imHtml : blockAnfang).trim()
}

/** Tags, die nichts umschließen — sie zählen beim Gleichgewicht nicht mit. */
const LEERE_TAGS = /^(br|img|hr|wbr)$/i

/** Ob jedes Tag im Stück auch innerhalb des Stücks wieder zugeht.
 *
 *  ⚠️ **Die Sicherung gegen einen Schnitt mitten durch einen Absatz.** Steht
 *  die Signatur im selben Absatz wie eigener Text („Danke! Viele Grüße …"),
 *  ginge der Schnitt über das schließende ``</p>`` hinaus, das ``<p>`` davor
 *  bliebe offen. Dann lieber gar nicht tauschen. */
function ausgewogen(stueck: string): boolean {
  const offen: string[] = []
  for (const [, zu, name] of stueck.matchAll(/<(\/?)([a-z][a-z0-9]*)\b[^>]*>/gi)) {
    if (LEERE_TAGS.test(name)) continue
    if (!zu) offen.push(name.toLowerCase())
    else if (offen.pop() !== name.toLowerCase()) return false
  }
  return offen.length === 0
}

/** Ob eine Signatur etwas zeigt: Text oder ein Bild.
 *
 *  ⚠️ **Ein leerer Absatz ist keine Signatur** (Issue #24, 30.11.2026): Eine
 *  Signatur, deren Bild beim Speichern wegfiel, stand als ``<p></p>`` da. Beim
 *  Wechsel zu ihrem Postfach setzte der Tausch diese Leerzeile ein, beim
 *  Zurückwechseln galt sie als „keine Signatur" und blieb stehen — mit jedem
 *  Hin und Her eine Leerzeile mehr. */
export function signaturZeigtEtwas(signaturHtml: string): boolean {
  return textMitKarte(signaturHtml).text.trim() !== '' || /<img\b[^>]*\ssrc\s*=\s*["']?[^"'\s>]/i.test(signaturHtml)
}

const BILD = /<img\b[^>]*>/gi

/** Die Quelle eines ``<img>``-Tags, wie sie im Attribut steht. */
function quelleVon(tag: string): string {
  return /\ssrc\s*=\s*(["'])(.*?)\1/i.exec(tag)?.[2] ?? ''
}

/** Wie viele Bilder der Signatur vor ihrem ersten und nach ihrem letzten Wort
 *  stehen (ein Logo im eigenen Absatz). Ohne Wörter ist das erste Bild der
 *  Anker, die übrigen stehen danach. */
function bilderAmRand(signaturHtml: string): { vor: number; nach: number } {
  const alle = [...signaturHtml.matchAll(BILD)].map((m) => m.index ?? 0)
  const { text, karte } = textMitKarte(signaturHtml)
  const erstes = text.search(/\S/)
  if (erstes === -1) return { vor: 0, nach: Math.max(0, alle.length - 1) }
  const letztes = text.trimEnd().length - 1
  const anfang = karte[erstes]
  const ende = karte[letztes]
  return { vor: alle.filter((i) => i < anfang).length, nach: alle.filter((i) => i > ende).length }
}

/** Kein sichtbarer Text zwischen zwei Stellen — nur Tags und Leerraum. */
function ohneText(stueck: string): boolean {
  return textMitKarte(stueck).text.trim() === ''
}

/** Wo die eingesetzte Signatur im Editor-HTML steht — ganz, mit ihren Tags.
 *
 *  ⚠️ **Die ganze Wortfolge, nicht die ersten sechs Wörter wie oben.** Wer
 *  hier zu kurz greift, ersetzt eine Signatur, unter die jemand von Hand
 *  „Mobil: …" geschrieben hat, und die Zeile ist weg. Gesucht wird nur im
 *  eigenen Teil: Ein Zitat kann dieselbe Signatur enthalten, und die gehört
 *  dem, der die Mail geschrieben hat. */
function signaturStelle(html: string, signaturHtml: string): { anfang: number; ende: number } | null {
  const worte = textMitKarte(signaturHtml)
    .text.split(/(?:\s|&nbsp;)+/i)
    .filter(Boolean)
  const eigen = html.slice(0, zitatBeginn(html))
  let anfang: number
  let ende: number
  if (worte.length > 0) {
    const muster = new RegExp(
      worte.map((w) => w.replace(SONDERZEICHEN, '\\$&')).join('(?:\\s|&nbsp;)+'),
      'i',
    )
    const { text, karte } = textMitKarte(eigen)
    const treffer = muster.exec(text)
    if (!treffer) return null
    anfang = karte[treffer.index]
    ende = karte[treffer.index + treffer[0].length - 1] + 1
  } else {
    /* Eine Signatur nur aus Bildern: wiedergefunden über die Quelle des ersten. */
    const quelle = quelleVon(/<img\b[^>]*>/i.exec(signaturHtml)?.[0] ?? '')
    if (!quelle) return null
    const treffer = [...eigen.matchAll(BILD)].find((m) => quelleVon(m[0]) === quelle)
    if (!treffer || treffer.index === undefined) return null
    anfang = treffer.index
    ende = treffer.index + treffer[0].length
  }

  /* ⚠️ **Die Bilder der Signatur gehen mit** (Issue #24, die „Grenze" aus
     0.35.3): ein Logo im eigenen Absatz vor oder nach dem Text. Genommen wird
     nur, was die Signatur selbst an Bildern hat, und nur, wenn dazwischen kein
     Text steht — ein Bild, das jemand selbst eingefügt hat, bleibt. */
  const rand = bilderAmRand(signaturHtml)
  for (let i = 0; i < rand.vor; i++) {
    const davor = [...eigen.slice(0, anfang).matchAll(BILD)].pop()
    if (!davor || davor.index === undefined || !ohneText(eigen.slice(davor.index, anfang))) break
    anfang = davor.index
  }
  for (let i = 0; i < rand.nach; i++) {
    BILD.lastIndex = ende
    const danach = BILD.exec(eigen)
    BILD.lastIndex = 0
    if (!danach || !ohneText(eigen.slice(ende, danach.index))) break
    ende = danach.index + danach[0].length
  }

  /* Nach vorn: die öffnenden Tags, die direkt davor stehen (``<p><strong>``).
     Nach hinten: die schließenden direkt dahinter (``</strong></p>``). */
  for (;;) {
    const davor = /<[^/!][^>]*>\s*$/.exec(eigen.slice(0, anfang))
    if (!davor || /^<img\b/i.test(davor[0])) break
    anfang = davor.index
  }
  for (;;) {
    const danach = /^\s*<\/[^>]+>/.exec(eigen.slice(ende))
    if (!danach) break
    ende += danach[0].length
  }
  return ausgewogen(eigen.slice(anfang, ende)) ? { anfang, ende } : null
}

/** Die Signatur eines anderen Postfachs an die Stelle der bisherigen.
 *
 *  Gebraucht, wenn beim Schreiben der Absender wechselt (Issue #24): Die
 *  Signatur kam mit dem ersten Postfach und blieb bis dahin stehen.
 *
 *  - Die bisherige steht unverändert da: Sie wird ersetzt (oder entfernt,
 *    wenn das neue Postfach keine hat).
 *  - Es gab keine: Die neue kommt ans Ende des eigenen Texts, bei einer
 *    Antwort mit der üblichen Leerzeile vor das Zitat.
 *  - ⚠️ Die bisherige ist **nicht mehr zu finden**, weil jemand sie
 *    umgeschrieben hat: `null`, und nichts wird angefasst. Eine zweite
 *    Signatur unter der umgeschriebenen wäre schlimmer als die alte.
 */
export function signaturTauschen(html: string, alt: string, neu: string): string | null {
  /* ⚠️ Eine Signatur, die nichts zeigt, zählt auf beiden Seiten als keine:
     Sonst käme beim Wechsel eine Leerzeile, die beim Zurückwechseln stehen
     bliebe. */
  const ersatz = signaturZeigtEtwas(neu) ? neu : ''
  if (signaturZeigtEtwas(alt)) {
    const stelle = signaturStelle(html, alt)
    if (!stelle) return null
    return html.slice(0, stelle.anfang) + ersatz + html.slice(stelle.ende)
  }
  if (!ersatz) return html
  neu = ersatz
  const zitat = zitatBeginn(html)
  if (zitat === html.length) return html + neu
  /* Die Vorlage einer Antwort ist „Leerzeile · Signatur · Leerzeile · Zitat";
     ohne Signatur stehen dort zwei Leerzeilen. Die neue kommt dazwischen. */
  const leerzeile = '<p></p>'
  const stelle = html.slice(0, zitat).endsWith(leerzeile) ? zitat - leerzeile.length : zitat
  return html.slice(0, stelle) + neu + html.slice(stelle)
}
