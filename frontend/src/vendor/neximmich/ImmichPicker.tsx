/**
 * "Aus Immich": the dialog that picks photos and videos from the person's own Immich (decisions 4, 7, 8, 10), taken
 * over from nexdiary's `ImmichPicker` and made the same in every app. It opens on the whole collection as a timeline
 * (newest first, grouped by month, more as one scrolls, a month to jump to); beside it "Neu in Immich" (uploaded
 * lately), the albums (where the key may read them), a search, and where the app has them the people of Immich with
 * their faces (nexfolk; a contact's name opens the dialog at the person of that name).
 *
 * Several can be chosen at once (one where the app takes one: `single`). Only what the app takes is listed; a video
 * carries its length and a play sign; what is larger than the app takes is greyed out with its size and the limit
 * (Immich names the size before anything is fetched). Where the app offers forms, the dialog has the choice: nexmail
 * "Für Mail (JPEG, verkleinert)" chosen at first, "Original" to switch on.
 *
 * "Übernehmen" hands the chosen ones to the app (`onPick`), which copies them the way it keeps an upload; done, the
 * dialog closes, refused it stays and says why. The small pictures come through the app, never from Immich.
 *
 * Since 0.1.1 the dialog has a fixed head (the ways and what belongs to the way chosen: the month, the search, back to
 * all albums), a fixed foot (the form, the line about copies, how many are chosen, "Abbrechen" and "Übernehmen") and
 * only the tiles scroll between them (`immich-scroll`): nothing runs under the foot or over its buttons, on a laptop or
 * a phone. The dialog keeps one height (the screen's, at most 46rem), so it does not jump between the ways. On a tile
 * too large for the app, the size and the limit stand on two lines, whole; the tile's name says both.
 *
 * Copied unchanged into frontend/src/vendor/neximmich/ by bauplaene/immich/tools/sync.py; changed only there.
 */
import { Check, ImageOff, Images, Loader2, Play, Search, UserRound } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react'

import { Button, Buttons, CheckboxRow, Dialog, Field, Notice, Segment, useNexuiTexts } from '../nexui'
import {
  IMMICH_BASE,
  IMMICH_BUTTONS,
  faceUrl,
  fillImmich,
  formatBytes,
  formatDuration,
  makeImmichApi,
  overLimit,
  personNamed,
  problemText,
  thumbnailUrl,
  useImmichTexts,
  type ImmichAlbum,
  type ImmichAsset,
  type ImmichForm,
  type ImmichPage,
  type ImmichPerson,
  type ImmichPickerInfo,
  type ImmichRequest,
  type ImmichTexts,
} from './immich'

export type ImmichPickerProps = {
  request: ImmichRequest
  base?: string
  language?: string
  /** What the app takes (`state.picker` of `GET <base>`). */
  info: ImmichPickerInfo
  /** The app's own title ("Foto für Anna"); the module's "Aus Immich" by default. */
  title?: string
  /** The app's name, in the line about copies. */
  app?: string
  /** Since 0.1.2: the app's own line about copies, where the module's ("Was du aus Immich anhängst …") does not fit
   * (nexfolk: a contact's photo is chosen, not attached). Shown as given, without `{app}`. */
  copies?: string
  /** Decision 10: a contact's name; the dialog opens at the person of Immich of that name, where there is one. */
  personName?: string
  /** One photo only (a contact's photo). */
  single?: boolean
  /** The time zone the months are named in (the account's), else the browser's. */
  zone?: string
  /** Copies the chosen ones into the app. Done, the dialog closes; thrown, it stays and says why. */
  onPick: (assets: ImmichAsset[], form: ImmichForm) => Promise<void> | void
  onClose: () => void
  testId?: string
}

type Way = 'timeline' | 'recent' | 'albums' | 'search' | 'people'

/** Pages of photos, one after the other: the first on its own when `key` changes, the rest with `more`. What was
 * loaded belongs to its key; a page of an older key that comes late is dropped. */
type Loaded = { key: string | null; items: ImmichAsset[]; next: number | null; mode: ImmichPage['mode']; problem: unknown; busy: boolean }
const NOTHING: Loaded = { key: null, items: [], next: null, mode: undefined, problem: null, busy: false }

