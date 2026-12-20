/* Die Rückfragen vor dem, was sich nicht zurücknehmen lässt — bis zur Wirkung durchgetragen.
 *
 * Je Rückfrage zwei Wege: „Abbrechen“ lässt alles, wie es war (am Server nachgesehen, nicht an der Oberfläche), und
 * „Bestätigen“ wirkt (gewartet wird auf die Antwort des Servers, nie auf die Uhr). Auf dem offenen Fenster stehen
 * keine namenlosen Knöpfe und keine rohen Schlüssel.
 *
 * ⚠️ **Nichts Fremdes geht verloren.** Gelöscht wird nur, was der Test selbst angelegt hat: eine Mail mit dem Betreff
 * `PW2-…` (als Entwurf abgelegt, dann in den Papierkorb gelegt) und ein Wegwerf-Benutzer `pw2-…`. Vor „Ordner leeren“
 * wird der vorhandene Papierkorb von Test2 in einen eigenen Ordner geparkt und danach zurückgelegt. Ein Postfach lässt
 * sich ohne fremdes Kennwort nicht anlegen; „Postfach entfernen“ geht deshalb bis zur Rückfrage, und das Bestätigen
 * wird abgefangen, bevor es den Server erreicht.
 */
import { expect, test, type Page } from '@playwright/test'
import {
  TESTPOSTFACH,
  anmelden,
  jederKnopfHatEinenNamen,
  keineRohenSchluessel,
  postfach,
  serverabsagen,
  zuEinstellungen,
} from './hilfen'

test.describe.configure({ mode: 'serial' })

/** Das Postfach für „Ordner leeren“: Test1 tragen die anderen Tests, Test2 braucht keiner. */
const LEERPOSTFACH = 'Test2'
const PARKORDNER = 'PW2-Parkplatz'
const PASSWORT = process.env.NEXMAIL_TEST_PASS ?? ''

interface Konto {
  id: string
  anzeigename: string
  adresse: string
}
interface Ordner {
  id: number
  name: string
  rolle: string
}
interface Zeile {
  id: number
  betreff: string
}

test.beforeEach(async ({ page }) => {
  await anmelden(page)
  await aufraeumen(page)
})

test.afterEach(async ({ page }) => {
  await aufraeumen(page)
})

/* --- Eine einzelne Mail im Papierkorb ----------------------------------- */

test('Löschen im Papierkorb fragt: Abbrechen lässt die Mail liegen, Bestätigen löscht sie endgültig', async ({ page }, info) => {
  const absagen = serverabsagen(page)
  const betreff = `PW2-Endgueltig-${info.project.name}`
  const { kontoId, papierkorb, id } = await mailImPapierkorb(page, TESTPOSTFACH, betreff)

  await ordnerOeffnen(page, TESTPOSTFACH, 'Papierkorb')
  const zeile = page.locator('button[draggable="true"]').filter({ hasText: betreff })
  await expect(zeile).toBeVisible({ timeout: 15_000 })
  await zeile.click()

  /* Der Knopf im Kopf der offenen Mail, breit wie schmal derselbe. */
  const frage = page.getByRole('dialog').filter({ hasText: 'Endgültig löschen?' })
  const endgueltig: string[] = []
  page.on('request', (r) => {
    if (r.url().includes('/api/nachrichten/endgueltig') || r.url().includes('/api/nachrichten/loeschen')) endgueltig.push(r.url())
  })
  await page.getByRole('button', { name: 'Löschen', exact: true }).first().click()
  await expect(frage).toBeVisible()
  await expect(frage).toContainText('auch auf dem Server')
  await jederKnopfHatEinenNamen(page)
  await keineRohenSchluessel(page)

  await frage.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(frage).toHaveCount(0)
  expect(endgueltig, 'Abbrechen hat trotzdem etwas an den Server geschickt.').toEqual([])
  expect((await nachrichtenIn(page, papierkorb)).map((n) => n.id), 'Nach „Abbrechen“ fehlt die Mail am Server.').toContain(id)
  /* Die Mail bleibt offen (schmal deckt sie die Liste ab). */
  await expect(page.getByRole('heading', { level: 1, name: betreff })).toBeVisible()

  await page.getByRole('button', { name: 'Löschen', exact: true }).first().click()
  await expect(frage).toBeVisible()
  const antwort = page.waitForResponse((r) => r.url().includes('/api/nachrichten/endgueltig') && r.request().method() === 'POST')
  await frage.getByRole('button', { name: 'Endgültig löschen' }).click()
  const r = await antwort
  expect(r.status()).toBe(200)
  expect(((await r.json()) as { bewegt: number }).bewegt).toBe(1)
  expect(r.request().postDataJSON()).toEqual({ ids: [id] })

  /* Am Server weg, nicht nur aus der Liste, und nicht in einen anderen Ordner gewandert. */
  await expect.poll(async () => (await nachrichtenIn(page, papierkorb)).map((n) => n.id)).not.toContain(id)
  expect(await suchen(page, kontoId, betreff)).toEqual([])
  await expect(zeile).toHaveCount(0)
  await expect(page.getByRole('heading', { level: 1, name: betreff })).toHaveCount(0)
  await absagen.pruefen()
})

