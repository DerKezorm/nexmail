// Vorlage nexoidc 1.2.0
/**
 * Ende-zu-Ende-Tests der gemeinsamen Anmeldung (einmal vom Modul kopiert, dann nexmails Datei).
 *
 * Der Anbieter ist der nachgebaute aus `e2e/fake-oidc.mjs` (http://localhost:8497, eine andere Site als nexmail auf
 * 127.0.0.1). Nie ein echter Anbieter, nie das Netz. Die Seite ist der Betreiber `betreiber` aus `global-setup.ts`.
 *
 * ⚠️ **Das Sitzungs-Cookie steht auf `SameSite=strict`.** Beim Verknüpfen schickt der Browser es auf dem Rückweg vom
 * Anbieter nicht mit; die Rückkehr reicht deshalb einmal über nexmails eigene Seite durch. Genau das prüft der erste
 * Teil von 33 in einem echten Chromium, was kein Server-Test kann.
 */
import { expect, test, type Page, type Request } from '@playwright/test'

const PROVIDER = 'http://localhost:8497'
/** Der zweite Anbieter, zu dem ein Konto umzieht (35). */
const ANDERER = 'http://localhost:8498'
const PASSWORT = process.env.NEXMAIL_E2E_PASSWORD ?? ''

type Eintrag = { id: number; slug: string }

async function eintragWeg(page: Page, slug: string): Promise<void> {
  const eintraege = (await (await page.request.get('/api/oidc/admin/providers')).json()) as Eintrag[]
  for (const e of eintraege) {
    if (e.slug === slug) await page.request.delete(`/api/oidc/admin/providers/${e.id}`)
  }
}

function probleme(page: Page): string[] {
  const liste: string[] = []
  page.on('console', (m) => {
    // Vor der Anmeldung fragt die Seite /api/auth/ich und bekommt 401 („niemand angemeldet“); 422 ist der gewollt
    // abgewiesene Aussteller im Formular. Der Browser schreibt beides als Fehler, die Seite sagt es in Worten.
    if (m.type() === 'error' && !/status of (401|422)/.test(m.text())) liste.push(m.text())
  })
  page.on('pageerror', (f) => liste.push(f.message))
  return liste
}

async function naechstePerson(person: object, anbieter = PROVIDER): Promise<void> {
  await fetch(`${anbieter}/next`, { method: 'POST', body: JSON.stringify(person) })
}

