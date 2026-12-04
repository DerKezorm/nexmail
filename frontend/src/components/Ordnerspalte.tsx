/* Die Ordnerspalte — die Wahrheit darueber, wo eine Nachricht liegt.
 *
 * Aufbau von oben nach unten:
 *
 *   "Alle Posteingaenge"  — der Sammel-Blick, immer da
 *   Favoriten            — quer ueber alle Postfaecher, nur wenn welche da sind
 *   je Postfach ein Baum — einklappbar auf den blossen Namen
 *
 * Zwei Feinheiten, die man leicht falsch macht:
 *
 * 1. **Ein Favorit traegt den Punkt seines Postfachs.** Drei Postfaecher
 *    haben drei Ordner namens "Posteingang" - ohne Punkt waeren drei
 *    gleichnamige Zeilen untereinander nicht auseinanderzuhalten.
 * 2. **Ein eingeklapptes Postfach zeigt weiter seine Ungelesen-Zahl.** Sonst
 *    versteckt das Einklappen genau die Angabe, wegen der man hinsieht - und
 *    dann klappt man es doch wieder auf.
 *
 * Sonderordner zuerst, in der Reihenfolge, in der man sie braucht; darunter
 * die eigenen. Nicht abonnierte Ordner erscheinen gar nicht - iCloud und
 * Gmail legen welche an, die niemand sehen will.
 */
import { Postfachzeichen, type Postfachmerkmale } from './Postfachzeichen'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Archive,
  ChevronDown,
  ChevronRight,
  Clock,
  FileText,
  Flag,
  Folder,
  Inbox,
  MoreHorizontal,
  Send,
  ShieldAlert,
  Star,
  Trash2,
} from 'lucide-react'
import type { ReactNode } from 'react'
import type { Konto, Ordner, OrdnerRolle } from '../daten/typen'
import { gruppenVon } from './Postfachgruppen'
import { elternVon, istWiedervorlage, ordnerName } from '../lib/ordnername'
import { useGemerkt } from '../lib/haken'
import {
  elternKarte,
  istSichtbar,
  mitKindern,
  nachkommen,
  OFFEN_SCHLUESSEL,
  SCHALTER_SCHLUESSEL,
  umschalten,
} from '../lib/ordnerklappen'

/* ⚠️ **„Markierte" ist ein Ziel, kein Ordner.**
 *
 * Es liegt in keinem Postfach, sondern quer über allen: Was man sich vormerkt,
 * merkt man sich als Mensch, nicht je Konto. Ein Filter über der Liste hätte
 * das nicht geleistet — der wirkt immer nur auf den gerade offenen Ordner.
 *
 * „Ausgang" genauso: Die Warteschlange liegt in nexmail, nicht beim Anbieter —
 * ein geplanter Versand gehört zu keinem IMAP-Ordner. */
export type Ziel =
  | { typ: 'alle' }
  | { typ: 'markiert' }
  | { typ: 'ausgang' }
  | { typ: 'ordner'; id: string }

const SYMBOL: Record<OrdnerRolle, ReactNode> = {
  posteingang: <Inbox />,
  gesendet: <Send />,
  entwuerfe: <FileText />,
  archiv: <Archive />,
  junk: <ShieldAlert />,
  papierkorb: <Trash2 />,
  eigen: <Folder />,
}

/** Reihenfolge der Sonderordner. Eigene haengen sich hinten an. */
const RANG: Record<OrdnerRolle, number> = {
  posteingang: 0,
  gesendet: 1,
  entwuerfe: 2,
  archiv: 3,
  junk: 4,
  papierkorb: 5,
  eigen: 6,
}

/* Welche Ordner einen übersetzten Namen tragen und warum: lib/ordnername.ts. */
const anzeigename = ordnerName


