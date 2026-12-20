/* Postfach-Fenster: Wer etwas geändert hat, wird vor dem Schließen gefragt
 * (gemeldet am 22.11.2026). Und die Gruppen-Reiter lassen sich ziehen. */
import { expect, test } from '@playwright/test'
import { TESTPOSTFACH, anmelden, postfach, zuEinstellungen } from './hilfen'

// eslint-disable-next-line no-empty-pattern -- Playwright verlangt die Zerlegung der Fixtures
test.beforeEach(({}, info) => {
  test.skip(info.project.name === 'schmal', 'Fenster und Ziehen werden breit geprüft.')
})

test('Ungespeicherte Änderungen im Postfach-Fenster: erst fragen, dann schließen', async ({ page }) => {
  await anmelden(page)
  await zuEinstellungen(page, 'Postfächer')
  await page.getByRole('button', { name: 'Bearbeiten' }).first().click()
  const fenster = page.getByRole('dialog').filter({ hasText: 'Postfach bearbeiten' })
  await expect(fenster).toBeVisible()

  // Nichts geändert: Escape schließt ohne Rückfrage.
  await page.keyboard.press('Escape')
  await expect(fenster).toHaveCount(0)

  await page.getByRole('button', { name: 'Bearbeiten' }).first().click()
  await expect(fenster).toBeVisible()
  const name = fenster.getByLabel(/Bezeichnung des Postfachs/)
  await name.fill((await name.inputValue()) + ' geändert')

  // Geändert: Escape fragt, „Abbrechen" lässt das Fenster mit der Änderung stehen.
  await page.keyboard.press('Escape')
  const frage = page.getByRole('dialog').filter({ hasText: 'Änderungen verwerfen?' })
  await expect(frage).toBeVisible()
  await frage.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(frage).toHaveCount(0)
  await expect(fenster).toBeVisible()
  await expect(name).toHaveValue(/ geändert$/)

  // Das Kreuz fragt genauso; „Verwerfen" schließt, gespeichert wird nichts.
  await fenster.getByRole('button', { name: 'Schließen' }).click()
  await expect(frage).toBeVisible()
  await frage.getByRole('button', { name: 'Verwerfen' }).click()
  await expect(fenster).toHaveCount(0)
  await expect(page.getByText(/ geändert/)).toHaveCount(0)
})

test('Gruppen-Reiter lassen sich ziehen, und die Reihenfolge bleibt', async ({ page }) => {
  await anmelden(page)
  await expect(page.getByTestId('profilzeile').first()).toBeVisible({ timeout: 15_000 })
  /* ⚠️ **Die Profilzeile steht vor den Postfächern.** Gemessen am 20.12.2026: Sie war nach 413 ms da, die Reiter erst
     danach; gezählt direkt nach ihr meldete der Test „keine zwei Postfachgruppen" und übersprang sich, grün. Erst wenn
     der Ordnerbaum des Testpostfachs steht, sind die Postfächer samt Schlagworten geladen. */
  await expect.poll(() => postfach(page).getByRole('button').count(), { timeout: 15_000 }).toBeGreaterThan(0)
  const leiste = page.getByTestId('postfachgruppen')
  test.skip((await leiste.count()) === 0, 'Diese Daten haben keine zwei Postfachgruppen.')
  const reiter = leiste.locator('[data-gruppe]')
  const vorher = await reiter.evaluateAll((r) => r.map((e) => e.getAttribute('data-gruppe')))
  test.skip(vorher.length < 2, 'Zum Ziehen braucht es zwei Gruppen.')

  try {
    const gespeichert = page.waitForResponse((r) => r.url().includes('/api/auth/ich/gruppen'))
    await reiter.nth(vorher.length - 1).dragTo(reiter.nth(0))
    expect((await gespeichert).status()).toBe(200)
    const erwartet = [vorher[vorher.length - 1], ...vorher.slice(0, -1)]
    await expect.poll(() => reiter.evaluateAll((r) => r.map((e) => e.getAttribute('data-gruppe')))).toEqual(erwartet)

    // Nach dem Neuladen kommt sie vom Server, nicht aus dem Browser.
    await page.reload()
    await expect.poll(() => reiter.evaluateAll((r) => r.map((e) => e.getAttribute('data-gruppe'))), {
      timeout: 15_000,
    }).toEqual(erwartet)
    // „Alle" bleibt vorn und lässt sich nicht ziehen.
    await expect(leiste.getByRole('tab').first()).toHaveText(/^Alle/)
    await expect(leiste.locator('[draggable="true"]').first()).toHaveAttribute('data-gruppe', erwartet[0] ?? '')
  } finally {
    await page.evaluate(() =>
      fetch('/api/auth/ich/gruppen', {
        method: 'PUT',
        credentials: 'include',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ reihenfolge: [] }),
      }),
    )
  }
})

