/* Regeln — wenn etwas zutrifft, tu etwas.
 *
 * ⚠️ **Die Reihenfolge ist Teil der Bedeutung.** Regeln laufen von oben nach
 * unten; deshalb steht die Nummer sichtbar davor und lässt sich verschieben.
 * Eine Liste, deren Reihenfolge wirkt, aber nicht zu sehen ist, erzeugt
 * Ergebnisse, die niemand erklären kann.
 *
 * ⚠️ **„Danach aufhören" wird erklärt, nicht nur angeboten.** Ohne diesen
 * Haken läuft eine Nachricht durch alle Regeln, und die letzte schiebt sie
 * dorthin zurück, wo die erste sie gerade weggeholt hat — der häufigste Grund
 * für „meine Regeln tun nichts".
 */
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Play, Plus, SlidersHorizontal, Trash2 } from 'lucide-react'
import { api } from '../api/client'
import { schlagworteLaden } from '../api/laden'
import { useNachfrage } from '../components/Nachfrage'
import type { Schlagwort } from '../daten/typen'
import { EmptyState } from '../ds'
import { Button, CheckboxRow, Field, IconButton, SelectField } from '../vendor/nexui'
import { servermeldung } from '../lib/servermeldung'
import { GRUPPENTITEL } from '../ds/beschriftung'

interface Bedingung {
  feld: string
  vergleich: string
  wert: string
}

interface Aktion {
  art: string
  wert: string
}

export interface RegelZeile {
  id: number
  name: string
  aktiv: boolean
  reihenfolge: number
  konto_id: string
  verknuepfung: string
  bedingungen: Bedingung[]
  aktionen: Aktion[]
  stopp: boolean
}

interface OrdnerZeile {
  id: number
  name: string
  pfad: string
  rolle?: string
}

interface KontoZeile {
  id: string
  adresse: string
  anzeigename: string
}

const FELDER = ['von', 'an', 'betreff', 'inhalt']
const VERGLEICHE = ['enthaelt', 'enthaelt_nicht', 'ist', 'beginnt', 'endet']
const ARTEN = ['verschieben', 'gelesen', 'markieren', 'schlagwort', 'loeschen']

/** Was der Rechtsklick „Regel erstellen …" an einer Mail mitgibt. */
export interface RegelVorlage {
  kontoId: string
  absender: string
}

/* Die Regel aus einer Mail: „Von enthält <Adresse>", verschieben in einen
   Ordner desselben Postfachs. Der Zielordner bleibt leer; den wählt der
   Mensch, und der Server weist eine Regel ohne Ziel ab, statt zu raten. */
function regelAus(vorlage: RegelVorlage): RegelZeile {
  return {
    ...leereRegel(),
    konto_id: vorlage.kontoId,
    bedingungen: [{ feld: 'von', vergleich: 'enthaelt', wert: vorlage.absender }],
    aktionen: [{ art: 'verschieben', wert: '' }],
  }
}

function leereRegel(): RegelZeile {
  return {
    id: 0,
    name: '',
    aktiv: true,
    reihenfolge: 0,
    konto_id: '',
    verknuepfung: 'und',
    bedingungen: [{ feld: 'von', vergleich: 'enthaelt', wert: '' }],
    aktionen: [{ art: 'gelesen', wert: '' }],
    stopp: true,
  }
}

interface Props {
  /** Kommt vom Rechtsklick auf eine Mail; öffnet das Formular vorbelegt. */
  vorlage?: RegelVorlage | null
  aufVorlageGenommen?: () => void
}

