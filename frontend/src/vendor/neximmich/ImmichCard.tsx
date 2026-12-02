/**
 * The card "Immich" under Mein Konto › Verbindungen (decisions 2 and 3), beside the cards of the other nex apps and
 * like them: a `Collapsible` card with the mark of Immich on a neutral tile (`ImmichMark`, since 0.1.1: the owner of the
 * apps decided on 02.12.2026 that the card names the service as a partner's card names its app), the state as a
 * `Badge` on the right, open the facts and the buttons of its state:
 *
 * - not connected: one sentence how it goes and "Verbinden", which opens the window: a link straight to the key page
 *   of the Immich the operator named, the rights the key needs (those for "Personen" apart, where the app has them),
 *   the field for the key, "Prüfen und verbinden"; the answer names the rights missing. No hint how to split keys and
 *   nothing taken over from another app: one key per app or the same everywhere is the person's own matter;
 * - connected: as which Immich account, since when, "Prüfen", "Trennen" (with a question; what was copied stays);
 * - not reachable (since when, the last state stays), refused (key deleted, rights missing, a new address of the
 *   operator): a `Notice` and "Neu verbinden";
 * - switched off by the operator (for the server or this account), no address yet: a `Notice`; for the operator
 *   "Einrichten" leads to Server › Verbindungen.
 *
 * Since 0.1.2 an app whose use the module's words do not fit (nexfolk: photos for its contacts, no videos, nothing
 * attached) passes its own line under the title (`subtitle`) and its own sentence before "Verbinden" (`how`).
 *
 * Copied unchanged into frontend/src/vendor/neximmich/ by bauplaene/immich/tools/sync.py; changed only there.
 */
import { useEffect, useState } from 'react'

import { Badge, Button, Buttons, Collapsible, ConfirmDialog, Dialog, Facts, Field, Notice, Row, Rows, formatMoment, useNexuiTexts, type Fact } from '../nexui'
import {
  IMMICH_BASE,
  IMMICH_BUTTONS,
  IMMICH_OPERATOR_PAGE,
  STATE_TONES,
  fillImmich,
  makeImmichApi,
  problemText,
  problemValue,
  useImmichTexts,
  type ImmichRequest,
  type ImmichState,
  type ImmichTexts,
} from './immich'
import { ImmichMark } from './ImmichMark'

export type ImmichCardProps = {
  /** This app's name (`nexnotes`), in the card's sentences. */
  app: string
  /** Since 0.1.2: the app's own line under the title, where the module's ("Fotos und Videos aus deinem Immich
   * anhängen.") does not say what it does (nexfolk: photos for its contacts, never videos). */
  subtitle?: string
  /** Since 0.1.2: the app's own sentence before "Verbinden", in place of the module's `card.how`. */
  how?: string
  request: ImmichRequest
  base?: string
  language?: string
  /** The signed-in account is an operator: "Einrichten" where the operator has to act. */
  operator?: boolean
  /** The card as it stands after a change (the app shows "Aus Immich" only while connected). */
  onChange?: (state: ImmichState) => void
  defaultOpen?: boolean
  testId?: string
}

function rightRows(texts: ImmichTexts, rights: string[], testId: string) {
  const words = texts.rights as Record<string, string>
  return (
    <Rows testId={testId}>
      {rights.map((right) => (
        <Row key={right} icon="Check" name={words[right] ?? right} sub={right} testId={`immich-right-${right}`} />
      ))}
    </Rows>
  )
}