interface Props {
  konten: Konto[]
  ordner: Ordner[]
  ziel: Ziel
  aufZiel: (z: Ziel) => void
  /** Was unten steht: die Profilzeile mit dem Weg in die Einstellungen (bis
   *  23.11.2026 stand hier „Postfach hinzufügen"). */
  fuss?: ReactNode
  aufKontext: (e: React.MouseEvent, o: Ordner) => void
  /** Kennungen der Ordner, die oben unter "Favoriten" stehen. */
  favoriten: string[]
  /** Kennungen der Postfaecher, deren Baum zugeklappt ist. */
  eingeklappt: string[]
  aufEinklappen: (kontoId: string) => void
  /** Fallengelassene Nachrichten in diesen Ordner verschieben. */
  aufAblegen?: (ordnerId: string, ids: string[]) => void
  /** Gesetzt heißt: Jeder Ordner trägt ein sichtbares „…", das sein Menü als
   *  Blatt öffnet. ⚠️ Nur schmal gesetzt: Am Telefon gibt es keinen
   *  Rechtsklick, und ein langer Druck wäre ein Griff, den man nicht sieht. */
  aufMenue?: (o: Ordner) => void
  /* ⚠️ **Das gewählte Schlagwort wohnt oben, nicht hier.** Es beschränkt
     nicht nur den Baum, sondern auch „Alle Posteingänge" und „Markierte" —
     und die holt `App` beim Server. Ein Zustand nur in dieser Spalte hieße:
     Der Baum zeigt „privat", die Liste zeigt alles. */
  gruppe: string
  /** Wie viele Nachrichten im Postausgang warten — geplant oder liegen
   *  geblieben. 0 blendet die Zeile aus: Ein Ausgang, der fast immer leer
   *  ist, waere sonst eine Zeile, die fast immer nichts sagt. */
  ausgangZahl: number
  /** Wartende Wiedervorlage-Eintraege je Postfach (kontoId → Zahl). Die Zahl
   *  steht an der Zeile des Wiedervorlage-Ordners, wenn sie groesser 0 ist. */
  wiedervorlageZahlen?: Record<string, number>
}


