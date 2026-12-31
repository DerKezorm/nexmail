/* Der Weg zu einer frischen Anmeldung: Ein Konto ohne Passwort bestätigt eine Änderung damit. Sagt der Server deshalb ab
 * (`fresh_sign_in_needed`), nennt er die Anbieter des Kontos (`werte.providers`); hier wird daraus je Anbieter der
 * Knopf, der hinführt und danach auf dieselbe Seite der Einstellungen zurück.
 */
import { ApiFehler } from '../api/client'
import type { FreshSignIn } from '../vendor/nexkonten/SecurityBoxes'
import { appPfad, ohneBasis } from './basis'

/** Eine Seite der Einstellungen, auf die eine Anmeldung zurückführen darf (dieselbe Regel wie im Server, `_SEITE` in
 *  `routers/oidc.py`), sonst `''`. */
export function einstellungsseite(pfad: string | null): string {
  return pfad && /^\/settings(\/[a-z0-9-]{1,40})?$/.test(pfad) ? pfad : ''
}

/** Die Wege, die eine Absage nennt; keine bei jeder anderen. */
export function nochmalAnmelden(fehler: unknown, t: (schluessel: string, werte?: Record<string, unknown>) => string): FreshSignIn[] {
  if (!(fehler instanceof ApiFehler) || fehler.detail !== 'fresh_sign_in_needed' || !Array.isArray(fehler.werte.providers)) return []
  return (fehler.werte.providers as Array<{ slug: string; label: string }>).map(({ slug, label }) => ({
    key: slug,
    label: t('oidc.login.button', { name: label }),
    go: () => {
      const seite = einstellungsseite(ohneBasis(window.location.pathname))
      window.location.assign(
        appPfad(`/api/oidc/${encodeURIComponent(slug)}/start?fresh=1${seite ? `&next=${encodeURIComponent(seite)}` : ''}`),
      )
    },
  }))
}