/** The window "Immich verbinden": the key page, the rights, the field; checked at once. */
function ConnectDialog({
  app,
  state,
  texts,
  code,
  closeLabel,
  onConnect,
  onClose,
}: {
  app: string
  state: ImmichState
  texts: ImmichTexts
  code: string
  closeLabel: string
  onConnect: (key: string) => Promise<void>
  onClose: () => void
}) {
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string>()
  const [missing, setMissing] = useState<string[]>([])
  const submit = async () => {
    setBusy(true)
    setProblem(undefined)
    setMissing([])
    try {
      await onConnect(key.trim())
    } catch (failure) {
      const lacking = problemValue(failure, 'missing')
      setMissing(Array.isArray(lacking) ? lacking.filter((one): one is string => typeof one === 'string') : [])
      setProblem(problemText(texts, failure, code))
      setBusy(false)
    }
  }
  return (
    <Dialog title={texts.connect.title} onClose={onClose} closeLabel={closeLabel} testId="immich-connect-dialog">
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault()
          if (key.trim()) void submit()
        }}
      >
        <div className="flex flex-col gap-2">
          <p className="m-0 text-sm text-[var(--nexui-text)]">1. {texts.connect.step1}</p>
          {state.keys_page && (
            <div>
              <Button kind={IMMICH_BUTTONS.keysPage.kind} icon={IMMICH_BUTTONS.keysPage.icon} size="sm" href={state.keys_page} testId="immich-keys-page">
                {texts.connect.openKeys}
              </Button>
            </div>
          )}
        </div>
        <div className="flex flex-col gap-2">
          <p className="m-0 text-sm text-[var(--nexui-text)]">2. {texts.connect.step2}</p>
          {rightRows(texts, state.needed, 'immich-needed')}
          {state.optional.length > 0 && (
            <>
              <p className="m-0 text-sm text-[var(--nexui-text-muted)]">{texts.connect.optional}</p>
              {rightRows(texts, state.optional, 'immich-optional')}
            </>
          )}
        </div>
        <div className="flex flex-col gap-2">
          <p className="m-0 text-sm text-[var(--nexui-text)]">3. {fillImmich(texts.connect.step3, { app })}</p>
          <Field
            label={texts.connect.key}
            value={key}
            onChange={(event) => setKey(event.target.value)}
            type="password"
            autoComplete="off"
            spellCheck={false}
            maxLength={400}
            mono
            hints={[fillImmich(texts.connect.keyHint, { app })]}
            error={problem}
            data-testid="immich-key"
          />
          {missing.length > 0 && rightRows(texts, missing, 'immich-missing')}
        </div>
        <Buttons end>
          <Button kind={IMMICH_BUTTONS.cancel.kind} icon={IMMICH_BUTTONS.cancel.icon} onClick={onClose} testId="immich-connect-cancel">
            {texts.buttons.cancel}
          </Button>
          <Button kind={IMMICH_BUTTONS.checkKey.kind} icon={IMMICH_BUTTONS.checkKey.icon} type="submit" busy={busy} disabled={!key.trim()} testId="immich-connect-submit">
            {texts.connect.submit}
          </Button>
        </Buttons>
      </form>
    </Dialog>
  )
}

