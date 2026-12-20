/* Server › Allgemein nach dem Bauplan „Einstellungen": nur Karten, aus dem Bausatz ui 1.1.0.
 *
 * 1. „Funktionen für alle Konten" (SlidersHorizontal): Kalender- und Adressbuchserver im eigenen Netz, Text der Mail
 *    an Webhooks. Beide wirken beim Anhaken, nicht über „Speichern".
 * 2. „Sprachen" (Modul sprachen).
 * 3. nexmails eigene Karte „Zeitzone des Servers".
 *
 * Server › Verbindungen (E67, `ServerVerbindungen`), das Gegenstück zu Mein Konto › Verbindungen:
 *
 * 1. „Andere nex-Apps" (Modul verbinden).
 * 2. „Schnittstellen" (Modul schluessel): API für Mitglieder, MCP-Zugang mit den Einstellungen des Moduls mcp
 *    (Programme erlauben, Höchste Stufe, Gesperrte Werkzeuge), iPhone-App erlauben.
 *
 * Die öffentliche Adresse steht seit dem Bauplan nur noch unter Server › Anmeldung.
 *
 * ⚠️ **Nur der Betreiber sieht das.** Was hier steht, gilt für alle Konten.
 */
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, modulAnfrage } from '../api/client'
import { verbindenAnfrage } from '../api/verbinden'
import { sprachenFetcher } from '../lib/sprachname'
import { InterfacesCard } from '../vendor/nexschluessel/InterfacesCard'
import { McpOperatorSettings } from '../vendor/nexmcp'
import { ConnectionsOperatorCard } from '../vendor/nexverbinden'
import { mcpWorte } from '../lib/mcpWorte'
import { LanguagesCard } from '../vendor/nexsprachen/LanguagesCard'
import { eigeneSprachenVergessen, englischeTexte } from '../i18n'
import { BASIS } from '../lib/basis'
import { servermeldung } from '../lib/servermeldung'
import { ImmichServerKarte } from '../immich/Karten'
import { Button, Card, CheckboxRow, Field, Notice } from '../vendor/nexui'

export function ServerAllgemein() {
  return (
    <>
      <FunktionenFuerAlle />
      {/* Bauplan Allgemein (E48): keine Karte „Grenzen“ (nexmail hat nichts zu begrenzen), kein „Web Push“ (nichts
          einzustellen, E33); „Sprachen“ aus dem Modul sprachen (E51); danach nexmails eigene Karte. „Andere nex-Apps“
          und „Schnittstellen“ stehen seit E67 unter Server › Verbindungen. */}
      <Sprachen />
      <ZeitzoneDesServers />
    </>
  )
}

/** Server › Verbindungen (E67): die anderen nex-Apps, dann die Schnittstellen, dieselben Karten wie vorher unter
 *  Allgemein. */
export function ServerVerbindungen({ dokuHref }: { dokuHref?: string }) {
  const { t } = useTranslation()
  return (
    <>
      <ConnectionsOperatorCard app="nexmail" request={verbindenAnfrage} />
      {/* Modul immich: die eine Adresse des Immich und der Schalter für den Server, neben „Andere nex-Apps“. */}
      <ImmichServerKarte />
      {/* Modul schluessel: „Programmschnittstelle (API) für Mitglieder" und „iPhone-App erlauben" (ersetzt den Schalter
          in der alten Karte „API-Schlüssel" und den in „iPhone verbinden"). */}
      <InterfacesCard
        request={modulAnfrage}
        docsHref={dokuHref}
        after={{ mcp: <McpOperatorSettings request={modulAnfrage} words={mcpWorte(t)} /> }}
      />
    </>
  )
}

/** Die Liste mit Namen für Sprachen, deren Datei keinen nennt (`lib/sprachname.ts`). */
const SPRACHEN_ABRUF = sprachenFetcher(() => BASIS, '/api/locales')

/** Server › Allgemein › Sprachen (Modul sprachen 1.0.0): die Vorlage macht die Seite aus nexmails englischen Texten. */
function Sprachen() {
  const [vorlage, setVorlage] = useState<Awaited<ReturnType<typeof englischeTexte>> | undefined>(undefined)
  useEffect(() => {
    void englischeTexte().then(setVorlage)
  }, [])
  return (
    <LanguagesCard
      app="nexmail"
      base="/api/locales"
      template={vorlage}
      onChange={eigeneSprachenVergessen}
      fetcher={SPRACHEN_ABRUF}
    />
  )
}

function FunktionenFuerAlle() {
  const { t } = useTranslation()
  return (
    // E48: die gemeinsame Karte „Funktionen für alle Konten“ (Bauplan Allgemein 2), überall mit demselben Satz.
    <Card id="features" icon="SlidersHorizontal" title={t('verwaltung.funktionen_titel')} subtitle={t('verwaltung.funktionen_text')}>
      <EigenesNetz />
      <WebhookMailtext />
    </Card>
  )
}

/** „Zeitzone des Servers" (nexmail): in ihr stehen Zeiten in Mails, Plänen und Sicherungen. Ein Feld mit eigenem
 *  Speichern, der Knopf auf Höhe des Felds. Die öffentliche Adresse bleibt dabei, wie sie ist.
 *
 *  ⚠️ **Nur die Zeitzone geht hinaus** (Befundsuche 28.11.2026). Bis dahin fuhr die beim Öffnen gemerkte Adresse mit;
 *  war sie nicht geladen oder inzwischen unter Server › Anmeldung geändert, leerte oder überschrieb dieses Speichern
 *  sie still. Ein Ladefehler steht in der Karte, und gespeichert wird erst nach dem Laden. */
