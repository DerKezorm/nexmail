/**
 * Heißt „Löschen“ hier „endgültig löschen“?
 *
 * ⚠️ **Nur, wenn jede gemeinte Mail im Papierkorb liegt** (20.12.2026). Dort
 * ging „in den Papierkorb“ ins Leere („Die Nachricht liegt schon dort.“), und
 * eine einzelne Mail ließ sich in der Weboberfläche gar nicht löschen. Eine
 * gemischte Auswahl (Suche, alle Posteingänge) geht wie bisher in den
 * Papierkorb: Der Server löscht endgültig nur, wenn alles aus Papierkorb oder
 * Junk kommt, und eine Mail aus dem Posteingang ohne Rückweg zu verlieren
 * wäre schlimmer als eine Absage. Junk bleibt außen vor: Gelöschtes geht von
 * dort in den Papierkorb, wie in Outlook.
 */
export function endgueltigGemeint(
  ids: readonly string[],
  nachrichten: readonly { id: string; ordnerId: string }[],
  ordner: readonly { id: string; rolle: string }[],
): boolean {
  if (ids.length === 0) return false
  const papierkorb = new Set(ordner.filter((o) => o.rolle === 'papierkorb').map((o) => o.id))
  return ids.every((id) => {
    const n = nachrichten.find((m) => m.id === id)
    return n !== undefined && papierkorb.has(n.ordnerId)
  })
}
