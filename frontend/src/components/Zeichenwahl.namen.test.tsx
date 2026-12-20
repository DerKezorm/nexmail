// @vitest-environment jsdom
/** Die Symbolwahl nennt ihre Symbole in der Sprache der Oberfläche (20.12.2026). Bis dahin stand der englische
 * Lucide-Name („trash“, „deadline“) als `aria-label` und `title` auch in der deutschen Oberfläche. */
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { describe, expect, it, vi } from 'vitest'
import de from '../i18n/de.json'
import en from '../i18n/en.json'
import { SYMBOLE } from '../lib/nextasksSymbole'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k, i18n: { language: 'de' } }) }))

import { Zeichenwahl } from './Zeichenwahl'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

describe('Namen der Symbole', () => {
  it('jedes Symbol hat einen Namen auf Deutsch und auf Englisch', () => {
    const namenDe = (de.konto as unknown as { symbolname: Record<string, string> }).symbolname
    const namenEn = (en.konto as unknown as { symbolname: Record<string, string> }).symbolname
    expect(SYMBOLE.filter((s) => !namenDe[s.name]).map((s) => s.name)).toEqual([])
    expect(SYMBOLE.filter((s) => !namenEn[s.name]).map((s) => s.name)).toEqual([])
    expect(namenDe.trash).not.toBe('trash')
  })

  it('die Knöpfe tragen den übersetzten Namen, nicht den Lucide-Namen', () => {
    const box = document.createElement('div')
    document.body.appendChild(box)
    const root = createRoot(box)
    act(() => root.render(<Zeichenwahl farbe={1} farbton="" symbol="" aufFarbton={() => {}} aufSymbol={() => {}} />))
    const namen = [...box.querySelectorAll('button[aria-label]')].map((b) => b.getAttribute('aria-label'))
    expect(namen).toContain('konto.symbolname.trash')
    expect(namen).not.toContain('trash')
    act(() => root.unmount())
    box.remove()
  })
})
