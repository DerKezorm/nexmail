/**
 * Die Karten des Moduls immich in nexmails Einstellungen: „Immich“ unter Mein Konto › Verbindungen (nach den anderen
 * nex-Apps) und unter Server › Verbindungen (nach „Andere nex-Apps“). Eine Änderung der eigenen Karte erreicht das
 * Verfassen-Fenster sofort („Aus Immich“ an der Büroklammer kommt oder geht).
 *
 * ⚠️ **Eigene Sätze für Zeile und Weg** (Bauplan B20): Die Wörter des Moduls sagen „Fotos und Videos … anhängen“;
 * nexmail nimmt nur Fotos, und angehängt wird an Mails.
 */
import { useTranslation } from 'react-i18next'

import { appPfad } from '../lib/basis'
import { pfadVon } from '../pages/einstellungen/bereiche'
import { ImmichCard, ImmichOperatorCard } from '../vendor/neximmich'
import { immichAnfrage, immichMerken } from './api'

export function ImmichKontoKarte({ betreiber }: { betreiber: boolean }) {
  const { t, i18n } = useTranslation()
  return (
    <ImmichCard
      app="nexmail"
      subtitle={t('immich.untertitel')}
      how={t('immich.wie')}
      request={immichAnfrage}
      language={i18n.language}
      operator={betreiber}
      onChange={immichMerken}
    />
  )
}

export function ImmichServerKarte() {
  const { i18n } = useTranslation()
  // Mit Vorbau (``NEXMAIL_URL_BASE``): der Weg zu Server › Konten, wo das Recht „Immich erlaubt“ je Konto steht.
  return <ImmichOperatorCard request={immichAnfrage} language={i18n.language} accountsHref={appPfad(pfadVon('accounts'))} />
}
