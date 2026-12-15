/* Die Nachbarn der offenen Mail vorausladen (15.12.2026).
 *
 * Anlass: Das Öffnen einer Mail dauerte manchmal Sekunden, weil der Server
 * ihren Text erst dann beim Mailserver holte. Seitdem lädt der Server die
 * neuesten Mails selbst vor. Für alles darüber hinaus (ältere Post, ein
 * Ordner weiter unten) fragt die Oberfläche nach dem Öffnen einer Mail die
 * nächste und die vorige an: Wer weiterblättert, findet sie dann fertig vor.
 *
 * ⚠️ **Nur ein Anstoß, keine Kopie im Browser.** Der Server holt den Text in
 * seine Datenbank, geöffnet wird wie immer über `nachrichtLaden`. So kann
 * nichts veralten (gelesen, freigegebene Bilder), und es geht kein Text
 * über die Leitung, den vielleicht niemand liest.
 */

/** Die Nachbarn der offenen Mail, die nächste zuerst. */
export function nachbarn(ids: readonly string[], offen: string): string[] {
  const stelle = ids.indexOf(offen)
  if (stelle < 0) return []
  return [ids[stelle + 1], ids[stelle - 1]].filter((id): id is string => id !== undefined)
}

/** Die Nachbarn anstoßen, jede Mail höchstens einmal je Sitzung im Browser.
 *
 *  ⚠️ **Fehler bleiben still.** Scheitert der Anstoß, öffnet die Mail eben
 *  wie früher; dafür gehört keine Meldung vor den Menschen. */
export function nachbarnVorladen(
  ids: readonly string[],
  offen: string,
  schonGefragt: Set<string>,
  anstossen: (id: string) => Promise<unknown>,
): string[] {
  const neu = nachbarn(ids, offen).filter((id) => !schonGefragt.has(id))
  for (const id of neu) {
    schonGefragt.add(id)
    anstossen(id).catch(() => undefined)
  }
  return neu
}
