/* Todo-Apps: Reiter, Fenster beim Umwandeln, Liste, Link zurück zur Mail.
 *
 * ⚠️ **Todoist wird vorgespielt**, an nexmails eigenen Adressen. Kein Lauf soll
 * ein echtes Todoist anfassen oder in `data-dev` Aufgaben hinterlassen. Was
 * der Server mit Todoist tut, prüft `test_todoist.py`; hier geht es darum, was
 * der Mensch sieht und was die Oberfläche dabei schickt.
 *
 * Einzeln ausführbar:
 *   npx playwright test tests/todoapps.spec.ts --reporter=line
 */
import { expect, test } from '@playwright/test'
import type { Page, Request } from '@playwright/test'
import { anmelden, bereich, jederKnopfHatEinenNamen, keineRohenSchluessel, postfach, zuEinstellungen, zurAnsicht } from './hilfen'

test.beforeEach(({ page: _page }, info) => {
  test.skip(info.project.name === 'schmal', 'Die Todo-Apps werden breit geprüft.')
})

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

const VERBINDUNG = {
  id: 'v1',
  art: 'todoist',
  name: '',
  fehler: '',
  angelegt: '2026-11-02T10:00:00Z',
  zuletzt_abgeglichen: null,
}
const LISTEN = [
  {
    verbindung_id: 'v1',
    art: 'todoist',
    name: '',
    fehler: '',
    listen: [
      { ziel: 'v1:p-eingang', name: 'Inbox' },
      { ziel: 'v1:p-arbeit', name: 'Arbeit' },
    ],
  },
]

function zeile(mehr: Record<string, unknown> = {}) {
  return {
    id: 901,
    nachricht_id: null,
    konto_id: '',
    betreff: 'Angebot schicken',
    von_name: 'Wer Auch Immer',
    von_adresse: 'wer@example.com',
    mail_datum: null,
    erledigt: null,
    faellig: '2026-11-05T00:00:00Z',
    verwaist: false,
    fern_art: 'todoist',
    fern_url: 'https://app.todoist.com/app/task/t1',
    fern_liste: 'Todoist › Arbeit',
    fern_geloescht: false,
    fern_verbunden: true,
    ...mehr,
  }
}

interface Spiel {
  angelegt: Array<Record<string, unknown>>
  einfach: number
}

async function vorspielen(
  page: Page,
  { verbunden = true, schonDa = false }: { verbunden?: boolean; schonDa?: boolean } = {},
): Promise<Spiel> {
  const spiel: Spiel = { angelegt: [], einfach: 0 }
  await page.route('**/api/aufgabenziele', (route) =>
    route.fulfill({
      json: { standard: verbunden ? 'v1:p-arbeit' : '', verbindungen: verbunden ? [VERBINDUNG] : [] },
    }),
  )
  await page.route('**/api/aufgabenziele/listen', (route) =>
    route.fulfill({ json: verbunden ? LISTEN : [] }),
  )
  await page.route('**/api/aufgaben/mit-ziel', async (route) => {
    const rumpf = route.request().postDataJSON() as Record<string, unknown>
    spiel.angelegt.push(rumpf)
    await route.fulfill({ json: { aufgabe: zeile({ betreff: rumpf.titel }), neu: !schonDa } })
  })
  await page.route(/\/api\/aufgaben$/, async (route) => {
    if (route.request().method() === 'POST') {
      spiel.einfach += 1
      await route.fulfill({ status: 201, json: zeile({ fern_art: '', fern_url: '', fern_liste: '' }) })
      return
    }
    await route.fallback()
  })
  await anmelden(page)
  return spiel
}

/** Ein Abschnitt des Reiters, an seiner Überschrift. ⚠️ Todoist, nextasks und
 * Webhook haben gleich beschriftete Felder („API-Token“, „Adresse“) und je ein
 * „Verbinden“; ohne Eingrenzung griffe ein Test das falsche. */
function abschnitt(page: Page, titel: string) {
  // Der nächste Abschnitt um die Überschrift: Seit dem Bausatz steht er in der Karte „Aufgaben“, selbst eine `section`.
  return page.getByRole('heading', { name: titel, exact: true }).locator('xpath=ancestor::section[1]')
}