function usePages(load: (page: number) => Promise<ImmichPage>, key: string | null) {
  const [data, setData] = useState<Loaded>(NOTHING)
  const generation = useRef(0)
  const loader = useRef(load)
  useEffect(() => {
    loader.current = load
  })

  useEffect(() => {
    if (key === null) return
    generation.current += 1
    const mine = generation.current
    loader.current(1).then(
      (found) => {
        if (mine === generation.current) setData({ key, items: found.assets, next: found.next, mode: found.mode, problem: null, busy: false })
      },
      (failure: unknown) => {
        if (mine === generation.current) setData({ ...NOTHING, key, problem: failure })
      },
    )
  }, [key])

  const fresh = key !== null && data.key === key
  const more = useCallback(() => {
    if (!fresh || data.busy || data.next === null) return
    const mine = generation.current
    const wanted = data.next
    setData((current) => ({ ...current, busy: true }))
    loader.current(wanted).then(
      (found) => {
        if (mine !== generation.current) return
        setData((current) => {
          const seen = new Set(current.items.map((entry) => entry.id))
          return { ...current, items: [...current.items, ...found.assets.filter((entry) => !seen.has(entry.id))], next: found.next, problem: null, busy: false }
        })
      },
      (failure: unknown) => {
        if (mine === generation.current) setData((current) => ({ ...current, problem: failure, busy: false }))
      },
    )
  }, [fresh, data.busy, data.next])
  return {
    items: fresh ? data.items : [],
    next: fresh ? data.next : null,
    busy: key !== null && (!fresh || data.busy),
    problem: fresh ? data.problem : null,
    mode: fresh ? data.mode : undefined,
    more,
    started: key !== null,
  }
}

type Pages = ReturnType<typeof usePages>

