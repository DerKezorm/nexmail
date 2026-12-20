/* Die Kontakte am Telefon: zwei Ebenen wie die Mail. Der offene Kontakt
 * ersetzt die Liste, oben steht der Rückweg; zurück steht die Liste wieder da.
 *
 * Nur im Projekt „schmal": Breit stehen Liste und Kontakt nebeneinander.
 *
 * ⚠️ Bis zum 20.12.2026 blieb die Liste auch schmal 320 px breit, und die
 * Maske daneben war rund 80 px schmal: kein Feld ließ sich lesen.
 *
 * ⚠️ **Jeder Test räumt hinter sich auf**: Der Kontakt landet in nexmails
 * eigener Datenbank und wird über die Adresse wieder entfernt.
 */
import { expect, test, type Page } from '@playwright/test'
import { anmelden, serverabsagen, zurAnsicht } from './hilfen'

test.describe.configure({ mode: 'serial' })

/** Ein Name, den kein echter Kontakt trägt. */
const VORNAME = 'ZZ-Telefonprobe'
const NACHNAME = 'Kontakt'

test.beforeEach(async ({ page }, info) => {
  test.skip(info.project.name !== 'schmal', 'Die zwei Ebenen der Kontakte gibt es nur schmal.')
  await anmelden(page)
  await aufraeumen(page)
})

test.afterEach(async ({ page }, info) => {
  if (info.project.name !== 'schmal') return
  await aufraeumen(page)
})

test('Ein Kontakt öffnet sich über die ganze Breite, speichert und führt zurück zur Liste', async ({ page }) => {
  const absagen = serverabsagen(page)
  const status = await page.evaluate(
    async ([vorname, nachname]) =>
      (
        await fetch('/api/kontakte', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ vorname, nachname, adresse: 'telefonprobe@example.org' }),
        })
      ).status,
    [VORNAME, NACHNAME],
  )
  expect(status).toBe(201)

  await zurAnsicht(page, 'Kontakte')
  const zeile = page.getByRole('button', { name: new RegExp(`${VORNAME} ${NACHNAME}`) })
  await expect(zeile).toBeVisible()
  await zeile.click()

  /* Die Liste ist weg, der Rückweg da, und die Maske nimmt die Breite. */
  const zurueck = page.getByRole('button', { name: 'Zurück', exact: true })
  await expect(zurueck).toBeVisible()
  await expect(zeile).toHaveCount(0)
  const feld = page.getByLabel('Spitzname')
  const breite = (await feld.boundingBox())?.width ?? 0
  expect(breite, 'Das Feld ist schmaler als die halbe Seite.').toBeGreaterThan((page.viewportSize()?.width ?? 0) / 2)

  await feld.fill('ZZ-Probe')
  const antwort = page.waitForResponse(
    (r) => /\/api\/kontakte\/[^/]+$/.test(new URL(r.url()).pathname) && ['PUT', 'PATCH'].includes(r.request().method()),
  )
  await page.getByRole('button', { name: 'Speichern', exact: true }).click()
  expect((await antwort).ok()).toBe(true)

  await zurueck.click()
  await expect(zurueck).toHaveCount(0)
  await expect(zeile).toBeVisible()
  await absagen.pruefen()

  /* Gespeichert heißt: beim Wiederöffnen steht es da. */
  await zeile.click()
  await expect(page.getByLabel('Spitzname')).toHaveValue('ZZ-Probe')
})

async function aufraeumen(page: Page) {
  await page.evaluate(async (vorname) => {
    const liste = (await (await fetch('/api/kontakte', { credentials: 'include' })).json()) as Array<{
      id: string
      vorname?: string
      name?: string
    }>
    for (const k of liste) {
      if ((k.vorname || k.name || '').startsWith(vorname)) {
        await fetch(`/api/kontakte/${k.id}`, { method: 'DELETE', credentials: 'include' })
      }
    }
  }, VORNAME)
}