/* „Postfach bearbeiten“ sucht beim Öffnen nicht nach dem Anbieter (bis 20.12.2026 tat es das sofort, weil die Adresse
   vorbelegt ist: Sie ging an den Webserver ihrer Domäne, und ein Fund überschrieb die eingetragenen Serverdaten). Erst
   eine geänderte Adresse sucht. Die Suche wird abgefangen und erfunden beantwortet, nichts geht ins Netz; die Uhr der
   Seite läuft von Hand über die halbe Sekunde Ruhe vor der Suche. */
const ERFUNDEN = {
  gefunden: true,
  quelle: 'autoconfig',
  anbietername: 'Probe',
  app_passwort_noetig: false,
  app_passwort_wo: '',
  imap: { server: 'imap.pw2-probe.example.org', port: 993, sicherheit: 'ssl', benutzer: 'pw2-probe@example.org' },
  smtp: { server: 'smtp.pw2-probe.example.org', port: 465, sicherheit: 'ssl', benutzer: 'pw2-probe@example.org' },
}

test('Postfach bearbeiten sucht beim Öffnen nicht, erst wenn sich die Adresse ändert', async ({ page }) => {
  const gesucht: unknown[] = []
  await page.route('**/api/konten/vorschlag', async (weg) => {
    gesucht.push(weg.request().postDataJSON())
    await weg.fulfill({ json: ERFUNDEN })
  })
  await page.clock.install()
  await anmelden(page)
  const konto = ((await (await page.request.get('/api/konten')).json()) as Array<Record<string, string | number>>).find(
    (k) => k.anzeigename === TESTPOSTFACH,
  )
  expect(konto, 'Das Testpostfach fehlt.').toBeTruthy()
  await zuEinstellungen(page, 'Postfächer')
  const kachel = page
    .locator('section')
    .filter({ hasText: String(konto!.adresse) })
    .filter({ has: page.getByRole('button', { name: 'Bearbeiten' }) })
    .filter({ hasNot: page.locator('section') })
  const fenster = page.getByRole('dialog').filter({ hasText: 'Postfach bearbeiten' })

  await kachel.getByRole('button', { name: 'Bearbeiten' }).click()
  await expect(fenster).toBeVisible()
  await expect(fenster.getByLabel('E-Mail-Adresse')).toHaveValue(String(konto!.adresse))
  await page.clock.runFor(2_000)
  await fenster.getByRole('button', { name: 'Serverdaten anzeigen' }).click()
  /* Die Serverdaten stehen, wie sie gespeichert sind: zuerst der Posteingang, dann der Postausgang. */
  const server = fenster.getByRole('textbox', { name: 'Server', exact: true })
  const port = fenster.getByRole('textbox', { name: 'Port', exact: true })
  const benutzer = fenster.getByRole('textbox', { name: 'Benutzername', exact: true })
  await expect(server.nth(0)).toHaveValue(String(konto!.imap_server))
  await expect(server.nth(1)).toHaveValue(String(konto!.smtp_server))
  await expect(port.nth(0)).toHaveValue(String(konto!.imap_port))
  await expect(port.nth(1)).toHaveValue(String(konto!.smtp_port))
  await expect(benutzer.nth(0)).toHaveValue(String(konto!.imap_benutzer))
  await expect(benutzer.nth(1)).toHaveValue(String(konto!.smtp_benutzer))
  expect(gesucht, 'Beim Öffnen wurde nach dem Anbieter gesucht.').toEqual([])

  // Nichts angefasst: Escape schließt ohne „Änderungen verwerfen?“.
  await page.keyboard.press('Escape')
  await expect(fenster).toHaveCount(0)
  await expect(page.getByRole('dialog').filter({ hasText: 'Änderungen verwerfen?' })).toHaveCount(0)

  await kachel.getByRole('button', { name: 'Bearbeiten' }).click()
  await expect(fenster).toBeVisible()
  await fenster.getByLabel('E-Mail-Adresse').fill('pw2-probe@example.org')
  await page.clock.runFor(2_000)
  await expect.poll(() => gesucht).toEqual([{ adresse: 'pw2-probe@example.org' }])
  if (await fenster.getByRole('button', { name: 'Serverdaten anzeigen' }).isVisible()) {
    await fenster.getByRole('button', { name: 'Serverdaten anzeigen' }).click()
  }
  await expect(server.nth(0)).toHaveValue('imap.pw2-probe.example.org')

  // Gespeichert wird nichts.
  await page.keyboard.press('Escape')
  const frage = page.getByRole('dialog').filter({ hasText: 'Änderungen verwerfen?' })
  await expect(frage).toBeVisible()
  await frage.getByRole('button', { name: 'Verwerfen' }).click()
  await expect(fenster).toHaveCount(0)
  const nachher = ((await (await page.request.get('/api/konten')).json()) as Array<Record<string, string | number>>).find(
    (k) => k.id === konto!.id,
  )
  expect([nachher?.adresse, nachher?.imap_server]).toEqual([konto!.adresse, konto!.imap_server])
})
