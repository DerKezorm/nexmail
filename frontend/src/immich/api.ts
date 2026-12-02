/**
 * nexmails Seite des gemeinsamen Moduls immich (`vendor/neximmich`): der Client für die Wege des Moduls
 * (`/api/immich`), was die Seite von der Verbindung des Kontos weiß (`useImmich`, einmal gefragt und von der Karte unter
 * Mein Konto › Verbindungen nachgeführt) und das Übernehmen der gewählten Fotos als Anlagen (`ausImmichHolen`).
 * „Aus Immich“ steht nur, solange die Verbindung `connected` sagt.
 */
import { useEffect, useSyncExternalStore } from 'react'

import { ApiFehler, modulAnfrage } from '../api/client'
import { IMMICH_BASE, type ImmichAsset, type ImmichForm, type ImmichRequest, type ImmichState } from '../vendor/neximmich'

/** Eine Ablehnung in der Form, die das Modul liest: `code` und die Werte (`values`), dazu `detail`, wenn der Server
 *  in der Form des Moduls antwortete. ⚠️ **Nicht `ModulFehler` selbst:** Dessen `detail` ist die Kennung als
 *  Zeichenkette (73 Stellen in nexmail lesen sie so), und das Modul suchte den Code dann vergeblich darin. */
export class ImmichFehler extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly values: Record<string, unknown>,
    readonly detail: Record<string, unknown> | undefined,
  ) {
    super(code)
  }
}

function alsImmichFehler(fehler: unknown): unknown {
  if (!(fehler instanceof ApiFehler)) return fehler
  const roh = (fehler as { rohdetail?: unknown }).rohdetail
  const detail = roh && typeof roh === 'object' ? (roh as Record<string, unknown>) : undefined
  return new ImmichFehler(fehler.status, fehler.detail, fehler.werte, detail)
}

export const immichAnfrage: ImmichRequest = async <T,>(pfad: string, init: Parameters<ImmichRequest>[1] = {}) => {
  try {
    return await modulAnfrage<T>(pfad, { method: init.method, body: init.body, query: init.query })
  } catch (fehler) {
    throw alsImmichFehler(fehler)
  }
}

let bekannt: ImmichState | null = null
let fragt: Promise<void> | null = null
const hoerer = new Set<() => void>()

function melden(): void {
  for (const h of hoerer) h()
}

/** Die Verbindung, wie der Server sie gerade nennt (und jeder, der „Aus Immich“ zeigt, hört es). */
export function immichMerken(stand: ImmichState | null): void {
  bekannt = stand
  melden()
}

/** Fragt den Server (mit `frisch` noch einmal); eine Ablehnung lässt „Aus Immich“ weg. */
export function immichLaden(frisch = false): Promise<void> {
  if (fragt && !frisch) return fragt
  fragt = immichAnfrage<ImmichState>(IMMICH_BASE).then(
    (stand) => immichMerken(stand),
    () => immichMerken(null),
  )
  return fragt
}

function abonnieren(h: () => void): () => void {
  hoerer.add(h)
  return () => hoerer.delete(h)
}

/** Die Verbindung des Kontos, oder null, solange sie nicht bekannt ist (beim ersten Einhängen gefragt). */
export function useImmich(): ImmichState | null {
  useEffect(() => {
    void immichLaden()
  }, [])
  return useSyncExternalStore(abonnieren, () => bekannt)
}

/** Vergisst, was die Seite wusste (die Tests). */
export function immichVergessen(): void {
  bekannt = null
  fragt = null
  melden()
}

/** Eine Anlage, wie die Büroklammer sie aus einer gewählten Datei baut. */
export type ImmichAnlage = { dateiname: string; mime_typ: string; inhalt_b64: string; groesse: number }

/**
 * Die gewählten Fotos nacheinander als Anlagen: Der Server holt jedes aus Immich (in der gewählten Form) und gibt es
 * zurück wie eine Datei, die die Büroklammer liest; liegen bleibt auf dem Server nichts. Zurück kommen die Anlagen in
 * der gewählten Reihenfolge, null, wo eins abgelehnt wurde (`abgelehnt` sagt warum).
 */
export async function ausImmichHolen(
  fotos: ImmichAsset[],
  form: ImmichForm,
  kontoId: string,
  abgelehnt: (fehler: unknown, foto: ImmichAsset) => void,
): Promise<(ImmichAnlage | null)[]> {
  const fertig: (ImmichAnlage | null)[] = []
  for (const foto of fotos) {
    try {
      fertig.push(
        await immichAnfrage<ImmichAnlage>(`${IMMICH_BASE}/assets/${encodeURIComponent(foto.id)}/take`, {
          method: 'POST',
          body: { form, target: { konto_id: kontoId } },
        }),
      )
    } catch (fehler) {
      abgelehnt(fehler, foto)
      fertig.push(null)
    }
  }
  return fertig
}
