/* Ein ZIP mit Ordnern einspielen: der Baum entsteht unter dem gewählten Ordner.
 *
 * ⚠️ **Dieser Test spielt wirklich ein** (anders als `umzug.spec.ts`): zwei kleine Ordner mit je einer Mail unter
 * „Archiv“ des Testpostfachs. Er räumt sie vorher und nachher über die Schnittstelle wieder weg; bricht er dazwischen
 * ab, entfernt der nächste Lauf, was liegen blieb (`ZZ-Umzug-…`).
 *
 * ⚠️ **Eigene Datei, beide Breiten.** `umzug.spec.ts` überspringt sich im schmalen Lauf (`NUR_BREIT`); der Weg über
 * das Blatt am Ordner gehört hier dazu.
 */
import { crc32, deflateRawSync } from 'node:zlib'
import { expect, test, type Page } from '@playwright/test'
import { TESTPOSTFACH, anmelden, postfach, serverabsagen, zuweisungenWeg } from './hilfen'

test.describe.configure({ mode: 'serial' })

/** Ein ZIP aus Name und Inhalt, gepackt mit Deflate, ohne fremde Bibliothek. */
function zip(dateien: Record<string, string>): Buffer {
  const lokal: Buffer[] = []
  const verzeichnis: Buffer[] = []
  let versatz = 0
  for (const [name, text] of Object.entries(dateien)) {
    const roh = Buffer.from(text, 'utf-8')
    const gepackt = deflateRawSync(roh)
    const n = Buffer.from(name, 'utf-8')
    const pruef = crc32(roh)
    const kopf = Buffer.alloc(30)
    kopf.writeUInt32LE(0x04034b50, 0)
    kopf.writeUInt16LE(20, 4)
    kopf.writeUInt16LE(0x0800, 6)
    kopf.writeUInt16LE(8, 8)
    kopf.writeUInt32LE(pruef, 14)
    kopf.writeUInt32LE(gepackt.length, 18)
    kopf.writeUInt32LE(roh.length, 22)
    kopf.writeUInt16LE(n.length, 26)
    const eintrag = Buffer.alloc(46)
    eintrag.writeUInt32LE(0x02014b50, 0)
    eintrag.writeUInt16LE(20, 4)
    eintrag.writeUInt16LE(20, 6)
    eintrag.writeUInt16LE(0x0800, 8)
    eintrag.writeUInt16LE(8, 10)
    eintrag.writeUInt32LE(pruef, 16)
    eintrag.writeUInt32LE(gepackt.length, 20)
    eintrag.writeUInt32LE(roh.length, 24)
    eintrag.writeUInt16LE(n.length, 28)
    eintrag.writeUInt32LE(versatz, 42)
    lokal.push(kopf, n, gepackt)
    verzeichnis.push(eintrag, n)
    versatz += kopf.length + n.length + gepackt.length
  }
  const vz = Buffer.concat(verzeichnis)
  const ende = Buffer.alloc(22)
  ende.writeUInt32LE(0x06054b50, 0)
  ende.writeUInt16LE(Object.keys(dateien).length, 8)
  ende.writeUInt16LE(Object.keys(dateien).length, 10)
  ende.writeUInt32LE(vz.length, 12)
  ende.writeUInt32LE(versatz, 16)
  return Buffer.concat([...lokal, vz, ende])
}

function mbox(kennung: string, betreff: string): string {
  return (
    `From nexmail Thu, 5 Mar 2026 09:00:00 +0000\r\nMessage-ID: <${kennung}@example.org>\r\n` +
    `From: wer@example.org\r\nDate: Thu, 5 Mar 2026 09:00:00 +0000\r\nSubject: ${betreff}\r\n\r\nInhalt.\r\n\r\n`
  )
}

interface Ordnerzeile {
  id: number
  pfad: string
  name: string
}

async function testkonto(page: Page): Promise<string> {
  const konten = (await (await page.request.get('/api/konten')).json()) as Array<{ id: string; anzeigename: string }>
  const konto = konten.find((k) => k.anzeigename === TESTPOSTFACH)
  expect(konto, 'Kein Testpostfach').toBeTruthy()
  return konto!.id
}

/** Alles weg, was ein Lauf angelegt hat, die tiefsten zuerst. */
async function wegraeumen(page: Page, stamm: string) {
  const konto = await testkonto(page)
  const ordner = (await (await page.request.get(`/api/konten/${konto}/ordner`)).json()) as Ordnerzeile[]
  const weg = ordner.filter((o) => o.pfad.includes(stamm)).sort((a, b) => b.pfad.length - a.pfad.length)
  for (const o of weg) {
    const antwort = await page.request.delete(`/api/konten/${konto}/ordner/${o.id}`)
    expect(antwort.status(), `Ordner ${o.pfad} ließ sich nicht entfernen`).toBe(200)
  }
}