export function ZeitzoneDesServers() {
  const { t } = useTranslation()
  const [zeitzone, setZeitzone] = useState('')
  const [geladen, setGeladen] = useState(false)
  const [fehler, setFehler] = useState('')
  const [gespeichert, setGespeichert] = useState(false)

  const laden = useCallback(async () => {
    const e = await api.holen<{ oeffentliche_adresse: string; zeitzone: string }>('/api/einstellungen')
    setZeitzone(e.zeitzone ?? '')
    setGeladen(true)
  }, [])

  useEffect(() => {
    laden().catch((f) => setFehler(servermeldung(f, t('anmeldung.fehler_allgemein'))))
  }, [laden, t])

  async function speichern() {
    setFehler('')
    setGespeichert(false)
    try {
      await api.aendern('/api/einstellungen', { zeitzone: zeitzone.trim() })
      setGespeichert(true)
    } catch (f) {
      setFehler(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
  }

  return (
    <Card id="server-time-zone" icon="Globe" title={t('verwaltung.zeitzone_titel')}>
      <Field
        label={t('darstellung.zeitzone')}
        hints={[t('verwaltung.zeitzone_hinweis')]}
        placeholder="Europe/Berlin"
        value={zeitzone}
        onChange={(e) => setZeitzone(e.target.value)}
        action={
          <Button kind="primary" icon="Check" disabled={!geladen} onClick={() => void speichern()}>
            {t('aktion.speichern')}
          </Button>
        }
      />
      {fehler && <Notice tone="danger">{fehler}</Notice>}
      {gespeichert && !fehler && <Notice tone="ok">{t('darstellung.gespeichert')}</Notice>}
    </Card>
  )
}

/** Der Riegel für Kalender- und Adressbuchserver im eigenen Netz.
 *
 * ⚠️ **Er wirkt beim Umlegen, nicht über „Speichern".** Ein Schalter, der erst
 * nach einem zweiten Knopf gilt, steht auf „an" und tut nichts. Dieselbe Form
 * wie der Riegel der API-Schlüssel: gleiche Entscheidung, gleiche Bedienung.
 *
 * ⚠️ **Der Preis steht im Hinweis, nicht in einer README.** Mit der Freigabe
 * kann jeder Benutzer nexmail eine Adresse im Netz des Betreibers ansprechen
 * lassen. Wer nexmail allein benutzt, verliert nichts; wer Fremde eingeladen
 * hat, soll es lesen, bevor er umlegt.
 */
function EigenesNetz() {
  const { t } = useTranslation()
  const [erlaubt, setErlaubt] = useState<boolean | null>(null)
  const [fehler, setFehler] = useState('')

  useEffect(() => {
    api
      .holen<{ erlaubt: boolean }>('/api/einstellungen/eigenes-netz')
      .then((e) => setErlaubt(e.erlaubt))
      .catch((f) => setFehler(servermeldung(f, t('anmeldung.fehler_allgemein'))))
  }, [t])

  async function umlegen(an: boolean) {
    setFehler('')
    try {
      const e = await api.aendern<{ erlaubt: boolean }>('/api/einstellungen/eigenes-netz', {
        erlaubt: an,
      })
      setErlaubt(e.erlaubt)
    } catch (f) {
      setFehler(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
  }

  return (
    <>
      <CheckboxRow
        label={t('verwaltung.eigenes_netz')}
        hint={t('verwaltung.eigenes_netz_hinweis')}
        checked={erlaubt ?? false}
        disabled={erlaubt === null}
        onChange={(an) => void umlegen(an)}
        testId="eigenes-netz"
      />
      {fehler && <Notice tone="danger">{fehler}</Notice>}
    </>
  )
}

/** Der Riegel für den Text der Mail an Webhooks (Issue #17).
 *
 * ⚠️ **Dieselbe Form wie das eigene Netz, und aus demselben Grund.** Mit der
 * Freigabe kann jeder Benutzer den Text seiner Mails an eine Adresse seiner
 * Wahl schicken lassen. Ob Mailtext das Haus verlässt, entscheidet der
 * Betreiber; der Benutzer schaltet es danach an seinem Webhook ein.
 */

function WebhookMailtext() {
  const { t } = useTranslation()
  const [erlaubt, setErlaubt] = useState<boolean | null>(null)
  const [fehler, setFehler] = useState('')

  useEffect(() => {
    api
      .holen<{ erlaubt: boolean }>('/api/einstellungen/webhook-mailtext')
      .then((e) => setErlaubt(e.erlaubt))
      .catch((f) => setFehler(servermeldung(f, t('anmeldung.fehler_allgemein'))))
  }, [t])

  async function umlegen(an: boolean) {
    setFehler('')
    try {
      const e = await api.aendern<{ erlaubt: boolean }>('/api/einstellungen/webhook-mailtext', {
        erlaubt: an,
      })
      setErlaubt(e.erlaubt)
    } catch (f) {
      setFehler(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
  }

  return (
    <>
      <CheckboxRow
        label={t('verwaltung.webhook_mailtext')}
        hint={t('verwaltung.webhook_mailtext_hinweis')}
        checked={erlaubt ?? false}
        disabled={erlaubt === null}
        onChange={(an) => void umlegen(an)}
        testId="webhook-mailtext"
      />
      {fehler && <Notice tone="danger">{fehler}</Notice>}
    </>
  )
}
