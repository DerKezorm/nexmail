// @vitest-environment jsdom
/**
 * „Aus Immich“ im Verfassen-Fenster (Modul immich, Bauplan B17 wie nexnotes): Ohne verbundenes Immich bleibt die
 * Büroklammer, wie sie war (eine Dateiwahl); verbunden ist sie ein Menü mit „Dateien wählen …“ und „Aus Immich …“.
 * Ein übernommenes Foto ist eine Anlage wie eine gewählte Datei und geht mit dem Entwurf hinaus; was der Server
 * ablehnt, sagt die Fehlerzeile mit dem Namen des Fotos. Dazu die Plätze der beiden Karten.
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (k: string, werte?: Record<string, unknown>) => (werte ? `${k} ${JSON.stringify(werte)}` : k),
    i18n: { language: 'de', resolvedLanguage: 'de' },
  }),
}))

/* Der echte Editor (Tiptap) gehört nicht zu dieser Frage; ein Platzhalter hält das Fenster schlank. Er zeigt einen
   Knopf für „Aus Immich“ am Bild-Knopf, wenn das Fenster ihn anbietet, und meldet, was eingefügt wird, als Text. */
const eingefuegt: unknown[] = []
vi.mock('../components/Editor', async () => {
  const { useEffect } = await import('react')
  return {
    Editor: (p: { aufEditor?: (e: unknown) => void; aufAendern: (html: string) => void; aufImmich?: () => void }) => {
      useEffect(() => {
        const kette = {
          focus: () => kette,
          insertContent: (inhalt: { attrs: { src: string } }[]) => {
            eingefuegt.push(inhalt)
            p.aufAendern(`<p>${inhalt.map((b) => `<img src="${b.attrs.src}">`).join('')}</p>`)
            return kette
          },
          run: () => true,
        }
        p.aufEditor?.({ isDestroyed: false, chain: () => kette })
        // Einmal beim Einhängen, wie der echte Editor.
        // eslint-disable-next-line react-hooks/exhaustive-deps
      }, [])
      return p.aufImmich ? (
        <button type="button" onClick={p.aufImmich}>
          bild-aus-immich
        </button>
      ) : null
    },
  }
})
let blobs = 0
URL.createObjectURL = () => `blob:test/${++blobs}`
URL.revokeObjectURL = () => undefined

type Aufruf = { pfad: string; init?: { method?: string; body?: unknown } }
const aufrufe: Aufruf[] = []
const gesendet: { pfad: string; koerper: unknown }[] = []
let stand: Record<string, unknown> = {}
let abweisen = false

const PICKER = { accepts: ['image'], limit: 25 * 1024 * 1024, forms: ['mail', 'original'], albums: true, people: false }
const FOTO = { id: 'a1', kind: 'image', taken_at: '2026-11-20T10:00:00+00:00', duration_ms: null, size: 2000, name: 'IMG_1234.HEIC' }

class Abgelehnt extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    readonly werte: Record<string, unknown>,
    readonly rohdetail: unknown,
  ) {
    super(detail)
  }
}

vi.mock('../api/client', async (original) => {
  const echt = await original<typeof import('../api/client')>()
  class ModulFehlerStub extends echt.ApiFehler {
    constructor(
      status: number,
      readonly code: string,
      readonly rohdetail: unknown,
      werte: Record<string, unknown>,
    ) {
      super(status, code, undefined, werte)
    }
  }
  return {
    ...echt,
    api: {
      ...echt.api,
      holen: async (pfad: string) => (pfad.startsWith('/api/verfassen/signatur/') ? { html: '' } : []),
      senden: async (pfad: string, koerper: unknown) => {
        gesendet.push({ pfad, koerper })
        return { uid: 7 }
      },
    },
    modulAnfrage: async (pfad: string, init: Aufruf['init'] = {}) => {
      aufrufe.push({ pfad, init })
      if (pfad === '/api/immich') return stand
      if (pfad === '/api/immich/timeline') return { assets: [FOTO], next: null }
      if (pfad === '/api/immich/albums') return { albums: [] }
      if (pfad === '/api/immich/recent') return { assets: [], next: null, more: false }
      if (pfad.endsWith('/take')) {
        if (abweisen) throw new ModulFehlerStub(404, 'postfach_unbekannt', 'postfach_unbekannt', {})
        return { dateiname: 'IMG_1234.jpg', mime_typ: 'image/jpeg', inhalt_b64: '/9j/4AAQ', groesse: 6 }
      }
      throw new Abgelehnt(404, 'nicht_da', {}, null)
    },
  }
})

import { VerfassenFenster } from '../components/VerfassenFenster'
import { immichVergessen } from './api'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const KONTO = { id: 'k1', anzeigename: 'Privat', adresse: 'anna@example.com', farbe: 1, tags: [] }
let root: Root
let ort: HTMLDivElement

function verbunden(): Record<string, unknown> {
  return { state: 'connected', reason: null, problem: null, missing: [], address: 'https://fotos.example.com',
    keys_page: '', needed: [], optional: [], account: { name: 'Anna', email: '' }, version: '1.140.1',
    since: null, ok_at: null, stale_since: null, picker: PICKER }
}

async function zeigen(): Promise<void> {
  await act(async () => {
    root.render(
      <VerfassenFenster offen art="neu" bezug={null} konten={[KONTO as never]} aufSchliessen={() => undefined} />,
    )
  })
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0))
  })
}

async function klick(el: Element | null | undefined): Promise<void> {
  expect(el).toBeTruthy()
  await act(async () => {
    ;(el as HTMLElement).click()
    await new Promise((r) => setTimeout(r, 0))
  })
}