export function Regeln({ vorlage = null, aufVorlageGenommen }: Props = {}) {
  const { t } = useTranslation()
  const { fragen, fenster: nachfrage } = useNachfrage()
  const [liste, setListe] = useState<RegelZeile[] | null>(null)
  const [konten, setKonten] = useState<KontoZeile[]>([])
  const [ordner, setOrdner] = useState<Record<string, OrdnerZeile[]>>({})
  const [marken, setMarken] = useState<Schlagwort[]>([])
  // ⚠️ Bis die Ordner da sind, ist „Jetzt anwenden" gesperrt. Ein Klick davor
  // hätte eine leere Auswahl gehabt und stumm nichts getan.
  const [ordnerGeladen, setOrdnerGeladen] = useState(false)
  const [offen, setOffen] = useState<RegelZeile | null>(null)
  const [fehler, setFehler] = useState('')
  const [meldung, setMeldung] = useState('')

  const laden = useCallback(async () => {
    setListe(await api.holen<RegelZeile[]>('/api/regeln'))
  }, [])

  useEffect(() => {
    void laden().catch(() => setListe([]))
    void schlagworteLaden()
      .then(setMarken)
      .catch(() => setMarken([]))
    void api
      .holen<KontoZeile[]>('/api/konten')
      .then(async (k) => {
        setKonten(k)
        const listen = await Promise.all(
          k.map((konto) => api.holen<OrdnerZeile[]>(`/api/konten/${konto.id}/ordner`)),
        )
        setOrdner(Object.fromEntries(k.map((konto, i) => [konto.id, listen[i]])))
        setOrdnerGeladen(true)
      })
      .catch(() => setKonten([]))
  }, [laden])

  useEffect(() => {
    if (!vorlage) return
    setOffen(regelAus(vorlage))
    aufVorlageGenommen?.()
  }, [vorlage, aufVorlageGenommen])

  /* „Jetzt anwenden": die Regeln über einen Ordner laufen lassen, der schon
     voll ist. Im Abgleich laufen sie nur über Neues; wer eine Regel anlegt,
     hat die dreitausend alten Mails aber schon liegen. ⚠️ Gefragt wird nach
     dem Ordner, nicht nach „allen": Ein Lauf über alle Ordner schöbe Post
     zurück, die jemand von Hand woandershin geräumt hat. */
  async function jetztAnwenden() {
    const werte = konten.flatMap((k) =>
      (ordner[k.id] ?? []).map((o) => ({
        wert: String(o.id),
        text: konten.length > 1 ? `${k.adresse} · ${o.pfad}` : o.pfad,
      })),
    )
    if (!werte.length) return
    const posteingang = konten
      .flatMap((k) => ordner[k.id] ?? [])
      .find((o) => o.rolle === 'posteingang')
    const antwort = await fragen({
      titel: t('regeln.anwenden'),
      text: t('regeln.anwenden_text'),
      knopf: t('regeln.anwenden_los'),
      auswahl: {
        beschriftung: t('regeln.anwenden_ordner'),
        werte,
        vorgabe: posteingang ? String(posteingang.id) : undefined,
      },
    })
    if (typeof antwort !== 'object' || !antwort?.ja) return
    const stand = await mit(
      () =>
        api.senden<{ geprueft: number; getroffen: number }>('/api/regeln/anwenden', {
          ordner_id: Number(antwort.wert),
        }),
    )
    if (stand) {
      setMeldung(
        t('regeln.anwenden_fertig', { getroffen: stand.getroffen, geprueft: stand.geprueft }),
      )
    }
  }

  async function mit<T>(tun: () => Promise<T>, erfolg = '') {
    setFehler('')
    setMeldung('')
    try {
      const ergebnis = await tun()
      await laden()
      if (erfolg) setMeldung(erfolg)
      return ergebnis
    } catch (f) {
      setFehler(servermeldung(f, t('anmeldung.fehler_allgemein')))
      return null
    }
  }

  async function speichern(regel: RegelZeile) {
    const nutzdaten = {
      name: regel.name,
      aktiv: regel.aktiv,
      konto_id: regel.konto_id,
      verknuepfung: regel.verknuepfung,
      bedingungen: regel.bedingungen,
      aktionen: regel.aktionen,
      stopp: regel.stopp,
      reihenfolge: regel.reihenfolge,
    }
    const ergebnis = await mit(() =>
      regel.id
        ? api.aendern<RegelZeile>(`/api/regeln/${regel.id}`, nutzdaten)
        : api.senden<RegelZeile>('/api/regeln', nutzdaten),
    )
    if (ergebnis) setOffen(null)
  }

  /** Zwei Regeln tauschen die Plätze. Beide werden gespeichert. */
  async function schieben(index: number, richtung: -1 | 1) {
    if (!liste) return
    const andere = index + richtung
    if (andere < 0 || andere >= liste.length) return
    const a = liste[index]
    const b = liste[andere]
    await mit(async () => {
      await api.aendern(`/api/regeln/${a.id}`, { ...a, reihenfolge: b.reihenfolge })
      await api.aendern(`/api/regeln/${b.id}`, { ...b, reihenfolge: a.reihenfolge })
    })
  }

  if (liste === null) return <div className="h-24" />

  if (offen) {
    return (
      <Formular
        regel={offen}
        konten={konten}
        ordner={ordner}
        marken={marken}
        fehler={fehler}
        aufAendern={setOffen}
        aufSpeichern={() => void speichern(offen)}
        aufAbbrechen={() => {
          setOffen(null)
          setFehler('')
        }}
      />
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-2">
        <Button kind="primary" icon={Plus} onClick={() => setOffen(leereRegel())}>
          {t('regeln.neu')}
        </Button>
        {liste.some((r) => r.aktiv) && (
          <Button kind="secondary" icon={Play} disabled={!ordnerGeladen} onClick={() => void jetztAnwenden()}>
            {t('regeln.anwenden')}
          </Button>
        )}
        <span className="flex-1" />
        {meldung && <span className="text-[13px] text-accent-text">{meldung}</span>}
        {fehler && <span className="text-[13px] text-danger">{fehler}</span>}
      </div>

      {liste.length === 0 ? (
        <EmptyState
          icon={<SlidersHorizontal />}
          title={t('regeln.leer')}
          description={t('regeln.leer_text')}
        />
      ) : (
        <ul className="flex flex-col gap-2">
          {liste.map((r, i) => (
            /* ⚠️ **Umbrechen statt quetschen** (20.12.2026): Bei 420 px bekam der Name
               0 px, und „Regel entfernen“ stand über den Rand. Wie die Schlagworte und
               nexui `Row` bricht die Zeile um; der Name verlangt 12rem (wie der Lesekopf),
               die Knöpfe gehen zusammen in die nächste Zeile. */
            <li
              key={r.id}
              className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-line bg-surface-2 px-3 py-2.5"
            >
              {/* Die Nummer steht sichtbar davor: Die Reihenfolge wirkt. */}
              <span className="w-5 shrink-0 text-right text-[12px] tabular-nums text-fg-4">
                {i + 1}
              </span>
              <button
                type="button"
                onClick={() => setOffen(r)}
                className="min-w-[min(12rem,100%)] flex-1 text-left"
              >
                <span className="block truncate text-[13px] font-medium text-fg-1">{r.name}</span>
                <span className="block truncate text-[12px] text-fg-3">
                  {t(`regeln.zusammenfassung`, {
                    bedingungen: r.bedingungen.length,
                    aktionen: r.aktionen.length,
                  })}
                  {r.stopp ? ` · ${t('regeln.stopp_kurz')}` : ''}
                </span>
              </button>
              <div className="ml-auto flex min-w-0 flex-wrap items-center gap-2">
                <CheckboxRow checked={r.aktiv} label={t('regeln.aktiv')} onChange={(an) =>
                    void mit(() => api.aendern(`/api/regeln/${r.id}`, { ...r, aktiv: an }))
                  } />
                <IconButton icon="ArrowUp" aria-label={t('regeln.hoch')} disabled={i === 0} onClick={() => void schieben(i, -1)} />
                <IconButton icon="ArrowDown" aria-label={t('regeln.runter')} disabled={i === liste.length - 1} onClick={() => void schieben(i, 1)} />
                <Button kind="danger" size="sm" icon={Trash2} onClick={() =>
                    void (async () => {
                      const ja = await fragen({
                        titel: t('regeln.entfernen'),
                        text: t('regeln.entfernen_sicher', { name: r.name }),
                        knopf: t('regeln.entfernen'),
                        gefaehrlich: true,
                      })
                      if (ja !== true) return
                      await mit(() => api.loeschen(`/api/regeln/${r.id}`))
                    })()
                  }>{t('regeln.entfernen')}</Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {nachfrage}
    </div>
  )
}

function Formular({
  regel,
  konten,
  ordner,
  marken,
  fehler,
  aufAendern,
  aufSpeichern,
  aufAbbrechen,
}: {
  regel: RegelZeile
  konten: KontoZeile[]
  ordner: Record<string, OrdnerZeile[]>
  marken: Schlagwort[]
  fehler: string
  aufAendern: (r: RegelZeile) => void
  aufSpeichern: () => void
  aufAbbrechen: () => void
}) {
  const { t } = useTranslation()

  // Zielordner: nur die des gewählten Postfachs. Eine Regel, die quer über
  // Konten schiebt, gibt es nicht — der Server weist sie ohnehin ab.
  const ziele = regel.konto_id
    ? (ordner[regel.konto_id] ?? [])
    : Object.values(ordner).flat()

  const setzen = (teil: Partial<RegelZeile>) => aufAendern({ ...regel, ...teil })

  return (
    <div className="flex max-w-[720px] flex-col gap-4">
      <Field label={t('regeln.name')} placeholder={t('regeln.name_platzhalter')} value={regel.name} onChange={(e) => setzen({ name: e.target.value })} />

      <SelectField
        label={t('regeln.postfach')}
        hints={[t('regeln.postfach_hinweis')]}
        value={regel.konto_id}
        onChange={(e) => setzen({ konto_id: e.target.value })}
        options={[
          { value: '', label: t('regeln.alle_postfaecher') },
          ...konten.map((k) => ({ value: k.id, label: k.adresse })),
        ]}
      />

      {/* --- Bedingungen ------------------------------------------------- */}
      <fieldset className="flex flex-col gap-3 rounded-lg border border-line bg-surface-2 p-4">
        <legend className={`px-1 ${GRUPPENTITEL}`}>
          {t('regeln.wenn')}
        </legend>

        <SelectField
          label={t('regeln.verknuepfung')}
          value={regel.verknuepfung}
          onChange={(e) => setzen({ verknuepfung: e.target.value })}
          options={[
            { value: 'und', label: t('regeln.und') },
            { value: 'oder', label: t('regeln.oder') },
          ]}
        />

        {regel.bedingungen.map((b, i) => (
          <div key={i} className="flex flex-wrap items-end gap-2">
            <div className="w-[140px]">
              <SelectField
                label={t('regeln.feld')}
                value={b.feld}
                onChange={(e) => {
                  const neu = [...regel.bedingungen]
                  neu[i] = { ...b, feld: e.target.value }
                  setzen({ bedingungen: neu })
                }}
                options={[
                  ...FELDER.map((f) => ({ value: f, label: t(`regeln.feld_${f}`) })),
                ]}
              />
            </div>
            <div className="w-[180px]">
              <SelectField
                label={t('regeln.vergleich')}
                value={b.vergleich}
                onChange={(e) => {
                  const neu = [...regel.bedingungen]
                  neu[i] = { ...b, vergleich: e.target.value }
                  setzen({ bedingungen: neu })
                }}
                options={[
                  ...VERGLEICHE.map((v) => ({ value: v, label: t(`regeln.vergleich_${v}`) })),
                ]}
              />
            </div>
            <div className="min-w-[200px] flex-1">
              <Field label={t('regeln.wert')} value={b.wert} onChange={(e) => {
                  const neu = [...regel.bedingungen]
                  neu[i] = { ...b, wert: e.target.value }
                  setzen({ bedingungen: neu })
                }} />
            </div>
            <Button kind="danger" size="sm" icon={Trash2} disabled={regel.bedingungen.length === 1} onClick={() => setzen({ bedingungen: regel.bedingungen.filter((_, j) => j !== i) })}>{t('regeln.bedingung_weg')}</Button>
          </div>
        ))}

        {/* ⚠️ Steht der Betreiber auf „Inhalt", muss er wissen, wie weit das
            reicht: Texte holt nexmail erst beim Öffnen. */}
        {regel.bedingungen.some((b) => b.feld === 'inhalt') && (
          <p className="text-[12px] text-warning">{t('regeln.inhalt_hinweis')}</p>
        )}

        <Button kind="secondary" icon={Plus} size="sm" onClick={() =>
            setzen({
              bedingungen: [...regel.bedingungen, { feld: 'von', vergleich: 'enthaelt', wert: '' }],
            })
          }>
          {t('regeln.bedingung_dazu')}
        </Button>
      </fieldset>

      {/* --- Aktionen ---------------------------------------------------- */}
      <fieldset className="flex flex-col gap-3 rounded-lg border border-line bg-surface-2 p-4">
        <legend className={`px-1 ${GRUPPENTITEL}`}>
          {t('regeln.dann')}
        </legend>

        {regel.aktionen.map((a, i) => (
          <div key={i} className="flex flex-wrap items-end gap-2">
            <div className="w-[200px]">
              <SelectField
                label={t('regeln.aktion')}
                value={a.art}
                onChange={(e) => {
                  const neu = [...regel.aktionen]
                  neu[i] = { ...a, art: e.target.value, wert: '' }
                  setzen({ aktionen: neu })
                }}
                options={[
                  ...ARTEN.map((art) => ({ value: art, label: t(`regeln.aktion_${art}`) })),
                ]}
              />
            </div>
            {a.art === 'verschieben' && (
              <div className="min-w-[220px] flex-1">
                <SelectField
                  label={t('regeln.zielordner')}
                  value={a.wert}
                  onChange={(e) => {
                    const neu = [...regel.aktionen]
                    neu[i] = { ...a, wert: e.target.value }
                    setzen({ aktionen: neu })
                  }}
                  options={[
                    { value: '', label: '—' },
                    ...ziele.map((o) => ({ value: String(o.id), label: o.pfad })),
                  ]}
                />
              </div>
            )}
            {/* ⚠️ **Der Wert ist das Atom, nicht der Name.** Umbenennen ändert
                nur die Anzeige; eine Regel mit dem Namen liefe danach ins Leere. */}
            {a.art === 'schlagwort' && (
              <div className="min-w-[220px] flex-1">
                <SelectField
                  label={t('regeln.schlagwort')}
                  value={a.wert}
                  hints={marken.length === 0 ? [t('regeln.schlagwort_keins')] : []}
                  onChange={(e) => {
                    const neu = [...regel.aktionen]
                    neu[i] = { ...a, wert: e.target.value }
                    setzen({ aktionen: neu })
                  }}
                  options={[
                    { value: '', label: '—' },
                    ...marken.map((s) => ({ value: s.atom, label: s.name })),
                  ]}
                />
              </div>
            )}
            <Button kind="danger" size="sm" icon={Trash2} disabled={regel.aktionen.length === 1} onClick={() => setzen({ aktionen: regel.aktionen.filter((_, j) => j !== i) })}>{t('regeln.aktion_weg')}</Button>
          </div>
        ))}

        <Button kind="secondary" icon={Plus} size="sm" onClick={() => setzen({ aktionen: [...regel.aktionen, { art: 'gelesen', wert: '' }] })}>
          {t('regeln.aktion_dazu')}
        </Button>
      </fieldset>

      <CheckboxRow checked={regel.stopp} label={t('regeln.stopp')} hint={t('regeln.stopp_hinweis')} onChange={(an) => setzen({ stopp: an })} />

      {fehler && <p className="text-[13px] text-danger">{fehler}</p>}

      <div className="flex items-center gap-2">
        <Button icon="Check" kind="primary" onClick={aufSpeichern}>
          {t('regeln.speichern')}
        </Button>
        <Button icon="X" kind="secondary" onClick={aufAbbrechen}>
          {t('aktion.abbrechen')}
        </Button>
      </div>
    </div>
  )
}
