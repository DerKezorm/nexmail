// @vitest-environment jsdom
/* Die wartende Einrichtung des zweiten Faktors (`totpWaiting` der Kästen des Moduls).
 *
 * Seit 20.12.2026 sagt der Server „nichts wartet“ mit 204 statt 410, damit der Browser nicht bei jedem Besuch der
 * Sicherheitsseite einen Fehler in die Konsole schreibt. Der Vertrag des Bausteins liest das als `null`. */
import i18next from 'i18next'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { sicherheitsAufrufe } from './client'

beforeAll(async () => {
  await i18next.init({ lng: 'en', resources: { en: { translation: {} }, de: { translation: {} } } })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function antwortet(status: number, rumpf?: unknown) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      status === 204
        ? new Response(null, { status })
        : new Response(JSON.stringify(rumpf ?? {}), { status, headers: { 'content-type': 'application/json' } }),
    ),
  )
}

describe('totpWaiting', () => {
  it('liest 204 als „nichts wartet“', async () => {
    antwortet(204)
    await expect(sicherheitsAufrufe().totpWaiting!()).resolves.toBeNull()
  })

  it('liest eine abgelaufene Einrichtung (410) ebenso', async () => {
    antwortet(410, { detail: 'enrolment_expired' })
    await expect(sicherheitsAufrufe().totpWaiting!()).resolves.toBeNull()
  })

  it('gibt eine wartende Einrichtung weiter', async () => {
    antwortet(200, { geheimnis: 'ABC', otpauth: 'otpauth://totp/x', qr_svg: '<svg/>', gilt_bis: null })
    await expect(sicherheitsAufrufe().totpWaiting!()).resolves.toEqual({
      secret: 'ABC',
      qr_svg: '<svg/>',
      uri: 'otpauth://totp/x',
      expires_at: null,
    })
  })

  it('lässt einen anderen Fehler durch', async () => {
    antwortet(500, { detail: 'kaputt' })
    await expect(sicherheitsAufrufe().totpWaiting!()).rejects.toBeTruthy()
  })
})