export function ImmichCard({ app, subtitle, how, request, base = IMMICH_BASE, language, operator = false, onChange, defaultOpen, testId = 'immich-card' }: ImmichCardProps) {
  const { texts, code } = useImmichTexts(language)
  const kit = useNexuiTexts()
  const [state, setState] = useState<ImmichState | null>(null)
  const [problem, setProblem] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [connecting, setConnecting] = useState(false)
  const [leaving, setLeaving] = useState(false)
  const api = makeImmichApi(request, base)

  useEffect(() => {
    let live = true
    makeImmichApi(request, base)
      .state()
      .then(
        (found) => {
          if (live) setState(found)
        },
        (failure: unknown) => {
          if (live) setProblem(problemText(texts, failure, code))
        },
      )
    return () => {
      live = false
    }
  }, [request, base, texts, code])

  const took = (found: ImmichState) => {
    setState(found)
    onChange?.(found)
  }
  const act = async (run: () => Promise<ImmichState>) => {
    setBusy(true)
    setProblem(undefined)
    try {
      took(await run())
    } catch (failure) {
      setProblem(problemText(texts, failure, code))
    }
    setBusy(false)
    setLeaving(false)
  }

  if (!state) {
    return problem ? (
      <Notice tone="danger" testId={`${testId}-problem`}>
        {problem}
      </Notice>
    ) : null
  }
  const at = (iso: string | null) => (iso ? formatMoment(iso, code) : '')
  const words = { app, when: at(state.stale_since), missing: state.missing.join(', '), rights: state.optional.join(', ') }
  const status = (
    <span className="flex min-w-0 max-w-full items-center gap-2" data-testid="immich-summary">
      <span className="shrink-0">
        <Badge tone={STATE_TONES[state.state]} testId="immich-state">
          {texts.states[state.state]}
        </Badge>
      </span>
      {state.state === 'unreachable' && state.stale_since ? (
        <span className="min-w-0 truncate text-sm text-[var(--nexui-text-muted)]">{at(state.stale_since)}</span>
      ) : state.account && state.state === 'connected' ? (
        <span className="min-w-0 truncate text-sm text-[var(--nexui-text-muted)]">{state.account.name || state.account.email}</span>
      ) : null}
    </span>
  )
  const facts: Fact[] = []
  if (state.account) facts.push({ label: texts.card.account, value: [state.account.name, state.account.email].filter(Boolean).join(' · '), testId: 'immich-account' })
  if (state.version) facts.push({ label: texts.card.version, value: state.version })
  if (state.since) facts.push({ label: texts.card.since, value: at(state.since) })
  if (state.ok_at) facts.push({ label: texts.card.lastOk, value: at(state.ok_at), testId: 'immich-ok-at' })
  const linked = ['connected', 'unreachable', 'refused'].includes(state.state)
  const connectButton = (again: boolean) => (
    <Button kind={IMMICH_BUTTONS.connect.kind} icon={IMMICH_BUTTONS.connect.icon} size={again ? 'sm' : 'md'} disabled={busy} onClick={() => setConnecting(true)} testId="immich-connect">
      {again ? texts.buttons.reconnect : texts.buttons.connect}
    </Button>
  )
  const setUp = operator ? (
    <div>
      <Button kind={IMMICH_BUTTONS.setUp.kind} icon={IMMICH_BUTTONS.setUp.icon} size="sm" href={IMMICH_OPERATOR_PAGE} testId="immich-set-up">
        {texts.buttons.setUp}
      </Button>
    </div>
  ) : null
  const refusedText =
    state.problem === 'moved'
      ? { title: texts.card.movedTitle, text: texts.card.movedText }
      : state.problem === 'rights_missing'
        ? { title: texts.card.rightsTitle, text: texts.card.rightsText }
        : { title: texts.card.keyRefusedTitle, text: texts.card.keyRefusedText }
  return (
    <Collapsible
      variant="card"
      id="immich"
      mark={<ImmichMark />}
      title={texts.title}
      subtitle={subtitle ?? texts.subtitle}
      status={status}
      defaultOpen={defaultOpen}
      testId={testId}
    >
      {problem && (
        <Notice tone="danger" testId="immich-problem">
          {problem}
        </Notice>
      )}
      {state.state === 'off' && (
        <>
          <Notice tone="warn" title={state.reason === 'account' ? texts.card.offAccountTitle : texts.card.offServerTitle} testId="immich-off">
            {state.reason === 'account' ? texts.card.offAccountText : texts.card.offServerText}
          </Notice>
          {state.reason === 'server' && setUp}
        </>
      )}
      {state.state === 'no_address' && (
        <>
          <Notice tone="warn" title={texts.card.noAddressTitle} testId="immich-no-address">
            {operator ? texts.card.noAddressOperator : texts.card.noAddressText}
          </Notice>
          {setUp}
        </>
      )}
      {state.state === 'unreachable' && (
        <Notice tone="warn" title={texts.card.unreachableTitle} testId="immich-unreachable">
          {fillImmich(texts.card.unreachableText, words)}
        </Notice>
      )}
      {state.state === 'refused' && (
        <Notice tone="danger" title={refusedText.title} testId={`immich-refused-${state.problem ?? 'key_refused'}`}>
          {fillImmich(refusedText.text, words)}
        </Notice>
      )}
      {state.state === 'none' && (
        <>
          <p className="m-0 text-sm text-[var(--nexui-text-muted)]" data-testid="immich-how">{how ?? texts.card.how}</p>
          <Buttons>{connectButton(false)}</Buttons>
        </>
      )}
      {linked && (
        <>
          {facts.length > 0 && <Facts items={facts} testId="immich-facts" />}
          {state.state === 'connected' && state.picker.people === false && state.optional.length > 0 && (
            <p className="m-0 text-sm text-[var(--nexui-text-muted)]" data-testid="immich-no-people">
              {fillImmich(texts.card.noPeople, words)}
            </p>
          )}
          <p className="m-0 text-xs text-[var(--nexui-text-muted)]">{fillImmich(texts.card.copies, words)}</p>
          <Buttons>
            {state.state === 'refused' && connectButton(true)}
            {state.state !== 'refused' && (
              <Button kind={IMMICH_BUTTONS.check.kind} icon={IMMICH_BUTTONS.check.icon} size="sm" busy={busy} onClick={() => void act(api.check)} testId="immich-check">
                {texts.buttons.check}
              </Button>
            )}
            <Button kind={IMMICH_BUTTONS.disconnect.kind} icon={IMMICH_BUTTONS.disconnect.icon} size="sm" disabled={busy} onClick={() => setLeaving(true)} testId="immich-disconnect">
              {texts.buttons.disconnect}
            </Button>
          </Buttons>
        </>
      )}
      {connecting && (
        <ConnectDialog
          app={app}
          state={state}
          texts={texts}
          code={code}
          closeLabel={kit.close}
          onClose={() => setConnecting(false)}
          onConnect={async (key) => {
            took(await api.connect(key))
            setConnecting(false)
          }}
        />
      )}
      {leaving && (
        <ConfirmDialog
          title={texts.disconnect.title}
          text={fillImmich(texts.disconnect.text, words)}
          confirm={{ label: texts.buttons.disconnect, kind: 'danger', icon: 'Unplug' }}
          cancel={texts.buttons.cancel}
          closeLabel={kit.close}
          busy={busy}
          onCancel={() => setLeaving(false)}
          onConfirm={() => void act(api.disconnect)}
          testId="immich-disconnect-dialog"
        />
      )}
    </Collapsible>
  )
}