export function Ordnerspalte({
  konten,
  ordner,
  ziel,
  aufZiel,
  fuss,
  aufKontext,
  aufMenue,
  favoriten,
  eingeklappt,
  aufEinklappen,
  aufAblegen,
  gruppe,
  ausgangZahl,
  wiedervorlageZahlen = {},
}: Props) {
  // Über welchem Ordner der Zeiger gerade schwebt. ⚠️ Ohne sichtbares Ziel
  // ist Ziehen ein Ratespiel: Man lässt los und weiß erst hinterher, wo es
  // gelandet ist.
  const [ueber, setUeber] = useState<string | null>(null)
  const { t } = useTranslation()
  // Unterordner auf- und zuklappen (Issue #32), siehe lib/ordnerklappen.ts.
  const [klappbar] = useGemerkt<boolean>(SCHALTER_SCHLUESSEL, true)
  const [offen, setOffen] = useGemerkt<string[]>(OFFEN_SCHLUESSEL, [])
  const offenMenge = new Set(offen)

  // ⚠️ Die Zahl an „Alle Posteingänge" folgt demselben Schlagwort wie die
  // Liste dahinter. Eine Zahl, die mehr verspricht als der Klick zeigt, ist
  // schlimmer als keine.
  const schlagworte = gruppenVon(konten)

  // Ein Schlagwort, das an keinem Postfach mehr hängt, darf nicht alles
  // ausblenden — sonst steht die Spalte nach dem Löschen eines Postfachs leer
  // da und niemand weiß, warum.
  const gewaehlt = schlagworte.some((w) => w.toLowerCase() === gruppe.toLowerCase()) ? gruppe : ''
  const sichtbareKonten = gewaehlt
    ? konten.filter((k) => (k.tags ?? []).some((w) => w.toLowerCase() === gewaehlt.toLowerCase()))
    : konten

  const ungelesenGesamt = ordner
    .filter((o) => o.rolle === 'posteingang')
    .filter((o) => sichtbareKonten.some((k) => k.id === o.kontoId))
    .reduce((s, o) => s + o.ungelesen, 0)


  // Reihenfolge wie angeheftet, nicht alphabetisch: Wer etwas nach oben legt,
  // legt es an eine Stelle.
  const angeheftet = favoriten
    .map((id) => ordner.find((o) => o.id === id))
    .filter((o): o is Ordner => Boolean(o))
    /* ⚠️ **Favoriten folgen dem Schlagwort, „Alle Posteingänge" nicht.**
       Das ist kein Versehen: „Alle Posteingänge" ist ausdrücklich der Ort, an
       dem nichts fehlt — ein Favorit dagegen ist ein Ordner in genau einem
       Postfach, und ein Arbeitsordner unter „privat" wäre dieselbe
       Vermischung, die der Umschalter aufheben soll. */
    .filter((o) => sichtbareKonten.some((k) => k.id === o.kontoId))

  function farbeVon(kontoId: string) {
    return konten.find((k) => k.id === kontoId)
  }


  return (
    <div className="flex h-full min-h-0 flex-col bg-surface-1">
      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        {/* Die Schlagworte der Postfächer stehen seit dem 22.11.2026 als
            Reiter über der ganzen Mail-Ansicht (`Postfachgruppen.tsx`), nicht
            mehr als Pillen hier. Gefiltert wird der Baum weiter hier. */}
        <Zeile
          symbol={<Inbox />}
          /* ⚠️ **„Alle Posteingänge" folgt dem Schlagwort.**
              Eine Sammelansicht, die den Filter
              ignoriert, macht das Umschalten wertlos. */
          name={t('ordner.alle_posteingaenge')}
          ungelesen={ungelesenGesamt}
          aktiv={ziel.typ === 'alle'}
          onClick={() => aufZiel({ typ: 'alle' })}
        />

        <Zeile
          symbol={<Flag />}
          name={t('ordner.markierte')}
          ungelesen={0}
          aktiv={ziel.typ === 'markiert'}
          onClick={() => aufZiel({ typ: 'markiert' })}
        />

        {/* Der Postausgang — nur sichtbar, wenn etwas wartet. Die Zahl sagt
            wie viel; das Schlagwort filtert hier nicht, denn die Warteschlange
            gehört zu keinem Postfachbaum. */}
        {ausgangZahl > 0 && (
          <Zeile
            symbol={<Clock />}
            name={t('ordner.postausgang')}
            ungelesen={ausgangZahl}
            aktiv={ziel.typ === 'ausgang'}
            onClick={() => aufZiel({ typ: 'ausgang' })}
          />
        )}

        {angeheftet.length > 0 && (
          <section className="mt-4">
            <div className="flex items-center gap-2 px-2 pb-1">
              <Star className="size-3 shrink-0 fill-current text-warning" />
              <span className="truncate text-[12px] font-semibold tracking-[0.06em] text-fg-3 uppercase">
                {t('ordner.favoriten')}
              </span>
            </div>
            {angeheftet.map((o) => (
              <Zeile
                key={`fav-${o.id}`}
                symbol={SYMBOL[o.rolle]}
                /* ⚠️ **Der Punkt allein genügt nicht.** Zwei Postfächer haben
                   beide einen „Posteingang"; unter „Favoriten" stünde er
                   zweimal gleich, und nur die Farbe unterschiede sie — das
                   liest niemand ab. Der Name des Postfachs muss dastehen. */
                name={`${anzeigename(o, t)} (${
                  konten.find((k) => k.id === o.kontoId)?.anzeigename ?? '?'
                })`}
                punkt={farbeVon(o.kontoId)}
                ungelesen={o.ungelesen}
                wartend={istWiedervorlage(o) ? (wiedervorlageZahlen[o.kontoId] ?? 0) : 0}
                aktiv={ziel.typ === 'ordner' && ziel.id === o.id}
                onClick={() => aufZiel({ typ: 'ordner', id: o.id })}
                onContextMenu={(e) => aufKontext(e, o)}
                aufMenue={aufMenue ? () => aufMenue(o) : undefined}
                ablegbar={Boolean(aufAblegen)}
                ueber={ueber === o.id}
                aufUeber={(an) => setUeber(an ? o.id : null)}
                aufAblegen={(ids) => aufAblegen?.(o.id, ids)}
              />
            ))}
            {/* Eine dezente Linie trennt die Favoriten von den Postfächern
                darunter (22.11.2026): Sonst lasen sich die Postfächer wie
                weitere Favoriten. */}
            <hr aria-hidden className="mx-2 mt-3 mb-0 border-0 border-t border-line-subtle" />
          </section>
        )}

        {sichtbareKonten.map((k) => {
          const zu = eingeklappt.includes(k.id)
          const eigene = ordner.filter((o) => o.kontoId === k.id)
          const meine = baumBilden(eigene)
          const eltern = elternKarte(eigene)
          const mitK = klappbar ? mitKindern(eltern) : new Set<string>()
          // ⚠️ Die Rinne für den Pfeil nur in Postfächern mit Unterordnern:
          // Sonst rückt eine flache Liste ohne Grund nach rechts.
          const rinne = mitK.size > 0
          const zahlVon = (o: Ordner) => (o.rolle === 'papierkorb' || o.rolle === 'junk' ? 0 : o.ungelesen)
          const sichtbar = klappbar ? meine.filter(({ ordner: o }) => istSichtbar(o.id, eltern, offenMenge)) : meine
          const ungelesenHier = meine.reduce(
            (s, { ordner: o }) => s + (o.rolle === 'papierkorb' ? 0 : o.ungelesen),
            0,
          )

          return (
            <section key={k.id} className="mt-4">
              <button
                type="button"
                onClick={() => aufEinklappen(k.id)}
                aria-expanded={!zu}
                title={zu ? t('ordner.postfach_ausklappen') : t('ordner.postfach_einklappen')}
                className="flex w-full items-center gap-1.5 rounded-md px-2 py-1 text-left transition-colors duration-[var(--dur-fast)] hover:bg-surface-3"
              >
                {zu ? (
                  <ChevronRight className="size-3.5 shrink-0 text-fg-4" />
                ) : (
                  <ChevronDown className="size-3.5 shrink-0 text-fg-4" />
                )}
                <Postfachzeichen konto={k} />
                <span className="min-w-0 flex-1 truncate text-[12px] font-semibold tracking-[0.06em] text-fg-3 uppercase">
                  {k.anzeigename}
                </span>
                {/* Zugeklappt zeigt der Kopf, was darunter liegt. */}
                {zu && ungelesenHier > 0 && (
                  <span className="shrink-0 text-[11px] font-semibold tabular-nums text-fg-3">
                    {ungelesenHier}
                  </span>
                )}
              </button>

              {!zu &&
                sichtbar.map(({ ordner: o, tiefe }) => {
                  const hatKinder = mitK.has(o.id)
                  const ordnerZu = hatKinder && !offenMenge.has(o.id)
                  /* Zugeklappt zählt der Ordner mit, was in ihm liegt, wie
                     der Kopf eines zugeklappten Postfachs. */
                  const ungelesen = ordnerZu
                    ? nachkommen(o.id, eltern).reduce(
                        (s, id) => s + zahlVon(eigene.find((x) => x.id === id) ?? o),
                        o.ungelesen,
                      )
                    : o.ungelesen
                  return (
                  <Zeile
                    key={o.id}
                    tiefe={tiefe}
                    rinne={rinne}
                    klappe={
                      hatKinder
                        ? { zu: ordnerZu, umschalten: (zweig) => setOffen(umschalten(offen, o.id, eltern, zweig)) }
                        : undefined
                    }
                    symbol={SYMBOL[o.rolle]}
                    name={anzeigename(o, t)}
                    ungelesen={ungelesen}
                    wartend={istWiedervorlage(o) ? (wiedervorlageZahlen[o.kontoId] ?? 0) : 0}
                    stern={favoriten.includes(o.id)}
                    aktiv={ziel.typ === 'ordner' && ziel.id === o.id}
                    onContextMenu={(e) => aufKontext(e, o)}
                    aufMenue={aufMenue ? () => aufMenue(o) : undefined}
                    onClick={() => aufZiel({ typ: 'ordner', id: o.id })}
                    ablegbar={Boolean(aufAblegen)}
                    ueber={ueber === o.id}
                    aufUeber={(an) => setUeber(an ? o.id : null)}
                    aufAblegen={(ids) => aufAblegen?.(o.id, ids)}
                  />
                  )
                })}
            </section>
          )
        })}
      </div>

      {fuss}
    </div>
  )
}

