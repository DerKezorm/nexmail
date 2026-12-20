/* Signaturen — der Textbaustein unter der eigenen Post.
 *
 * ⚠️ **Derselbe Editor wie beim Schreiben.** Eine Signatur, die man in einem
 * anderen Feld baut als die Mail, sieht in der Mail anders aus — und man merkt
 * es erst beim Empfänger.
 */
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { PenLine, Plus, Trash2 } from 'lucide-react'
import { api } from '../api/client'
import { useNachfrage } from '../components/Nachfrage'
import { EmptyState } from '../ds'
import { Button, CheckboxRow, Field, SelectField } from '../vendor/nexui'
import { Editor } from '../components/Editor'
import { servermeldung } from '../lib/servermeldung'

export interface SignaturZeile {
  id: number
  name: string
  konto_id: string
  html: string
  standard: boolean
}

interface KontoZeile {
  id: string
  adresse: string
}

/** Wie groß ein Bild in einer Signatur sein darf; der Server hält dieselbe Grenze. */
export const SIGNATURBILD_KB = 512

/** Woran man die erlaubten Arten am Inhalt erkennt, nicht an der Endung. */
const KENNUNGEN: { art: string; bytes: (number | null)[] }[] = [
  { art: 'image/png', bytes: [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a] },
  { art: 'image/jpeg', bytes: [0xff, 0xd8, 0xff] },
  { art: 'image/gif', bytes: [0x47, 0x49, 0x46, 0x38] },
  // RIFF....WEBP
  { art: 'image/webp', bytes: [0x52, 0x49, 0x46, 0x46, null, null, null, null, 0x57, 0x45, 0x42, 0x50] },
]

/** Die Art eines Bildes aus seinen ersten Bytes, leer bei allem anderen. */
export function bildArt(anfang: Uint8Array): string {
  const treffer = KENNUNGEN.find(
    (k) => anfang.length >= k.bytes.length && k.bytes.every((b, i) => b === null || anfang[i] === b),
  )
  return treffer?.art ?? ''
}

export type Signaturbild = { quelle: string; grund?: undefined } | { quelle?: undefined; grund: 'keine_bilddatei' | 'zu_gross' }

/** Ein Bild für die Signatur als ``data:``-Adresse, sonst der Grund.
 *
 *  ⚠️ **Am Inhalt geprüft, nicht an der Endung** (20.12.2026). Der Browser
 *  meldet den Typ nach dem Dateinamen: Eine Textdatei namens `logo.png` kam als
 *  `image/png` durch und stand als kaputtes Bild im Editor. Und abgelehnt wird
 *  mit Grund: Bis dahin stand für beides derselbe Satz da. */
export async function signaturBild(datei: File): Promise<Signaturbild> {
  if (datei.size > SIGNATURBILD_KB * 1024) return { grund: 'zu_gross' }
  const art = bildArt(new Uint8Array(await datei.slice(0, 16).arrayBuffer()))
  if (!art) return { grund: 'keine_bilddatei' }
  const quelle = await new Promise<string>((fertig) => {
    const leser = new FileReader()
    leser.onload = () => fertig(typeof leser.result === 'string' ? leser.result : '')
    leser.onerror = () => fertig('')
    leser.readAsDataURL(new Blob([datei], { type: art }))
  })
  return quelle ? { quelle } : { grund: 'keine_bilddatei' }
}

function leer(): SignaturZeile {
  return { id: 0, name: '', konto_id: '', html: '<p></p>', standard: false }
}