/** The photos as small tiles under the name of their month; the last line asks for more once it is in view. */
function Tiles({
  pages,
  base,
  texts,
  code,
  zone,
  limit,
  form,
  chosen,
  onToggle,
  empty,
  scroller,
}: {
  pages: Pages
  base: string
  texts: ImmichTexts
  code: string
  zone: string | undefined
  limit: number | null
  form: ImmichForm
  chosen: Set<string>
  onToggle: (asset: ImmichAsset) => void
  empty: string
  /** The part of the dialog that scrolls: more is asked for once the last line comes near its end. */
  scroller: RefObject<HTMLDivElement | null>
}) {
  const sentinel = useRef<HTMLDivElement>(null)
  const { more } = pages
  useEffect(() => {
    const element = sentinel.current
    if (!element || typeof IntersectionObserver === 'undefined') return
    const watcher = new IntersectionObserver((seen) => seen.some((entry) => entry.isIntersecting) && more(), { root: scroller.current, rootMargin: '400px' })
    watcher.observe(element)
    return () => watcher.disconnect()
  }, [more, pages.items.length, pages.next, scroller])
  const format = useMemo(() => {
    const make = (options: Intl.DateTimeFormatOptions) => {
      try {
        return new Intl.DateTimeFormat(code, { ...options, timeZone: zone || undefined })
      } catch {
        return new Intl.DateTimeFormat(code, options)
      }
    }
    const key = make({ year: 'numeric', month: '2-digit' })
    const title = make({ year: 'numeric', month: 'long' })
    const label = make({ day: 'numeric', month: 'long', year: 'numeric', hour: '2-digit', minute: '2-digit' })
    return { key: (iso: string) => key.format(new Date(iso)), title: (iso: string) => title.format(new Date(iso)), label: (iso: string) => label.format(new Date(iso)) }
  }, [code, zone])
  const groups: { key: string; title: string; entries: ImmichAsset[] }[] = []
  for (const entry of pages.items) {
    const key = format.key(entry.taken_at)
    const last = groups[groups.length - 1]
    if (last && last.key === key) last.entries.push(entry)
    else groups.push({ key, title: format.title(entry.taken_at), entries: [entry] })
  }
  return (
    <div data-testid="immich-tiles">
      {groups.map((group) => (
        <section key={group.key} className="mb-4">
          <h3 className="sticky top-0 z-[1] m-0 mb-2 bg-[var(--nexui-surface)] py-1 text-xs font-semibold tracking-wide text-[var(--nexui-text-muted)] uppercase">{group.title}</h3>
          <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
            {group.entries.map((entry) => {
              const large = overLimit(entry, limit, form)
              const on = chosen.has(entry.id)
              const when = format.label(entry.taken_at)
              const sizes = large && entry.size !== null && limit !== null ? { size: formatBytes(entry.size, code), limit: formatBytes(limit, code) } : null
              return (
                <button
                  key={entry.id}
                  type="button"
                  disabled={large}
                  aria-pressed={on}
                  onClick={() => onToggle(entry)}
                  aria-label={sizes ? fillImmich(texts.picker.selectTooLarge, { when, ...sizes }) : fillImmich(texts.picker.select, { when })}
                  title={sizes ? fillImmich(texts.picker.tooLarge, sizes) : when}
                  className={`relative cursor-pointer overflow-hidden rounded-[10px] border-2 border-solid p-0 disabled:cursor-not-allowed ${on ? 'border-[var(--nexui-accent)]' : 'border-transparent'}`}
                  data-testid={`immich-asset-${entry.id}`}
                  data-kind={entry.kind}
                  data-large={large || undefined}
                >
                  <img src={thumbnailUrl(base, entry.id)} alt="" loading="lazy" draggable={false} className={`block aspect-square w-full bg-[var(--nexui-surface-hover)] object-cover ${large ? 'opacity-35 grayscale' : ''}`} />
                  {entry.kind === 'video' && (
                    <span className="absolute right-1 bottom-1 inline-flex items-center gap-1 rounded-full bg-black/60 px-1.5 py-0.5 text-[11px] font-semibold text-white" data-testid="immich-video">
                      <Play aria-hidden className="h-3 w-3" fill="currentColor" strokeWidth={0} />
                      <span>{entry.duration_ms !== null ? formatDuration(entry.duration_ms) : ''}</span>
                      <span className="sr-only">{fillImmich(texts.picker.video, { duration: entry.duration_ms !== null ? formatDuration(entry.duration_ms) : '' })}</span>
                    </span>
                  )}
                  {sizes && (
                    <span aria-hidden className="absolute inset-x-1 bottom-1 flex flex-col rounded-md bg-black/65 px-1 py-0.5 text-center text-[11px] leading-[14px] font-medium break-words text-white" data-testid="immich-too-large">
                      <span className="block" data-part="size">
                        {sizes.size}
                      </span>
                      <span className="block" data-part="limit">
                        {fillImmich(texts.picker.tooLargeLimit, sizes)}
                      </span>
                    </span>
                  )}
                  {on && (
                    <span className="absolute top-1 right-1 grid h-6 w-6 place-items-center rounded-full bg-[var(--nexui-accent)] text-[var(--nexui-on-accent)]" data-testid="immich-chosen">
                      <Check aria-hidden className="h-4 w-4" strokeWidth={3} />
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        </section>
      ))}
      {pages.started && !pages.busy && pages.items.length === 0 && !pages.problem && (
        <p className="m-0 py-10 text-center text-sm text-[var(--nexui-text-muted)]" data-testid="immich-empty">
          <ImageOff aria-hidden className="mx-auto mb-1 block h-5 w-5" /> {empty}
        </p>
      )}
      {Boolean(pages.problem) && (
        <Notice tone="danger" testId="immich-page-problem">
          {problemText(texts, pages.problem, code)}
        </Notice>
      )}
      <div ref={sentinel} className="flex min-h-10 items-center justify-center">
        {pages.busy ? (
          <Loader2 aria-label={texts.picker.loading} className="h-5 w-5 animate-spin text-[var(--nexui-text-muted)]" />
        ) : (
          pages.next !== null && (
            <Button kind={IMMICH_BUTTONS.more.kind} icon={IMMICH_BUTTONS.more.icon} size="sm" onClick={pages.more} testId="immich-more">
              {texts.picker.more}
            </Button>
          )
        )}
      </div>
    </div>
  )
}

export function ImmichPicker({ request, base = IMMICH_BASE, language, info, title, app = '', copies, personName, single = false, zone, onPick, onClose, testId = 'immich-picker' }: ImmichPickerProps) {
  const { texts, code } = useImmichTexts(language)
  const kit = useNexuiTexts()
  const api = useMemo(() => makeImmichApi(request, base), [request, base])
  const [way, setWay] = useState<Way>('timeline')
  const [until, setUntil] = useState('')
  const [albums, setAlbums] = useState<ImmichAlbum[] | null>(null)
  const [album, setAlbum] = useState<ImmichAlbum | null>(null)
  const [people, setPeople] = useState<ImmichPerson[] | null>(null)
  const [person, setPerson] = useState<ImmichPerson | null>(null)
  const [typed, setTyped] = useState('')
  const [word, setWord] = useState('')
  const [chosen, setChosen] = useState<ImmichAsset[]>([])
  const [form, setForm] = useState<ImmichForm>(info.forms[0] ?? 'original')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<unknown>(null)
  const [listProblem, setListProblem] = useState<unknown>(null)
  const scroller = useRef<HTMLDivElement>(null)

  const timeline = usePages((page) => api.timeline(page, until), way === 'timeline' ? `t:${until}` : null)
  const recent = usePages(() => api.recent(), way === 'recent' ? 'recent' : null)
  const inAlbum = usePages((page) => api.album(album?.id ?? '', page), way === 'albums' && album ? album.id : null)
  const found = usePages((page) => api.search(word, page), way === 'search' && word ? `s:${word}` : null)
  const ofPerson = usePages((page) => api.person(person?.id ?? '', page), way === 'people' && person ? person.id : null)

  useEffect(() => {
    if (!info.albums || way !== 'albums' || albums !== null) return
    api.albums().then(
      (result) => setAlbums(result.albums),
      (failure: unknown) => setListProblem(failure),
    )
  }, [api, info.albums, way, albums])

  // Decision 10: the people are asked once where the app has them; a contact's name opens the dialog at its person.
  const asked = useRef(false)
  useEffect(() => {
    if (!info.people || asked.current) return
    asked.current = true
    api.people().then(
      (result) => {
        setPeople(result.people)
        const named = personNamed(result.people, personName)
        if (named) {
          setPerson(named)
          setWay('people')
        }
      },
      (failure: unknown) => setListProblem(failure),
    )
  }, [api, info.people, personName])

  // Another way, album, person, search or month starts at the top of the tiles.
  const albumId = album?.id
  const personId = person?.id
  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = 0
  }, [way, albumId, personId, word, until])

  const chosenIds = useMemo(() => new Set(chosen.map((asset) => asset.id)), [chosen])
  const toggle = (asset: ImmichAsset) => {
    setProblem(null)
    setChosen((all) => (all.some((one) => one.id === asset.id) ? all.filter((one) => one.id !== asset.id) : single ? [asset] : [...all, asset]))
  }
  const changeForm = (next: ImmichForm) => {
    setForm(next)
    // What is larger than the app takes in the new form goes out of the choice.
    setChosen((all) => all.filter((asset) => !overLimit(asset, info.limit, next)))
  }
  const take = async () => {
    if (chosen.length === 0) return
    setBusy(true)
    setProblem(null)
    try {
      await onPick(chosen, form)
      onClose()
    } catch (failure) {
      setProblem(failure)
      setBusy(false)
    }
  }

  const ways: { value: Way; label: string; testId: string }[] = [
    { value: 'timeline', label: texts.picker.timeline, testId: 'immich-way-timeline' },
    { value: 'recent', label: texts.picker.recent, testId: 'immich-way-recent' },
    ...(info.albums ? [{ value: 'albums' as Way, label: texts.picker.albums, testId: 'immich-way-albums' }] : []),
    { value: 'search', label: texts.picker.search, testId: 'immich-way-search' },
    ...(info.people ? [{ value: 'people' as Way, label: texts.picker.people, testId: 'immich-way-people' }] : []),
  ]
  const tiles = (pages: Pages, empty: string) => (
    <Tiles pages={pages} base={base} texts={texts} code={code} zone={zone} limit={info.limit} form={form} chosen={chosenIds} onToggle={toggle} empty={empty} scroller={scroller} />
  )
  const count = chosen.length === 0 ? texts.picker.selectedNone : chosen.length === 1 ? texts.picker.selectedOne : fillImmich(texts.picker.selectedMany, { count: chosen.length })
  const items = (number: number) => (number === 1 ? texts.picker.countOne : fillImmich(texts.picker.countMany, { count: number }))
  const mailChoice = info.forms[0] === 'mail' && info.forms.includes('original')
  const back = (label: string, onClick: () => void) => (
    <div className="flex min-w-0 items-center gap-2">
      <Button kind={IMMICH_BUTTONS.back.kind} icon={IMMICH_BUTTONS.back.icon} size="sm" onClick={onClick} testId="immich-back">
        {label}
      </Button>
    </div>
  )

  return (
    <Dialog title={title ?? texts.picker.title} onClose={onClose} closeLabel={kit.close} wide testId={testId}>
      {/* Since 0.1.1: head and foot stay, only the tiles scroll between them; one height on every way. */}
      <div className="flex h-[min(46rem,calc(100dvh_-_8.5rem))] min-h-0 min-w-0 flex-col" data-testid="immich-layout">
        <div className="flex min-w-0 shrink-0 flex-col gap-3 pb-3" data-testid="immich-head">
          <Segment<Way>
            label={texts.picker.ways}
            hideLabel
            value={way}
            onChange={(value) => {
              setWay(value)
              setListProblem(null)
            }}
            options={ways}
            testId="immich-ways"
          />
          {Boolean(listProblem) && <Notice tone="danger">{problemText(texts, listProblem, code)}</Notice>}

          {way === 'timeline' && (
            <div className="flex flex-wrap items-end gap-2" data-testid="immich-jump">
              <label className="flex flex-col gap-1 text-sm text-[var(--nexui-text)]">
                {texts.picker.month}
                <input
                  type="month"
                  value={until}
                  min="1900-01"
                  max="2200-12"
                  onChange={(event) => setUntil(/^\d{4}-\d{2}$/.test(event.target.value) ? event.target.value : '')}
                  className="h-9 rounded-[9px] border border-solid border-[var(--nexui-line)] bg-[var(--nexui-field)] px-3 text-sm text-[var(--nexui-text)]"
                  data-testid="immich-month"
                />
              </label>
              {until && (
                <Button kind="secondary" icon="RotateCcw" size="sm" onClick={() => setUntil('')} testId="immich-newest">
                  {texts.picker.newest}
                </Button>
              )}
            </div>
          )}

          {way === 'recent' && <p className="m-0 text-xs text-[var(--nexui-text-muted)]">{texts.picker.recentHint}</p>}

          {way === 'albums' && album && (
            <div className="flex min-w-0 flex-col gap-2">
              {back(texts.picker.allAlbums, () => setAlbum(null))}
              <p className="m-0 truncate text-sm font-semibold text-[var(--nexui-text)]">{album.name || texts.picker.unnamed}</p>
            </div>
          )}

          {way === 'search' && (
            <>
              <form
                className="flex min-w-0 flex-col gap-2"
                onSubmit={(event) => {
                  event.preventDefault()
                  setWord(typed.trim())
                }}
              >
                <Field
                  label={texts.picker.searchLabel}
                  value={typed}
                  maxLength={100}
                  onChange={(event) => setTyped(event.target.value)}
                  placeholder={texts.picker.searchPlaceholder}
                  data-testid="immich-search"
                  action={
                    <Button kind="primary" icon={Search} type="submit" disabled={!typed.trim()} testId="immich-search-do">
                      {texts.picker.searchDo}
                    </Button>
                  }
                />
              </form>
              {found.mode && <p className="m-0 text-xs text-[var(--nexui-text-muted)]">{found.mode === 'smart' ? texts.picker.smart : texts.picker.metadata}</p>}
            </>
          )}

          {way === 'people' && person && (
            <div className="flex min-w-0 flex-col gap-2">
              {back(texts.picker.allPeople, () => setPerson(null))}
              <p className="m-0 truncate text-sm font-semibold text-[var(--nexui-text)]" data-testid="immich-person">
                {person.name}
              </p>
            </div>
          )}
        </div>

        <div ref={scroller} className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain" data-testid="immich-scroll">
          {way === 'timeline' && tiles(timeline, texts.picker.nothing)}

          {way === 'recent' && tiles(recent, texts.picker.nothing)}

          {way === 'albums' &&
            (album ? (
              tiles(inAlbum, texts.picker.nothing)
            ) : (
              <ul className="m-0 grid list-none grid-cols-2 gap-3 p-0 sm:grid-cols-3" data-testid="immich-albums">
                {(albums ?? []).map((entry) => (
                  <li key={entry.id}>
                    <button type="button" onClick={() => setAlbum(entry)} className="w-full cursor-pointer overflow-hidden rounded-[12px] border border-solid border-[var(--nexui-line)] bg-transparent p-0 text-left hover:border-[var(--nexui-accent)]" data-testid={`immich-album-${entry.id}`}>
                      {entry.cover ? (
                        <img src={thumbnailUrl(base, entry.cover)} alt="" loading="lazy" draggable={false} className="block aspect-[4/3] w-full bg-[var(--nexui-surface-hover)] object-cover" />
                      ) : (
                        <span className="flex aspect-[4/3] w-full items-center justify-center bg-[var(--nexui-surface-hover)] text-[var(--nexui-text-muted)]">
                          <Images aria-hidden className="h-6 w-6" />
                        </span>
                      )}
                      <span className="block px-3 py-2">
                        <span className="block truncate text-sm font-semibold text-[var(--nexui-text)]">{entry.name || texts.picker.unnamed}</span>
                        <span className="block text-xs text-[var(--nexui-text-muted)]">{items(entry.count)}</span>
                      </span>
                    </button>
                  </li>
                ))}
                {albums !== null && albums.length === 0 && <li className="col-span-full py-8 text-center text-sm text-[var(--nexui-text-muted)]">{texts.picker.noAlbums}</li>}
              </ul>
            ))}

          {way === 'search' && (word ? tiles(found, texts.picker.nothing) : <p className="m-0 py-8 text-center text-sm text-[var(--nexui-text-muted)]">{texts.picker.searchHint}</p>)}

          {way === 'people' &&
            (person ? (
              tiles(ofPerson, texts.picker.nothing)
            ) : (
              <ul className="m-0 grid list-none grid-cols-3 gap-3 p-0 sm:grid-cols-5" data-testid="immich-people">
                {(people ?? []).map((entry) => (
                  <li key={entry.id}>
                    <button type="button" onClick={() => setPerson(entry)} className="flex w-full cursor-pointer flex-col items-center gap-1.5 border-0 bg-transparent p-1 text-center" data-testid={`immich-person-${entry.id}`}>
                      <img src={faceUrl(base, entry.id)} alt="" loading="lazy" draggable={false} className="block aspect-square w-full max-w-24 rounded-full bg-[var(--nexui-surface-hover)] object-cover" />
                      <span className="block w-full truncate text-xs font-medium text-[var(--nexui-text)]">{entry.name}</span>
                    </button>
                  </li>
                ))}
                {people !== null && people.length === 0 && (
                  <li className="col-span-full py-8 text-center text-sm text-[var(--nexui-text-muted)]">
                    <UserRound aria-hidden className="mx-auto mb-1 block h-5 w-5" />
                    {texts.picker.noPeople}
                  </li>
                )}
              </ul>
            ))}
        </div>

        <div className="flex min-w-0 shrink-0 flex-col gap-3 border-t border-solid border-[var(--nexui-line)] bg-[var(--nexui-surface)] pt-3" data-testid="immich-foot">
          {mailChoice ? (
            <CheckboxRow label={texts.picker.originalOption} hint={texts.picker.originalHint} checked={form === 'original'} onChange={(on) => changeForm(on ? 'original' : 'mail')} testId="immich-original" />
          ) : (
            info.forms.length > 1 && (
              <Segment<ImmichForm>
                label={texts.picker.title}
                hideLabel
                value={form}
                onChange={changeForm}
                options={info.forms.map((one) => ({ value: one, label: texts.picker.forms[one], testId: `immich-form-${one}` }))}
                testId="immich-forms"
              />
            )
          )}
          {Boolean(problem) && (
            <Notice tone="danger" testId="immich-take-problem">
              {problemText(texts, problem, code)}
            </Notice>
          )}
          {(copies || app) && (
            <p className="m-0 text-xs text-[var(--nexui-text-muted)]" data-testid="immich-copies">
              {copies || fillImmich(texts.picker.copies, { app })}
            </p>
          )}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span className="text-sm text-[var(--nexui-text-muted)]" role="status" data-testid="immich-count">
              {count}
            </span>
            <Buttons end>
              <Button kind={IMMICH_BUTTONS.cancel.kind} icon={IMMICH_BUTTONS.cancel.icon} onClick={onClose} testId="immich-cancel">
                {texts.buttons.cancel}
              </Button>
              <Button kind={IMMICH_BUTTONS.take.kind} icon={IMMICH_BUTTONS.take.icon} busy={busy} disabled={chosen.length === 0} onClick={() => void take()} testId="immich-take">
                {texts.picker.take}
              </Button>
            </Buttons>
          </div>
        </div>
      </div>
    </Dialog>
  )
}
