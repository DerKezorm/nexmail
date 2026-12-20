/* Die zwei Seiten des Moduls mcp 1.1.0 außerhalb der Einstellungen, für ein angemeldetes Konto:
 *
 * - `/oauth/authorize`: „Programm verbinden“ (Zustimmung eines KI-Programms über OAuth), mit Stufe, Postfächern und
 *   dem Extra „Mailtext lesen“ (ab Werk aus); danach geht es zur Adresse des Programms zurück.
 * - `/mcp/requests/<nr>`: eine Rückfrage mit allen Angaben, Erlauben oder Ablehnen. Hierher führt die Mitteilung im
 *   Browser („Ein Programm wartet auf dein Ja“) und „Ansehen“ in „Wartende Rückfragen“.
 *
 * Beide nur aus den Bausteinen des Moduls; der Rahmen ist der der Seiten vor der Anmeldung, ohne deren Formular.
 *
 * Dazu die zwei Seiten des Moduls verbinden (`/connect/app`, `/connect/return`). Die bringen seit verbinden 0.1.8 ihren
 * Rahmen selbst mit (`PAGE_FRAME`: ganze Höhe, Karte in der Mitte, in jeder App gleich); nexmail legt keinen darum.
 */
import { useTranslation } from 'react-i18next'

import { modulAnfrage } from '../api/client'
import { verbindenAnfrage } from '../api/verbinden'
import { mcpWorte } from '../lib/mcpWorte'
import { appPfad, ohneBasis } from '../lib/basis'
import { pfadteil } from '../lib/pfadteil'
import { zeitpunkt } from '../lib/format'
import { ConsentPage, RequestPage } from '../vendor/nexmcp'
import { ConsentPage as VerbindenZustimmung, ReturnPage as VerbindenZurueck } from '../vendor/nexverbinden'
import { Button } from '../vendor/nexui'

/** Welche Seite des Moduls die Adresse meint, sonst `null`. */
export function mcpSeiteVon(
  pfad: string,
): { art: 'zustimmung' | 'verbinden' | 'zurueck' } | { art: 'rueckfrage'; nummer: string } | null {
  const ohne = ohneBasis(pfad) ?? ''
  if (ohne === '/oauth/authorize') return { art: 'zustimmung' }
  // Modul verbinden 0.1.1: die festen Orte der Zustimmung einer anderen nex-App und des Rücksprungs.
  if (ohne === '/connect/app') return { art: 'verbinden' }
  if (ohne === '/connect/return') return { art: 'zurueck' }
  const treffer = /^\/mcp\/requests\/([^/]+)$/.exec(ohne)
  return treffer ? { art: 'rueckfrage', nummer: pfadteil(treffer[1]) ?? treffer[1] } : null
}

export function McpSeite({ seite }: { seite: NonNullable<ReturnType<typeof mcpSeiteVon>> }) {
  const { t, i18n } = useTranslation()
  const worte = mcpWorte(t)
  if (seite.art === 'verbinden' || seite.art === 'zurueck') {
    // Nur der Ort zum Rollen: nexmail rollt nie als Ganzes (`body { overflow: hidden }`), eine lange Zustimmung muss es.
    return (
      <div className="h-full overflow-auto" data-testid="verbinden-seite">
        {seite.art === 'verbinden' ? (
          <VerbindenZustimmung app="nexmail" request={verbindenAnfrage} language={i18n.language} />
        ) : (
          <VerbindenZurueck app="nexmail" request={verbindenAnfrage} done={appPfad('/settings/connections')} language={i18n.language} />
        )}
      </div>
    )
  }
  return (
    <div className="flex min-h-full items-start justify-center overflow-auto bg-canvas px-4 py-10" data-testid="mcp-seite">
      <div className="flex w-full max-w-[620px] flex-col gap-4">
        {seite.art === 'zustimmung' ? (
          <ConsentPage request={modulAnfrage} areaWord={t('mcp.postfaecher')} words={worte} language={i18n.language} />
        ) : (
          <>
            <RequestPage
              request={modulAnfrage}
              id={'nummer' in seite ? seite.nummer : ''}
              words={worte}
              language={i18n.language}
              when={(iso, sprache) => zeitpunkt(iso, sprache)}
            />
            <div>
              <Button kind="secondary" icon="ArrowLeft" href={appPfad('/settings/connections')}>
                {t('nav.einstellungen')}
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
