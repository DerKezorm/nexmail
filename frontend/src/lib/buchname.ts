/* Wie ein Adressbuch in der Oberfläche heißt.
 *
 * ⚠️ **Nur das lokale Buch bekommt einen übersetzten Namen, und nur solange
 * es den Namen trägt, mit dem der Server es anlegt** (services/adressbuecher.
 * LOKAL_NAME). Die Datenbankzeile bleibt deutsch, damit eine Sicherung
 * wiederzuerkennen ist; bis 0.38.2 stand „Meine Kontakte“ deshalb auch in der
 * englischen Oberfläche (Issue #31). Wer das Buch über die API umbenannt hat,
 * liest seinen eigenen Namen. Dasselbe Muster wie `lib/ordnername.ts` bei der
 * Wiedervorlage.
 */

/** Der Name, mit dem der Server das lokale Buch anlegt. */
export const LOKAL_NAME = 'Meine Kontakte'

export function buchName(
  b: { name: string; ist_lokal?: boolean },
  t: (schluessel: string) => string,
): string {
  if (b.ist_lokal && b.name === LOKAL_NAME) return t('kontakte.buch_lokal_name')
  return b.name
}