/* --- Papierkorb leeren --------------------------------------------------- */

test('Papierkorb leeren fragt: Abbrechen lässt alles liegen, Bestätigen leert ihn', async ({ page }, info) => {
  const absagen = serverabsagen(page)
  const konto = await kontoNamens(page, LEERPOSTFACH)
  const ordner = await ordnerVon(page, konto.id)
  const papierkorb = rolle(ordner, 'papierkorb')

  /* Was schon im Papierkorb liegt, gehört dem Ausgangsbestand: erst parken. */
  const park = await ordnerAnlegen(page, konto.id, PARKORDNER)
  const vorher = await nachrichtenIn(page, papierkorb.id)
  if (vorher.length) await verschieben(page, vorher.map((n) => n.id), park.id)
  await bisZahl(page, park.id, vorher.length)
  await bisZahl(page, papierkorb.id, 0)
  try {
    const betreff = `PW2-Leeren-${info.project.name}`
    const { id } = await mailImPapierkorb(page, LEERPOSTFACH, betreff)
    expect((await nachrichtenIn(page, papierkorb.id)).map((n) => n.id)).toEqual([id])

    const menue = await ordnermenue(page, LEERPOSTFACH, 'Papierkorb')
    const geleert: string[] = []
    page.on('request', (r) => {
      if (r.url().includes('/leeren')) geleert.push(r.url())
    })
    await menue.getByRole('menuitem', { name: 'Ordner leeren' }).click()
    const frage = page.getByRole('dialog').filter({ hasText: 'endgültig leeren?' })
    await expect(frage).toBeVisible()
    await expect(frage).toContainText('„Papierkorb" endgültig leeren?')
    await jederKnopfHatEinenNamen(page)
    await keineRohenSchluessel(page)

    await frage.getByRole('button', { name: 'Abbrechen' }).click()
    await expect(frage).toHaveCount(0)
    expect(geleert, 'Abbrechen hat trotzdem geleert.').toEqual([])
    expect((await nachrichtenIn(page, papierkorb.id)).map((n) => n.id), 'Nach „Abbrechen“ ist der Papierkorb leer.').toEqual([id])

    const menue2 = await ordnermenue(page, LEERPOSTFACH, 'Papierkorb')
    await menue2.getByRole('menuitem', { name: 'Ordner leeren' }).click()
    await expect(frage).toBeVisible()
    const antwort = page.waitForResponse((r) => r.url().endsWith(`/api/nachrichten/ordner/${papierkorb.id}/leeren`))
    await frage.getByRole('button', { name: 'Ordner leeren' }).click()
    const r = await antwort
    expect(r.status()).toBe(200)
    expect(((await r.json()) as { bewegt: number }).bewegt).toBe(1)
    await bisZahl(page, papierkorb.id, 0)
    expect(await suchen(page, konto.id, betreff)).toEqual([])
    await absagen.pruefen()
  } finally {
    await zurueckAusDemPark(page, konto.id, park.id, papierkorb.id, vorher.length)
    expect((await nachrichtenIn(page, papierkorb.id)).map((n) => n.betreff).sort(), 'Der Papierkorb ist nicht wie vorher.').toEqual(
      vorher.map((n) => n.betreff).sort(),
    )
  }
})

/* --- Postfach entfernen -------------------------------------------------- */