test('33: sign-in through the provider button ends in a session', async ({ page, browser }) => {
  const fehler = probleme(page)
  await eintragWeg(page, 'standin')
  const angelegt = await page.request.post('/api/oidc/admin/providers', {
    data: { label: 'Stand-in', slug: 'standin', issuer: PROVIDER, client_id: 'e2e-client', client_secret: `e2e-${Date.now()}` },
  })
  expect(angelegt.ok(), await angelegt.text()).toBe(true)
  await naechstePerson({ sub: 'betreiber-33', preferred_username: 'jemand-anderes', email: 'betreiber@example.com' })

  // Verknüpfen unter Einstellungen → Sicherheit: das Passwort noch einmal, dann zum Anbieter und zurück.
  await page.goto('/konto/sicherheit')
  const zeile = page.getByTestId('anmeldeanbieter-konto').getByRole('listitem').filter({ hasText: 'Stand-in' })
  await expect(zeile).toContainText('Nicht verknüpft')
  await zeile.getByRole('button', { name: 'Verknüpfen' }).click()
  const fenster = page.getByRole('dialog')
  await fenster.getByLabel('Passwort').fill(PASSWORT)
  await fenster.getByRole('button', { name: 'Verknüpfen' }).click()
  // Zurück, über die Seite, die einmal durchreicht: Die Rückkehr sah die Sitzung trotz SameSite=strict.
  await page.waitForURL((url) => url.port === '8496' && !url.pathname.startsWith('/api/'))
  await expect(page.getByRole('status').filter({ hasText: 'Dein Konto ist jetzt mit Stand-in verknüpft.' })).toBeVisible()
  await expect(zeile).toContainText('Verknüpft')
  await expect(page).not.toHaveURL(/error=/)
  expect(fehler).toEqual([])

  // Ein Browser ohne Sitzung: der Knopf auf der Anmeldeseite, und hinein.
  const frisch = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  const besuch = await frisch.newPage()
  const besuchFehler = probleme(besuch)
  await besuch.goto('/')
  await besuch.getByRole('link', { name: 'Mit Stand-in anmelden' }).click()
  await besuch.waitForURL((url) => url.port === '8496' && !url.pathname.startsWith('/api/'))
  await expect(besuch).not.toHaveURL(/error=/)
  const ich = await besuch.request.get('/api/auth/ich')
  expect((await ich.json()).benutzername).toBe('betreiber')
  expect(besuchFehler).toEqual([])
  await frisch.close()

  // Eine fremde Person beim Anbieter, mit derselben Adresse und bestätigt: kein Konto, die Seite sagt es in Worten.
  await naechstePerson({ sub: 'fremd-33', email: 'betreiber@example.com', email_verified: true })
  const fremd = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  const fremder = await fremd.newPage()
  await fremder.goto('/')
  await fremder.getByRole('link', { name: 'Mit Stand-in anmelden' }).click()
  await expect(fremder.getByText('Für dich gibt es hier kein Konto.', { exact: false })).toBeVisible()
  expect((await fremder.request.get('/api/auth/ich')).status()).toBe(401)
  await fremd.close()

  // Wieder lösen: Das Passwort bleibt der Weg.
  await page.goto('/konto/sicherheit')
  await zeile.getByRole('button', { name: 'Lösen' }).click()
  await expect(zeile).toContainText('Nicht verknüpft')
  await eintragWeg(page, 'standin')
})