export function Signaturen() {
  const { t } = useTranslation()
  const { fragen, fenster: nachfrage } = useNachfrage()
  const [liste, setListe] = useState<SignaturZeile[] | null>(null)
  const [konten, setKonten] = useState<KontoZeile[]>([])
  const [offen, setOffen] = useState<SignaturZeile | null>(null)
  const [fehler, setFehler] = useState('')

  const laden = useCallback(async () => {
    setListe(await api.holen<SignaturZeile[]>('/api/signaturen'))
  }, [])

  useEffect(() => {
    void laden().catch(() => setListe([]))
    void api.holen<KontoZeile[]>('/api/konten').then(setKonten).catch(() => setKonten([]))
  }, [laden])

  async function mit<T>(tun: () => Promise<T>) {
    setFehler('')
    try {
      const ergebnis = await tun()
      await laden()
      return ergebnis
    } catch (f) {
      setFehler(servermeldung(f, t('anmeldung.fehler_allgemein')))
      return null
    }
  }

  async function speichern(s: SignaturZeile) {
    const nutzdaten = { name: s.name, html: s.html, konto_id: s.konto_id, standard: s.standard }
    const ergebnis = await mit(() =>
      s.id
        ? api.aendern<SignaturZeile>(`/api/signaturen/${s.id}`, nutzdaten)
        : api.senden<SignaturZeile>('/api/signaturen', nutzdaten),
    )
    if (ergebnis) setOffen(null)
  }

  if (liste === null) return <div className="h-24" />

  if (offen) {
    return (
      <div className="flex max-w-[720px] flex-col gap-4">
        <Field label={t('signaturen.name')} value={offen.name} onChange={(e) => setOffen({ ...offen, name: e.target.value })} />
        <SelectField
          label={t('signaturen.postfach')}
          hints={[t('signaturen.postfach_hinweis')]}
          value={offen.konto_id}
          onChange={(e) => setOffen({ ...offen, konto_id: e.target.value })}
          options={[{ value: '', label: t('signaturen.alle_postfaecher') }, ...konten.map((k) => ({ value: k.id, label: k.adresse }))]}
        />

        <div className="flex min-h-[220px] flex-col overflow-hidden rounded-lg border border-line bg-surface-1">
          <Editor
            inhalt={offen.html}
            aufAendern={(html) => setOffen((alt) => (alt ? { ...alt, html } : alt))}
            // Ein Bild (Logo) steht eingebettet in der Signatur (Issue #24); beim
            // Senden macht der Server daraus einen Teil der Mail. ⚠️ Klein halten:
            // Es fährt bei **jeder** Mail mit, darum die Grenze.
            aufBild={async (datei) => {
              const bild = await signaturBild(datei)
              setFehler(
                bild.grund === 'zu_gross'
                  ? t('signaturen.bild_zu_gross', { kb: SIGNATURBILD_KB, name: datei.name })
                  : bild.grund === 'keine_bilddatei'
                    ? t('signaturen.bild_keine_bilddatei', { name: datei.name })
                    : '',
              )
              return bild.quelle ?? ''
            }}
          />
        </div>

        <CheckboxRow checked={offen.standard} label={t('signaturen.standard')} hint={t('signaturen.standard_hinweis')} onChange={(an) => setOffen({ ...offen, standard: an })} />

        {fehler && <p className="text-[13px] text-danger">{fehler}</p>}

        <div className="flex items-center gap-2">
          <Button icon="Check" kind="primary" onClick={() => void speichern(offen)}>
            {t('signaturen.speichern')}
          </Button>
          <Button icon="X" kind="secondary" onClick={() => setOffen(null)}>
            {t('aktion.abbrechen')}
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-2">
        <Button kind="primary" icon={Plus} onClick={() => setOffen(leer())}>
          {t('signaturen.neu')}
        </Button>
        <span className="flex-1" />
        {fehler && <span className="text-[13px] text-danger">{fehler}</span>}
      </div>

      {liste.length === 0 ? (
        <EmptyState
          icon={<PenLine />}
          title={t('signaturen.leer')}
          description={t('signaturen.leer_text')}
        />
      ) : (
        <ul className="flex flex-col gap-2">
          {liste.map((s) => (
            <li
              key={s.id}
              className="flex items-center gap-3 rounded-lg border border-line bg-surface-2 px-3 py-2.5"
            >
              <button type="button" onClick={() => setOffen(s)} className="min-w-0 flex-1 text-left">
                <span className="block truncate text-[13px] font-medium text-fg-1">
                  {s.name}
                  {s.standard && (
                    <span className="ml-2 text-[11px] font-normal text-accent-text">
                      {t('signaturen.standard_kurz')}
                    </span>
                  )}
                </span>
                <span className="block truncate text-[12px] text-fg-3">
                  {konten.find((k) => k.id === s.konto_id)?.adresse ??
                    t('signaturen.alle_postfaecher')}
                </span>
              </button>
              <Button kind="danger" size="sm" icon={Trash2} onClick={() =>
                  void (async () => {
                    const ja = await fragen({
                      titel: t('signaturen.entfernen'),
                      text: t('signaturen.entfernen_sicher', { name: s.name }),
                      knopf: t('signaturen.entfernen'),
                      gefaehrlich: true,
                    })
                    if (ja !== true) return
                    await mit(() => api.loeschen(`/api/signaturen/${s.id}`))
                  })()
                }>{t('signaturen.entfernen')}</Button>
            </li>
          ))}
        </ul>
      )}
      {nachfrage}
    </div>
  )
}
