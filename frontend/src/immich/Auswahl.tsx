/**
 * „Aus Immich“ im Verfassen-Fenster (das gemeinsame Modul immich): der Eintrag im Menü der Büroklammer und der Dialog.
 * `useImmichAuswahl(fensterOffen, kontoId, anhaengen, sagen)` gibt, ob „Aus Immich“ angeboten wird (die Verbindung des Kontos ist
 * `connected`), den Weg, den Dialog zu öffnen, und den Dialog selbst (irgendwo im Fenster einhängen).
 *
 * Der Dialog bleibt offen, solange der Server die gewählten Fotos aus Immich holt („Übernehmen“ arbeitet), eins nach
 * dem anderen (`ausImmichHolen`); jedes, das kam, ist sofort eine Anlage des Entwurfs, wie eine Datei der Büroklammer.
 * Was abgelehnt wurde, sagt die Fehlerzeile des Fensters: in nexmails Worten (zu groß, Postfach unbekannt), bei Codes
 * `immich_…` in denen des Moduls.
 */
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiFehler } from '../api/client'
import { servermeldung } from '../lib/servermeldung'
import { ImmichPicker, problemText, useImmichTexts, type ImmichAsset } from '../vendor/neximmich'
import { ausImmichHolen, immichAnfrage, immichLaden, useImmich, type ImmichAnlage } from './api'

export type ImmichAuswahl = {
  /** „Aus Immich“ darf angeboten werden: das Immich des Kontos ist verbunden. */
  verbunden: boolean
  oeffnen: () => void
  /** Der Dialog, solange er offen ist, sonst null. */
  dialog: ReactNode
}

/** Eine Ablehnung in Worten: die des Moduls für seine Codes (`immich_…`), sonst nexmails. */
function ablehnungstext(fehler: unknown, texte: ReturnType<typeof useImmichTexts>): string {
  const code = (fehler as { code?: unknown } | null)?.code
  if (typeof code === 'string' && code.startsWith('immich_')) return problemText(texte.texts, fehler, texte.code)
  const status = (fehler as { status?: unknown } | null)?.status
  const werte = (fehler as { values?: Record<string, unknown> } | null)?.values ?? {}
  return servermeldung(typeof code === 'string' && code ? new ApiFehler(typeof status === 'number' ? status : 0, code, undefined, werte) : fehler)
}

export function useImmichAuswahl(
  fensterOffen: boolean,
  kontoId: string,
  anhaengen: (anlagen: ImmichAnlage[]) => void,
  sagen: (fehler: string) => void,
): ImmichAuswahl {
  const { t, i18n } = useTranslation()
  const immich = useImmich()
  /* Bei jedem Öffnen des Fensters neu gefragt: Der Betreiber kann Immich inzwischen ausgeschaltet haben, und ein
     „Aus Immich“, das erst beim Klick „abgeschaltet“ sagt, wäre ein Knopf, der lügt. */
  useEffect(() => {
    if (fensterOffen) void immichLaden(true)
  }, [fensterOffen])
  const texte = useImmichTexts(i18n.language)
  const [offen, setOffen] = useState(false)
  const verbunden = immich?.state === 'connected' && Boolean(kontoId)

  const oeffnen = useCallback(() => {
    sagen('')
    setOffen(true)
  }, [sagen])

  const dialog =
    offen && immich && verbunden ? (
      <ImmichPicker
        request={immichAnfrage}
        info={immich.picker}
        app="nexmail"
        copies={t('immich.kopien')}
        language={i18n.language}
        onPick={async (fotos, form) => {
          const abgelehnt: { foto: ImmichAsset; fehler: unknown }[] = []
          const fertig = await ausImmichHolen(fotos, form, kontoId, (fehler, foto) => abgelehnt.push({ foto, fehler }))
          anhaengen(fertig.filter((a): a is ImmichAnlage => a !== null))
          if (abgelehnt.length) {
            const [erstes] = abgelehnt
            const grund = ablehnungstext(erstes.fehler, texte)
            sagen(
              abgelehnt.length === 1
                ? t('immich.abgelehnt', { name: erstes.foto.name, grund })
                : t('immich.abgelehnt_mehr', { count: abgelehnt.length, name: erstes.foto.name, grund }),
            )
          }
        }}
        onClose={() => setOffen(false)}
      />
    ) : null

  return { verbunden, oeffnen, dialog }
}
