// neximmich in the browser: what the routes answer, how the page calls them, the module's words and the small rules of
// the cards and the dialog (states, sizes, lengths, the person a contact's name opens at). The parts themselves are
// ImmichCard.tsx, ImmichOperatorCard.tsx and ImmichPicker.tsx (built from the ui kit). Copied unchanged into
// frontend/src/vendor/neximmich/ by bauplaene/immich/tools/sync.py; changed only there.

import { languageOf, ownTexts, useNexuiLanguage } from '../nexui'
import de from './immich.de.json'
import en from './immich.en.json'
import fr from './immich.fr.json'

/** Where the module's routes are mounted for the browser (the same in every app). */
export const IMMICH_BASE = '/api/immich'
/** The pages of the settings that hold the cards (the person's and the operator's), with the cards' anchor. */
export const IMMICH_PAGE = '/settings/connections#immich'
export const IMMICH_OPERATOR_PAGE = '/settings/server-connections#immich'
/** Where the operator gives an account the right "Immich erlaubt" (module konten). */
export const ACCOUNTS_PAGE = '/settings/accounts'

export type ImmichKind = 'image' | 'video'
export type ImmichForm = 'original' | 'preview' | 'mail'
export type ImmichStateName = 'none' | 'connected' | 'unreachable' | 'refused' | 'off' | 'no_address'

/** What the dialog offers in this app: what it takes, its limit per file (bytes, null for none), the forms (the first
 * chosen at the start), whether the key may read albums, and whether the app has the tab "Personen". */
export type ImmichPickerInfo = { accepts: ImmichKind[]; limit: number | null; forms: ImmichForm[]; albums: boolean; people: boolean }

/** `GET <base>`: the person's card. `reason` of `off`: `server` or `account`; `problem` of `refused`: `key_refused`,
 * `rights_missing` (with `missing`) or `moved` (the operator named another address). */
export type ImmichState = {
  state: ImmichStateName
  reason: 'server' | 'account' | null
  problem: 'key_refused' | 'rights_missing' | 'moved' | null
  missing: string[]
  address: string
  keys_page: string
  needed: string[]
  optional: string[]
  account: { name: string; email: string } | null
  version: string | null
  since: string | null
  ok_at: string | null
  stale_since: string | null
  picker: ImmichPickerInfo
}

/** A photo or video as the dialog shows it: `size` of the original as Immich names it (null where it does not). */
export type ImmichAsset = {
  id: string
  kind: ImmichKind
  taken_at: string
  duration_ms: number | null
  size: number | null
  name: string
  uploaded_at?: string
}

export type ImmichPage = { assets: ImmichAsset[]; next: number | null; mode?: 'smart' | 'metadata'; more?: boolean }
export type ImmichAlbum = { id: string; name: string; count: number; cover: string | null }
export type ImmichPerson = { id: string; name: string }
export type ImmichFace = { x: number; y: number; width: number; height: number; person_id: string | null; name: string | null }

/** What answers at the operator's address: `found` (with the version where Immich says it), `unreachable`, `timeout`,
 * `tls` (a certificate the server does not trust), `redirect`, `not_immich`, `refused`. */
export type ImmichCheck = { ok: boolean; code: string; version: string | null; secure: boolean }
export type ImmichAdmin = { allowed: boolean; address: string; connected: number; keys_page: string; check: ImmichCheck | null }

/** The app's way to call its server (its own client with its headers): `query` as search parameters, `body` as JSON.
 * A refusal rejects with something whose `code` (or `detail.code`) is the module's code. */
export type ImmichRequest = <T>(path: string, init?: { method?: 'GET' | 'PUT' | 'POST' | 'DELETE'; query?: Record<string, string | undefined>; body?: unknown }) => Promise<T>

