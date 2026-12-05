/* Nach einem neuen Passwort über einen Link: „Diese Geräte haben noch Zugriff“ mit „Alle trennen“ (Kontenmodul).
 * Seit konten 1.4.0 der Kasten des Moduls (`RemainingAccess`); nexmail zeigt ihn weiter einmal nach der Anmeldung in
 * einem Fenster, nicht erst unter Sicherheit.
 *
 * ⚠️ **Ein neues Passwort beendet nur Browser-Anmeldungen.** Die iPhone-App und API-Schlüssel bleiben (Entwurf,
 * Entscheidung „Neues Passwort“): Wer sein Passwort vergessen hat, soll nicht jedes Gerät neu koppeln müssen. Wer es
 * zurücksetzt, weil jemand anders hineinkam, trennt hier alles mit einem Klick. Gezeigt wird das einmal, bei der
 * nächsten Anmeldung; danach weiß der Server, dass es gesehen ist.
 */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, sicherheitsAufrufe, zugangszeilen, type Zugaenge } from '../api/client'
import { servermeldung } from '../lib/servermeldung'
import { RemainingAccess, type SecurityCalls } from '../vendor/nexkonten/SecurityBoxes'
import { Dialog } from '../vendor/nexui'

/** Den Link machte nicht man selbst: ein Betreiber unter Konten oder der Notbefehl auf dem Server (`RESET_OPERATOR`,
 *  `RESET_SERVER`). Dann sagt der Kasten das auch ohne übrige Zugänge (`byOperator`). */
const VOM_BETREIBER = new Set(['operator', 'server'])

export function NeuesPasswort({ aufErledigt }: { aufErledigt: () => void }) {
  const { t } = useTranslation()
  const [aufrufe, setAufrufe] = useState<SecurityCalls | null>(null)
  const [vomBetreiber, setVomBetreiber] = useState(false)

  useEffect(() => {
    api
      .holen<Zugaenge>('/api/auth/zugaenge')
      .then((z) => {
        // Nichts zu trennen und niemand anders war beteiligt: nichts zu zeigen.
        const betreiber = VOM_BETREIBER.has(z.herkunft)
        if (z.zugaenge.length === 0 && !betreiber) {
          void api.senden('/api/auth/zugaenge/gesehen', {}).then(aufErledigt, () => undefined)
          return
        }
        // Der Kasten liest die schon geholte Liste, statt sie ein zweites Mal zu holen.
        const zeilen = zugangszeilen(z)
        setVomBetreiber(betreiber)
        setAufrufe({ ...sicherheitsAufrufe(), access: () => Promise.resolve(zeilen) })
      })
      .catch(() => undefined)
  }, [aufErledigt])

  if (!aufrufe) return null

  return (
    <Dialog
      title={t('profil.neues_passwort_titel')}
      closeLabel={t('aktion.schliessen')}
      onClose={() => void aufrufe.accessSeen().then(aufErledigt, () => undefined)}
      testId="neues-passwort"
    >
      <RemainingAccess t={t} problem={(f) => servermeldung(f, t('anmeldung.fehler_allgemein'))} calls={aufrufe} onDone={aufErledigt} byOperator={vomBetreiber} />
    </Dialog>
  )
}
