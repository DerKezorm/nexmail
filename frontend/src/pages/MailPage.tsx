/* Die Mail-Ansicht.
 *
 * Breit: Ordner | Liste | Lesebereich, mit ziehbaren Griffen dazwischen.
 * Ohne Lesebereich (`lesemodus` nicht `rechts`) bekommt die Liste die ganze
 * Breite, und eine Mail geht per Doppelklick über der Liste oder als Fenster
 * auf.
 * Schmal: zwei Ebenen - Liste, dann Nachricht - und die Ordner liegen in
 * einer Schublade von links. Kein drittes Layout dazwischen: Wer bei 1000 px
 * eine Sonderform baut, pflegt danach drei.
 */
import { useMemo } from 'react'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, X } from 'lucide-react'
import { AusgangListe } from '../components/AusgangListe'
import { Griff } from '../components/Griff'
import { Lesebereich } from '../components/Lesebereich'
import { Nachrichtenliste } from '../components/Nachrichtenliste'
import type { Wischen } from '../components/Nachrichtenliste'
import { Ordnerspalte } from '../components/Ordnerspalte'
import type { Ziel } from '../components/Ordnerspalte'
import type { MenueEintrag } from '../components/Kontextmenue'
import { Dialog, IconButton } from '../ds'
import type { Lesemodus } from '../lib/lesemodus'
import { kopfzahlen } from '../lib/kopfzahlen'
import type { Ausgangseintrag, Konto, Nachricht, Ordner, Schlagwort } from '../daten/typen'
import type { VolleNachricht } from '../api/laden'
import type { Verfassart } from '../components/VerfassenFenster'
import type { Vorbelegung } from '../lib/leselinks'
import { ordnerName } from '../lib/ordnername'

