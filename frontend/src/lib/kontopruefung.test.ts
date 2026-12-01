import { describe, expect, it } from 'vitest'
import { pruefDaten } from './kontopruefung'

describe('pruefDaten', () => {
  it('nimmt beim Bearbeiten die Kennung des Postfachs mit', () => {
    const daten = pruefDaten({ imap_passwort: '', smtp_passwort: '' }, 'k1')
    expect(daten.konto_id).toBe('k1')
    expect(daten.imap_passwort).toBe('')
  })

  it('schickt beim Anlegen keine Kennung', () => {
    expect(pruefDaten({ imap_passwort: 'x' }).konto_id).toBe('')
  })
})

describe('das Formular', () => {
  it('schickt den Verbindungstest über pruefDaten, mit der Kennung des Postfachs', () => {
    const quelle = Object.values(
      import.meta.glob('../pages/KontoFormular.tsx', { query: '?raw', eager: true, import: 'default' }) as Record<string, string>,
    )[0]
    expect(quelle).toMatch(/'\/api\/konten\/pruefen',\s*pruefDaten\(nutzdaten\(\),\s*bestehend\?\.id\)/)
  })
})
