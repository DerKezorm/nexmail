// @vitest-environment jsdom
/** Issue #24, Runde 3 (01.12.2026): Ein Bild in der Signatur verschwand nach dem Speichern, und beim Wechsel zu einem
 * Absender ohne Signatur kam jedes Mal eine Leerzeile dazu. Der Server behielt das Bild seit 0.36.0, aber der Editor
 * warf eingebettete Bilder (`data:`) beim Laden weg (Tiptap `allowBase64` ist ab Werk aus). Übrig blieb ein leerer
 * Absatz, und der blieb bei jedem Tausch stehen. Die Proben laufen deshalb durch den echten Editor, nicht nur über
 * Zeichenketten. */
import { Editor as TiptapEditor } from '@tiptap/core'
import { afterEach, describe, expect, it } from 'vitest'

import { signaturTauschen } from '../lib/eigenerteil'
import { editorErweiterungen } from './Editor'

const BILD = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
const MIT_TEXT = `<p>Viele Grüße</p><p>Alex Beispiel</p><p><img src="${BILD}"></p>`
const NUR_BILD = `<p><img src="${BILD}"></p>`

const offen: TiptapEditor[] = []
afterEach(() => {
  while (offen.length) offen.pop()?.destroy()
})

/** Wie der Editor einen Inhalt lädt und wieder abgibt. */
function geladen(html: string): TiptapEditor {
  const editor = new TiptapEditor({ extensions: editorErweiterungen(), content: html })
  offen.push(editor)
  return editor
}

describe('Bild in der Signatur', () => {
  it('bleibt beim Laden erhalten', () => {
    expect(geladen(MIT_TEXT).getHTML()).toContain(`src="${BILD}"`)
    expect(geladen(NUR_BILD).getHTML()).toContain(`src="${BILD}"`)
  })

  it('übersteht Speichern und erneutes Öffnen', () => {
    const einmal = geladen(MIT_TEXT).getHTML()
    expect(geladen(einmal).getHTML()).toBe(einmal)
  })
})

describe('Wechsel zu einem Absender ohne Signatur und zurück', () => {
  for (const [name, signatur] of [
    ['Text mit Bild', MIT_TEXT],
    ['nur Bild', NUR_BILD],
  ] as const) {
    for (const art of ['neue Mail', 'Antwort'] as const) {
      const anfang = '<p></p>'
      it(`${name}, ${art}: zehnmal hin und her ändert nichts`, () => {
        const zitat = art === 'Antwort' ? '<p></p><p>Am 1. Dez. schrieb Bea:</p><blockquote><p>Hallo</p></blockquote>' : ''
        const editor = geladen(`${anfang}${signatur}${zitat}`)
        /* Tiptap hängt beim ersten Bearbeiten einmal einen leeren Absatz hinter das Zitat (TrailingNode); gezählt
           wird ab dort, er darf nicht mehr werden. */
        editor.commands.setContent(editor.getHTML())
        const start = editor.getHTML()
        for (let i = 0; i < 10; i++) {
          const ohne = signaturTauschen(editor.getHTML(), signatur, '')
          expect(ohne).not.toBeNull()
          editor.commands.setContent(ohne!)
          expect(editor.getHTML()).not.toContain('<img')
          const mit = signaturTauschen(editor.getHTML(), '', signatur)
          editor.commands.setContent(mit!)
        }
        expect(editor.getHTML()).toBe(start)
      })
    }
  }
})
