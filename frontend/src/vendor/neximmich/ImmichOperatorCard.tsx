/**
 * The card "Immich" under Server › Verbindungen (decision 2), beside "Andere nex-Apps" and like it: the switch "Immich
 * erlaubt" (off on a new server; off, nobody fetches anything, saved keys stay), the one address of the Immich every
 * person connects to, checked when it is kept as the other apps' addresses are (what answers there, its version,
 * whether the server trusts its certificate; kept anyway), how many accounts connected (never who), and where the
 * operator decides which accounts may use it: the right "Immich erlaubt" of each account (module konten).
 *
 * One "Speichern" keeps the switch and the address; "Prüfen" asks the address again. Opened at `#immich` (the person's
 * card leads here with "Einrichten"), the card comes into view once it has loaded.
 *
 * Since 0.1.1 the card shows the mark of Immich on a neutral tile (`ImmichMark`), as the person's card does.
 *
 * Copied unchanged into frontend/src/vendor/neximmich/ by bauplaene/immich/tools/sync.py; changed only there.
 */
import { useEffect, useState } from 'react'

import { Button, Buttons, Card, CheckboxRow, Field, Notice, TextLink } from '../nexui'
import {
  ACCOUNTS_PAGE,
  IMMICH_BASE,
  IMMICH_BUTTONS,
  checkText,
  fillImmich,
  makeImmichApi,
  problemText,
  useImmichTexts,
  type ImmichAdmin,
  type ImmichCheck,
  type ImmichRequest,
} from './immich'
import { ImmichMark } from './ImmichMark'

export type ImmichOperatorCardProps = {
  request: ImmichRequest
  base?: string
  language?: string
  /** Where the operator gives accounts the right (Server › Konten); the module's way by default. */
  accountsHref?: string
  testId?: string
}

export function ImmichOperatorCard({ request, base = IMMICH_BASE, language, accountsHref = ACCOUNTS_PAGE, testId = 'immich-operator' }: ImmichOperatorCardProps) {
  const { texts, code } = useImmichTexts(language)
  const [admin, setAdmin] = useState<ImmichAdmin | null>(null)
  const [address, setAddress] = useState('')
  const [allowed, setAllowed] = useState(false)
  const [check, setCheck] = useState<ImmichCheck | null>(null)
  const [wrong, setWrong] = useState<string>()
  const [problem, setProblem] = useState<string>()
  const [said, setSaid] = useState<string>()
  const [busy, setBusy] = useState(false)
  const api = makeImmichApi(request, base)
  const loaded = admin !== null

  useEffect(() => {
    makeImmichApi(request, base)
      .admin()
      .then(
        (found) => {
          setAdmin(found)
          setAddress(found.address)
          setAllowed(found.allowed)
        },
        (failure: unknown) => setProblem(problemText(texts, failure, code)),
      )
  }, [request, base, texts, code])

  useEffect(() => {
    if (loaded && typeof document !== 'undefined' && window.location.hash === '#immich') document.getElementById('immich')?.scrollIntoView?.({ block: 'start' })
  }, [loaded])

  const run = async (work: () => Promise<ImmichAdmin>, saving: boolean) => {
    setBusy(true)
    setProblem(undefined)
    setWrong(undefined)
    setSaid(undefined)
    try {
      const found = await work()
      setAdmin(found)
      setAddress(found.address)
      setAllowed(found.allowed)
      setCheck(found.check)
      if (saving) setSaid(texts.operator.saved)
    } catch (failure) {
      const text = problemText(texts, failure, code)
      if (saving) setWrong(text)
      else setProblem(text)
    }
    setBusy(false)
  }

  const connected = admin ? (admin.connected === 0 ? texts.operator.connectedNone : admin.connected === 1 ? texts.operator.connectedOne : fillImmich(texts.operator.connectedMany, { count: admin.connected })) : ''
  const hints = check?.ok ? [checkText(texts, check), check.secure ? texts.operator.secure : texts.operator.insecure] : [texts.operator.addressHint]
  return (
    <Card id="immich" mark={<ImmichMark />} title={texts.title} subtitle={texts.operator.subtitle} testId={testId}>
      {problem && <Notice tone="danger">{problem}</Notice>}
      {admin && (
        <>
          <CheckboxRow label={texts.operator.switch} hint={texts.operator.switchHint} checked={allowed} onChange={setAllowed} testId="immich-allowed" />
          <Field
            label={texts.operator.address}
            value={address}
            onChange={(event) => setAddress(event.target.value)}
            type="url"
            maxLength={255}
            placeholder={texts.operator.placeholder}
            hints={hints}
            error={wrong ?? (check && !check.ok ? checkText(texts, check) : undefined)}
            data-testid="immich-address"
          />
          <p className="m-0 text-sm text-[var(--nexui-text-muted)]" data-testid="immich-connected">
            {connected}
          </p>
          <p className="m-0 text-xs text-[var(--nexui-text-muted)]">
            {texts.operator.accountsHint}{' '}
            <TextLink href={accountsHref} testId="immich-accounts">
              {texts.buttons.openAccounts}
            </TextLink>
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <Buttons>
              <Button kind={IMMICH_BUTTONS.save.kind} icon={IMMICH_BUTTONS.save.icon} busy={busy} onClick={() => void run(() => api.saveAdmin({ address: address.trim(), allowed }), true)} testId="immich-save">
                {texts.buttons.save}
              </Button>
              {admin.address && (
                <Button kind={IMMICH_BUTTONS.check.kind} icon={IMMICH_BUTTONS.check.icon} disabled={busy} onClick={() => void run(api.checkAdmin, false)} testId="immich-admin-check">
                  {texts.buttons.check}
                </Button>
              )}
            </Buttons>
            {said && (
              <p className="m-0 text-xs leading-4 text-[var(--nexui-text-muted)]" role="status" data-testid="immich-saved">
                {said}
              </p>
            )}
          </div>
        </>
      )}
    </Card>
  )
}