interface ZeileProps {
  symbol: ReactNode
  name: string
  ungelesen: number
  /** Wartende Wiedervorlage-Eintraege dieses Kontos — nur an der Zeile des
   *  Wiedervorlage-Ordners gesetzt, 0 blendet die Marke aus. */
  wartend?: number
  aktiv: boolean
  onClick: () => void
  onContextMenu?: (e: React.MouseEvent) => void
  /** Öffnet das Menü dieses Ordners als Blatt; gesetzt nur am Telefon. */
  aufMenue?: () => void
  /** Postfach-Punkt — nur bei Favoriten, wo die Herkunft sonst fehlt. */
  /** Das Postfach, dessen Zeichen vorn steht. */
  punkt?: Postfachmerkmale
  /** Kleiner Stern im Baum, wenn der Ordner oben angeheftet ist. */
  stern?: boolean
  /** Wie tief im Baum — 0 ist die oberste Ebene. */
  tiefe?: number
  /** Nimmt dieser Ordner gezogene Nachrichten an? */
  ablegbar?: boolean
  ueber?: boolean
  aufUeber?: (an: boolean) => void
  aufAblegen?: (ids: string[]) => void
  /** Platz links für den Pfeil, auch an Zeilen ohne: So stehen die Symbole
   *  eines Postfachs untereinander. */
  rinne?: boolean
  /** Gesetzt an Ordnern mit Unterordnern, wenn der Schalter an ist. */
  klappe?: { zu: boolean; umschalten: (zweig: boolean) => void }
}

