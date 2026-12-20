/* Der Auswahlmodus der schmalen Ansicht — die Regeln, ohne Browser.
 *
 * Am Rechner sammelt man Nachrichten mit Strg und Umschalt und wirkt auf die
 * Auswahl über Tastatur und Rechtsklick. Am Telefon gibt es keinen dieser
 * Wege, und auf dem iPhone löst ein langer Druck nicht einmal das
 * Kontextmenü aus. Der Weg dort ist der aus Outlook, Apple Mail und Gmail:
 * ein Modus, in dem ein Tipp markiert statt öffnet, ein Zähler oben und
 * eine Leiste unten für alles, was auf die Auswahl wirkt.
 *
 * Hier stehen nur die Entscheidungen, damit die schnelle Prüfebene sie laden
 * kann — dieselbe Trennung wie bei `wischen.ts` und `pushlage.ts`. Die
 * Gesten sitzen in `Nachrichtenliste.tsx`, die Leiste in
 * `Auswahlleiste.tsx`.
 */

/** Ab so vielen Millisekunden gilt ein Druck als lang. Outlook und Apple
 *  liegen bei rund einer halben Sekunde; deutlich kürzer feuert er beim
 *  Rollen, deutlich länger fühlt er sich kaputt an. */
export const LANGDRUCK_MS = 450

/** So weit darf der Finger dabei wandern. Darüber ist es Rollen oder ein
 *  Wisch, und der Druck bricht ab — sonst markierte jedes Rollen mit
 *  ruhendem Daumen eine Zeile. */
export const LANGDRUCK_TOLERANZ_PX = 8

export function zuWeitGewandert(
  x0: number,
  y0: number,
  x: number,
  y: number,
  toleranz = LANGDRUCK_TOLERANZ_PX,
): boolean {
  return Math.abs(x - x0) > toleranz || Math.abs(y - y0) > toleranz
}

/** Was der Gelesen-Knopf der Leiste tut. Sind alle gewählten gelesen, macht
 *  er sie ungelesen; sonst gelesen. ⚠️ Eine gemischte Auswahl wird gelesen —
 *  beim Aufräumen ist das der häufigere Wunsch, und Outlook entscheidet
 *  genauso. */
export function gelesenZiel(
  gewaehlte: ReadonlyArray<{ gelesen: boolean }>,
): 'gelesen' | 'ungelesen' {
  if (gewaehlte.length > 0 && gewaehlte.every((n) => n.gelesen)) return 'ungelesen'
  return 'gelesen'
}

/** Sind alle sichtbaren Zeilen in der Auswahl? Bei leerer Liste nein —
 *  sonst hieße der Knopf „Keine", obwohl es nichts zu nehmen gibt. */
export function sindAlleGewaehlt(sichtbare: readonly string[], auswahl: readonly string[]): boolean {
  return sichtbare.length > 0 && sichtbare.every((id) => auswahl.includes(id))
}

/** „Alle" schaltet um: Sind schon alle sichtbaren gewählt, nimmt es sie alle
 *  heraus; sonst nimmt es alle hinein. ⚠️ Nur die **sichtbaren** — die Liste
 *  hält eine Seite, und „alle" meint, was man vor sich hat. */
export function alleUmschalten(sichtbare: readonly string[], auswahl: readonly string[]): string[] {
  return sindAlleGewaehlt(sichtbare, auswahl) ? [] : [...sichtbare]
}

/** Ist das Strg+A (am Mac Cmd+A)? Nur ohne Alt und ohne Umschalt: Strg+Umschalt+A
 *  belegen Browser und Erweiterungen, und AltGr meldet sich unter Windows als
 *  Strg+Alt. Groß/klein egal, damit eine Feststelltaste nichts ändert. */