/** Das Ordner-Menü an „Archiv“: Rechtsklick am Schreibtisch, das „…“ in der Schublade am Telefon. */
async function einspielenAuf(page: Page, schmal: boolean) {
  if (schmal) {
    await page.getByRole('button', { name: 'Ordner ausklappen' }).click()
    const bereich = page.locator('aside section').filter({ hasText: TESTPOSTFACH }).last()
    await expect(bereich).toBeVisible()
    const kopf = bereich.getByRole('button').first()
    if ((await kopf.getAttribute('aria-expanded')) === 'false') await kopf.click()
    await bereich.getByRole('button', { name: 'Mehr zu „Archiv“' }).click()
  } else {
    await expect
      .poll(() => postfach(page).getByRole('button').count(), { timeout: 15000 })
      .toBeGreaterThan(0)
    await postfach(page).getByRole('button', { name: /^Archiv( \d+)?$/ }).first().click({ button: 'right' })
  }
  await page.getByRole('menuitem', { name: /Post einspielen/ }).click()
  const fenster = page.getByRole('dialog').filter({ hasText: 'einspielen' })
  await expect(fenster).toBeVisible()
  return fenster
}

test.beforeEach(async ({ page }) => {
  await anmelden(page)
  await zuweisungenWeg(page)
})

test.afterEach(async ({ page }) => {
  await zuweisungenWeg(page)
})

test('Ein ZIP mit zwei Ordnern wird als Baum unter dem Ordner angelegt', async ({ page }, info) => {
  const schmal = info.project.name === 'schmal'
  const stamm = `ZZ-Umzug-${info.project.name}`
  await wegraeumen(page, stamm)
  const absagen = serverabsagen(page)

  const fenster = await einspielenAuf(page, schmal)
  /* Der Satz steht da, bevor jemand eine Datei wählt. */
  await expect(fenster.getByText(/als Baum unter diesem Ordner/)).toBeVisible()

  await fenster.locator('input[type="file"]').setInputFiles({
    name: 'Thunderbird.zip',
    mimeType: 'application/zip',
    buffer: zip({
      [stamm]: mbox(`${stamm}-oben`, `${stamm} oben`),
      [`${stamm}.msf`]: 'index',
      [`${stamm}.sbd/Kunden`]: mbox(`${stamm}-kunden`, `${stamm} Kunden`),
    }),
  })
  await expect(fenster.getByText('Thunderbird.zip')).toBeVisible()

  const gestartet = page.waitForResponse(
    (r) => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/api/austausch/import'),
  )
  await fenster.getByRole('button', { name: 'Einspielen' }).click()
  expect((await gestartet).status()).toBe(200)
  await absagen.pruefen()

  await expect(fenster.getByText('Fertig.')).toBeVisible({ timeout: 30_000 })
  await expect(fenster.getByText('2 Ordner angelegt:')).toBeVisible()
  await expect(fenster.getByText(`${stamm}/Kunden`, { exact: true })).toBeVisible()
  await expect(fenster.getByText(/2 eingespielt/)).toBeVisible()
  await fenster.getByRole('button', { name: 'Schließen' }).click()
  await expect(fenster).toBeHidden()

  /* Die Wirkung im Ordnerbaum: der neue Ordner unter „Archiv“ (ab Werk zugeklappt, dann hinter dem Pfeil). */
  const baum = schmal ? page.locator('aside section').filter({ hasText: TESTPOSTFACH }).last() : postfach(page)
  if (schmal && !(await page.locator('aside[aria-hidden="false"]').count())) {
    await page.getByRole('button', { name: 'Ordner ausklappen' }).click()
  }
  const zeigen = baum.getByRole('button', { name: 'Unterordner von „Archiv“ zeigen' })
  const neuer = baum.getByRole('button', { name: new RegExp(`^${stamm}( \\d+)?$`) })
  await expect(zeigen.or(neuer).first()).toBeVisible({ timeout: 20_000 })
  if (await zeigen.count()) await zeigen.first().click()
  await expect(neuer.first()).toBeVisible()

  /* Und der Server weiß es: beide Ordner mit ihrer Mail. */
  const konto = await testkonto(page)
  const ordner = (await (await page.request.get(`/api/konten/${konto}/ordner`)).json()) as Array<
    Ordnerzeile & { anzahl: number }
  >
  const eigene = ordner.filter((o) => o.pfad.includes(stamm)).map((o) => [o.name, o.anzahl])
  expect(eigene.sort()).toEqual([
    ['Kunden', 1],
    [stamm, 1],
  ])

  await wegraeumen(page, stamm)
})
