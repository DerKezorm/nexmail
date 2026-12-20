// @vitest-environment jsdom
/* Die Hülle `verbindenAnfrage`: Der Baustein verbinden bekommt eine Absage so, wie der Server sie schickt.
 *
 * ⚠️ Bis zum 20.12.2026 bekam er nexmails `ModulFehler`, dessen `detail` nur die Kennung ist. Nach „Ablehnen“ bei
 * nextasks fehlte damit der Partner: zurück ohne `#nextasks`, und keine Karte sagte, dass abgelehnt wurde. Geprüft
 * wird der Weg mit der echten Rücksprungseite und dem echten `fetch`-Weg, nur die Antwort des Servers ist gestellt. */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { NexuiLanguage } from '../vendor/nexui'
import { ReturnPage, refusalCode, refusalPartner } from '../vendor/nexverbinden'
import { modulAnfrage } from './client'
import { verbindenAnfrage } from './verbinden'

const ABSAGE = { code: 'declined', message: 'The connection was turned down.', partner: 'nextasks' }

let root: Root
let box: HTMLDivElement

beforeEach(() => {
  ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  window.sessionStorage.clear()
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify({ detail: ABSAGE }), { status: 409, headers: { 'content-type': 'application/json' } })),
  )
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  vi.unstubAllGlobals()
})

describe('verbindenAnfrage', () => {
  it('reicht Kennung und Partner einer Absage an den Baustein weiter', async () => {
    const fehler = await verbindenAnfrage('/api/connect/return', { method: 'POST', body: {} }).catch((f: unknown) => f)
    expect(refusalCode(fehler)).toBe('declined')
    expect(refusalPartner(fehler)).toBe('nextasks')
  })

  it('nach „Ablehnen“ führt die Rücksprungseite zur Karte des Partners und trägt die Absage dorthin', async () => {
    const gegangen: string[] = []
    await act(async () => {
      root.render(
        <NexuiLanguage language="de">
          <ReturnPage
            app="nexmail"
            request={verbindenAnfrage}
            search="?error=access_denied&state=s"
            done="/settings/connections"
            navigate={(ziel) => gegangen.push(ziel)}
          />
        </NexuiLanguage>,
      )
    })
    await act(async () => {
      await new Promise((fertig) => setTimeout(fertig, 20))
    })

    expect(gegangen).toEqual(['/settings/connections#nextasks'])
    expect(JSON.parse(window.sessionStorage.getItem('nexverbinden.problem') ?? '{}')).toEqual({ partner: 'nextasks', code: 'declined' })
  })

  it('die blanke modulAnfrage verliert den Partner (darum die Hülle)', async () => {
    const fehler = await modulAnfrage('/api/connect/return', { method: 'POST', body: {} }).catch((f: unknown) => f)
    expect(refusalPartner(fehler)).toBeUndefined()
  })
})