interface Props {
  /** Steht die Anwendung dunkel? Nur durchgereicht — siehe `Lesebereich`. */
  dunkelmodus: boolean
  /** Geladen, und kein Postfach ist angebunden: Die Liste zeigt den Weg zum Hinzufügen. */
  ohnePostfach?: boolean
  aufPostfachHinzufuegen?: () => void
  konten: Konto[]
  ordner: Ordner[]
  nachrichten: Nachricht[]
  /** Die geoeffnete Nachricht - mit Koerper, Anhaengen und Bildstand. */
  offene: VolleNachricht | null
  offeneLaedt: boolean
  ziel: Ziel
  aufZiel: (z: Ziel) => void
  gewaehlt: string | null
  aufWahl: (id: string | null, mitStrg?: boolean, mitUmschalt?: boolean) => void
  mehrfach: string[]
  suche: string
  /** Das Ergebnis der Serversuche. `null` heißt: es wird gerade nicht gesucht. */
  suchbefund: { treffer: Nachricht[]; vollstaendig: boolean } | null
  suchtLaeuft?: boolean
  /** „Auch beim Anbieter suchen" — dauert, deshalb nur auf Klick. */
  aufAnbietersuche?: () => void
  ordnerBreite: number
  aufOrdnerBreite: (b: number) => void
  listeBreite: number
  aufListeBreite: (b: number) => void
  ordnerOffen: boolean
  schmal: boolean
  schubladeOffen: boolean
  aufSchublade: (offen: boolean) => void
  aufVerfassen: (art: Verfassart, n: Nachricht | null) => void
  /** Ein `mailto:`-Link in der offenen Mail. Siehe `Lesebereich`. */
  aufMailto?: (v: Vorbelegung, n: Nachricht) => void
  /** Von einer Liste abmelden. Siehe `Lesebereich`. */
  aufAbbestellen?: (n: VolleNachricht) => Promise<boolean>
  /** Darf die offene Mail zusammengefasst werden? */
  kiZusammenfassen?: boolean
  /** Ziehen beginnt — welche Nachrichten kommen mit? */
  aufZiehen?: (n: Nachricht) => string[]
  kompakt?: boolean
  anreisserZeigen?: boolean
  punkteZeigen?: boolean
  /** Das Bild je Absender, für Liste und Lesebereich (Diskussion #4).
   *  Fehlt es, ist es unter Darstellung abgeschaltet. */
  bildQuelle?: (n: Nachricht) => string
  /** Gewähltes Schlagwort. Leer heißt: alle Postfächer. */
  gruppe: string
  aufMehr?: () => void
  mehrLaedt?: boolean
  amEnde?: boolean
  gruppiert?: boolean
  aufGruppiert?: (an: boolean) => void
  aufStrang?: (schluessel: string) => Promise<Nachricht[]>
  /** Wisch-Aktionen — `App` reicht sie nur in der schmalen Ansicht herein. */
  wischen?: Wischen
  filter?: 'alle' | 'ungelesen' | 'markiert'
  aufFilter?: (f: 'alle' | 'ungelesen') => void
  /** Die Schlagwort-Definitionen — Marken in Liste und Lesebereich. */
  schlagworte?: Schlagwort[]
  /** Gewähltes Schlagwort-Atom der Filterzeile. Leer heißt: alle. */
  schlagwortFilter?: string
  aufSchlagwortFilter?: (atom: string) => void
  /** Ein Schlagwort an einer Mail umschalten (Lesebereich). */
  aufSchlagwort?: (n: Nachricht, atom: string, setzen: boolean) => void
  aufNeuesSchlagwort?: (n: Nachricht) => void
  /** Fallengelassen über einem Ordner. */
  aufAblegen?: (ordnerId: string, ids: string[]) => void
  /** Liegt die geöffnete Nachricht im Entwurfsordner? */
  istEntwurf?: boolean
  /** Unten in der Ordnerspalte: die Profilzeile (Weg in die Einstellungen). */
  ordnerFuss?: ReactNode
  /** Steht etwas hier, nimmt es den Platz von Liste und Lesebereich ein, und
   *  die Ordnerspalte bleibt daneben: so gehen die Einstellungen auf, wie in
   *  nexnotes neben der Seitenleiste. Nur breit. */
  ersatz?: ReactNode
  aufNachrichtKontext: (e: React.MouseEvent, n: Nachricht) => void
  aufOrdnerKontext: (e: React.MouseEvent, o: Ordner) => void
  /** Das Blatt mit denselben Einträgen — der Weg am Telefon, wo es keinen
   *  Rechtsklick gibt. */
  aufOrdnerMenue: (o: Ordner) => void
  favoriten: string[]
  eingeklappt: string[]
  aufEinklappen: (kontoId: string) => void
  /** Der Postausgang — geplante und liegen gebliebene Sendungen. */
  ausgaenge: Ausgangseintrag[]
  aufAusgangAbbrechen: (eintrag: Ausgangseintrag) => void
  /** Wartende Wiedervorlage-Eintraege je Postfach (kontoId → Zahl). */
  wiedervorlageZahlen?: Record<string, number>
  /** Aufwach-Zeitpunkte je Nachricht-Kennung (ISO) — Marken in der Liste. */
  aufwachZeiten?: Record<string, string>
  /** Das Untermenü „Wiedervorlage" für „Weitere Aktionen" im Lesebereich. */
  wiedervorlageMenue?: (n: Nachricht) => MenueEintrag[]
  /** Archivieren, Löschen, Markieren aus der Kopfleiste des Lesebereichs. */
  aufLeseAktion?: (aktion: 'archivieren' | 'loeschen' | 'markieren', n: Nachricht) => void
  /** Der Auswahlmodus der schmalen Ansicht, samt seiner Leiste unten. `App`
   *  baut die Leiste mit ihren Handgriffen; hier bekommt sie nur ihren Platz
   *  unter der Liste. Am Schreibtisch bleibt alles davon leer. */
  auswahlmodus?: boolean
  aufAuswahlmodus?: (an: boolean) => void
  aufLangdruck?: (n: Nachricht) => void
  alleGewaehlt?: boolean
  aufAlleWaehlen?: () => void
  auswahlleiste?: ReactNode
  /** Wo eine Mail am Schreibtisch aufgeht. Schmal ohne Wirkung. */
  lesemodus: Lesemodus
  /** Ohne Lesebereich: Ist gerade eine Mail offen (über der Liste oder im
   *  Fenster)? Mit Lesebereich bedeutungslos — dort ist die gewählte offen. */
  geoeffnet: boolean
  aufOeffnen: (id: string) => void
  aufSchliessen: () => void
}