/** Wie lange ein Ziehen über einem zugeklappten Ordner verweilt, bis er
 *  aufgeht: Sonst käme man nie in einen Unterordner. */
const AUFKLAPPEN_BEIM_ZIEHEN_MS = 700

/* ⚠️ **Ein Unterordner gehört unter seinen Ordner, nicht ans Ende der Liste.**
 *
 * Vorher war die Spalte flach: sortiert nach Rolle, dann nach Namen. Ein
 * `INBOX/Rechnungen` bekam die Rolle „eigen" und landete damit ganz unten —
 * weit weg von dem Ordner, in dem er liegt. Das sah aus wie ein
 * Darstellungsfehler und war eine fehlende Funktion.
 *
 * Der Ebenentrenner ist je Server verschieden (`/` bei Gmail, `.` bei
 * All-Inkl). Er wird deshalb **nicht geraten**, sondern aus den Pfaden
 * abgelesen: Ein Ordner ist Kind eines anderen, wenn sein Pfad mit dessen
 * Pfad plus **einem** Trennzeichen beginnt.
 */
interface Knoten {
  ordner: Ordner
  tiefe: number
}

function baumBilden(liste: Ordner[]): Knoten[] {
  const nachPfad = new Map(liste.map((o) => [o.pfad, o]))

  const kinder = new Map<string, Ordner[]>()
  const wurzeln: Ordner[] = []
  for (const o of liste) {
    const eltern = elternVon(o, liste)
    if (eltern) {
      const bisher = kinder.get(eltern.pfad) ?? []
      bisher.push(o)
      kinder.set(eltern.pfad, bisher)
    } else {
      wurzeln.push(o)
    }
  }

  const sortieren = (a: Ordner, b: Ordner) =>
    RANG[a.rolle] - RANG[b.rolle] || a.name.localeCompare(b.name)

  const ergebnis: Knoten[] = []
  function hinzu(o: Ordner, tiefe: number) {
    ergebnis.push({ ordner: o, tiefe })
    for (const kind of (kinder.get(o.pfad) ?? []).slice().sort(sortieren)) {
      // ⚠️ Nicht tiefer als drei Ebenen einrücken: Danach bleibt in einer
      // 220 px breiten Spalte kein Platz mehr für den Namen.
      hinzu(kind, Math.min(tiefe + 1, 3))
    }
  }
  for (const o of wurzeln.slice().sort(sortieren)) hinzu(o, 0)

  // Was durch einen Zirkel verlorenging, kommt hinten dran - lieber
  // unsortiert sichtbar als still verschwunden.
  if (ergebnis.length !== liste.length) {
    const drin = new Set(ergebnis.map((k) => k.ordner.id))
    for (const o of liste) if (!drin.has(o.id)) ergebnis.push({ ordner: o, tiefe: 0 })
  }
  void nachPfad
  return ergebnis
}