test('34: add, edit and remove a provider; the authentik card lists its steps', async ({ page }) => {
  const fehler = probleme(page)
  await eintragWeg(page, 'stand-in')
  await eintragWeg(page, 'standin')
  await page.goto('/')
  await page.getByRole('button', { name: 'Verwaltung' }).click()
  await page.getByRole('tab', { name: 'Anmeldung' }).click()
  await expect(page.getByRole('heading', { name: 'Anmeldung', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Anmeldeanbieter' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'authentik in einem Schritt' })).toBeVisible()
  await expect(page.getByTestId('oidc-anbieter-leer')).toBeVisible()
  await page.getByRole('button', { name: 'Anbieter hinzufügen' }).click()
  const formular = page.getByTestId('provider-form')
  await formular.getByLabel('Name auf dem Knopf').fill('Stand-in')
  // Der Kurzname folgt dem Namen, die Rückleitadresse dem Kurznamen.
  await expect(formular.getByLabel('Kurzname')).toHaveValue('stand-in')
  await expect(formular.getByTestId('provider-redirect')).toHaveText(/\/api\/oidc\/stand-in\/callback$/)
  // Ein Aussteller, der nicht als einer antwortet, wird am Feld abgewiesen, und nichts ist gespeichert.
  await formular.getByLabel('Aussteller (Issuer)').fill(`${PROVIDER}/nothing-here`)
  await formular.getByLabel('Client-ID').fill('e2e-client')
  await formular.getByLabel('Client-Geheimnis').fill(`e2e-${Date.now()}`)
  await formular.getByRole('button', { name: 'Speichern' }).click()
  await expect(formular.getByText(/Anbieter/).filter({ hasText: /erreichbar|verständlich|nennt sich/ })).toBeVisible()
  await formular.getByLabel('Aussteller (Issuer)').fill(PROVIDER)
  await formular.getByRole('button', { name: 'Speichern' }).click()
  const liste = page.getByTestId('provider-list')
  const zeile = liste.getByRole('listitem').filter({ hasText: 'Stand-in' })
  await expect(zeile).toContainText(PROVIDER)
  await expect(zeile).toContainText('aktiv')
  await zeile.getByRole('button', { name: /^Bearbeiten/ }).click()
  await expect(formular.getByText('stand-in', { exact: true })).toBeVisible()
  await formular.getByLabel('Name auf dem Knopf').fill('Stand-in 2')
  await formular.getByRole('button', { name: 'Speichern' }).click()
  const umbenannt = liste.getByRole('listitem').filter({ hasText: 'Stand-in 2' })
  await expect(umbenannt).toBeVisible()
  // Die Anmeldeseite hat jetzt ihren Knopf.
  const knoepfe = await (await page.request.get('/api/oidc/providers')).json()
  expect(knoepfe).toContainEqual({ slug: 'stand-in', label: 'Stand-in 2' })
  await umbenannt.getByRole('button', { name: /^Entfernen/ }).click()
  const frage = page.getByRole('dialog')
  await expect(frage).toContainText('Konten verlieren die Verknüpfung')
  await frage.getByRole('button', { name: 'Entfernen' }).click()
  await expect(page.getByText('Stand-in 2')).toHaveCount(0)
  // Die authentik-Karte: unter einer Adresse, an der niemand antwortet, scheitert der erste Schritt, in Worten.
  await page.getByLabel('Adresse von authentik').fill('http://127.0.0.1:9')
  await page.getByLabel('API-Token').fill(`e2e-${Date.now()}`)
  // Ohne öffentliche Adresse (eine frische App) heißt der Knopf „Übernehmen und einrichten“ (1.0.10).
  await expect(page.getByTestId('authentik-no-address')).toBeVisible()
  await page.getByRole('button', { name: /^(Einrichten|Übernehmen und einrichten)$/ }).click()
  const schritte = page.getByTestId('authentik-steps')
  await expect(schritte).toContainText('Verbindung zu authentik')
  await expect(schritte).toContainText('authentik ist unter dieser Adresse nicht erreichbar.')
  // Die übernommene Adresse bleibt gespeichert, auch wenn authentik nicht antwortet, und Karte 1 zeigt sie.
  await expect(page.getByLabel('Öffentliche Adresse')).toHaveValue('http://127.0.0.1:8496')
  await expect(page.getByTestId('authentik-no-address')).toHaveCount(0)
  expect(fehler).toEqual([])
})

test('35: an account without a password moves from one provider to another', async ({ page, browser }) => {
  // Issue 39: über den alten Anbieter gekommen, kein Passwort, soll zum neuen. Beide Rückkehren (bestätigen, verknüpfen)
  // kommen von fremder Seite, ohne das Sitzungs-Cookie; nexmail reicht jede einmal durch.
  for (const [label, slug, issuer] of [['Alt', 'alt', PROVIDER], ['Neu', 'neu', ANDERER]]) {
    await eintragWeg(page, slug)
    const angelegt = await page.request.post('/api/oidc/admin/providers', {
      data: { label, slug, issuer, client_id: 'e2e-client', client_secret: `e2e-${Date.now()}`, auto_create: slug === 'alt' },
    })
    expect(angelegt.ok(), await angelegt.text()).toBe(true)
  }
  await naechstePerson({ sub: 'anna-alt', preferred_username: 'anna' })
  await naechstePerson({ sub: 'anna-neu', preferred_username: 'anna' }, ANDERER)

  const leer = { storageState: { cookies: [], origins: [] } }
  const kontext = await browser.newContext(leer)
  const anna = await kontext.newPage()
  const fehler = probleme(anna)
  const zurueckInNexmail = (url: URL) => url.port === '8496' && !url.pathname.startsWith('/api/')
  await anna.goto('/')
  await anna.getByRole('link', { name: 'Mit Alt anmelden' }).click()
  await anna.waitForURL(zurueckInNexmail)

  await anna.goto('/konto/sicherheit')
  const kasten = anna.getByTestId('anmeldeanbieter-konto')
  const alt = kasten.getByRole('listitem').filter({ hasText: 'Alt' })
  const neu = kasten.getByRole('listitem').filter({ hasText: 'Neu' })
  await expect(kasten).toContainText('Dieses Konto hat kein Passwort')
  await expect(alt).toContainText('Dieses Konto meldet sich nur über Alt an.')
  await expect(alt.getByRole('button')).toHaveCount(0)
  await neu.getByRole('button', { name: 'Verknüpfen' }).click()
  const fenster = anna.getByRole('dialog')
  await expect(fenster).toContainText('Du meldest dich zuerst noch einmal bei Alt an')
  await expect(fenster.locator('input')).toHaveCount(0)
  const besucht: string[] = []
  anna.on('request', (r) => {
    if (r.isNavigationRequest()) besucht.push(new URL(r.url()).origin + new URL(r.url()).pathname)
  })
  await fenster.getByRole('button', { name: 'Verknüpfen' }).click()
  await expect(anna.getByRole('status').filter({ hasText: 'Dein Konto ist jetzt mit Neu verknüpft.' })).toBeVisible()
  // Erst der alte, dann der neue, und jede Rückkehr zweimal: ohne und mit Sitzung.
  const nexmail = 'http://127.0.0.1:8496'
  expect(besucht).toEqual([
    `${PROVIDER}/authorize`,
    `${nexmail}/api/oidc/alt/callback`,
    `${nexmail}/api/oidc/alt/callback`,
    `${ANDERER}/authorize`,
    `${nexmail}/api/oidc/neu/callback`,
    `${nexmail}/api/oidc/neu/callback`,
    `${nexmail}/konto/sicherheit`,
  ])

  await alt.getByRole('button', { name: 'Lösen' }).click()
  await expect(anna.getByRole('status').filter({ hasText: 'Die Verknüpfung mit Alt ist gelöst.' })).toBeVisible()
  await expect(neu).toContainText('Dieses Konto meldet sich nur über Neu an.')
  await expect(neu.getByRole('button')).toHaveCount(0)
  expect(fehler).toEqual([])
  await kontext.close()

  const wieder = await browser.newContext(leer)
  const besuch = await wieder.newPage()
  await besuch.goto('/')
  await besuch.getByRole('link', { name: 'Mit Neu anmelden' }).click()
  await besuch.waitForURL(zurueckInNexmail)
  expect((await (await besuch.request.get('/api/auth/ich')).json()).benutzername).toBe('anna')
  await wieder.close()
  await eintragWeg(page, 'alt')
  await eintragWeg(page, 'neu')
})

test('36: linking works over plain http under a name of the home network', async ({ page, browser }) => {
  // Über http und nicht auf localhost schickt der Browser kein `Sec-Fetch-Site`. Bis 0.42.0 hing das Durchreichen
  // daran, und jedes Verknüpfen endete mit „gehört zu einem anderen Konto“.
  await eintragWeg(page, 'heim')
  const angelegt = await page.request.post('/api/oidc/admin/providers', {
    data: { label: 'Heim', slug: 'heim', issuer: PROVIDER, client_id: 'e2e-client', client_secret: `e2e-${Date.now()}` },
  })
  expect(angelegt.ok(), await angelegt.text()).toBe(true)
  await naechstePerson({ sub: 'betreiber-36', preferred_username: 'jemand' })

  const nexmail = 'http://nexmail.test:8496'
  const kontext = await browser.newContext({ baseURL: nexmail, storageState: { cookies: [], origins: [] } })
  const seite = await kontext.newPage()
  await seite.goto('/')
  const angemeldet = await seite.evaluate(
    async (passwort) =>
      (
        await fetch('/api/auth/anmelden', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ benutzername: 'betreiber', passwort }),
        })
      ).status,
    PASSWORT,
  )
  expect(angemeldet).toBe(200)

  await seite.goto('/konto/sicherheit')
  const zeile = seite.getByTestId('anmeldeanbieter-konto').getByRole('listitem').filter({ hasText: 'Heim' })
  await zeile.getByRole('button', { name: 'Verknüpfen' }).click()
  const fenster = seite.getByRole('dialog')
  await fenster.getByLabel('Passwort').fill(PASSWORT)
  const rueckkehren: Request[] = []
  seite.on('request', (r) => {
    if (r.isNavigationRequest() && r.url().startsWith(`${nexmail}/api/oidc/heim/callback`)) {
      rueckkehren.push(r)
    }
  })
  await fenster.getByRole('button', { name: 'Verknüpfen' }).click()
  await expect(seite.getByRole('status').filter({ hasText: 'Dein Konto ist jetzt mit Heim verknüpft.' })).toBeVisible()
  // Zweimal zurück, und beide Male ohne den Kopf: Sonst prüfte dieser Fall gar nicht, was er soll.
  const koepfe = await Promise.all(rueckkehren.map((r) => r.allHeaders()))
  expect(koepfe.map((k) => [k.host, k['sec-fetch-site']])).toEqual([
    ['nexmail.test:8496', undefined],
    ['nexmail.test:8496', undefined],
  ])
  await kontext.close()
  await eintragWeg(page, 'heim')
})