test('Postfach entfernen nennt, was mitgeht; Abbrechen lässt es stehen, Bestätigen schickt genau dieses weg', async ({ page }) => {
  const absagen = serverabsagen(page)
  const konto = await kontoNamens(page, TESTPOSTFACH)
  const umfang = (await (await page.request.get(`/api/konten/${konto.id}/umfang`)).json()) as {
    nachrichten: number
    ordner: number
  }
  expect(umfang.nachrichten, 'Test1 ist leer, die Liste in der Rückfrage hätte nichts zu nennen.').toBeGreaterThan(0)

  await zuEinstellungen(page, 'Postfächer')
  /* Die Kachel ist der innerste Abschnitt mit der Adresse (die Seite selbst ist auch einer). */
  const kachel = page
    .locator('section')
    .filter({ hasText: konto.adresse })
    .filter({ has: page.getByRole('button', { name: 'Entfernen' }) })
    .filter({ hasNot: page.locator('section') })
  await expect(kachel).toHaveCount(1)
  const frage = page.getByRole('dialog').filter({ hasText: 'Aus nexmail verschwinden damit' })

  const entfernt: string[] = []
  page.on('request', (r) => {
    if (r.method() === 'DELETE' && r.url().includes('/api/konten/')) entfernt.push(r.url())
  })
  await kachel.getByRole('button', { name: 'Entfernen' }).click()
  await expect(frage).toBeVisible()
  await expect(frage).toContainText(`Postfach „${konto.anzeigename}“ entfernen?`)
  const zeilen = frage.getByRole('listitem')
  await expect(zeilen.filter({ hasText: `${umfang.nachrichten} Nachrichten (die Kopien` })).toHaveCount(1)
  await expect(zeilen.filter({ hasText: `${umfang.ordner} Ordner (beim Mailserver` })).toHaveCount(1)
  await jederKnopfHatEinenNamen(page)
  await keineRohenSchluessel(page)

  await frage.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(frage).toHaveCount(0)
  expect(entfernt, 'Abbrechen hat trotzdem entfernt.').toEqual([])
  expect((await konten(page)).map((k) => k.id), 'Nach „Abbrechen“ fehlt das Postfach am Server.').toContain(konto.id)
  await expect(kachel).toHaveCount(1)

  /* Bestätigen: Die Anfrage wird abgefangen (Test1 tragen die anderen Tests), geprüft wird, dass genau dieses Postfach
     ohne Kalender gemeint ist und die Oberfläche danach neu lädt. */
  const geloescht: string[] = []
  await page.route(`**/api/konten/${konto.id}*`, async (weg) => {
    if (weg.request().method() !== 'DELETE') return weg.fallback()
    geloescht.push(new URL(weg.request().url()).pathname + new URL(weg.request().url()).search)
    await weg.fulfill({ status: 204, body: '' })
  })
  await kachel.getByRole('button', { name: 'Entfernen' }).click()
  await expect(frage).toBeVisible()
  const neu = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/konten' && r.request().method() === 'GET')
  await frage.getByRole('button', { name: 'Postfach entfernen' }).click()
  await neu
  expect(geloescht).toEqual([`/api/konten/${konto.id}`])
  await expect(frage).toHaveCount(0)
  await page.unrouteAll({ behavior: 'wait' })
  expect((await konten(page)).map((k) => k.id)).toContain(konto.id)
  await absagen.pruefen()
})

/* --- Einen Benutzer löschen ---------------------------------------------- */

