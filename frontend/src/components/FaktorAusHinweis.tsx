/* Der Nothammer ist unten (konten 0.3.3, `NOTICES`: `account.secondFactorOff`): Niemand wird nach einem zweiten
 * Faktor gefragt. Deutlich, damit ihn niemand vergisst zurückzustellen. Seit konten 1.4.0 der Hinweis des Moduls
 * (`SecondFactorOffNotice`); nexmail reicht nur seine zwei Namen der Variable hinein. */
import { useTranslation } from 'react-i18next'
import { SecondFactorOffNotice } from '../vendor/nexkonten/SecurityBoxes'

/** nexmail kennt zwei Namen für dieselbe Variable: den alten und den des Moduls. */
const VARIABLEN = 'NEXMAIL_ZWEI_FAKTOR_AUS / NEXMAIL_SECOND_FACTOR_OFF'

export function FaktorAusHinweis() {
  const { t } = useTranslation()
  return <SecondFactorOffNotice t={(key, values) => t(key, { secondFactorOffEnv: VARIABLEN, ...values })} on />
}