async function mailMenue(page: Page) {
  const baum = postfach(page)
  await expect.poll(() => baum.getByRole('button').count(), { timeout: 15000 }).toBeGreaterThan(0)
  await baum.getByRole('button', { name: 'Posteingang' }).first().click()
  const erste = page.locator('button[draggable="true"]').first()
  await expect(erste).toBeVisible()
  await erste.click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Zu Aufgabe machen' }).click()
}

test('Ohne verbundene App bleibt es ein Klick ohne Fenster', async ({ page }) => {
  const spiel = await vorspielen(page, { verbunden: false })
  await mailMenue(page)
  await expect.poll(() => spiel.einfach).toBe(1)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(spiel.angelegt).toEqual([])
})

test('Mit verbundener App: Standardliste vorbelegt, Enter legt an', async ({ page }) => {
  const spiel = await vorspielen(page)
  await mailMenue(page)

  const fenster = page.getByRole('dialog')
  await expect(fenster).toBeVisible()
  const titel = fenster.getByLabel('Titel')
  await expect(titel).toBeFocused()
  const betreff = await titel.inputValue()
  expect(betreff.length).toBeGreaterThan(0)
  await expect(fenster.getByLabel('Liste')).toHaveValue('v1:p-arbeit')
  await jederKnopfHatEinenNamen(page)
  await keineRohenSchluessel(page)
  await page.screenshot({ path: 'test-results/todoapps-fenster.png' })

  await titel.press('Enter')
  await expect(fenster).toHaveCount(0)
  expect(spiel.angelegt).toHaveLength(1)
  const rumpf = spiel.angelegt[0]
  expect(rumpf.ziel).toBe('v1:p-arbeit')
  expect(rumpf.titel).toBe(betreff)
  expect(rumpf.faellig).toBeNull()
  expect(rumpf.liste_name).toBe('Todoist › Arbeit')
  expect(String(rumpf.adresse)).toMatch(/^http:\/\/(localhost|127\.0\.0\.1):5175/)
})

test('Die Schnellwahl setzt das Datum, die eigene Liste ist wählbar', async ({ page }) => {
  const spiel = await vorspielen(page)
  await mailMenue(page)
  const fenster = page.getByRole('dialog')
  await fenster.getByRole('button', { name: 'Morgen' }).click()
  await expect(fenster.getByRole('button', { name: 'Morgen' })).toHaveAttribute('aria-pressed', 'true')
  await fenster.getByLabel('Liste').selectOption('')
  await fenster.getByRole('button', { name: 'Anlegen' }).click()
  await expect(fenster).toHaveCount(0)

  const morgen = new Date()
  morgen.setDate(morgen.getDate() + 1)
  const erwartet = `${morgen.getFullYear()}-${String(morgen.getMonth() + 1).padStart(2, '0')}-${String(morgen.getDate()).padStart(2, '0')}`
  expect(spiel.angelegt[0].faellig).toBe(erwartet)
  expect(spiel.angelegt[0].ziel).toBe('')
})

test('Gibt es die Aufgabe schon, sagt das Fenster wo, mit Link', async ({ page }) => {
  await vorspielen(page, { schonDa: true })
  await mailMenue(page)
  await page.getByRole('dialog').getByRole('button', { name: 'Anlegen' }).click()
  const fenster = page.getByRole('dialog')
  await expect(fenster.getByText('Gibt es schon')).toBeVisible()
  await expect(fenster.getByRole('link', { name: 'In der Todo-App öffnen' })).toHaveAttribute(
    'href',
    'https://app.todoist.com/app/task/t1',
  )
  await page.screenshot({ path: 'test-results/todoapps-schon-da.png' })
})

