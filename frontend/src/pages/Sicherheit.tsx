/* Sicherheit — seit konten 0.3.6 ganz aus dem Kontenmodul (`PAGES.security`): Passwort, Zweiter Faktor („An“/„Aus“),
 * Wiederherstellungscodes, Passkeys, „Angemeldete Geräte“ mit „Überall sonst abmelden“, „Mail bei neuer Anmeldung“;
 * Überschriften, Hinweise und Knöpfe sind die Wortlaute des Moduls, die Teile stehen untereinander. Danach nexmails
 * eigene Teile: Anmeldeanbieter verknüpfen, Google- und Microsoft-Konten (`pageOrder`).
 *
 * Seit konten 1.4.0 (E70) kommen zweiter Faktor samt Codes, Passkeys und angemeldete Geräte als Kästen aus dem Modul
 * (`vendor/nexkonten/SecurityBoxes`): „Passkey hinzufügen“ fragt in EINEM Fenster (Bezeichnung und Passwort) wie in
 * den anderen Apps, nicht mehr in zweien. nexmail reicht nur hinein, was seins ist: die Aufrufe seiner Routen
 * (`sicherheitsAufrufe`), sein Konto, seine Fehlerwörter (`servermeldung`) und `ich` neu laden. Eigen bleiben
 * Passwort ändern, Mail bei neuer Anmeldung, Anmeldeanbieter, Google und Microsoft und die Reihenfolge der Seite.
 *
 * Aufgebaut wie nexnotes, nur aus dem gemeinsamen Bausatz (`vendor/nexui`, bauplaene/ui; 25.11.2026): jeder Teil des
 * Moduls ein `Box` in EINER Karte „Sicherheit“ (auch das Passwort), die Anmeldeanbieter ein `Box` mit einer `Row` je
 * Anbieter in derselben Karte, Google und Microsoft danach als eigene Karte.
 *
 * ⚠️ **Angemeldete Geräte gehören sichtbar und einzeln kündbar.** Genau
 * dafür liegen die Sitzungen im Server und nicht im Token: „Überall sonst
 * abmelden" wirkt sofort. Eine Anwendung, die alle Postfächer hält, muss
 * zeigen können, wer sie gerade offen hat.
 *
 * ⚠️ **Die Zahl der übrigen Wiederherstellungscodes steht hier.** Sonst
 * erfährt man sie erst, wenn keiner mehr da ist — und dann ist es zu spät.
 */
import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ShieldCheck } from 'lucide-react'
import { api, sicherheitsAufrufe, type PasskeyStand } from '../api/client'
import type { Ich } from '../api/client'
import { AccountButton } from '../components/AccountButton'
import { Oauthzugaenge } from '../components/Oauthzugaenge'
import { PASSWORD_MIN, fieldLabel } from '../vendor/nexkonten/konten'
import { appPfad } from '../lib/basis'
import { KONTO_RUECKWEG } from '../lib/kontorueckweg'
import { pfadVon } from './einstellungen/bereiche'
import { confirmOf } from '../lib/accountButton'
import { nochmalAnmelden } from '../lib/nochmalAnmelden'
import { servermeldung } from '../lib/servermeldung'
import { PAGES, pageOrder, passwordChanged, type PagePart } from '../vendor/nexkonten/konten'
import { PasskeysBox, SecondFactorBoxes, SessionsBox, type SecurityAccount } from '../vendor/nexkonten/SecurityBoxes'
import { MyProviders, type MyProviderCalls } from '../vendor/nexoidc/MyProviders'
import { Box, Card, CheckboxRow, ConfirmDialog, Field, Notice } from '../vendor/nexui'

/** nexmails eigene Teile der Sicherheit, nach denen des Moduls. */
export const SICHERHEIT_EIGENE = ['providers', 'googleMicrosoft'] as const
export const SICHERHEIT_TEILE = pageOrder('security', SICHERHEIT_EIGENE)

/** Was der Kasten „Anmeldeanbieter“ des Anmeldemoduls aufruft (oidc 1.4.0). Eine Konstante: Er lädt neu, sobald sich
 *  die Aufrufe ändern. */
const ANBIETER_AUFRUFE: MyProviderCalls = {
  mine: () => api.holen('/api/oidc/me'),
  link: (slug, password) => api.senden(`/api/oidc/${encodeURIComponent(slug)}/link`, { password }),
  unlink: (slug) => api.loeschen(`/api/oidc/${encodeURIComponent(slug)}/link`),
}

