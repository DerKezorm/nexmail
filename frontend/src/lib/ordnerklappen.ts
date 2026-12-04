/* Unterordner auf- und zuklappen (Issue #32).
 *
 * ⚠️ **Gemerkt wird, was offen ist, nicht was zu ist.** Mit dem Schalter
 * „Unterordner einklappen“ (Darstellung, an ab Werk) startet jeder Ordner mit
 * Unterordnern zugeklappt. Wer 80 verschachtelte Ordner hat, soll nicht erst
 * 80-mal klicken, um Ordnung zu bekommen, und ein Ordner, der morgen neu
 * dazukommt, landet ebenfalls zugeklappt. Schalter aus: alles offen und kein
 * Pfeil, wie bis 0.38.
 *
 * Anders als auf iPhone und iPad (dort startet alles offen, der Pfeil steht
 * rechts): Im Web hat man eine Maus, und Alt-Klick klappt einen ganzen Zweig.
 *
 * Gemerkt zuerst im Browser (`useGemerkt`), darüber am Konto (`lib/klappzustand.ts`, `/api/ordnerklappen`), seit
 * Issue #32 Runde 2: Ein Browser, der beim Schließen seine Daten löscht, verlor sonst bei jeder Anmeldung den Baum.
 */
import { elternVon } from './ordnername'

/** Schlüssel in `useGemerkt`: der Schalter und die offenen Ordner. */
export const SCHALTER_SCHLUESSEL = 'nexmail.unterordner_einklappen'
export const OFFEN_SCHLUESSEL = 'nexmail.ordner_offen'

interface Baumordner {
  id: string
  pfad: string
  namensraum?: string
}

/** Für jeden Ordner die Kennung seines Elternordners (oder undefined). */
export function elternKarte<O extends Baumordner>(liste: readonly O[]): Map<string, string | undefined> {
  const karte = new Map<string, string | undefined>()
  for (const o of liste) karte.set(o.id, elternVon(o, liste)?.id)
  return karte
}

/** Die Ordner, unter denen mindestens ein anderer liegt. */
export function mitKindern(eltern: Map<string, string | undefined>): Set<string> {
  const menge = new Set<string>()
  for (const e of eltern.values()) if (e) menge.add(e)
  return menge
}

/** Alle Ordner unter `id`, beliebig tief. */
export function nachkommen(id: string, eltern: Map<string, string | undefined>): string[] {
  const ergebnis: string[] = []
  for (const [kind, e] of eltern) {
    let weiter = e
    // Ein Zirkel im Baum darf hier nicht endlos laufen.
    for (let schritt = 0; weiter && schritt < 64; schritt++) {
      if (weiter === id) {
        ergebnis.push(kind)
        break
      }
      weiter = eltern.get(weiter)
    }
  }
  return ergebnis
}

/** Ist dieser Ordner zu sehen? Nur, wenn jeder Vorfahre offen ist. */
export function istSichtbar(id: string, eltern: Map<string, string | undefined>, offen: ReadonlySet<string>): boolean {
  let e = eltern.get(id)
  for (let schritt = 0; e && schritt < 64; schritt++) {
    if (!offen.has(e)) return false
    e = eltern.get(e)
  }
  return true
}

/** Die offenen Ordner, nachdem `id` umgeschaltet wurde. Mit `zweig` (Alt-Klick)
 *  folgt jeder Ordner darunter, der selbst Unterordner hat. */
export function umschalten(
  offen: readonly string[],
  id: string,
  eltern: Map<string, string | undefined>,
  zweig = false,
): string[] {
  const menge = new Set(offen)
  const aufmachen = !menge.has(id)
  const betroffen = [id]
  if (zweig) {
    const eltern_ = mitKindern(eltern)
    betroffen.push(...nachkommen(id, eltern).filter((k) => eltern_.has(k)))
  }
  for (const k of betroffen) {
    if (aufmachen) menge.add(k)
    else menge.delete(k)
  }
  return [...menge]
}

/** Alle Ordner mit Unterordnern dieses Postfachs auf (`auf`) oder zu. */
export function allesUmschalten(
  offen: readonly string[],
  ordnerDesPostfachs: readonly Baumordner[],
  auf: boolean,
): string[] {
  const eltern = mitKindern(elternKarte(ordnerDesPostfachs))
  const menge = new Set(offen)
  for (const id of eltern) {
    if (auf) menge.add(id)
    else menge.delete(id)
  }
  return [...menge]
}