test('Die Liste zeigt Todoist-Aufgaben mit Link und ohne Datumsfeld', async ({ page }) => {
  const abgleiche: Request[] = []
  page.on('request', (r) => {
    if (r.url().endsWith('/api/aufgaben/abgleichen')) abgleiche.push(r)
  })
  await page.route(/\/api\/aufgaben$/, (route) =>
    route.request().method() === 'GET'
      ? route.fulfill({
          json: [
            zeile(),
            zeile({ id: 902, fern_art: '', fern_url: '', fern_liste: '', betreff: 'Selbst', faellig: null }),
            zeile({ id: 903, betreff: 'Dort geloescht', fern_geloescht: true }),
          ],
        })
      : route.fallback(),
  )
  await page.route('**/api/aufgaben/abgleichen', (route) => route.fulfill({ status: 204 }))
  await anmelden(page)
  await zurAnsicht(page, 'Aufgaben')

  const app = page.locator('li').filter({ hasText: 'Angebot schicken' })
  await expect(app.getByText('Todoist › Arbeit')).toBeVisible()
  await expect(app.getByRole('link', { name: 'In der Todo-App öffnen' })).toBeVisible()
  await expect(app.getByLabel('Fällig am')).toHaveCount(0)
  await expect(app.getByRole('button', { name: /in der Todo-App bleibt sie/ })).toBeVisible()

  const weg = page.locator('li').filter({ hasText: 'Dort geloescht' })
  await expect(weg.getByText('In der Todo-App gelöscht')).toBeVisible()
  await expect(weg.getByRole('link')).toHaveCount(0)

  const eigene = page.locator('li').filter({ hasText: 'Selbst' })
  await expect(eigene.getByLabel('Fällig am')).toBeVisible()
  // Ohne Datum nur der Kalenderknopf, kein Bruchstück des Platzhalters: Mit
  // durchsichtiger Schrift sieht das Feld genauso aus wie ohne.
  const datum = eigene.getByLabel('Fällig am')
  const wieEs = await datum.screenshot()
  await datum.evaluate((feld) => { (feld as HTMLElement).style.color = 'transparent' })
  const ohneSchrift = await datum.screenshot()
  await datum.evaluate((feld) => { (feld as HTMLElement).style.color = '' })
  expect(wieEs.equals(ohneSchrift)).toBe(true)
  await expect.poll(() => abgleiche.length).toBeGreaterThan(0)
  await keineRohenSchluessel(page)
  await page.screenshot({ path: 'test-results/todoapps-liste.png' })
})

test('Der Reiter Aufgaben verbindet Todoist und nennt einen abgelehnten Token', async ({ page }) => {
  const gesendet: Array<Record<string, unknown>> = []
  let verbunden = false
  await page.route('**/api/aufgabenziele', async (route) => {
    if (route.request().method() === 'POST') {
      gesendet.push(route.request().postDataJSON())
      verbunden = true
      await route.fulfill({ status: 201, json: VERBINDUNG })
      return
    }
    await route.fulfill({
      json: {
        standard: '',
        verbindungen: verbunden ? [{ ...VERBINDUNG, fehler: 'todoist_zugang_ungueltig' }] : [],
      },
    })
  })
  await page.route('**/api/aufgabenziele/listen', (route) => route.fulfill({ json: LISTEN }))
  await anmelden(page)
  await zuEinstellungen(page)
  await bereich(page, 'Verbindungen')

  const todoist = abschnitt(page, 'Todoist verbinden')
  const token = todoist.getByLabel('API-Token')
  await expect(token).toHaveAttribute('type', 'password')
  await token.fill('probe-tok-1')
  await todoist.getByRole('button', { name: 'Verbinden' }).click()
  await expect(page.getByText('Todoist nimmt den Token nicht mehr an', { exact: false })).toBeVisible()
  expect(gesendet[0]).toMatchObject({ art: 'todoist', zugang: 'probe-tok-1' })
  // Der Token steht nach dem Verbinden nirgends mehr auf der Seite.
  await expect(token).toHaveValue('')
  await expect(page.getByLabel('Standardliste')).toBeVisible()
  await keineRohenSchluessel(page)
  await page.screenshot({ path: 'test-results/todoapps-reiter.png', fullPage: true })
})

const WEBHOOK = {
  id: 'v2',
  art: 'webhook',
  name: 'Praxis',
  fehler: '',
  angelegt: '2026-11-03T10:00:00Z',
  zuletzt_abgeglichen: null,
}

