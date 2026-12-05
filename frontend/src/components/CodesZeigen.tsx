/* Die Wiederherstellungscodes beim Anmelden, genau einmal gezeigt.
 *
 * Das Einschalten des zweiten Faktors (QR-Code, Probe, Codes) wohnt seit konten 1.4.0 im Kasten des Moduls unter
 * Sicherheit (`SecondFactorBoxes`); hier bleibt nur, was die Anmeldung braucht.
 *
 * ⚠️ **Der zweite Faktor ist eine Wahl, keine Pflicht** (01.09.2026). Vorher stand er als
 * Schritt 2 fest in der Ersteinrichtung, und man kam ohne Telefon nicht
 * heraus. Das sperrte genau die Leute aus, für die nexmail gedacht ist:
 * jemanden, der es abends im eigenen Netz aufsetzt.
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Checkbox, Notice } from '../vendor/nexui'
import { AccountButton } from './AccountButton'

/** Die Wiederherstellungscodes, genau einmal gezeigt: nach dem Einschalten unter Sicherheit und nach dem Einrichten
 *  beim Anmelden („Zweiten Faktor für alle verlangen“). */
export function CodesZeigen({
  codes,
  benutzername,
  aufFertig,
}: {
  codes: string[]
  benutzername: string
  aufFertig: () => void
}) {
  const { t } = useTranslation()
  const [gesichert, setGesichert] = useState(false)
  const [kopiert, setKopiert] = useState(false)

  function kopieren() {
    void navigator.clipboard.writeText(codes.join('\n'))
    setKopiert(true)
    window.setTimeout(() => setKopiert(false), 2000)
  }

  function herunterladen() {
    const inhalt =
      `nexmail — Wiederherstellungscodes für ${benutzername}\n\n` +
      codes.map((c) => `  ${c}`).join('\n') +
      '\n\nJeder Code gilt genau einmal.\n'
    const blob = new Blob([inhalt], { type: 'text/plain;charset=utf-8' })
    const verweis = document.createElement('a')
    verweis.href = URL.createObjectURL(blob)
    verweis.download = `nexmail-wiederherstellungscodes-${benutzername}.txt`
    verweis.click()
    URL.revokeObjectURL(verweis.href)
    setGesichert(true)
  }

  return (
    <div className="flex flex-col gap-4">
      <section className="rounded-lg border border-line bg-surface-2 p-4">
        <h2 className="mb-1 font-display text-[16px] font-medium text-fg-1">
          {t('einrichtung.codes_titel')}
        </h2>
        <p className="mb-3 text-[13px] text-fg-3">
          {t('einrichtung.codes_text').replace(/\*\*/g, '')}
        </p>

        <ul className="mb-3 grid list-none grid-cols-2 gap-1.5 p-0">
          {codes.map((c) => (
            <li
              key={c}
              className="rounded-sm bg-surface-1 px-2 py-1.5 text-center font-mono text-[13px] tracking-wide text-fg-1 select-all"
            >
              {c}
            </li>
          ))}
        </ul>

        <div className="flex flex-wrap gap-2">
          <AccountButton name="download" onClick={herunterladen}>
            {t('einrichtung.codes_herunterladen')}
          </AccountButton>
          <AccountButton name="copy" onClick={kopieren}>
            {kopiert ? t('einrichtung.codes_kopiert') : t('einrichtung.codes_kopieren')}
          </AccountButton>
        </div>
      </section>

      <Notice tone="warn" title={t('einrichtung.warnung_titel')}>
        {t('einrichtung.warnung_text')}
      </Notice>

      {/* ⚠️ **Der Haken steht hier, nicht vor dem Code.** Erst hat man die
          Codes gesehen, dann bestätigt man, sie gesichert zu haben. */}
      <Checkbox label={t('einrichtung.codes_gesichert')} checked={gesichert} onChange={setGesichert} />

      <div>
        <AccountButton name="done" disabled={!gesichert} onClick={aufFertig}>
          {t('sicherheit.faktor_fertig')}
        </AccountButton>
      </div>
    </div>
  )
}