/** Kind and symbol of every button (at most one primary per box; what ends something is `danger`). */
export const IMMICH_BUTTONS = {
  connect: { kind: 'primary', icon: 'Link' },
  checkKey: { kind: 'primary', icon: 'KeyRound' },
  reconnect: { kind: 'primary', icon: 'Link' },
  check: { kind: 'secondary', icon: 'RefreshCw' },
  disconnect: { kind: 'danger', icon: 'Unplug' },
  cancel: { kind: 'secondary', icon: 'X' },
  keysPage: { kind: 'secondary', icon: 'ExternalLink' },
  save: { kind: 'primary', icon: 'Check' },
  setUp: { kind: 'secondary', icon: 'SlidersHorizontal' },
  take: { kind: 'primary', icon: 'Plus' },
  more: { kind: 'secondary', icon: 'ArrowDown' },
  back: { kind: 'secondary', icon: 'ArrowLeft' },
} as const

/** The badge of each state (the tones of the cards of the other nex apps). */
export const STATE_TONES = {
  none: 'off',
  connected: 'on',
  unreachable: 'warn',
  refused: 'danger',
  off: 'off',
  no_address: 'warn',
} as const

export type ImmichTexts = typeof de
export const IMMICH_TEXTS: Record<'de' | 'en' | 'fr', ImmichTexts> = { de, en, fr }

/** The module's words in the kit's language (or the one given), and the operator's own words over them (ui 1.4.0). */
export function useImmichTexts(language?: string): { texts: ImmichTexts; code: 'de' | 'en' | 'fr' } {
  const kitCode = useNexuiLanguage()
  const code = language ? languageOf(language) : kitCode
  return { texts: ownTexts('immich', IMMICH_TEXTS[code], language), code }
}

/** Fills `{name}`, `{size}` … */
export function fillImmich(text: string, values: Record<string, string | number>): string {
  return text.replace(/\{(\w+)\}/g, (whole, key: string) => (key in values ? String(values[key] ?? '') : whole))
}

function detailOf(error: unknown): Record<string, unknown> | null {
  const found = error as { detail?: unknown; body?: unknown; values?: unknown } | null
  const inner = found?.detail ?? (found?.body as { detail?: unknown } | undefined)?.detail ?? found
  return inner && typeof inner === 'object' ? (inner as Record<string, unknown>) : null
}

/** The code of a refused request: the module's `{code}` in FastAPI's `detail`, or on the error itself. */
export function problemCode(error: unknown): string | undefined {
  const code = detailOf(error)?.code
  return typeof code === 'string' ? code : undefined
}

/** A value of a refusal (`missing`, `size`, `limit`): in `detail`, on the error, or in the app's `values`. */
export function problemValue(error: unknown, key: string): unknown {
  const detail = detailOf(error)
  if (detail && key in detail) return detail[key]
  const values = (error as { values?: Record<string, unknown> } | null)?.values
  return values?.[key]
}

/** A size in the page's language ("12,3 MB"). */
export function formatBytes(bytes: number, code: string): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  const digits = unit === 0 || value >= 100 ? 0 : 1
  return `${new Intl.NumberFormat(code, { maximumFractionDigits: digits, minimumFractionDigits: 0 }).format(value)} ${units[unit]}`
}