test('Ein Webhook wird verbunden, sein Geheimnis steht genau einmal da', async ({ page }) => {
  const gesendet: Array<Record<string, unknown>> = []
  let verbunden = false
  await page.route('**/api/aufgabenziele', (route) =>
    route.fulfill({ json: { standard: '', verbindungen: verbunden ? [WEBHOOK] : [] } }),
  )
  await page.route('**/api/aufgabenziele/listen', (route) =>
    route.fulfill({
      json: verbunden
        ? [{ verbindung_id: 'v2', art: 'webhook', name: 'Praxis', fehler: '', listen: [{ ziel: 'v2:webhook', name: 'praxis.example.com' }] }]
        : [],
    }),
  )
  await page.route('**/api/aufgabenziele/webhook', async (route) => {
    gesendet.push(route.request().postDataJSON())
    verbunden = true
    await route.fulfill({ status: 201, json: { verbindung: WEBHOOK, geheimnis: 'whsec_nur_ein_probegeheimnis' } })
  })
  await anmelden(page)
  await zuEinstellungen(page)
  await bereich(page, 'Verbindungen')

  // Die Beschriftung trägt den Hinweis mit, deshalb nach dem Anfang.
  const formular = abschnitt(page, 'Webhook verbinden')
  await formular.getByRole('textbox', { name: /^Adresse/ }).fill('https://praxis.example.com/hook')
  await formular.getByRole('textbox', { name: /^Name \(optional\)/ }).fill('Praxis')
  await formular.getByText('Nur senden', { exact: true }).click()
  await formular.getByRole('button', { name: 'Verbinden' }).click()

  const fenster = page.getByRole('dialog')
  await expect(fenster.getByText('Webhook verbunden')).toBeVisible()
  await expect(fenster.getByRole('textbox')).toHaveValue('whsec_nur_ein_probegeheimnis')
  expect(gesendet).toEqual([
    {
      url: 'https://praxis.example.com/hook',
      name: 'Praxis',
      geheimnis: '',
      nur_senden: true,
      mit_text: false,
    },
  ])
  await jederKnopfHatEinenNamen(page)
  await keineRohenSchluessel(page)
  await page.screenshot({ path: 'test-results/todoapps-webhook-geheimnis.png' })

  await fenster.getByRole('button', { name: 'Schließen' }).last().click()
  await expect(fenster).toHaveCount(0)
  await expect(page.getByText('whsec_nur_ein_probegeheimnis')).toHaveCount(0)
  await expect(page.getByText('Webhook · Praxis').first()).toBeVisible()
  await expect(page.getByLabel('Standardliste')).toContainText('Webhook · Praxis › praxis.example.com')
})