export function MailPage(p: Props) {
  const { t } = useTranslation()

  // Einmal herausgezogen: TypeScript verliert die Einengung von p.ziel,
  // sobald sie durch eine Rueckruffunktion muss - und "p" koennte sich
  // theoretisch zwischendurch aendern. Eine lokale Konstante kann das nicht.
  const ziel = p.ziel

  const sichtbar = useMemo(() => {
    // ⚠️ **Bei einer Suche kommt die Liste aus dem Server, nicht von hier.**
    // Der Browser hält 200 Zeilen des aktuellen Ordners; darin zu filtern
    // fände fast nichts von dem, was jemand sucht — und zwar lautlos.
    if (p.suchbefund) return p.suchbefund.treffer

    // ⚠️ **Bei „Markierte" nicht örtlich filtern.** Der Server hat schon
    // postfachübergreifend gesucht; hier noch einmal nach Ordner zu sieben
    // würde genau das wieder wegwerfen.
    if (ziel.typ === 'markiert') return p.nachrichten

    // Beim Ausgang zeigt die Spalte keine Nachrichten - siehe `listenspalte`.
    if (ziel.typ === 'ausgang') return []

    return ziel.typ === 'alle'
      ? p.nachrichten.filter((n) => {
          const o = p.ordner.find((x) => x.id === n.ordnerId)
          return o?.rolle === 'posteingang'
        })
      : p.nachrichten.filter((n) => n.ordnerId === ziel.id)
  }, [p.nachrichten, p.ordner, ziel, p.suchbefund])

  const titel = p.suchbefund
    ? t('suche.treffer', { count: p.suchbefund.treffer.length })
    : ziel.typ === 'alle'
      ? t('ordner.alle_posteingaenge')
      : ziel.typ === 'markiert'
        ? t('ordner.markierte')
        : ziel.typ === 'ausgang'
          ? t('ordner.postausgang')
          : (() => {
              const o = p.ordner.find((x) => x.id === ziel.id)
              return o ? ordnerName(o, t) : ''
            })()

  /* ⚠️ **Der Hinweis ist Pflicht, nicht Zierde.** nexmail hält alle Kopfdaten,
     aber Texte nur von dem, was schon einmal geöffnet wurde. Eine Suche, die
     das verschweigt, lässt aus null Treffern schließen, dass es die Mail nicht
     gibt — dabei wurde nur nie hineingesehen. */
  const hinweis =
    p.suchbefund && !p.suchbefund.vollstaendig ? (
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line-subtle bg-surface-2 px-3 py-2 text-[12px] text-fg-3">
        <span>{t('suche.nur_zwischenspeicher')}</span>
        <button
          type="button"
          onClick={p.aufAnbietersuche}
          disabled={p.suchtLaeuft}
          className="rounded-sm px-1.5 py-0.5 font-medium text-accent-text underline underline-offset-2 hover:bg-surface-3 disabled:opacity-60"
        >
          {p.suchtLaeuft ? t('suche.laeuft') : t('suche.beim_anbieter')}
        </button>
      </div>
    ) : null

  const offene = p.offene
  const ohneLesebereich = !p.schmal && p.lesemodus !== 'rechts'

  const lesebereich = (
    <Lesebereich
      dunkelmodus={p.dunkelmodus}
      nachricht={offene}
      laedt={p.offeneLaedt}
      aufVerfassen={(art, n) => p.aufVerfassen(art, n)}
      aufMailto={p.aufMailto}
      aufAbbestellen={p.aufAbbestellen}
      kiZusammenfassen={p.kiZusammenfassen}
      istEntwurf={p.istEntwurf}
      schlagworte={p.schlagworte}
      aufSchlagwort={p.aufSchlagwort}
      aufNeuesSchlagwort={p.aufNeuesSchlagwort}
      wiedervorlageMenue={p.wiedervorlageMenue}
      aufAktion={p.aufLeseAktion}
      bildQuelle={p.bildQuelle}
    />
  )

  /* Die mittlere Spalte. Beim Ziel „ausgang" zeigt sie die Warteschlange
     statt eines Ordners — einmal gebaut, damit schmal und breit nicht
     auseinanderlaufen. */
  const listenspalte =
    ziel.typ === 'ausgang' ? (
      <AusgangListe eintraege={p.ausgaenge} aufAbbrechen={p.aufAusgangAbbrechen} />
    ) : (
      <Nachrichtenliste
        nachrichten={sichtbar}
        zahlen={kopfzahlen({
          ziel,
          ordner: p.ordner,
          konten: p.konten,
          gruppe: p.gruppe,
          filter: p.filter ?? 'alle',
          schlagwortFilter: p.schlagwortFilter ?? '',
          suche: Boolean(p.suchbefund),
        })}
        konten={p.konten}
        gewaehlt={p.gewaehlt}
        aufWahl={p.aufWahl}
        mehrfach={p.mehrfach}
        postfachZeigen={ziel.typ !== 'ordner' && p.punkteZeigen !== false}
        titel={titel}
        aufKontext={p.aufNachrichtKontext}
        aufZiehen={p.aufZiehen}
        kompakt={p.kompakt}
        anreisserZeigen={p.anreisserZeigen}
        bildQuelle={p.bildQuelle}
        filter={ziel.typ === 'markiert' ? 'markiert' : p.filter}
        aufFilter={p.aufFilter}
        schlagworte={p.schlagworte}
        schlagwortFilter={p.schlagwortFilter}
        aufSchlagwortFilter={p.aufSchlagwortFilter}
        aufMehr={p.aufMehr}
        mehrLaedt={p.mehrLaedt}
        amEnde={p.amEnde}
        gruppiert={p.gruppiert}
        aufGruppiert={p.aufGruppiert}
        aufStrang={p.aufStrang}
        wischen={p.wischen}
        aufwachZeiten={p.aufwachZeiten}
        auswahlmodus={p.auswahlmodus}
        aufAuswahlmodus={p.aufAuswahlmodus}
        aufLangdruck={p.aufLangdruck}
        alleGewaehlt={p.alleGewaehlt}
        aufAlleWaehlen={p.aufAlleWaehlen}
        aufOeffnen={ohneLesebereich ? p.aufOeffnen : undefined}
        ohnePostfach={p.ohnePostfach}
        aufPostfachHinzufuegen={p.aufPostfachHinzufuegen}
      />
    )

  const ordnerspalte = (
    <Ordnerspalte
      gruppe={p.gruppe}
      ausgangZahl={p.ausgaenge.length}
      wiedervorlageZahlen={p.wiedervorlageZahlen}
      konten={p.konten}
      ordner={p.ordner}
      /* Neben den Einstellungen ist kein Ordner gewählt: Hervorgehoben ist
         dann nur die Profilzeile, wie in nexnotes. */
      ziel={p.ersatz ? { typ: 'ordner', id: '' } : ziel}
      aufZiel={(z) => {
        p.aufZiel(z)
        p.aufWahl(null)
        p.aufSchublade(false)
      }}
      fuss={p.ordnerFuss}
      aufKontext={p.aufOrdnerKontext}
      aufMenue={p.schmal ? p.aufOrdnerMenue : undefined}
      favoriten={p.favoriten}
      aufAblegen={p.aufAblegen}
      eingeklappt={p.eingeklappt}
      aufEinklappen={p.aufEinklappen}
    />
  )

  /* --- Schmal: zwei Ebenen ------------------------------------------- */
  if (p.schmal) {
    return (
      <div className="relative min-h-0 flex-1 overflow-hidden">
        {p.gewaehlt !== null ? (
          <div className="flex h-full flex-col">
            <div className="flex h-10 shrink-0 items-center gap-2 border-b border-line-subtle bg-surface-1 px-2">
              <IconButton icon={<ArrowLeft />} label={t('aktion.zurueck')} onClick={() => p.aufWahl(null)} />
              <span className="truncate text-[13px] text-fg-3">{titel}</span>
            </div>
            <div className="min-h-0 flex-1">{lesebereich}</div>
          </div>
        ) : (
          <div className="flex h-full flex-col">
            {hinweis}
            {listenspalte}
            {/* Die Leiste des Auswahlmodus steht UNTER der Liste, nicht
                darüber: als Flex-Kind schiebt sie die Liste hoch, und die
                letzte Zeile bleibt erreichbar statt unter der Leiste. */}
            {p.auswahlmodus && p.auswahlleiste}
          </div>
        )}

        {/* Die Schublade. Sie schiebt sich ueber die Liste, statt sie zur
            Seite zu draengen - auf 390 px bliebe daneben nichts uebrig. */}
        <div
          hidden={!p.schubladeOffen}
          className="absolute inset-0 z-40 bg-[var(--surface-overlay)]"
          onClick={() => p.aufSchublade(false)}
        />
        <aside
          className={
            'absolute inset-y-0 left-0 z-40 flex w-[280px] max-w-[85vw] flex-col border-r border-line bg-surface-1 ' +
            'shadow-[var(--shadow-3)] transition-transform duration-[var(--dur-mid)] ' +
            (p.schubladeOffen ? 'translate-x-0' : '-translate-x-full')
          }
          aria-hidden={!p.schubladeOffen}
        >
          <div className="flex h-10 shrink-0 items-center justify-between border-b border-line-subtle px-2">
            <span className="px-1 font-display text-[15px] text-fg-1">nexmail</span>
            <IconButton
              icon={<X />}
              label={t('aktion.schliessen')}
              size="sm"
              onClick={() => p.aufSchublade(false)}
            />
          </div>
          <div className="min-h-0 flex-1">{ordnerspalte}</div>
        </aside>
      </div>
    )
  }

  /* --- Breit: drei Spalten mit Griffen -------------------------------- */
  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {p.ordnerOffen && (
        <>
          <div style={{ width: p.ordnerBreite }} className="shrink-0 border-r border-line-subtle">
            {ordnerspalte}
          </div>
          <Griff
            breite={p.ordnerBreite}
            aufBreite={p.aufOrdnerBreite}
            min={180}
            max={380}
            label={t('griff.ordner')}
          />
        </>
      )}

      {p.ersatz ? (
        <div className="flex min-w-0 flex-1 flex-col">{p.ersatz}</div>
      ) : ohneLesebereich ? (
        /* ⚠️ **Über der Liste heißt: an ihrer Stelle, wie am Telefon.** Die
           Ordnerspalte bleibt stehen; ein Klick auf einen Ordner schließt die
           Mail, denn er wählt ab. */
        p.lesemodus === 'ganz' && p.geoeffnet ? (
          <div className="flex min-w-0 flex-1 flex-col">
            <div className="flex h-10 shrink-0 items-center gap-2 border-b border-line-subtle bg-surface-1 px-2">
              <IconButton icon={<ArrowLeft />} label={t('aktion.zurueck')} onClick={p.aufSchliessen} />
              <span className="truncate text-[13px] text-fg-3">{titel}</span>
            </div>
            <div className="min-h-0 flex-1">{lesebereich}</div>
          </div>
        ) : (
          <div className="flex min-w-0 flex-1 flex-col">
            {hinweis}
            {listenspalte}
          </div>
        )
      ) : (
        <>
          <div style={{ width: p.listeBreite }} className="flex shrink-0 flex-col">
            {hinweis}
            {listenspalte}
          </div>
          <Griff
            breite={p.listeBreite}
            aufBreite={p.aufListeBreite}
            min={280}
            max={560}
            label={t('griff.liste')}
          />

          <div className="min-w-0 flex-1">{lesebereich}</div>
        </>
      )}

      {/* Das Fenster über der Liste. Die Liste dahinter bleibt, wie sie war —
          wer es schließt, steht wieder an derselben Zeile. */}
      {!p.ersatz && ohneLesebereich && p.lesemodus === 'fenster' && (
        <Dialog
          open={p.geoeffnet}
          onClose={p.aufSchliessen}
          closeLabel={t('aktion.schliessen')}
          width="min(1100px, 100%)"
        >
          <div className="-mx-5 -my-4 h-[80vh]">{lesebereich}</div>
        </Dialog>
      )}
    </div>
  )
}