test('37: on a phone the name of a provider stands whole next to its badge and button', async ({ page }) => {
  // Bis Bausatz 1.8.0 blieb dem Namen nur, was Marke und Knopf übrig ließen: aus „Pocket ID“ wurde „P… ID“.
  const namen = ['Pocket ID', 'Anmeldung der Familie Beispiel im Heimnetz']
  for (const [i, label] of namen.entries()) {
    await eintragWeg(page, `schmal${i}`)
    const angelegt = await page.request.post('/api/oidc/admin/providers', {
      data: { label, slug: `schmal${i}`, issuer: PROVIDER, client_id: 'e2e-client', client_secret: `e2e-${Date.now()}` },
    })
    expect(angelegt.ok(), await angelegt.text()).toBe(true)
  }
  const kasten = page.getByTestId('anmeldeanbieter-konto')
  for (const width of [1440, 420, 360]) {
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/konto/sicherheit')
    for (const label of namen) {
      const zeile = kasten.getByRole('listitem').filter({ hasText: label })
      const knopf = zeile.getByRole('button')
      await expect(knopf).toBeVisible()
      const name = await zeile.getByText(label, { exact: true }).evaluate((e) => {
        const text = document.createRange()
        text.selectNodeContents(e)
        return { zeilen: text.getClientRects().length, zuBreit: e.scrollWidth - e.clientWidth, links: e.getBoundingClientRect().left }
      })
      expect(name.zuBreit, `${label} bei ${width}`).toBe(0)
      if (label === 'Pocket ID') expect(name.zeilen, `${label} bei ${width}`).toBe(1)
      const symbol = await zeile.locator('svg').first().boundingBox()
      const rand = await zeile.boundingBox()
      const k = await knopf.boundingBox()
      if (!symbol || !rand || !k) throw new Error('nothing drawn')
      // Der Name bleibt neben seinem Symbol, der Knopf endet am rechten Rand, auch in der zweiten Zeile.
      expect(name.links).toBeGreaterThan(symbol.x + symbol.width)
      expect(Math.abs(rand.x + rand.width - (k.x + k.width))).toBeLessThan(1)
    }
    if (process.env.NEXMAIL_E2E_BILDER) await kasten.screenshot({ path: `${process.env.NEXMAIL_E2E_BILDER}/kasten-${width}.png` })
  }
  for (const i of namen.keys()) await eintragWeg(page, `schmal${i}`)
})