test('Konto löschen fragt nach dem Passwort: Abbrechen lässt den Benutzer, Bestätigen löscht ihn', async ({ page, playwright }, info) => {
  expect(PASSWORT, 'NEXMAIL_TEST_PASS fehlt (tests/.zugang).').not.toBe('')
  const absagen = serverabsagen(page)
  const name = `pw2-wegwerf-${info.project.name}-${Date.now().toString(36)}`
  const id = await wegwerfBenutzer(page, playwright, name)

  await zuEinstellungen(page, 'Konten')
  const zeile = page.getByTestId(`konto-${name}`)
  await expect(zeile).toBeVisible({ timeout: 10_000 })
  await zeile.getByRole('button', { name: /verwalten$/ }).click()
  const fenster = page.getByRole('dialog').filter({ has: page.getByRole('heading', { name: /verwalten$/ }) })
  await expect(fenster).toBeVisible()
  await fenster.getByRole('button', { name: 'Konto löschen' }).click()
  const frage = page.getByTestId('verwalten-frage')
  await expect(frage).toBeVisible()
  await expect(frage.getByTestId('entfernen-zahlen')).toContainText('Mailserver')
  const loeschen = frage.getByRole('button', { name: 'Konto löschen' })
  await expect(loeschen, 'Ohne Passwort lässt sich löschen.').toBeDisabled()
  await jederKnopfHatEinenNamen(page)
  await keineRohenSchluessel(page)

  const gesendet: string[] = []
  page.on('request', (r) => {
    if (r.method() === 'DELETE' && r.url().includes(`/api/benutzer/${id}`)) gesendet.push(r.url())
  })
  await frage.locator('input[type="password"]').fill(PASSWORT)
  await frage.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(frage).toHaveCount(0)
  expect(gesendet, 'Abbrechen hat trotzdem gelöscht.').toEqual([])
  expect((await benutzer(page, id))?.geloescht_am ?? null, 'Nach „Abbrechen“ ist der Benutzer gelöscht.').toBeNull()

  /* Abbrechen schließt nur die Rückfrage; das Fenster „verwalten“ steht noch, sonst wieder öffnen. */
  if (!(await fenster.isVisible())) await zeile.getByRole('button', { name: /verwalten$/ }).click()
  await fenster.getByRole('button', { name: 'Konto löschen' }).click()
  await expect(frage).toBeVisible()
  await frage.locator('input[type="password"]').fill(PASSWORT)
  const antwort = page.waitForResponse((r) => r.request().method() === 'DELETE' && r.url().includes(`/api/benutzer/${id}`))
  await frage.getByRole('button', { name: 'Konto löschen' }).click()
  expect((await antwort).status()).toBe(204)
  /* Gelöscht heißt seit konten 1.1.0: 30 Tage zurückholbar, angemeldet wird nicht mehr. */
  expect((await benutzer(page, id))?.geloescht_am ?? null, 'Bestätigt, aber am Server nicht gelöscht.').not.toBeNull()
  await absagen.pruefen()
})

/* --- Hilfen -------------------------------------------------------------- */

async function konten(page: Page): Promise<Konto[]> {
  const r = await page.request.get('/api/konten')
  expect(r.status()).toBe(200)
  return (await r.json()) as Konto[]
}

async function kontoNamens(page: Page, name: string): Promise<Konto> {
  const konto = (await konten(page)).find((k) => k.anzeigename === name)
  expect(konto, `Das Postfach ${name} fehlt.`).toBeTruthy()
  return konto as Konto
}

async function ordnerVon(page: Page, kontoId: string): Promise<Ordner[]> {
  const r = await page.request.get(`/api/konten/${kontoId}/ordner`)
  expect(r.status()).toBe(200)
  return (await r.json()) as Ordner[]
}

function rolle(ordner: Ordner[], name: string): Ordner {
  const o = ordner.find((x) => x.rolle === name)
  expect(o, `Kein Ordner mit der Rolle ${name}.`).toBeTruthy()
  return o as Ordner
}

async function nachrichtenIn(page: Page, ordnerId: number): Promise<Zeile[]> {
  const r = await page.request.get(`/api/nachrichten?ordner_id=${ordnerId}&grenze=500`)
  expect(r.status()).toBe(200)
  return (await r.json()) as Zeile[]
}

/** Alle Mails eines Postfachs mit diesem Betreff, in jedem Ordner. */
async function suchen(page: Page, kontoId: string, betreff: string): Promise<number[]> {
  const treffer: number[] = []
  for (const o of await ordnerVon(page, kontoId)) {
    for (const n of await nachrichtenIn(page, o.id)) if (n.betreff === betreff) treffer.push(n.id)
  }
  return treffer
}

/** Warten, bis nexmail im Ordner genau so viele Mails kennt (Verschobenes zieht es im Hintergrund nach). */
async function bisZahl(page: Page, ordnerId: number, zahl: number) {
  await expect
    .poll(async () => (await nachrichtenIn(page, ordnerId)).length, { message: `Ordner ${ordnerId} kommt nicht auf ${zahl}.`, timeout: 20_000 })
    .toBe(zahl)
}

/** Den geparkten Papierkorb zurücklegen. ⚠️ Der Parkordner geht erst weg, wenn nexmail ihn leer kennt: Ein Ordner,
 *  der beim Mailserver entfernt wird, nimmt seine Mails mit. */