test('Die Einstellungen eines Webhooks: Test senden nennt den Status, gesperrter Text sagt warum', async ({ page }) => {
  const geaendert: Array<Record<string, unknown>> = []
  await page.route('**/api/aufgabenziele', (route) =>
    route.fulfill({ json: { standard: '', verbindungen: [WEBHOOK] } }),
  )
  await page.route('**/api/aufgabenziele/listen', (route) => route.fulfill({ json: [] }))
  await page.route('**/api/aufgabenziele/v2/webhook', async (route) => {
    const stand = { url: 'https://praxis.example.com/hook', nur_senden: false, mit_text: false, mailtext_erlaubt: false }
    if (route.request().method() === 'PUT') {
      const rumpf = route.request().postDataJSON() as Record<string, unknown>
      geaendert.push(rumpf)
      await route.fulfill({ json: { ...stand, ...rumpf } })
      return
    }
    await route.fulfill({ json: stand })
  })
  await page.route('**/api/aufgabenziele/v2/test', (route) =>
    route.fulfill({ status: 502, json: { detail: 'webhook_fehler', werte: { status: 401 } } }),
  )
  await anmelden(page)
  await zuEinstellungen(page)
  await bereich(page, 'Verbindungen')
  await page.getByRole('button', { name: 'Einstellungen' }).last().click()

  await expect(page.getByText('nicht freigegeben', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Test senden' }).click()
  await expect(page.getByRole('alert')).toContainText('HTTP 401')

  // Ein Schalter speichert sofort, mit der gespeicherten Adresse, nicht mit
  // einer halb getippten.
  await page.getByRole('textbox', { name: /^Adresse/ }).first().fill('https://halb')
  await page.getByText('Nur senden', { exact: true }).first().click()
  await expect.poll(() => geaendert.length).toBe(1)
  expect(geaendert[0]).toEqual({ url: 'https://praxis.example.com/hook', nur_senden: true, mit_text: false })
  await keineRohenSchluessel(page)
  await page.screenshot({ path: 'test-results/todoapps-webhook-einstellungen.png', fullPage: true })
})

test('Der Link aus Todoist öffnet die Mail über ihre Message-ID', async ({ page }) => {
  const gefragt: string[] = []
  await anmelden(page)
  // Eine echte Mail aus dem Testpostfach, über die Liste des Posteingangs.
  const baum = postfach(page)
  await expect.poll(() => baum.getByRole('button').count(), { timeout: 15000 }).toBeGreaterThan(0)
  await baum.getByRole('button', { name: 'Posteingang' }).first().click()
  const erste = page.locator('button[draggable="true"]').first()
  await expect(erste).toBeVisible()
  const antwort = page.waitForResponse(/\/api\/nachrichten\/\d+$/)
  await erste.click()
  const mail = (await (await antwort).json()) as { id: number; betreff: string }

  await page.route('**/api/aufgaben/mail?**', (route) => {
    gefragt.push(new URL(route.request().url()).searchParams.get('message_id') ?? '')
    return route.fulfill({ json: { nachricht_id: mail.id } })
  })
  await page.goto('/?mail=%3Cprobe%40example.com%3E')
  await expect(page.locator('article iframe')).toBeVisible()
  // ⚠️ Im Entwicklungsmodus läuft der Effekt zweimal (StrictMode); gefragt
  // wird also mindestens einmal, und immer nach genau dieser Kennung.
  expect(gefragt.length).toBeGreaterThan(0)
  expect(new Set(gefragt)).toEqual(new Set(['<probe@example.com>']))
  // Die Mail selbst steht da, nicht die Startseite mit Ordnern.
  await expect(page.locator('article').getByText(mail.betreff, { exact: true }).first()).toBeVisible()
  await expect(postfach(page)).toHaveCount(0)
  await page.screenshot({ path: 'test-results/todoapps-link.png' })
})

const NEXTASKS = {
  id: 'v3',
  art: 'nextasks',
  name: '',
  fehler: '',
  angelegt: '2026-11-07T10:00:00Z',
  zuletzt_abgeglichen: null,
}
const NEXTASKS_LISTEN = [
  {
    verbindung_id: 'v3',
    art: 'nextasks',
    name: '',
    fehler: '',
    listen: [
      { ziel: 'v3:l-einkauf', name: 'Familie › Einkauf' },
      { ziel: 'v3:l-einkauf/s-markt', name: 'Familie › Einkauf › Markt' },
    ],
  },
]

/** nextasks steht seit dem 24.11.2026 in seiner Karte oben unter „Verbindungen"
 *  und klappt dort auf (MAIL-1, Befund 1).
 *
 *  ⚠️ **Seit verbinden 0.1.8 ist es die Karte des Bausteins** (`vendor/nexverbinden`, ConnectionCard): „Mit nextasks
 *  verbinden" und, nur für den Betreiber, „Von Hand verbinden". nexmails Formular (Adresse und Schlüssel, bei einer
 *  bestehenden Verbindung zum Erneuern) steht erst hinter „Von Hand verbinden"; die Verbindung selbst mit Listenwahl,
 *  Standardliste und „Trennen" steht offen in der Karte. */
async function nextasksKarte(page: Page) {
  await page.getByRole('region', { name: 'nextasks' }).getByRole('button', { name: /nextasks/ }).first().click()
}

async function vonHand(page: Page) {
  await page.getByRole('region', { name: 'nextasks' }).getByRole('button', { name: 'Von Hand verbinden' }).click()
}

test('nextasks wird mit Adresse und Token verbunden, ein Lese-Token sagt warum', async ({ page }) => {
  const gesendet: Array<Record<string, unknown>> = []
  let verbunden = false
  await page.route('**/api/aufgabenziele', (route) =>
    route.fulfill({ json: { standard: '', verbindungen: verbunden ? [NEXTASKS] : [] } }),
  )
  await page.route('**/api/aufgabenziele/listen', (route) =>
    route.fulfill({ json: verbunden ? NEXTASKS_LISTEN : [] }),
  )
  await page.route('**/api/aufgabenziele/nextasks', async (route) => {
    gesendet.push(route.request().postDataJSON())
    if (gesendet.length === 1) {
      await route.fulfill({ status: 409, json: { detail: 'nextasks_nur_lesen' } })
      return
    }
    verbunden = true
    await route.fulfill({ status: 201, json: NEXTASKS })
  })
  await page.route('**/api/aufgabenziele/v3/nextasks', (route) =>
    route.fulfill({ json: { url: 'https://tasks.example.com' } }),
  )
  await anmelden(page)
  await zuEinstellungen(page)
  await bereich(page, 'Verbindungen')
  await nextasksKarte(page)

  const formular = page.getByRole('region', { name: 'nextasks' })
  await expect(formular.getByRole('button', { name: 'Mit nextasks verbinden' })).toBeVisible()
  await expect(formular.getByLabel('API-Schlüssel')).toHaveCount(0)
  await vonHand(page)
  const token = formular.getByLabel('API-Schlüssel')
  await expect(token).toHaveAttribute('type', 'password')
  await formular.getByRole('textbox', { name: /^Adresse/ }).fill('https://tasks.example.com')
  await token.fill('lese-tok')
  await formular.getByRole('button', { name: 'Verbinden', exact: true }).click()
  // ⚠️ 409 meldet nicht aus nexmail ab, der Grund steht am Formular.
  await expect(formular.getByRole('alert')).toContainText('nur lesen')
  await expect(token).toHaveValue('lese-tok')

  await token.fill('probe-tok-1')
  await formular.getByRole('button', { name: 'Verbinden', exact: true }).click()
  await expect.poll(() => gesendet.length).toBe(2)
  expect(gesendet[1]).toEqual({ url: 'https://tasks.example.com', token: 'probe-tok-1', name: '' })

  // Verbunden: Statuszeile mit Adresse, darunter die Standardliste, unten „Trennen"; der Schlüssel wird unter
  // „Von Hand verbinden" erneuert, dort steht jetzt das Formular zum Erneuern mit der Adresse.
  const verbindung = formular.locator('li').filter({ hasText: 'tasks.example.com' })
  await expect(verbindung.getByText('verbunden', { exact: true })).toBeVisible()
  await expect(page.getByLabel('Standardliste')).toContainText('nextasks › Familie › Einkauf › Markt')
  const trennen = verbindung.getByRole('button', { name: 'Trennen', exact: true })
  const [b, liste] = await Promise.all([trennen.boundingBox(), page.getByLabel('Standardliste').boundingBox()])
  expect(b!.y).toBeGreaterThan(liste!.y)
  await expect(formular.getByRole('button', { name: 'Verbinden', exact: true })).toHaveCount(0)
  await expect(formular.getByRole('textbox', { name: /^Adresse/ })).toHaveValue('https://tasks.example.com')
  await expect(formular.getByLabel('API-Schlüssel')).toHaveValue('')
  await jederKnopfHatEinenNamen(page)
  await keineRohenSchluessel(page)
  await page.screenshot({ path: 'test-results/todoapps-nextasks.png', fullPage: true })
})

test('Schlüssel ändern hält nextasks verbunden und zeigt das alte nie', async ({ page }) => {
  const geaendert: Array<Record<string, unknown>> = []
  await page.route('**/api/aufgabenziele', (route) =>
    route.fulfill({
      json: {
        standard: '',
        verbindungen: [{ ...NEXTASKS, fehler: geaendert.length ? '' : 'nextasks_zugang_ungueltig' }],
      },
    }),
  )
  await page.route('**/api/aufgabenziele/listen', (route) => route.fulfill({ json: NEXTASKS_LISTEN }))
  await page.route('**/api/aufgabenziele/v3/nextasks', async (route) => {
    if (route.request().method() === 'PUT') {
      geaendert.push(route.request().postDataJSON())
      await route.fulfill({ json: NEXTASKS })
      return
    }
    await route.fulfill({ json: { url: 'https://tasks.example.com' } })
  })
  await anmelden(page)
  await zuEinstellungen(page)
  await bereich(page, 'Verbindungen')
  await nextasksKarte(page)

  const verbindung = page.getByRole('region', { name: 'nextasks' })
  await expect(verbindung.getByText('nextasks nimmt den Schlüssel nicht mehr an', { exact: false })).toBeVisible()
  await expect(verbindung.getByText('Zugang abgelehnt', { exact: true })).toBeVisible()
  // Der Schlüssel wird seit der Karte des Bausteins unter „Von Hand verbinden" erneuert.
  await vonHand(page)
  await expect(verbindung.getByRole('textbox', { name: /^Adresse/ })).toHaveValue('https://tasks.example.com')
  const token = verbindung.getByLabel('API-Schlüssel').first()
  await expect(token).toHaveValue('')
  await token.fill('probe-tok-2')
  await verbindung.getByRole('button', { name: 'Speichern' }).click()

  await expect.poll(() => geaendert.length).toBe(1)
  expect(geaendert[0]).toEqual({ url: 'https://tasks.example.com', token: 'probe-tok-2' })
  await expect(verbindung.getByText('verbunden', { exact: true })).toBeVisible()
  await expect(verbindung.getByText('Zugang abgelehnt', { exact: true })).toHaveCount(0)
  await keineRohenSchluessel(page)
})