function Zeile({
  symbol,
  name,
  ungelesen,
  wartend = 0,
  aktiv,
  onClick,
  onContextMenu,
  aufMenue,
  punkt,
  stern,
  tiefe = 0,
  ablegbar = false,
  ueber = false,
  aufUeber,
  aufAblegen,
  rinne = false,
  klappe,
}: ZeileProps) {
  const { t } = useTranslation()
  const ziehUhr = useRef<number | null>(null)
  const uhrWeg = () => {
    if (ziehUhr.current !== null) window.clearTimeout(ziehUhr.current)
    ziehUhr.current = null
  }
  useEffect(() => uhrWeg, [])
  const einzug = 8 + tiefe * 14 + (rinne ? 16 : 0)
  const knopf = (
    <button
      type="button"
      onClick={onClick}
      onContextMenu={onContextMenu}
      onDragOver={
        ablegbar
          ? (e) => {
              // ⚠️ **``preventDefault`` ist hier keine Formsache.** Ohne das
              // lehnt der Browser das Ablegen ab, und der Ordner wirkt tot.
              e.preventDefault()
              e.dataTransfer.dropEffect = 'move'
              if (!ueber) aufUeber?.(true)
              if (klappe?.zu && ziehUhr.current === null) {
                ziehUhr.current = window.setTimeout(() => {
                  ziehUhr.current = null
                  klappe.umschalten(false)
                }, AUFKLAPPEN_BEIM_ZIEHEN_MS)
              }
            }
          : undefined
      }
      onDragLeave={
        ablegbar
          ? () => {
              uhrWeg()
              aufUeber?.(false)
            }
          : undefined
      }
      onDrop={
        ablegbar
          ? (e) => {
              e.preventDefault()
              uhrWeg()
              aufUeber?.(false)
              try {
                const ids = JSON.parse(e.dataTransfer.getData('text/nexmail-nachrichten') || '[]')
                if (Array.isArray(ids) && ids.length > 0) aufAblegen?.(ids)
              } catch {
                // Was hier ankommt und kein nexmail-Paket ist, geht uns nichts
                // an - eine Datei vom Schreibtisch etwa.
              }
            }
          : undefined
      }
      aria-current={aktiv ? 'true' : undefined}
      // Einrücken über Polster, nicht über einen Rand: So bleibt die ganze
      // Zeile anklickbar und als Ablageziel erreichbar.
      style={einzug > 8 ? { paddingLeft: einzug } : undefined}
      className={
        'flex w-full min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1.5 text-left text-[13px] ' +
        'transition-colors duration-[var(--dur-fast)] [&>svg]:size-4 [&>svg]:shrink-0 ' +
        (ueber
          ? 'bg-accent-soft ring-1 ring-accent-line ring-inset text-accent-text'
          : aktiv
            ? 'bg-accent-soft font-medium text-accent-text'
            : 'text-fg-2 hover:bg-surface-3 hover:text-fg-1')
      }
    >
      {punkt && <Postfachzeichen konto={punkt} />}
      {symbol}
      <span className="min-w-0 flex-1 truncate">{name}</span>
      {stern && <Star className="size-3 shrink-0 fill-current text-warning opacity-70" />}
      {/* Wartende Wiedervorlagen dieses Kontos. Die Uhr sagt, dass es keine
          Ungelesen-Zahl ist — und der vorlesbare Name sagt es Vorlesehilfen. */}
      {wartend > 0 && (
        <span
          role="img"
          aria-label={t('wiedervorlage.wartend', { count: wartend })}
          title={t('wiedervorlage.wartend', { count: wartend })}
          className="flex shrink-0 items-center gap-0.5 text-[11px] font-semibold tabular-nums text-fg-3"
        >
          <Clock aria-hidden className="size-3" />
          {wartend}
        </span>
      )}
      {ungelesen > 0 && (
        <span className="shrink-0 text-[11px] font-semibold tabular-nums text-fg-3">{ungelesen}</span>
      )}
    </button>
  )
  /* ⚠️ **Der Pfeil liegt über der Zeile, nicht in ihr**: ein Knopf in einem
     Knopf ist kein gültiges Dokument. Er sitzt im Einzug, die Zeile bleibt
     bis an den Rand anklickbar und Ablageziel. Alt-Klick klappt den ganzen
     Zweig. */
  const zeile = klappe ? (
    <div className="relative flex min-w-0 flex-1">
      {knopf}
      <button
        type="button"
        aria-expanded={!klappe.zu}
        aria-label={klappe.zu ? t('ordner.unterordner_zeigen', { name }) : t('ordner.unterordner_ausblenden', { name })}
        title={t('ordner.klappen_hinweis')}
        onClick={(e) => klappe.umschalten(e.altKey)}
        style={{ left: einzug - 18 }}
        className="absolute top-1/2 flex size-4 -translate-y-1/2 items-center justify-center rounded-sm text-fg-4 hover:bg-surface-3 hover:text-fg-1"
      >
        {klappe.zu ? <ChevronRight className="size-3.5" /> : <ChevronDown className="size-3.5" />}
      </button>
    </div>
  ) : (
    knopf
  )
  if (!aufMenue) return zeile

  /* ⚠️ **Neben der Zeile, nicht in ihr.** Die Zeile ist selbst ein Knopf, und
     ein Knopf in einem Knopf ist kein gültiges Dokument: Der innere wäre für
     die Tastatur und für Vorlesehilfen nicht erreichbar. */
  return (
    <div className="flex items-center gap-0.5">
      {zeile}
      <button
        type="button"
        aria-label={t('ordner.mehr_zu', { name })}
        title={t('ordner.mehr_zu', { name })}
        onClick={aufMenue}
        className="flex size-8 shrink-0 items-center justify-center rounded-md text-fg-3 transition-colors duration-[var(--dur-fast)] hover:bg-surface-3 hover:text-fg-1 [&_svg]:size-4"
      >
        <MoreHorizontal aria-hidden />
      </button>
    </div>
  )
}