/** In der Karte „Sicherheit“ stehen die Teile des Moduls und die Anmeldeanbieter; Google und Microsoft danach. */
const eigeneKarte = (name: string) => name === 'googleMicrosoft'

function teil(name: string): PagePart {
  return PAGES.security.parts.find((p: PagePart) => p.part === name) as PagePart
}

/** Was die Kästen des Moduls vom eigenen Konto wissen müssen (aus `ich` und dem Stand der Passkeys). */
export function sicherheitskonto(ich: Ich | null, passkeys: PasskeyStand | null): SecurityAccount {
  return {
    app: 'nexmail',
    name: ich?.benutzername ?? '',
    // Ein Konto aus OIDC hat kein Passwort und bestätigt mit einer frischen Anmeldung beim Anbieter.
    withPassword: ich?.hat_kennwort !== false,
    /* konten 1.4.0, in allen Apps gleich: Ein Konto ohne Passwort richtet keine Authenticator-App ein (der Anbieter
       prüft den zweiten Faktor, die Routen sagen `oidc_account`); eine von früher schaltet es mit frischer Anmeldung
       aus. Neue Codes gibt es mit jedem zweiten Faktor, auch einem Passkey allein. */
    totp: Boolean(ich?.zwei_faktor_aktiv),
    factorState: ich?.zweiter_faktor,
    recoveryLeft: ich?.offene_codes ?? 0,
    // Die Liste der Passkeys, sobald der Kasten sie geladen hat (sie folgt jeder Änderung sofort), bis dahin `ich`.
    passkeys: passkeys?.passkeys.length ?? ich?.passkeys ?? 0,
    passkeysAllowed: passkeys ? (passkeys.eingeschaltet ?? passkeys.erlaubt) : undefined,
    passkeysCanAdd: passkeys ? (passkeys.passkeys_can_add ?? passkeys.erlaubt) : undefined,
    operator: Boolean(ich?.ist_betreiber),
  }
}