/** A video's length, "0:12" or "1:02:03". */
export function formatDuration(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = String(total % 60).padStart(2, '0')
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}` : `${minutes}:${seconds}`
}

/** Decision 8: whether a photo or video is larger than the app takes, in the form chosen (only an original has the
 * size Immich names; a preview is always small). */
export function overLimit(asset: ImmichAsset, limit: number | null, form: ImmichForm): boolean {
  return form === 'original' && limit !== null && asset.size !== null && asset.size > limit
}

/** The words of a refusal of the module (by its code), with the rights missing, a size and the limit. */
export function problemText(texts: ImmichTexts, error: unknown, code: string): string {
  const found = problemCode(error)
  const words = texts.errors as Record<string, string>
  const missing = problemValue(error, 'missing')
  const size = problemValue(error, 'size')
  const limit = problemValue(error, 'limit')
  return fillImmich(found && words[found] ? words[found] : texts.errors.failed, {
    missing: Array.isArray(missing) ? missing.join(', ') : '',
    size: typeof size === 'number' ? formatBytes(size, code) : '',
    limit: typeof limit === 'number' ? formatBytes(limit, code) : '',
  })
}

/** A name for comparing: without accents, case and extra spaces. */
export function plainName(name: string): string {
  return name.normalize('NFD').replace(/\p{M}/gu, '').toLocaleLowerCase().split(/\s+/).filter(Boolean).join(' ')
}

/** Decision 10: the person of Immich a contact's name names (the same name, accents and case aside), or none. */
export function personNamed(people: ImmichPerson[], name: string | undefined): ImmichPerson | undefined {
  const wanted = plainName(name ?? '')
  if (!wanted) return undefined
  return people.find((person) => plainName(person.name) === wanted)
}

/** The small picture of a photo or video, through the app. */
export function thumbnailUrl(base: string, asset: string): string {
  return `${base}/assets/${encodeURIComponent(asset)}/thumbnail`
}

/** The face of a person of Immich, through the app. */
export function faceUrl(base: string, person: string): string {
  return `${base}/people/${encodeURIComponent(person)}/thumbnail`
}

/** The routes as functions over the app's `request`. */
export function makeImmichApi(request: ImmichRequest, base: string = IMMICH_BASE) {
  return {
    state: () => request<ImmichState>(base),
    connect: (key: string) => request<ImmichState>(base, { method: 'PUT', body: { key } }),
    disconnect: () => request<ImmichState>(base, { method: 'DELETE' }),
    check: () => request<ImmichState>(`${base}/check`, { method: 'POST' }),
    timeline: (page: number, until = '') => request<ImmichPage>(`${base}/timeline`, { query: { page: String(page), until: until || undefined } }),
    recent: () => request<ImmichPage>(`${base}/recent`),
    albums: () => request<{ albums: ImmichAlbum[] }>(`${base}/albums`),
    album: (album: string, page: number) => request<ImmichPage>(`${base}/albums/${encodeURIComponent(album)}/assets`, { query: { page: String(page) } }),
    search: (q: string, page: number) => request<ImmichPage>(`${base}/search`, { method: 'POST', body: { q, page } }),
    people: () => request<{ people: ImmichPerson[] }>(`${base}/people`),
    person: (person: string, page: number) => request<ImmichPage>(`${base}/people/${encodeURIComponent(person)}/assets`, { query: { page: String(page) } }),
    faces: (asset: string) => request<{ faces: ImmichFace[] }>(`${base}/assets/${encodeURIComponent(asset)}/faces`),
    take: <T>(asset: string, form: ImmichForm, target: Record<string, unknown>) =>
      request<T>(`${base}/assets/${encodeURIComponent(asset)}/take`, { method: 'POST', body: { form, target } }),
    admin: () => request<ImmichAdmin>(`${base}/admin`),
    saveAdmin: (change: { address?: string; allowed?: boolean }) => request<ImmichAdmin>(`${base}/admin`, { method: 'PUT', body: change }),
    checkAdmin: () => request<ImmichAdmin>(`${base}/admin/check`, { method: 'POST' }),
  }
}

export type ImmichApi = ReturnType<typeof makeImmichApi>

/** Whether a refusal says the person's connection is gone or unusable (the app hides "Aus Immich" again). */
export function lostConnection(error: unknown): boolean {
  return ['immich_not_connected', 'immich_off', 'immich_not_allowed', 'immich_no_address'].includes(problemCode(error) ?? '')
}

/** What the field says about the address it keeps. */
export function checkText(texts: ImmichTexts, check: ImmichCheck): string {
  const words = texts.operator.checks as Record<string, string>
  if (check.code === 'found') return check.version ? fillImmich(words.found ?? '', { version: check.version }) : (words.foundBare ?? '')
  return words[check.code] ?? words.unreachable ?? ''
}