async function zurueckAusDemPark(page: Page, kontoId: string, park: number, papierkorb: number, imPark: number) {
  await bisZahl(page, park, imPark)
  const vorher = (await nachrichtenIn(page, papierkorb)).length
  const geparkt = await nachrichtenIn(page, park)
  if (geparkt.length) await verschieben(page, geparkt.map((n) => n.id), papierkorb)
  await bisZahl(page, park, 0)
  await bisZahl(page, papierkorb, vorher + imPark)
  await ordnerEntfernen(page, kontoId, park)
}

async function verschieben(page: Page, ids: number[], ordnerId: number) {
  const r = await page.request.post('/api/nachrichten/verschieben', { data: { ids, ordner_id: ordnerId } })
  expect(r.status(), 'Verschieben ging nicht.').toBe(200)
  expect(((await r.json()) as { bewegt: number }).bewegt).toBe(ids.length)
}

async function ordnerAnlegen(page: Page, kontoId: string, name: string): Promise<Ordner> {
  const r = await page.request.post(`/api/konten/${kontoId}/ordner`, { data: { name } })
  expect(r.status(), 'Der Parkordner ließ sich nicht anlegen.').toBe(201)
  return (await r.json()) as Ordner
}

async function ordnerEntfernen(page: Page, kontoId: string, ordnerId: number) {
  const r = await page.request.delete(`/api/konten/${kontoId}/ordner/${ordnerId}`)
  expect(r.status(), 'Der Parkordner ließ sich nicht entfernen.').toBeLessThan(300)
}

/** Eine eigene Mail im Papierkorb: als Entwurf abgelegt, dann in den Papierkorb gelegt (beides über IMAP). */
async function mailImPapierkorb(page: Page, kontoName: string, betreff: string) {
  const konto = await kontoNamens(page, kontoName)
  const ordner = await ordnerVon(page, konto.id)
  const abgelegt = await page.request.post('/api/verfassen/entwurf', {
    data: { konto_id: konto.id, an: [], betreff, text: 'Probe der Rückfrage, darf weg.' },
  })
  expect(abgelegt.status(), 'Der Entwurf ließ sich nicht ablegen.').toBe(200)
  const entwurf = (await nachrichtenIn(page, rolle(ordner, 'entwuerfe').id)).find((n) => n.betreff === betreff)
  expect(entwurf, 'Der abgelegte Entwurf steht nicht in der Datenbank.').toBeTruthy()
  const weg = await page.request.post('/api/nachrichten/loeschen', { data: { ids: [entwurf!.id] } })
  expect(weg.status()).toBe(200)
  expect(await weg.json(), 'Die Mail ging nicht in den Papierkorb.').toMatchObject({ bewegt: 1, nicht_bewegt: 0 })
  /* Der Papierkorb kennt sie erst, wenn nexmail ihn nachgezogen hat: auf den Server warten, nicht auf die Uhr. */
  const papierkorb = rolle(ordner, 'papierkorb').id
  let drin: Zeile | undefined
  await expect
    .poll(async () => (drin = (await nachrichtenIn(page, papierkorb)).find((n) => n.betreff === betreff))?.id ?? 0, {
      message: 'Die Mail ist nicht im Papierkorb angekommen.',
      timeout: 15_000,
    })
    .toBeGreaterThan(0)
  return { kontoId: konto.id, papierkorb, id: drin!.id }
}

/** Den Ordner in der Spalte öffnen; schmal über die Schublade. */
async function ordnerOeffnen(page: Page, kontoName: string, ordner: string) {
  const baum = await baumVon(page, kontoName)
  await baum.getByRole('button', { name: new RegExp(`^${ordner}( \\d+)?$`) }).first().click()
}

/** Das Menü eines Ordners: breit der Rechtsklick, schmal das „…“ in der Schublade. */
async function ordnermenue(page: Page, kontoName: string, ordner: string) {
  const baum = await baumVon(page, kontoName)
  const mehr = baum.getByRole('button', { name: `Mehr zu „${ordner}“` })
  if (await mehr.isVisible()) {
    await mehr.click()
  } else {
    await baum.getByRole('button', { name: new RegExp(`^${ordner}( \\d+)?$`) }).first().click({ button: 'right' })
  }
  const menue = page.getByRole('menu').or(page.getByRole('dialog')).first()
  await expect(menue.getByRole('menuitem', { name: 'Ordner leeren' })).toBeVisible()
  return menue
}

