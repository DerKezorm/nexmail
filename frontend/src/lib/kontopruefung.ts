/* Was „Verbindung testen" an den Server schickt.

   ⚠️ **Bei einem bestehenden Postfach die Kennung dazu.** Das Formular kennt
   das gespeicherte Passwort nicht und schickt, solange niemand das Feld
   anfasst, ein leeres. Ohne Kennung prüfte der Server bis 0.36.2 mit leerem
   Passwort und meldete bei jedem Postfach „abgewiesen" (01.12.2026). Mit ihr
   nimmt er das gespeicherte, aber nur zum selben Server. */
export function pruefDaten<T extends object>(daten: T, kontoId?: string): T & { konto_id: string } {
  return { ...daten, konto_id: kontoId ?? '' }
}