function knopf(text: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('button, [role="menuitem"]')].find((b) => b.textContent?.trim() === text)
}

beforeEach(() => {
  aufrufe.length = 0
  gesendet.length = 0
  eingefuegt.length = 0
  abweisen = false
  immichVergessen()
  ort = document.createElement('div')
  document.body.appendChild(ort)
  root = createRoot(ort)
})

afterEach(() => {
  act(() => root.unmount())
  ort.remove()
})

describe('die Büroklammer im Verfassen-Fenster', () => {
  it('bleibt ohne verbundenes Immich eine Dateiwahl ohne Menü', async () => {
    stand = { ...verbunden(), state: 'none' }
    await zeigen()
    const wahl = document.querySelector('input[type="file"]')
    expect(wahl?.closest('label')?.textContent).toBe('verfassen.anhang')
    expect(knopf('verfassen.anhang')).toBeUndefined()
    expect(knopf('bild-aus-immich')).toBeUndefined()
  })

  it('wird mit Verbindung ein Menü, und ein Foto aus Immich geht als Anlage mit dem Entwurf', async () => {
    stand = verbunden()
    await zeigen()
    expect(aufrufe.some((a) => a.pfad === '/api/immich')).toBe(true)
    await klick(knopf('verfassen.anhang'))
    expect(knopf('verfassen.dateien_waehlen')).toBeTruthy()
    await klick(knopf('verfassen.aus_immich'))
    const dialog = document.querySelector('[data-testid="immich-picker"]')
    expect(dialog).toBeTruthy()
    // Eigene Zeile zu den Kopien (B20): nexmail hängt an Mails an.
    expect(dialog?.textContent).toContain('immich.kopien')
    await klick(document.querySelector('[data-testid="immich-picker"] [aria-pressed]'))
    await klick([...dialog!.querySelectorAll('button')].find((b) => /Übernehmen/.test(b.textContent ?? '')))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    const holen = aufrufe.find((a) => a.pfad.endsWith('/take'))
    expect(holen?.init?.body).toEqual({ form: 'mail', target: { konto_id: 'k1' } })
    expect(document.querySelector('[data-testid="immich-picker"]')).toBeNull()
    expect(document.body.textContent).toContain('IMG_1234.jpg')
    // Das Kreuz bewahrt den Entwurf auf: die Anlage fährt darin mit wie eine Datei der Büroklammer.
    await klick(document.querySelector('[aria-label="verfassen.schliessen_bewahrt"]'))
    const entwurf = gesendet.find((g) => g.pfad === '/api/verfassen/entwurf')?.koerper as { anlagen: unknown[] }
    expect(entwurf.anlagen).toEqual([{ dateiname: 'IMG_1234.jpg', mime_typ: 'image/jpeg', inhalt_b64: '/9j/4AAQ', cid: '' }])
  })

  it('sagt, welches Foto der Server ablehnte, und hängt nichts an', async () => {
    stand = verbunden()
    abweisen = true
    await zeigen()
    await klick(knopf('verfassen.anhang'))
    await klick(knopf('verfassen.aus_immich'))
    const dialog = document.querySelector('[data-testid="immich-picker"]')!
    await klick(dialog.querySelector('[aria-pressed]'))
    await klick([...dialog.querySelectorAll('button')].find((b) => /Übernehmen/.test(b.textContent ?? '')))
    const zeile = document.querySelector('[role="alert"]')
    expect(zeile?.textContent).toContain('immich.abgelehnt')
    expect(zeile?.textContent).toContain('IMG_1234.HEIC')
    expect(document.body.textContent).not.toContain('IMG_1234.jpg')
  })

  it('setzt Fotos über den Bild-Knopf an die Schreibmarke, nur „Für Mail“, und sie fahren im Text mit', async () => {
    stand = verbunden()
    await zeigen()
    await klick(knopf('bild-aus-immich'))
    const dialog = document.querySelector('[data-testid="immich-picker"]')!
    expect(dialog.textContent).toContain('immich.kopien_text')
    // Kein „Original statt verkleinert“: ein HEIC zeigt im Text kaum ein Programm an (B31).
    expect(dialog.querySelector('input[type="checkbox"]')).toBeNull()
    await klick(dialog.querySelector('[aria-pressed]'))
    await klick([...dialog.querySelectorAll('button')].find((b) => /Übernehmen/.test(b.textContent ?? '')))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    expect(aufrufe.find((a) => a.pfad.endsWith('/take'))?.init?.body).toEqual({ form: 'mail', target: { konto_id: 'k1' } })
    expect(eingefuegt).toEqual([[{ type: 'image', attrs: { src: expect.stringMatching(/^blob:/) } }]])
    // Nicht in der Liste der Anhänge: das Bild steht im Text.
    expect([...document.querySelectorAll('li')].some((li) => li.textContent?.includes('IMG_1234.jpg'))).toBe(false)
    await klick(document.querySelector('[aria-label="verfassen.schliessen_bewahrt"]'))
    const entwurf = gesendet.find((g) => g.pfad === '/api/verfassen/entwurf')?.koerper as { html: string; anlagen: { cid: string; dateiname: string }[] }
    expect(entwurf.anlagen).toHaveLength(1)
    expect(entwurf.anlagen[0].dateiname).toBe('IMG_1234.jpg')
    expect(entwurf.anlagen[0].cid).toMatch(/^bild/)
    expect(entwurf.html).toContain(`cid:${entwurf.anlagen[0].cid}`)
    expect(entwurf.html).not.toContain('blob:')
  })
})