async function baumVon(page: Page, kontoName: string) {
  const schublade = page.getByRole('button', { name: 'Ordner ausklappen' })
  if (await schublade.isVisible()) await schublade.click()
  const baum = (await page.locator('aside[aria-hidden="false"]').count())
    ? page.locator('aside section').filter({ hasText: kontoName }).last()
    : postfach(page, kontoName)
  await expect.poll(() => baum.getByRole('button').count(), { timeout: 15_000 }).toBeGreaterThan(0)
  const kopf = baum.getByRole('button').first()
  if ((await kopf.getAttribute('aria-expanded')) === 'false') await kopf.click()
  return baum
}

async function wegwerfBenutzer(page: Page, playwright: typeof import('@playwright/test'), name: string): Promise<string> {
  const einladung = await page.request.post('/api/benutzer/einladungen', {
    data: { adresse: '', anzeigename: name, tage: 1, senden: false },
  })
  expect(einladung.status(), 'Die Einladung ließ sich nicht anlegen.').toBe(201)
  const link = ((await einladung.json()) as { link: string }).link
  const schluessel = link.replace(/\/+$/, '').split('/').pop()
  /* Eigener Cookie-Topf: Die Annahme meldet den Neuen an, nicht den Betreiber ab. */
  const fremd = await playwright.request.newContext({ baseURL: test.info().project.use.baseURL })
  try {
    const kennwort = `Pw2-${crypto.randomUUID()}`
    const angenommen = await fremd.post(`/api/einladung/${schluessel}`, {
      data: { passwort: kennwort, anzeigename: name, benutzername: name, kontaktadresse: '' },
    })
    expect(angenommen.status(), 'Die Einladung ließ sich nicht annehmen.').toBeLessThan(300)
  } finally {
    await fremd.dispose()
  }
  const id = ((await alleBenutzer(page)).find((b) => b.benutzername === name) ?? { id: '' }).id
  expect(id, 'Der Wegwerf-Benutzer steht nicht in der Liste.').not.toBe('')
  return id
}

async function alleBenutzer(page: Page) {
  const r = await page.request.get('/api/benutzer')
  expect(r.status()).toBe(200)
  return ((await r.json()) as { benutzer: Array<{ id: string; benutzername: string; geloescht_am?: string | null }> }).benutzer
}

async function benutzer(page: Page, id: string) {
  return (await alleBenutzer(page)).find((b) => b.id === id)
}

/** Was ein abgebrochener Lauf liegen ließ: eigene Mails, der Parkordner (zurück in den Papierkorb), Wegwerf-Benutzer. */
async function aufraeumen(page: Page) {
  for (const konto of (await konten(page)).filter((k) => k.anzeigename === TESTPOSTFACH || k.anzeigename === LEERPOSTFACH)) {
    const ordner = await ordnerVon(page, konto.id)
    const papierkorb = ordner.find((o) => o.rolle === 'papierkorb')
    const park = ordner.find((o) => o.name === PARKORDNER)
    if (park && papierkorb) {
      await zurueckAusDemPark(page, konto.id, park.id, papierkorb.id, (await nachrichtenIn(page, park.id)).length)
    }
    const eigene: number[] = []
    for (const o of ordner.filter((x) => x.name !== PARKORDNER)) {
      for (const n of await nachrichtenIn(page, o.id)) if (n.betreff.startsWith('PW2-')) eigene.push(n.id)
    }
    if (eigene.length) {
      await page.request.post('/api/nachrichten/loeschen', { data: { ids: eigene } })
      if (papierkorb) {
        const drin = (await nachrichtenIn(page, papierkorb.id)).filter((n) => n.betreff.startsWith('PW2-'))
        if (drin.length) await page.request.post('/api/nachrichten/endgueltig', { data: { ids: drin.map((n) => n.id) } })
      }
    }
  }
  for (const b of await alleBenutzer(page)) {
    if (b.benutzername.startsWith('pw2-') && !b.geloescht_am) {
      await page.request.delete(`/api/benutzer/${b.id}`, { data: { passwort: PASSWORT } })
    }
  }
}