export function istAllesWaehlen(e: {
  key: string
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
  shiftKey: boolean
}): boolean {
  return (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'a'
}

/** Was in der Leiste steht und deshalb im Blatt „Mehr" nicht noch einmal. */
export const IN_DER_LEISTE: readonly string[] = ['loeschen', 'archivieren', 'verschieben', 'gelesen']

/** Was nur auf genau eine Nachricht wirkt und in einer Auswahl keinen Sinn
 *  hat — im Kontextmenü stehen diese Einträge grau, im Blatt fehlen sie. */
export const NUR_EINZELN: readonly string[] = ['antworten', 'allen', 'weiter', 'anhang', 'drucken']

/** Die Einträge des Kontextmenüs, die ins Blatt „Mehr" gehören: alles außer
 *  dem, was die Leiste schon trägt, dem, was nur einzeln geht, und dem
 *  Platzhalter für Regeln. Die Reihenfolge bleibt die des Menüs. */
export function fuersMehrBlatt<T extends { id: string; deaktiviert?: boolean }>(eintraege: readonly T[]): T[] {
  return eintraege.filter(
    (e) => !IN_DER_LEISTE.includes(e.id) && !NUR_EINZELN.includes(e.id) && e.id !== 'regel',
  )
}

/** Was ein Strg-Klick (am Mac Cmd-Klick) aus der Mehrfachauswahl macht.
 *
 *  ⚠️ **Die offene Mail gehört dazu, sobald das Sammeln beginnt** (Issue #36).
 *  Bis 0.39.2 nahm der erste Strg-Klick nur die geklickte Zeile auf; die Mail,
 *  die vorher mit einem einfachen Klick gewählt war, blieb hervorgehoben, aber
 *  draußen. Der Zähler zählte eine weniger, und Entf ließ sie stehen. So
 *  sammeln Outlook und der Explorer: A klicken, B und C mit Strg dazu, gewählt
 *  sind A, B und C.
 *
 *  Im Auswahlmodus der schmalen Ansicht nicht: Dort ist ein Tipp ein
 *  Strg-Klick, und die zuletzt gelesene Mail soll nicht still mitkommen. */
export function mitStrgUmschalten(
  mehrfach: readonly string[],
  offen: string | null,
  id: string,
  auswahlmodus = false,
): string[] {
  const basis = mehrfach.length === 0 && offen !== null && !auswahlmodus ? [offen] : [...mehrfach]
  return basis.includes(id) ? basis.filter((x) => x !== id) : [...basis, id]
}

/** Wie eine Zeile der Liste aussieht. ⚠️ **Was wie gewählt aussieht, ist
 *  gewählt** (Issue #36): Läuft eine Mehrfachauswahl und die offene Mail ist
 *  nicht darin, trägt sie nur noch die leise Marke „offen“, nicht die Farbe
 *  der Auswahl. Sonst sähe man eine Mail markiert, auf die Entf nicht wirkt. */
export type Zeilenart = 'gewaehlt' | 'mit' | 'offen' | 'frei'

export function zeilenart(istOffen: boolean, istMit: boolean, sammelt: boolean): Zeilenart {
  if (istOffen && (!sammelt || istMit)) return 'gewaehlt'
  if (istMit) return 'mit'
  if (istOffen) return 'offen'
  return 'frei'
}

/** Gewählte (offene) Mail und Mehrfachauswahl der Liste. `anker` ist die
 *  zuletzt ohne Umschalt angeklickte Zeile, von der Umschalt-Klick zählt. */
export interface Wahlstand {
  gewaehlt: string | null
  mehrfach: string[]
  anker?: string | null
}

/** Was ein Klick in der Liste aus der Auswahl macht: einfach, mit Strg (Cmd)
 *  oder mit Umschalt. `reihe` sind die Kennungen in der Reihenfolge der Liste.
 *  Die Regel steht hier und nicht in `App`, damit ein Test sie mit der echten
 *  Liste und echten Klicks prüfen kann (`auswahl.liste.test.tsx`). */
export function wahlNach(
  stand: Wahlstand,
  id: string | null,
  strg: boolean,
  umschalt: boolean,
  reihe: readonly string[],
  auswahlmodus = false,
): Wahlstand {
  if (id === null) return { gewaehlt: null, mehrfach: [], anker: null }
  if (strg) {
    // Zur Auswahl hinzu oder heraus. Der Lesebereich bleibt, wo er ist: Wer
    // sammelt, will nicht bei jedem Klick eine andere Mail sehen.
    return {
      gewaehlt: stand.gewaehlt,
      mehrfach: mitStrgUmschalten(stand.mehrfach, stand.gewaehlt, id, auswahlmodus),
      anker: id,
    }
  }
  /* ⚠️ **Umschalt zählt ab dem letzten Klick, nicht ab der offenen Mail**
     (20.12.2026). Nach Strg-Klicks auf 0, 2, 4 nahm Umschalt-Klick auf 8 alle
     Zeilen ab 0; Outlook, Thunderbird und der Explorer nehmen 4 bis 8. */
  const von = stand.anker ?? stand.gewaehlt
  if (umschalt && von) {
    const a = reihe.indexOf(von)
    const b = reihe.indexOf(id)
    if (a >= 0 && b >= 0) {
      return { gewaehlt: stand.gewaehlt, mehrfach: reihe.slice(Math.min(a, b), Math.max(a, b) + 1), anker: von }
    }
  }
  return { gewaehlt: id, mehrfach: [], anker: id }
}