export function Sicherheit({
  ich,
  ichNeuLaden,
}: {
  ich: Ich | null
  ichNeuLaden?: () => void
}) {
  const { t, i18n } = useTranslation()
  const [fehler, setFehler] = useState('')
  const [passkeys, setPasskeys] = useState<PasskeyStand | null>(null)

  /* ⚠️ **Auch den angemeldeten Benutzer.** Der zweite Faktor, die Zahl der Wiederherstellungscodes, der Anzeigename —
     alles steckt in `ich`, und das kommt von oben. Ohne `ichNeuLaden` sieht man seine eigene Änderung erst nach F5.
     Die Kästen des Moduls rufen es über `onChanged`; die Aufrufe selbst halten es über einen Verweis, weil der Wert von
     oben bei jedem Zeichnen neu ist und die Aufrufe gleich bleiben müssen (sonst laden die Kästen ohne Ende). */
  const neuLaden = useRef(ichNeuLaden)
  useEffect(() => {
    neuLaden.current = ichNeuLaden
  }, [ichNeuLaden])
  const nachAenderung = () => neuLaden.current?.()
  const [aufrufe] = useState(() => sicherheitsAufrufe(setPasskeys, () => neuLaden.current?.()))
  const problem = (f: unknown) => servermeldung(f, t('anmeldung.fehler_allgemein'))
  /* konten 1.5.0: Verlangt der Server eine frische Anmeldung, steht im Fenster der Knopf zum Anbieter. */
  const wieder = (f: unknown) => nochmalAnmelden(f, t)
  const konto = sicherheitskonto(ich, passkeys)

  async function mit<T>(tun: () => Promise<T>) {
    setFehler('')
    try {
      const ergebnis = await tun()
      nachAenderung()
      return ergebnis
    } catch (f) {
      setFehler(problem(f))
      return null
    }
  }

  /* Passwort ändern. Die Schnittstelle gab es seit Stufe 0, einen Dialog
     dafür erst seit 0.23.0. ⚠️ Das bisherige Passwort wird verlangt, auch
     angemeldet: Sonst genügt eine geklaute Sitzung, um den Eigentümer
     auszusperren. Danach fliegen die anderen Geräte hinaus, das eigene
     bleibt; die Liste darunter zeigt es nach dem nächsten Laden. */
  const [wechsel, setWechsel] = useState(false)
  const [altes, setAltes] = useState('')
  const [neues, setNeues] = useState('')
  const [neuesNochmal, setNeuesNochmal] = useState('')
  const [wechselFehler, setWechselFehler] = useState('')
  const [wechselLaeuft, setWechselLaeuft] = useState(false)
  const [gewechselt, setGewechselt] = useState('')
  /** Zählt hoch, wenn sich die Geräte geändert haben (Passwort gewechselt): Der Kasten des Moduls lädt dann neu. */
  const [geraeteStand, setGeraeteStand] = useState(0)

  function wechselZu() {
    setWechsel(false)
    setAltes('')
    setNeues('')
    setNeuesNochmal('')
    setWechselFehler('')
  }

  const wechselGrund =
    neues.length > 0 && neues.length < PASSWORD_MIN
      ? t('einrichtung.grund_kennwort_lang', { fehlen: PASSWORD_MIN - neues.length })
      : neuesNochmal && neues !== neuesNochmal
        ? t('account.passwordMismatch')
        : ''

  async function kennwortWechseln() {
    setWechselFehler('')
    setWechselLaeuft(true)
    try {
      const ergebnis = await api.aendern<{ abgemeldet: number }>('/api/auth/passwort', {
        altes,
        neues,
      })
      wechselZu()
      setGewechselt(t('sicherheit.kennwort_geaendert', { count: ergebnis.abgemeldet }))
      setGeraeteStand((n) => n + 1)
      nachAenderung()
    } catch (f) {
      setWechselFehler(problem(f))
    } finally {
      setWechselLaeuft(false)
    }
  }

  /* Die Teile der Seite, wie das Kontenmodul sie ordnet (`PAGES.security`): Überschrift, Hinweis und Knöpfe aus
     seinen Wortlauten. nexmails eigene (Anbieter verknüpfen, Google und Microsoft) folgen danach. */
  const teile: Record<string, () => ReactNode> = {
    password: () => {
      if (ich?.hat_kennwort === false) return null
      const p = teil('password')
      // konten 0.3.10: „Zuletzt geändert am …“ (Tag ohne Uhrzeit), bei Konten von vorher „unbekannt“.
      const geaendert = passwordChanged(ich?.passwort_geaendert)
      const tag = geaendert.date
        ? new Date(geaendert.date).toLocaleDateString(i18n.language, { day: '2-digit', month: '2-digit', year: 'numeric' })
        : ''
      return (
        <Box
          title={t(p.title)}
          hint={p.hint ? t(p.hint) : undefined}
          testId="passwort"
          actions={
            <AccountButton
              name="account.passwordChange"
              onClick={() => {
                setGewechselt('')
                setWechsel(true)
              }}
            />
          }
        >
          <p className="m-0 text-sm text-[var(--nexui-text-muted)]" data-testid="passwort-geaendert">
            {t(geaendert.text, { day: tag })}
          </p>
          {gewechselt ? <Notice tone="ok">{gewechselt}</Notice> : null}
        </Box>
      )
    },
    /* konten 1.4.0: zweiter Faktor und Wiederherstellungscodes sind EIN Baustein des Moduls (zwei Kästen); er steht
       an der Stelle des zweiten Faktors, die Codes gleich darunter wie bisher. */
    secondFactor: () => (
      <SecondFactorBoxes t={t} problem={problem} language={i18n.language} account={konto} calls={aufrufe} onChanged={nachAenderung} signInAgain={wieder} />
    ),
    recoveryCodes: () => null,
    /* Steht, sobald der Betreiber Passkeys erlaubt; vorhandene stehen auch sonst da, damit man sie entfernen kann.
       Ohne öffentliche https-Adresse sagt der Kasten, was fehlt (dem Betreiber mit Link zu Server › Anmeldung). */
    passkeys: () => (
      <PasskeysBox
        t={t}
        problem={problem}
        language={i18n.language}
        account={konto}
        calls={aufrufe}
        onChanged={nachAenderung}
        signInHref={appPfad(pfadVon('sign-in'))}
        signInAgain={wieder}
      />
    ),
    sessions: () => (
      <SessionsBox
        key={geraeteStand}
        t={t}
        problem={problem}
        language={i18n.language}
        calls={aufrufe}
        // Browser und gekoppelte iPhones/iPads; Kalender-Programme, API-Schlüssel, Passkeys bleiben. Seit konten 1.4.0
        // fragt der Kasten selbst nach und zeigt einen Fehler in seinem Fenster; deshalb nicht über `mit`.
        onEverywhere={() => api.senden('/api/sitzungen/alle-beenden', {}).then(nachAenderung)}
      />
    ),
    /* Kontenmodul Teil 2: eine Mail, wenn sich jemand aus einem Browser anmeldet, den nexmail für dieses Konto noch
       nicht kennt. Ab Werk an; geht nur an eine bestätigte Adresse. */
    newSignInMail: () => {
      const p = teil('newSignInMail')
      return (
        <CheckboxRow
          label={t(p.title)}
          hint={t(p.hint)}
          checked={ich?.mail_neue_anmeldung ?? true}
          onChange={(an) => void mit(() => api.aendern('/api/auth/ich/neue-anmeldung', { an }))}
        />
      )
    },
    /* --- nexmails eigene Teile ------------------------------------------ */
    /* Anmeldeanbieter: verknüpfen und lösen, der Kasten des Anmeldemoduls in der Karte „Sicherheit“ (oidc 1.4.0). Womit
       sich das Konto vorher ausweist (Passwort, oder ohne eins der schon verknüpfte Anbieter), sagt der Server je Zeile.
       Wie das Verknüpfen ausging, bringt die Adresse mit (`lib/kontorueckweg.ts`). */
    providers: () => (
      <MyProviders
        t={t}
        calls={ANBIETER_AUFRUFE}
        problem={problem}
        linked={KONTO_RUECKWEG.verknuepft}
        error={KONTO_RUECKWEG.fehler}
        testId="anmeldeanbieter-konto"
      />
    ),
    /* ⚠️ **Google und Microsoft hier, nicht beim Postfach.** Eine Zustimmung gilt fuer Postfach UND Kalender; sie an
       einem der beiden aufzuhaengen hiesse, sie beim anderen zu verstecken. */
    googleMicrosoft: () => <Oauthzugaenge istBetreiber={Boolean(ich?.ist_betreiber)} />,
  }

  return (
    <div className="flex flex-col gap-6">
      {fehler && <Notice tone="danger">{fehler}</Notice>}
      {/* `layout: 'stacked'`: ein Teil unter dem anderen, auch auf breiten Bildschirmen. Die des Moduls und die
          Anmeldeanbieter in der Karte „Sicherheit“, Google und Microsoft danach als eigene Karte. */}
      <Card id="security" icon={ShieldCheck} title={t(PAGES.security.title)}>
        {SICHERHEIT_TEILE.filter((name) => name in teile && !eigeneKarte(name)).map((name) => (
          <Fragment key={name}>{teile[name]()}</Fragment>
        ))}
      </Card>
      {SICHERHEIT_TEILE.filter((name) => name in teile && eigeneKarte(name)).map((name) => (
        <Fragment key={name}>{teile[name]()}</Fragment>
      ))}

      {wechsel && (
        <ConfirmDialog
          title={t('account.passwordChange')}
          text={t('sicherheit.kennwort_folge')}
          confirm={confirmOf('resetSubmit', t('account.passwordChange'))}
          cancel={t('aktion.abbrechen')}
          closeLabel={t('aktion.schliessen')}
          busy={wechselLaeuft}
          error={wechselFehler || wechselGrund}
          confirmDisabled={!altes || neues.length < PASSWORD_MIN || neues !== neuesNochmal}
          onCancel={wechselZu}
          onConfirm={() => void kennwortWechseln()}
        >
          <Field label={t('account.currentPassword')} type="password" autoComplete="current-password" value={altes} onChange={(e) => setAltes(e.target.value)} />
          <Field
            label={t(fieldLabel('change', 'newPassword'))}
            type="password"
            autoComplete="new-password"
            hints={[t('account.passwordRules', { minimum: PASSWORD_MIN })]}
            value={neues}
            onChange={(e) => setNeues(e.target.value)}
          />
          <Field label={t('account.passwordRepeat')} type="password" autoComplete="new-password" value={neuesNochmal} onChange={(e) => setNeuesNochmal(e.target.value)} />
        </ConfirmDialog>
      )}
    </div>
  )
}
