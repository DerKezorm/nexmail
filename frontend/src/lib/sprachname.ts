/* Der Name einer hochgeladenen Sprache, wenn ihre Datei keinen nennt.
 *
 * ⚠️ Das Modul sprachen nimmt den Namen aus `_meta.name` der Datei, sonst den Code. Eine Übersetzung ohne `_meta`
 * hieß deshalb „fr (fr)“. nexmail fragt dann den Browser (`Intl.DisplayNames`) nach dem Namen der Sprache in ihr
 * selbst („Français“), wie „Deutsch“ und „English“ in jedem Menü; kennt er sie nicht, bleibt der Code. Ein Name aus
 * der Datei geht immer vor. */
import type { LanguageEntry } from '../vendor/nexsprachen/sprachen'

/** Der Name von `code` in der Sprache selbst, sonst der Code. */
export function sprachname(code: string): string {
  try {
    const name = new Intl.DisplayNames([code], { type: 'language', fallback: 'none' }).of(code)
    if (!name || name === code) return code
    return name.charAt(0).toLocaleUpperCase(code) + name.slice(1)
  } catch {
    return code
  }
}

/** Die Liste des Moduls mit einem Namen für jede Sprache, deren Datei keinen nennt (Name gleich Code oder leer). */
export function mitSprachnamen(liste: unknown): unknown {
  if (!Array.isArray(liste)) return liste
  return liste.map((eintrag: unknown) => {
    const e = eintrag as Partial<LanguageEntry> | null
    if (!e || typeof e.code !== 'string' || (e.name && e.name !== e.code)) return eintrag
    return { ...e, name: sprachname(e.code) }
  })
}

/** Ein `fetch` für das Modul sprachen, das die Liste (`GET <base>`) um die Namen ergänzt; alles andere unverändert. */
export function sprachenFetcher(basis: () => string, liste: string) {
  return async (pfad: string, init: RequestInit): Promise<Response> => {
    const antwort = await fetch(`${basis()}${pfad}`, { credentials: 'include', ...init })
    if (pfad !== liste || (init.method ?? 'GET') !== 'GET' || !antwort.ok) return antwort
    const daten: unknown = await antwort.json()
    return new Response(JSON.stringify(mitSprachnamen(daten)), {
      status: antwort.status,
      headers: { 'content-type': 'application/json' },
    })
  }
}
