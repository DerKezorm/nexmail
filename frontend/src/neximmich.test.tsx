// Vorlage neximmich 0.1.2
// @vitest-environment jsdom
/**
 * Immich in the app (plan "Immich – Modul"): the person's card under Mein Konto › Verbindungen in each of its states
 * (not connected, connected as an Immich account, not reachable since, refused, switched off for the server or the
 * account, no address yet, for the operator with the way there), the window "Immich verbinden" with the link to the
 * key page, the rights and the rights a key lacks, "Trennen" after asking; the operator's card under
 * Server › Verbindungen; the dialog "Aus Immich" with videos and their length, what is larger than the app takes greyed
 * out with size and limit, several chosen at once, the choice "Für Mail" and "Original", the people of Immich and the
 * person a contact's name names. Since 0.1.1: the mark of Immich in both cards, the dialog's fixed head and foot with
 * only the tiles scrolling between them, the size and the limit of a tile too large on two whole lines, and its name.
 * Since 0.1.2: the app's own line under the card's title, its sentence before "Verbinden" and its line about copies.
 * Copied once by bauplaene/immich/tools/sync.py to `frontend/src/neximmich.test.tsx`;
 * then the app's file. Fill in the places marked APP.
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { NexuiLanguage } from './vendor/nexui'
import { ImmichCard } from './vendor/neximmich/ImmichCard'
import { ImmichMark } from './vendor/neximmich/ImmichMark'
import { ImmichOperatorCard } from './vendor/neximmich/ImmichOperatorCard'
import { ImmichPicker } from './vendor/neximmich/ImmichPicker'
import { IMMICH_TEXTS, formatDuration, overLimit, personNamed } from './vendor/neximmich/immich'
import type { ImmichAdmin, ImmichAsset, ImmichForm, ImmichPickerInfo, ImmichRequest, ImmichState } from './vendor/neximmich/immich'

// APP: where the app mounts the routes for the browser, and its name.
const BASE = '/api/immich'
const APP = 'nexmail'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const PICKER: ImmichPickerInfo = { accepts: ['image', 'video'], limit: 3 * 1024 * 1024, forms: ['original'], albums: true, people: false }

function card(state: Partial<ImmichState> = {}): ImmichState {
  return {
    state: 'none',
    reason: null,
    problem: null,
    missing: [],
    address: 'https://photos.example.com',
    keys_page: 'https://photos.example.com/user-settings?isOpen=api-keys',
    needed: ['asset.read', 'asset.view', 'asset.download', 'album.read', 'user.read'],
    optional: [],
    account: null,
    version: null,
    since: null,
    ok_at: null,
    stale_since: null,
    picker: PICKER,
    ...state,
  }
}

const PHOTO: ImmichAsset = { id: '0b7d7c84-4c4e-4f3c-9a0e-8d0f7b1c2a3e', kind: 'image', taken_at: '2026-11-20T10:00:00+00:00', duration_ms: null, size: 2_000_000, name: 'IMG_1.HEIC' }
const VIDEO: ImmichAsset = { id: '1c8e8d95-5d5f-4a4d-8b1f-9e1a8c2d3b4f', kind: 'video', taken_at: '2026-11-21T10:00:00+00:00', duration_ms: 72_400, size: 1_000_000, name: 'CLIP.MP4' }
const LARGE: ImmichAsset = { id: '2d9f9ea6-6e6a-4b5e-9c2a-af2b9d3e4c5a', kind: 'image', taken_at: '2026-11-19T10:00:00+00:00', duration_ms: null, size: 5 * 1024 * 1024, name: 'BIG.JPG' }

let root: Root
let box: HTMLDivElement
let calls: { path: string; method: string; body?: unknown }[]
let state: ImmichState
let admin: ImmichAdmin
let refuse: unknown

const request: ImmichRequest = async <T,>(path: string, init?: { method?: string; query?: Record<string, string | undefined>; body?: unknown }) => {
  const method = init?.method ?? 'GET'
  calls.push({ path, method, body: init?.body })
  if (refuse && method !== 'GET') throw refuse
  if (path === BASE && method === 'PUT') state = card({ state: 'connected', account: { name: 'Kim', email: 'kim@example.com' }, version: '1.140.1', since: '2026-12-02T09:00:00+00:00' })
  if (path === BASE && method === 'DELETE') state = card()
  if (path === BASE || path === `${BASE}/check`) return state as T
  if (path === `${BASE}/admin`) {
    if (method === 'PUT') admin = { ...admin, ...(init?.body as object), check: { ok: true, code: 'found', version: '1.140.1', secure: true } }
    return admin as T
  }
  if (path === `${BASE}/timeline`) return { assets: [VIDEO, PHOTO, LARGE], next: null } as T
  if (path === `${BASE}/albums`) return { albums: [] } as T
  if (path === `${BASE}/people`) return { people: [{ id: 'p1', name: 'Anna Müller' }, { id: 'p2', name: 'Ben' }] } as T
  if (path === `${BASE}/people/p1/assets`) return { assets: [PHOTO], next: null } as T
  return { assets: [], next: null } as T
}

async function settle(): Promise<void> {
  for (let turn = 0; turn < 6; turn += 1) {
    await act(async () => {
      await Promise.resolve()
    })
  }
}

async function show(node: React.ReactNode): Promise<void> {
  await act(async () => {
    root.render(<NexuiLanguage language="de">{node}</NexuiLanguage>)
  })
  await settle()
}

const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`)
const text = () => document.body.textContent ?? ''

async function click(element: Element | null): Promise<void> {
  expect(element).not.toBeNull()
  await act(async () => {
    ;(element as HTMLElement).click()
  })
  await settle()
}

async function type(element: Element | null, value: string): Promise<void> {
  const input = element as HTMLInputElement
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  await act(async () => {
    setter.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

async function open(): Promise<void> {
  const head = document.querySelector('[data-card="immich"] button[aria-expanded]')
  if (head?.getAttribute('aria-expanded') === 'false') await click(head)
}

beforeEach(() => {
  box = document.createElement('div')
  document.body.appendChild(box)
  root = createRoot(box)
  calls = []
  state = card()
  admin = { allowed: false, address: '', connected: 0, keys_page: '', check: null }
  refuse = null
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
  document.body.innerHTML = ''
})

const de = IMMICH_TEXTS.de

describe('the card under Mein Konto › Verbindungen (neximmich 0.1.0)', () => {
  it('connects through the window with the key page, the rights and the key, checked at once', async () => {
    await show(<ImmichCard app={APP} request={request} base={BASE} />)
    expect(byTest('immich-state')?.textContent).toBe(de.states.none)
    await open()
    await click(byTest('immich-connect'))
    expect(byTest('immich-keys-page')?.getAttribute('href')).toBe('https://photos.example.com/user-settings?isOpen=api-keys')
    expect(byTest('immich-right-album.read')?.textContent).toContain(de.rights['album.read'])
    await type(byTest('immich-key'), 'k-123')
    await click(byTest('immich-connect-submit'))
    expect(calls.find((call) => call.method === 'PUT')?.body).toEqual({ key: 'k-123' })
    expect(byTest('immich-state')?.textContent).toBe(de.states.connected)
    expect(byTest('immich-account')?.textContent).toContain('kim@example.com')
    expect(text()).not.toContain('k-123')
  })

  it('names the rights a key lacks and keeps the window open', async () => {
    refuse = { detail: { code: 'immich_rights_missing', missing: ['album.read'] } }
    await show(<ImmichCard app={APP} request={request} base={BASE} />)
    await open()
    await click(byTest('immich-connect'))
    await type(byTest('immich-key'), 'k-123')
    await click(byTest('immich-connect-submit'))
    expect(byTest('immich-connect-dialog')).not.toBeNull()
    expect(byTest('immich-missing')?.textContent).toContain(de.rights['album.read'])
    expect(text()).toContain('album.read')
  })

  it('asks before it disconnects; what was copied stays', async () => {
    state = card({ state: 'connected', account: { name: 'Kim', email: '' }, since: '2026-12-02T09:00:00+00:00' })
    await show(<ImmichCard app={APP} request={request} base={BASE} defaultOpen />)
    await click(byTest('immich-disconnect'))
    expect(byTest('immich-disconnect-dialog')?.textContent).toContain(de.disconnect.text.replace('{app}', APP))
    await click(document.querySelector('[data-testid="immich-disconnect-dialog"] [data-kind="danger"]'))
    expect(calls.some((call) => call.method === 'DELETE')).toBe(true)
    expect(byTest('immich-state')?.textContent).toBe(de.states.none)
  })

  it('says each state: unreachable since, refused, a new address, switched off, no address', async () => {
    const cases: [Partial<ImmichState>, string][] = [
      [{ state: 'unreachable', stale_since: '2026-12-01T08:00:00+00:00', account: { name: 'Kim', email: '' } }, 'immich-unreachable'],
      [{ state: 'refused', problem: 'key_refused' }, 'immich-refused-key_refused'],
      [{ state: 'refused', problem: 'rights_missing', missing: ['asset.download'] }, 'immich-refused-rights_missing'],
      [{ state: 'refused', problem: 'moved' }, 'immich-refused-moved'],
      [{ state: 'off', reason: 'server' }, 'immich-off'],
      [{ state: 'off', reason: 'account' }, 'immich-off'],
      [{ state: 'no_address' }, 'immich-no-address'],
    ]
    for (const [given, part] of cases) {
      state = card(given)
      await show(<ImmichCard key={part + String(given.reason)} app={APP} request={request} base={BASE} defaultOpen operator />)
      expect(byTest(part), part).not.toBeNull()
    }
    expect(byTest('immich-set-up')?.getAttribute('href')).toBe('/settings/server-connections#immich')
    state = card({ state: 'refused', problem: 'rights_missing', missing: ['asset.download'] })
    await show(<ImmichCard key="rights" app={APP} request={request} base={BASE} defaultOpen />)
    expect(byTest('immich-refused-rights_missing')?.textContent).toContain('asset.download')
    expect(byTest('immich-connect')?.textContent).toBe(de.buttons.reconnect)
  })
})

describe('the card under Server › Verbindungen (neximmich 0.1.0)', () => {
  it('keeps the switch and the one address, and says what answers there', async () => {
    await show(<ImmichOperatorCard request={request} base={BASE} />)
    await click(byTest('immich-allowed'))
    await type(byTest('immich-address'), 'https://photos.example.com')
    await click(byTest('immich-save'))
    expect(calls.find((call) => call.method === 'PUT')?.body).toEqual({ address: 'https://photos.example.com', allowed: true })
    expect(text()).toContain('Immich 1.140.1')
    expect(byTest('immich-saved')?.textContent).toBe(de.operator.saved)
    expect(byTest('immich-accounts')?.getAttribute('href')).toBe('/settings/accounts')
  })
})

describe('the mark of Immich in both cards (neximmich 0.1.1)', () => {
  it('shows Immich\'s windmill on a neutral tile in the person\'s card and the operator\'s card', async () => {
    await show(<ImmichCard app={APP} request={request} base={BASE} />)
    const own = document.querySelector('[data-card="immich"] [data-part="card-mark"] [data-part="immich-mark"]')
    expect(own).not.toBeNull()
    expect(own?.querySelectorAll('path').length).toBe(5)
    expect(own?.closest('[aria-hidden]')).not.toBeNull()
    await act(async () => root.unmount())
    root = createRoot(box)
    await show(<ImmichOperatorCard request={request} base={BASE} />)
    expect(document.querySelector('[data-part="card-mark"] [data-part="immich-mark"]')).not.toBeNull()
  })

  it('has a light and a dark tile', async () => {
    await show(
      <>
        <ImmichMark dark={false} />
        <ImmichMark dark />
      </>,
    )
    const marks = document.querySelectorAll('[data-part="immich-mark"]')
    const [light, dark] = [marks.item(0), marks.item(1)]
    expect(light.getAttribute('data-theme')).toBe('light')
    expect(dark.getAttribute('data-theme')).toBe('dark')
    expect(light.querySelector('rect')?.getAttribute('fill')).not.toBe(dark.querySelector('rect')?.getAttribute('fill'))
  })
})

describe('the dialog "Aus Immich": fixed head and foot (neximmich 0.1.1)', () => {
  it('keeps the head and the foot outside the part that scrolls, which holds only the tiles', async () => {
    await show(<ImmichPicker request={request} base={BASE} app={APP} info={PICKER} onPick={() => undefined} onClose={() => undefined} />)
    const layout = byTest('immich-layout') as HTMLElement
    const parts = Array.from(layout.children).map((child) => child.getAttribute('data-testid'))
    expect(parts).toEqual(['immich-head', 'immich-scroll', 'immich-foot'])
    const [head, scroll, foot] = ['immich-head', 'immich-scroll', 'immich-foot'].map((id) => byTest(id) as HTMLElement) as [HTMLElement, HTMLElement, HTMLElement]
    expect(layout.className).toMatch(/\bflex-col\b/)
    expect(layout.className).toMatch(/\bh-\[min\(/)
    expect(scroll.className.split(' ')).toEqual(expect.arrayContaining(['min-h-0', 'flex-1', 'overflow-y-auto']))
    expect(head.className.split(' ')).toContain('shrink-0')
    expect(foot.className.split(' ')).toContain('shrink-0')
    expect(foot.className).not.toMatch(/\bsticky\b/)
    expect(scroll.contains(byTest('immich-tiles'))).toBe(true)
    expect(scroll.querySelector('h3')?.textContent).toBeTruthy()
    for (const part of ['immich-copies', 'immich-count', 'immich-cancel', 'immich-take']) {
      expect(foot.contains(byTest(part)), part).toBe(true)
      expect(scroll.contains(byTest(part)), part).toBe(false)
    }
    expect(byTest('immich-copies')?.textContent).toBe(de.picker.copies.replace('{app}', APP))
    expect(head.contains(byTest('immich-ways'))).toBe(true)
    expect(head.contains(byTest('immich-month'))).toBe(true)
    await click(byTest('immich-way-search'))
    expect(head.contains(byTest('immich-search'))).toBe(true)
    expect(scroll.contains(byTest('immich-search'))).toBe(false)
  })

  it('writes the size and the limit of a tile too large whole, on two lines, and names both', async () => {
    await show(<ImmichPicker request={request} base={BASE} info={PICKER} onPick={() => undefined} onClose={() => undefined} />)
    const large = byTest(`immich-asset-${LARGE.id}`) as HTMLButtonElement
    const badge = large.querySelector('[data-testid="immich-too-large"]') as HTMLElement
    expect(badge.querySelector('[data-part="size"]')?.textContent).toBe('5 MB')
    expect(badge.querySelector('[data-part="limit"]')?.textContent).toBe(de.picker.tooLargeLimit.replace('{limit}', '3 MB'))
    expect(badge.className).not.toMatch(/\btruncate\b/)
    expect(large.getAttribute('title')).toBe(de.picker.tooLarge.replace('{size}', '5 MB').replace('{limit}', '3 MB'))
    const label = large.getAttribute('aria-label') ?? ''
    expect(label).toContain('5 MB')
    expect(label).toContain('3 MB')
    expect(label).not.toBe(large.getAttribute('title'))
  })
})

describe('the dialog "Aus Immich" (neximmich 0.1.0)', () => {
  it('shows videos with their length, greys out what is too large, takes several at once', async () => {
    let picked: { assets: ImmichAsset[]; form: ImmichForm } | null = null
    let closed = 0
    await show(<ImmichPicker request={request} base={BASE} info={PICKER} onPick={(assets, form) => { picked = { assets, form } }} onClose={() => (closed += 1)} />)
    const video = byTest(`immich-asset-${VIDEO.id}`)
    expect(video?.querySelector('[data-testid="immich-video"]')?.textContent).toContain('1:12')
    const large = byTest(`immich-asset-${LARGE.id}`) as HTMLButtonElement
    expect(large.disabled).toBe(true)
    expect(large.textContent).toContain('5 MB')
    expect(large.textContent).toContain('3 MB')
    expect(byTest(`immich-asset-${PHOTO.id}`)?.getAttribute('src') ?? byTest(`immich-asset-${PHOTO.id}`)?.querySelector('img')?.getAttribute('src')).toBe(`${BASE}/assets/${PHOTO.id}/thumbnail`)
    await click(video)
    await click(byTest(`immich-asset-${PHOTO.id}`))
    expect(byTest('immich-count')?.textContent).toBe(de.picker.selectedMany.replace('{count}', '2'))
    await click(byTest('immich-take'))
    expect(picked).toEqual({ assets: [VIDEO, PHOTO], form: 'original' })
    expect(closed).toBe(1)
  })

  it('offers "Für Mail" first and "Original" to switch on', async () => {
    let form: ImmichForm | null = null
    await show(<ImmichPicker request={request} base={BASE} info={{ ...PICKER, accepts: ['image'], forms: ['mail', 'original'], limit: 25 * 1024 * 1024 }} onPick={(_assets, chosen) => { form = chosen }} onClose={() => undefined} />)
    expect(byTest('immich-original')).not.toBeNull()
    await click(byTest(`immich-asset-${PHOTO.id}`))
    await click(byTest('immich-take'))
    expect(form).toBe('mail')
  })

  it('opens at the person of Immich a contact is named after', async () => {
    await show(<ImmichPicker request={request} base={BASE} info={{ ...PICKER, people: true, forms: ['preview'] }} personName="anna mueller" single onPick={() => undefined} onClose={() => undefined} />)
    expect(byTest('immich-person')).toBeNull()
    await act(async () => root.unmount())
    root = createRoot(box)
    await show(<ImmichPicker request={request} base={BASE} info={{ ...PICKER, people: true, forms: ['preview'] }} personName="Anna  MÜLLER" single onPick={() => undefined} onClose={() => undefined} />)
    expect(byTest('immich-person')?.textContent).toBe('Anna Müller')
    expect(calls.some((call) => call.path === `${BASE}/people/p1/assets`)).toBe(true)
  })

  it('takes the app\'s own words where the module\'s do not say what it does (neximmich 0.1.2)', async () => {
    await show(<ImmichCard app={APP} request={request} base={BASE} subtitle="Kontaktfotos aus deinem Immich." how="Danach wählst du Kontaktfotos aus Immich." />)
    expect(text()).toContain('Kontaktfotos aus deinem Immich.')
    expect(text()).not.toContain(de.subtitle)
    await open()
    expect(byTest('immich-how')?.textContent).toBe('Danach wählst du Kontaktfotos aus Immich.')
    await act(async () => root.unmount())
    root = createRoot(box)
    await show(<ImmichCard app={APP} request={request} base={BASE} />)
    expect(text()).toContain(de.subtitle)
    await open()
    expect(byTest('immich-how')?.textContent).toBe(de.card.how)
    await act(async () => root.unmount())
    root = createRoot(box)
    await show(<ImmichPicker request={request} base={BASE} info={PICKER} app={APP} copies="Das Foto wird eine Kopie im Kontakt." onPick={() => undefined} onClose={() => undefined} />)
    expect(byTest('immich-copies')?.textContent).toBe('Das Foto wird eine Kopie im Kontakt.')
    await act(async () => root.unmount())
    root = createRoot(box)
    await show(<ImmichPicker request={request} base={BASE} info={PICKER} app={APP} onPick={() => undefined} onClose={() => undefined} />)
    expect(byTest('immich-copies')?.textContent).toBe(de.picker.copies.replace('{app}', APP))
  })

  it('knows lengths, limits and names the way the module does', () => {
    expect(formatDuration(3_723_000)).toBe('1:02:03')
    expect(overLimit(LARGE, 3 * 1024 * 1024, 'original')).toBe(true)
    expect(overLimit(LARGE, 3 * 1024 * 1024, 'preview')).toBe(false)
    expect(personNamed([{ id: 'a', name: 'Zoë Brandt' }], 'zoe brandt')?.id).toBe('a')
    expect(personNamed([{ id: 'a', name: 'Zoë Brandt' }], '')).toBeUndefined()
  })
})
