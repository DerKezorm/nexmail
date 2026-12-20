/* nexmail — die Anwendung.
 *
 * Hier läuft der Zustand der Oberfläche zusammen. Seit Stufe 2 kommen die
 * Daten vom Server; die erfundenen Inhalte der Attrappe sind weg.
 *
 * ⚠️ **Was den Server verändert, wird auch dort verändert.** „Gelesen" und
 * „markiert" gehen als IMAP-Flag hinaus, bevor sie hier stehen. Eine
 * Anwendung, die das nur lokal merkt, macht ihrem Besitzer etwas vor: Auf dem
 * Telefon steht die Mail weiter ungelesen da, und beim nächsten Abgleich
 * springt sie hier zurück.
 *
 * Das gilt seit Stufe 3 auch für Verschieben, Archivieren und Löschen: Sie
 * gehen als IMAP-Befehl hinaus, und erst danach verschwindet die Zeile hier.
 * Geht es auf dem Server nicht, ändert sich auch hier nichts.
 */
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Archive,
  ChevronsDownUp,
  ChevronsUpDown,
  Download,
  Clock,
  CornerUpLeft,
  CornerUpRight,
  Flag,
  ListChecks,
  CalendarClock,
  FolderInput,
  FolderCog,
  FolderPlus,
  FolderX,
  Paperclip,
  PenLine,
  RefreshCw,
  Plus,
  Printer,
  Mail,
  MailOpen,
  ReplyAll,
  ShieldAlert,
  SlidersHorizontal,
  Star,
  StarOff,
  Tag,
  Trash2,
  Upload,
  PanelLeft,
} from 'lucide-react'
import { IconButton } from './ds'
import { Kopfbanner } from './components/Kopfbanner'
import { WhatsNewAfterUpdate } from './vendor/nexwasneu/WhatsNew'
import { serverAbruf } from './lib/serverAbruf'
import { Ansichtswahl } from './components/Ansichtswahl'
import type { Ansicht } from './components/Ansichtswahl'
import { Ansichtsleiste } from './components/Ansichtsleiste'
import type { Ansichtsrahmen } from './components/Ansichtsleiste'
import { Seitenspalte } from './components/Seitenspalte'
import { Profilzeile } from './components/Profilzeile'
import { Kopfleiste } from './components/Kopfleiste'
import { Postfachgruppen } from './components/Postfachgruppen'
import type { Suchbereich } from './components/Kopfleiste'
import { Kontextmenue } from './components/Kontextmenue'
import { useNachfrage } from './components/Nachfrage'
import { endgueltigGemeint } from './lib/endgueltig'
import type { MenueEintrag } from './components/Kontextmenue'
import { Aktionsblatt } from './components/Aktionsblatt'
import { Auswahlleiste } from './components/Auswahlleiste'
import { alleUmschalten, fuersMehrBlatt, gelesenZiel, istAllesWaehlen, sindAlleGewaehlt, wahlNach } from './lib/auswahl'
import { useGelesenRegel } from './lib/gelesenregel'
/* ⚠️ **Editor und Kalenderseite kommen erst auf Klick.** Zusammen wiegen sie
   439 kB, also gut ein Drittel des JavaScript, und beide hingen fest am
   Einstieg — auch bei jemandem, der nur Post liest. Am 04.09.2026 nachgeholt,
   als die Waage in `tools/gewicht-pruefen.mjs` das zweite Mal anschlug.

   ⚠️ **Das Verfassen-Fenster hing IMMER im Baum** und schaltete über `offen`.
   Bedingt zu zeichnen ändert, **wann** es seinen Zustand aufbaut — genau davor
   warnt die Erfahrung. Der Ausweg ist ein Riegel statt einer Bedingung: Einmal
   geöffnet, bleibt es hängen. Vorher tut es ohnehin nichts; alle vier seiner
   Effekte beginnen mit `if (!offen) return`. */
const VerfassenFenster = lazy(() =>
  import('./components/VerfassenFenster').then((m) => ({ default: m.VerfassenFenster })),
)
import type { Sendedaten, Verfassart } from './components/VerfassenFenster'
import { mailtoLesen, ohneStartMailto, startMailto } from './lib/leselinks'
import type { Vorbelegung } from './lib/leselinks'
import type { Ziel } from './components/Ordnerspalte'
import { Lesebereich } from './components/Lesebereich'
import { MailPage } from './pages/MailPage'
import { AufgabenPage } from './pages/AufgabenPage'
const KalenderPage = lazy(() =>
  import('./pages/KalenderPage').then((m) => ({ default: m.KalenderPage })),
)
import { KontaktePage } from './pages/KontaktePage'
/* ⚠️ **Die Einstellungsseite hält den Editor am Einstieg fest.** Signaturen
   und Textvorlagen benutzen denselben `Editor` wie das Verfassen-Fenster; so
   lange sie fest eingebunden sind, hilft ein `lazy()` am Fenster gar nichts —
   Tiptap bleibt im ersten Besuch. Am 04.09.2026 gemessen: erst mit dieser
   Zeile fällt der 380-kB-Block wirklich heraus. */
const EinstellungenPage = lazy(() =>
  import('./pages/EinstellungenPage').then((m) => ({ default: m.EinstellungenPage })),
)
import type { Bereich } from './pages/EinstellungenPage'
import type { RegelVorlage } from './pages/Regeln'
import type { Ich } from './api/client'
import type { Suchbefund } from './api/laden'
import { RUECKWEG } from './lib/oauthrueckweg'
import { nachbarnVorladen } from './lib/vorladen'
import { KONTO_RUECKWEG } from './lib/kontorueckweg'
import { Erinnerungsfenster } from './components/Erinnerungsfenster'
import { api, ApiFehler } from './api/client'
import {
  abbestellen,
  abgleichen,
  mailVorladen,
  ordnerNachziehen,
  ereignisWarten,
  SEITE,
  merkpunkt,
  kontenLaden,
  nachrichtLaden,
  strangLaden,
  nachrichtenLaden,
  ordnerLaden,
  ordnerAnlegen,
  ordnerEntfernen,
  ordnerRolleSetzen,
  ordnerUmbenennen,
  ordnerAlsGelesen,
  ordnerLeeren,
  endgueltigLoeschen,
  flagsSetzen as flagsSetzenAufDemServer,
  schlagwortAnlegen,
  schlagwortSetzen,
  schlagworteLaden,
  suchen as ladenSuchen,
  verschieben,
  wiedervorlagenLaden,
  wiedervorlegen,
  zug,
  zurueckholen,
} from './api/laden'
import type { Rueckweg, VolleNachricht, WiedervorlageEintrag } from './api/laden'
import type { Ausgangseintrag, Konto, Nachricht, Ordner, Schlagwort } from './daten/typen'
import { Schlagwortmarke } from './components/Schlagwortmarke'
import { Umzugsfenster } from './components/Umzugsfenster'
import { useGemerkt, useSchmal } from './lib/haken'
import {
  FAVORITEN_SCHLUESSEL,
  browserListe,
  browserSpeicher,
  favoritenLaden,
  favoritUmschalten,
} from './lib/favoriten'
import { lesemodusAus } from './lib/lesemodus'
import type { Lesemodus } from './lib/lesemodus'
import { danachAus, danachWaehlen } from './lib/danach'
import { absenderbildQuelle } from './lib/absenderbild'
import { appPfad } from './lib/basis'
import { bereichDerAdresse, useEinstellungsAdresse } from './pages/einstellungen/adresse'
import type { Danach } from './lib/danach'
import { ZUWEISBARE_ROLLEN } from './lib/ordnerrollen'
import { WISCH_LINKS_VORGABE, WISCH_RECHTS_VORGABE } from './lib/wischen'
import type { WischAktion } from './lib/wischen'
import { nachrichtDrucken } from './lib/drucken'
import type { Listenfilter } from './api/laden'
import { zeitzoneSetzen } from './lib/format'
import { servermeldung } from './lib/servermeldung'
import { flagsAnwenden, zaehlerUebernehmen } from './lib/flags'
import type { Flagstand, Flagwunsch } from './lib/flags'
import { namensraumWurzel, ordnerName } from './lib/ordnername'
import { allesUmschalten, elternKarte, mitKindern, OFFEN_SCHLUESSEL, SCHALTER_SCHLUESSEL } from './lib/ordnerklappen'
import { useKlappzustandAmKonto, type Klappweg } from './lib/klappzustand'
import { ausMenue } from './lib/befehle'
import type { Befehl } from './lib/befehle'
import { Befehlspalette } from './components/Befehlspalette'
import { AufgabeAnlegen } from './components/AufgabeAnlegen'
import { Postfachzeichen } from './components/Postfachzeichen'
import { TerminAusMail, type MailFuerTermin } from './components/TerminAusMail'
import { ZU_NEXTIME } from './pages/einstellungen/NexApps'
import type { Mailkopf } from './components/AufgabeAnlegen'
import type { ZielStand } from './lib/aufgabenziele'

type Modus = 'dark' | 'light'

interface AppProps {
  modus: Modus
  aufModus: (m: Modus) => void
  /** Was unter Darstellung gewählt ist, samt „Wie das System“. */
  darstellung?: Modus | 'system'
  aufDarstellung?: (w: Modus | 'system') => void
  ich: Ich | null
  /** Den angemeldeten Benutzer neu holen — nach jeder Änderung an ihm. */
  ichNeuLaden?: () => void
  aufAbmelden: () => void
}

/** Wie lange eine Nachricht im Lesebereich stehen muss, bis sie als gelesen
 *  gilt. Outlooks Vorgabe. Einstellbar wird das später — der Wert steht
 *  deshalb hier oben und nicht mitten im Code. */
/** Vorgabe, bis jemand etwas anderes einstellt: zwei Sekunden. */
const GELESEN_NACH_VORGABE = 2

/** Kam die App mit einer Adresse der Einstellungen (`/settings/<slug>`, auch ein alter Name)? Einmal beim Laden. Der
 *  Anker zählt mit: `/settings/general#nex-apps` ist seit E67 Server › Verbindungen. */
const START_EINSTELLUNGEN = typeof window === 'undefined' ? null : bereichDerAdresse()

/** Kam die App mit einer Suche in der Adresse (`?suche=`, aus nexfolk)? Einmal beim Laden. */
const START_SUCHE =
  typeof window === 'undefined' ? '' : (new URLSearchParams(window.location.search).get('suche') ?? '').trim()

/** Kam die App als Mail-Programm des Rechners (`?mailto=`, `protocol_handlers` im Manifest)? Einmal beim Laden. */
const START_MAILTO = typeof window === 'undefined' ? null : startMailto(window.location.search)

/** Ordner gibt es Dutzende; sie erscheinen in der Palette erst beim Suchen. */
const NUR_GESUCHT = new Set(['ordner'])

/** Der Klapp-Zustand der Ordnerspalte am Konto (`lib/klappzustand.ts`). Fest, damit der Haken ihn nicht neu sieht. */
const KLAPPWEG: Klappweg = {
  holen: () => api.holen('/api/ordnerklappen'),
  schreiben: (stand) => api.aendern('/api/ordnerklappen', stand),
}

/* Die festen Zeitpunkte der Wiedervorlage — Ortszeit rein, ISO-UTC raus,
 * dasselbe Muster wie „Später senden" im Verfassen-Fenster. */

function heute18(): Date {
  const d = new Date()
  d.setHours(18, 0, 0, 0)
  return d
}

function morgen8(): Date {
  const d = new Date()
  d.setDate(d.getDate() + 1)
  d.setHours(8, 0, 0, 0)
  return d
}

function naechsterMontag8(): Date {
  const d = new Date()
  // getDay(): So=0 … Sa=6. „Nächsten Montag" heißt nie heute — wer es am
  // Montagmorgen wählt, meint den in einer Woche.
  const tage = (8 - d.getDay()) % 7 || 7
  d.setDate(d.getDate() + tage)
  d.setHours(8, 0, 0, 0)
  return d
}

interface Menuelage {
  x: number
  y: number
  eintraege: MenueEintrag[]
}

export default function App({ modus, aufModus, darstellung, aufDarstellung, ich, ichNeuLaden, aufAbmelden }: AppProps) {
  const { t, i18n } = useTranslation()
  const schmal = useSchmal()

  /** Aus welcher Ansicht die Einstellungen geöffnet wurden; deren Seitenspalte
   *  bleibt links stehen. */
  const [einstellungenVon, setEinstellungenVon] = useState<Ansicht>('mail')
  const [ansicht, setAnsicht] = useState<Ansicht>(
    RUECKWEG.weiter === 'postfach' || KONTO_RUECKWEG.da || START_EINSTELLUNGEN ? 'einstellungen' : 'mail',
  )
  const [ziel, setZiel] = useState<Ziel>({ typ: 'alle' })
  const [paletteOffen, setPaletteOffen] = useState(false)
  const [gewaehlt, setGewaehlt] = useState<string | null>(null)
  // Alle / nur ungelesene. Gemerkt, weil man selten wechselt und sich sonst
  // jedes Mal neu wundert, wo die Mails geblieben sind.
  const [listenfilter, setListenfilter] = useGemerkt<Listenfilter>('nexmail.filter', 'alle')
  /* Das gewählte Schlagwort. Leer heißt: alle Postfächer.
     ⚠️ **Hier oben, nicht in der Ordnerspalte.** Es beschränkt auch „Alle
     Posteingänge" und „Markierte", und die holt diese Ebene beim Server.
     Gemerkt: Wer morgens auf „arbeit" stellt, will nicht nach jedem Neuladen
     wieder umschalten. */
  const [gruppe, setGruppe] = useGemerkt('nexmail.gruppe', '')
  /* Die Reihenfolge der Gruppen-Reiter, am Konto gespeichert. ⚠️ Gleich hier
     gesetzt, nicht erst nach der Antwort: Sonst spränge der gezogene Reiter
     kurz an seinen alten Platz zurück. Scheitert das Speichern, gilt wieder,
     was der Server kennt. */
  const [gruppenReihe, setGruppenReihe] = useState<string[]>([])
  useEffect(() => {
    setGruppenReihe(ich?.gruppen_reihenfolge ?? [])
  }, [ich?.gruppen_reihenfolge])
  const gruppenOrdnen = useCallback(
    (reihe: string[]) => {
      setGruppenReihe(reihe)
      api
        .aendern('/api/auth/ich/gruppen', { reihenfolge: reihe })
        .then(() => ichNeuLaden?.())
        .catch((f) => {
          setGruppenReihe(ich?.gruppen_reihenfolge ?? [])
          setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
        })
    },
    [ich?.gruppen_reihenfolge, ichNeuLaden, t],
  )
  /* Wann eine offene Nachricht als gelesen gilt, in Sekunden.
     0 = sofort, −1 = nur von Hand. Eingestellt unter Darstellung. */
  const [gelesenNach] = useGemerkt<number>('nexmail.gelesen_nach', GELESEN_NACH_VORGABE)
  /* Gespräche zusammenfassen.
     ⚠️ **Vorgabe aus.** Falsch gruppiert steckt eine Mail in einem
     zugeklappten Strang, und man merkt es erst, wenn man sie sucht — deshalb
     erst einschalten, wenn man der Gruppierung an echter Post traut. */
  const [gruppiert, setGruppiert] = useGemerkt<boolean>('nexmail.gruppiert', false)
  /* Wie viele Aufgaben heute fällig oder überfällig sind — für die Zahl an der Leiste.
     ⚠️ **Eine Aufgabenliste, die man erst sieht, wenn man hinklickt, wird
     vergessen.** Dann hätte man sie sich sparen können.
     ⚠️ **Der Server zählt** (`/api/aufgaben/zahl`, gemeldet am 30.11.2026): dieselbe
     Menge wie die Ansicht „Heute und überfällig“, aus nextasks und den Aufgaben aus
     Mails, und dieselbe Zahl wie in der iPhone-App. Vorher standen hier nur die
     Aufgaben aus Mails (1), während in nextasks 17 offen waren. */
  const [offeneAufgaben, setOffeneAufgaben] = useState(0)
  const aufgabenZaehlen = useCallback(async () => {
    try {
      const { faellig } = await api.holen<{ faellig: number }>('/api/aufgaben/zahl')
      setOffeneAufgaben(faellig)
    } catch {
      // Die Zahl ist Beiwerk. Ein Fehler hier darf nicht die Mail-Ansicht
      // stören — die Aufgabenseite selbst meldet ihn deutlich genug.
    }
  }, [])

  useEffect(() => {
    void aufgabenZaehlen()
  }, [aufgabenZaehlen])

  /* Die wartenden Wiedervorlage-Eintraege. Daran haengen die Zahl an der
     Zeile des Wiedervorlage-Ordners und die Aufwach-Marken in der Liste. */
  const [wiedervorlagen, setWiedervorlagen] = useState<WiedervorlageEintrag[]>([])
  const wiedervorlagenNachsehen = useCallback(async () => {
    try {
      setWiedervorlagen(await wiedervorlagenLaden())
    } catch {
      // Zahl und Marken sind Beiwerk — der alte Bestand bleibt stehen, wie
      // bei den Aufgaben.
    }
  }, [])

  useEffect(() => {
    void wiedervorlagenNachsehen()
  }, [wiedervorlagenNachsehen])

  /* Der Postausgang — geplante und liegen gebliebene Sendungen. Die Zeile in
     der Ordnerspalte erscheint nur, wenn hier etwas liegt. */
  const [ausgaenge, setAusgaenge] = useState<Ausgangseintrag[]>([])
  const ausgangLaden = useCallback(async () => {
    try {
      setAusgaenge(await api.holen<Ausgangseintrag[]>('/api/verfassen/ausgang'))
    } catch {
      // ⚠️ Der alte Bestand bleibt stehen, wie bei den Postfächern: Eine
      // misslungene Auffrischung darf nicht wie ein geleerter Ausgang
      // aussehen — dann glaubte man, die geplante Mail sei draußen.
    }
  }, [])

  useEffect(() => {
    void ausgangLaden()
  }, [ausgangLaden])

  const [mehrLaedt, setMehrLaedt] = useState(false)
  const [amEnde, setAmEnde] = useState(false)
  /* ⚠️ **Eine Sperre, die sofort greift.** `mehrLaedt` steht erst nach dem
     nächsten Zeichnen; der Beobachter am Fuß feuert schneller und schöbe
     dieselbe Seite zweimal an. */
  const mehrLaedtRef = useRef(false)
  /* „öffnen“ aus nexfolks Karte „In den anderen Apps“ (verbinden 0.1.13): `/?suche=<adresse>` sucht die Adresse in
     allen Postfächern (der Server findet bei einer Adresse auch An und Cc). */
  const [suche, setSuche] = useState(START_SUCHE)
  const [bereich, setBereich] = useState<Suchbereich>(START_SUCHE ? 'alle' : 'ordner')
  const [befund, setBefund] = useState<Suchbefund | null>(null)
  const [suchtLaeuft, setSuchtLaeuft] = useState(false)
  const suchUhr = useRef<number | undefined>(undefined)
  // Für welche Eingabe die laufende Suche gestartet wurde. Antworten zu einer
  // älteren Eingabe werden verworfen — sonst überschreibt eine langsame
  // Serversuche das Ergebnis der schnelleren, die danach kam.
  const suchtFuer = useRef('')

  const [konten, setKonten] = useState<Konto[]>([])
  const [ordner, setOrdner] = useState<Ordner[]>([])

  /* ⚠️ **Ein geöffneter Ordner wird im Hintergrund nachgezogen** (Issue #35).
     Bis 0.39.0 holte der Takt nur den Posteingang; andere Ordner blieben leer,
     bis jemand „Aktualisieren“ klickte. Anstoßen, nicht abwarten: Was kommt,
     meldet der Ereigniszähler, und die Liste lädt von selbst nach. */
  const offenerOrdnerId = ziel.typ === 'ordner' ? ziel.id : null
  const offenesPostfach = offenerOrdnerId
    ? (ordner.find((o) => o.id === offenerOrdnerId)?.kontoId ?? null)
    : null
  useEffect(() => {
    if (offenerOrdnerId && offenesPostfach) void ordnerNachziehen(offenesPostfach, offenerOrdnerId)
  }, [offenerOrdnerId, offenesPostfach])
  /* Die Schlagwort-Definitionen — Marken, Menü und Filterzeile hängen daran.
     Geladen mit dem Stamm: Der Abgleich kann fremde Atome mitbringen, und
     die sollen ohne F5 erscheinen. */
  const [schlagworte, setSchlagworte] = useState<Schlagwort[]>([])
  /* Das gewählte Schlagwort der Filterzeile (Atom). Leer heißt: alle.
     ⚠️ Gefiltert wird im **Server** — derselbe Grund wie beim
     ungelesen-Filter. */
  const [schlagwortFilter, setSchlagwortFilter] = useGemerkt('nexmail.schlagwort', '')
  const [nachrichten, setNachrichten] = useState<Nachricht[]>([])
  /* Spiegel des Bestands für Rückrufe, die den Zustand nur LESEN wollen.
     ⚠️ Nicht im `setNachrichten`-Rückruf nachsehen: React darf ihn zweimal
     ausführen, und ein Zähler, der dabei zweimal springt, ist falsch. */
  const nachrichtenRef = useRef<Nachricht[]>([])
  /* Mails, die gerade gelöscht oder verschoben werden. Sie sind schon aus der
     Liste genommen (siehe `handeln`); ein Nachladen, das vor dem Server fertig
     ist, darf sie nicht wieder hineinholen. Sonst blinkt bei schnell
     hintereinander gelöschten Mails die zweite noch einmal auf. */
  const unterwegsRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    nachrichtenRef.current = nachrichten
  }, [nachrichten])
  const [offene, setOffene] = useState<VolleNachricht | null>(null)
  const [offeneLaedt, setOffeneLaedt] = useState(false)
  const [gleichtAb, setGleichtAb] = useState(false)

  const [menue, setMenue] = useState<Menuelage | null>(null)
  /* Der Auswahlmodus der schmalen Ansicht (langer Druck oder „Auswählen")
     und das Blatt von unten, das dort das Kontextmenü ersetzt. Beides gibt es
     nur schmal; am Schreibtisch bleiben sie aus. */
  const [auswahlmodus, setAuswahlmodus] = useState(false)
  const [blatt, setBlatt] = useState<{ titel: string; eintraege: MenueEintrag[] } | null>(null)
  /* Welcher Ordner gerade ein- oder ausgespielt wird. Der Vorgang selbst
     lebt im Server; hier steht nur, welches Fenster offen ist. */
  const [umzug, setUmzug] = useState<{ ordner: Ordner; art: 'ein' | 'aus' } | null>(null)
  const [mehrfach, setMehrfach] = useState<string[]>([])
  // Eine Handlung, die nicht ging, und der Satz dazu. Verschwindet von
  // selbst — eine Meldung, die man wegklicken muss, wird weggeklickt.
  const { fragen, fenster: nachfrage } = useNachfrage()
  const [stoerung, setStoerung] = useState('')
  /** Die Mails, für die das Fenster „Zu Aufgabe machen" offen steht. */
  const [aufgabeFuer, setAufgabeFuer] = useState<Mailkopf[]>([])
  /** Die Mail hinter „Termin daraus machen“ (MAIL-1 AC-17), `null` heißt zu. */
  const [terminAus, setTerminAus] = useState<MailFuerTermin | null>(null)
  const stoerUhr = useRef<number | undefined>(undefined)
  useEffect(() => {
    if (!stoerung) return
    window.clearTimeout(stoerUhr.current)
    stoerUhr.current = window.setTimeout(() => setStoerung(''), 6000)
    return () => window.clearTimeout(stoerUhr.current)
  }, [stoerung])

  /* Die Rückgängig-Leiste. ⚠️ **`weg` ist ein Versprechen, kein Wert**
     (22.11.2026): Die Leiste steht da, sobald die Mail aus der Liste geht,
     nicht erst, wenn der Server den Rückweg geliefert hat (das dauerte 1 bis 2 s
     und länger; gemeldet: „dann dauert es, bis die Meldung für Rückgängig
     kommt"). Wer früh klickt, wartet in `zurueck` auf den Rückweg. */
  const [rueckgaengig, setRueckgaengig] = useState<{
    text: string
    weg: Promise<Rueckweg | null>
    nr: number
  } | null>(null)
  const rueckNr = useRef(0)
  const rueckUhr = useRef<number | undefined>(undefined)

  /* „Senden rückholen": solange der Aufschub läuft, liegt die Nachricht im
     Ausgang und die Leiste unten bietet „Rückgängig" an. `daten` ist der
     Inhalt aus dem Verfassen-Fenster — er bleibt hier im Speicher, damit das
     Fenster nach dem Rückholen sofort wieder gefüllt aufgeht, statt den
     Umweg über den vom Abbruch angelegten Entwurf zu nehmen. */
  const [sendeRueck, setSendeRueck] = useState<{
    ausgangId: string
    bis: number
    daten: Sendedaten
  } | null>(null)
  const [sendeRest, setSendeRest] = useState(0)

  // Aus dem Reiter „Darstellung". Sie liegen im Browser, weil sie zum Gerät
  // gehören — siehe Darstellung.tsx.
  const [dichte] = useGemerkt<'kompakt' | 'normal'>('nexmail.dichte', 'normal')
  /* Wischen in der schmalen Ansicht — die Vorgabe folgt den Tasten:
     links = Loeschen (Entf), rechts = Archivieren (E). */
  const [wischLinks] = useGemerkt<WischAktion>('nexmail.wisch_links', WISCH_LINKS_VORGABE)
  const [wischRechts] = useGemerkt<WischAktion>('nexmail.wisch_rechts', WISCH_RECHTS_VORGABE)
  const [anreisserZeigen] = useGemerkt<boolean>('nexmail.anreisser', true)
  const [punkteZeigen] = useGemerkt<boolean>('nexmail.punkte', true)
  /* Das Bild vor jedem Absender (Diskussion #4). Ob es überhaupt dasteht,
     gehört zum Gerät; ob Logos von draußen geholt werden, entscheidet der
     Server je Benutzer und reist am `ich` mit. */
  const [absenderbilder] = useGemerkt<boolean>('nexmail.absenderbilder', true)
  const absenderlogos = ich?.absenderlogos ?? false
  /* ⚠️ **Das Logo nur an geprüften Mails.** Eine Mail, die die
     Absenderprüfung nicht bestanden hat, fragt gar nicht erst danach; so
     bekommt eine gefälschte Bank-Mail nie das Logo der Bank. */
  const bildQuelle = useCallback(
    (n: Nachricht) =>
      absenderbildQuelle(n.von.adresse, absenderlogos && n.absenderGeprueft === true, appPfad),
    [absenderlogos],
  )
  const [ordnerOffen, setOrdnerOffen] = useGemerkt('nexmail.ordnerOffen', true)
  const [lesemodusGemerkt, setLesemodus] = useGemerkt<Lesemodus>('nexmail.lesemodus', 'rechts')
  const lesemodus = lesemodusAus(lesemodusGemerkt)
  /* Was nach Löschen, Archivieren, Verschieben aufgeht. Eingestellt unter
     Darstellung, ab Werk nichts — siehe `lib/danach.ts`. */
  const [danachGemerkt] = useGemerkt<Danach>('nexmail.danach', 'nichts')
  const danach = danachAus(danachGemerkt)
  const [ordnerBreite, setOrdnerBreite] = useGemerkt('nexmail.ordnerBreite', 232)
  /* Die Seitenspalten der anderen Ansichten: je Ansicht eine eigene Breite,
     eingeklappt aber gemeinsam mit der Ordnerspalte (ein Knopf, eine Wirkung). */
  const [kalenderBreite, setKalenderBreite] = useGemerkt('nexmail.kalenderBreite', 240)
  const [kontakteBreite, setKontakteBreite] = useGemerkt('nexmail.kontakteBreite', 260)
  const [aufgabenBreite, setAufgabenBreite] = useGemerkt('nexmail.aufgabenBreite', 240)
  const [listeBreite, setListeBreite] = useGemerkt('nexmail.listeBreite', 380)
  const [schubladeOffen, setSchubladeOffen] = useState(false)

  /* Die Favoriten am Konto (`/api/favoriten`), nicht mehr im Browser; die
     alte Browser-Liste wandert beim ersten Start einmal hinauf
     (`lib/favoriten.ts`). ⚠️ Umschalten ist sofort zu sehen und geht danach
     zum Server; lehnt er ab, gilt wieder sein letzter Stand. Nur die Antwort
     der jüngsten Anfrage zählt, sonst setzte ein langsames erstes PUT einen
     schnellen zweiten Klick zurück. */
  const [favoriten, setFavoriten] = useState<string[]>([])
  const favoritenBestaetigt = useRef<string[]>([])
  const favoritenAnfrage = useRef(0)
  useEffect(() => {
    let vorbei = false
    favoritenLaden(
      () => api.holen<{ ordner: string[] }>('/api/favoriten').then((a) => a.ordner),
      (liste) => api.aendern<{ ordner: string[] }>('/api/favoriten', { ordner: liste }).then((a) => a.ordner),
      browserSpeicher,
    )
      .then((liste) => {
        if (vorbei) return
        favoritenBestaetigt.current = liste
        setFavoriten(liste)
      })
      .catch(() => {
        // Server nicht erreichbar: wenigstens zeigen, was der Browser noch kennt.
        if (!vorbei) setFavoriten(browserListe(browserSpeicher.lesen(FAVORITEN_SCHLUESSEL)))
      })
    return () => {
      vorbei = true
    }
  }, [])
  const favoritUmschaltenUndSpeichern = useCallback(
    (id: string) => {
      const neu = favoritUmschalten(favoriten, id)
      const nummer = ++favoritenAnfrage.current
      setFavoriten(neu)
      api
        .aendern<{ ordner: string[] }>('/api/favoriten', { ordner: neu })
        .then((a) => {
          favoritenBestaetigt.current = a.ordner
          if (nummer === favoritenAnfrage.current) setFavoriten(a.ordner)
        })
        .catch((f) => {
          if (nummer === favoritenAnfrage.current) setFavoriten(favoritenBestaetigt.current)
          setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
        })
    },
    [favoriten, t],
  )
  const [eingeklappt, setEingeklappt] = useGemerkt<string[]>('nexmail.eingeklappt', [])
  // Unterordner klappen (Issue #32): dieselben Schlüssel wie die Ordnerspalte.
  const [unterordnerKlappbar] = useGemerkt<boolean>(SCHALTER_SCHLUESSEL, true)
  const [offeneUnterordner, setOffeneUnterordner] = useGemerkt<string[]>(OFFEN_SCHLUESSEL, [])
  // Beides am Konto, nicht nur im Browser (Issue #32 Runde 2): übersteht einen Browser, der beim Schließen aufräumt.
  useKlappzustandAmKonto(KLAPPWEG, offeneUnterordner, setOffeneUnterordner, eingeklappt, setEingeklappt)

  const [verfassen, setVerfassen] = useState<{
    offen: boolean
    art: Verfassart
    bezug: Nachricht | null
    /** Gesetzt nach „Rückgängig" beim Senden: Das Fenster öffnet mit diesem
     *  Inhalt aus dem Speicher, statt eine Vorlage zu holen. */
    wiederauf?: Sendedaten | null
    /** Gesetzt nach einem Klick auf einen `mailto:`-Link in einer Mail. */
    vorbelegt?: (Vorbelegung & { kontoId?: string }) | null
  }>({ offen: false, art: 'neu', bezug: null })

  /** Ein `mailto:`-Link in einer Mail öffnet eine neue Nachricht aus dem
   *  Postfach, in dem die Mail liegt. */
  const mailtoOeffnen = (v: Vorbelegung, n: Nachricht) =>
    setVerfassen({ offen: true, art: 'neu', bezug: null, vorbelegt: { ...v, kontoId: n.kontoId } })

  /* Ein `mailto:`-Link von außerhalb (nexmail ist das Mail-Programm des
     Rechners) öffnet eine neue Nachricht. ⚠️ **Erst wenn die Postfächer da
     sind:** Das Fenster wählt beim Öffnen das Postfach, und ohne Liste bliebe
     der Absender leer. Danach fällt `?mailto=` aus der Adresse, sonst öffnet
     ein Neuladen dieselbe Mail noch einmal. */
  const mailtoVonAussen = useRef(START_MAILTO)
  useEffect(() => {
    const v = mailtoVonAussen.current
    if (!v || konten.length === 0) return
    mailtoVonAussen.current = null
    window.history.replaceState(window.history.state, '', ohneStartMailto(window.location.href))
    setVerfassen({ offen: true, art: 'neu', bezug: null, vorbelegt: v })
  }, [konten])

  /** Von einer Liste abmelden.
   *
   * ⚠️ **Jeder Weg fragt zuerst, und die Frage nennt die Gegenstelle.** Der
   * Knopf steht in nexmails eigener Oberfläche, seine Adresse aber hat der
   * Absender geschrieben. Eine gefälschte Mail darf dadurch nicht
   * vertrauenswürdiger aussehen als ein Link in ihrem Text.
   *
   * ⚠️ **Eine Mail geht nur übers Verfassen-Fenster hinaus.** Sie trägt die
   * eigene Adresse, und nexmail verschickt nichts ungefragt. */
  async function abbestellenFragen(n: VolleNachricht): Promise<boolean> {
    const weg = n.abbestellen
    if (!weg) return false
    const fragesatz = {
      einklick: t('lesen.abbestellen_einklick_frage', { stelle: weg.stelle }),
      seite: t('lesen.abbestellen_seite_frage', { stelle: weg.stelle }),
      mail: t('lesen.abbestellen_mail_frage', { stelle: weg.stelle }),
    }
    const ja = await fragen({
      titel: t('lesen.abbestellen_titel'),
      text: fragesatz[weg.art],
      knopf: t('lesen.abbestellen'),
    })
    if (ja !== true) return false

    if (weg.art === 'seite') {
      window.open(weg.ziel, '_blank', 'noopener,noreferrer')
      return false
    }
    if (weg.art === 'mail') {
      const vorbelegt = mailtoLesen(weg.ziel)
      if (vorbelegt) mailtoOeffnen(vorbelegt, n)
      return false
    }
    try {
      await abbestellen(n.id)
      return true
    } catch (f) {
      setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
      return false
    }
  }

  /* ⚠️ **Ein Riegel, keine Bedingung.** Sobald das Fenster einmal offen war,
     bleibt es im Baum — von da an verhält sich alles wie vorher, samt „Senden
     rückgängig". Vorher ist es nicht da, und das kostet nichts: Alle seine
     Effekte steigen bei `!offen` sofort aus. */
  const [verfassenGebraucht, setVerfassenGebraucht] = useState(false)
  useEffect(() => {
    if (verfassen.offen) setVerfassenGebraucht(true)
  }, [verfassen.offen])

  /* ⚠️ **Vorgeholt, sobald der Browser Luft hat.** Ohne das wäre der erste
     Klick auf „Neue Nachricht" eine Wartezeit von 380 kB — das Gewicht wäre
     gespart und die Bedienung schlechter. So ist der Brocken meist schon da,
     bevor ihn jemand braucht. */
  useEffect(() => {
    const holen = () => void import('./components/VerfassenFenster')
    const w = window as Window & { requestIdleCallback?: (cb: () => void) => number }
    if (w.requestIdleCallback) w.requestIdleCallback(holen)
    else setTimeout(holen, 2000)
  }, [])

  // Zurück vom Anmeldeanbieter nach dem Verknüpfen: gleich unter Sicherheit (lib/kontorueckweg.ts).
  /* Der Bereich der Einstellungen; `null` ist `/settings` allein (auf dem Handy die Liste). */
  const [reiter, setReiter] = useState<Bereich | null>(
    KONTO_RUECKWEG.da
      ? 'security'
      : START_EINSTELLUNGEN
        ? 'bereich' in START_EINSTELLUNGEN
          ? START_EINSTELLUNGEN.bereich
          : null
        : 'mailboxes',
  )

  /* ⚠️ **Jeder Bereich hat seine Adresse** (`/settings/<slug>`, Bauplan „Einstellungen", `einstellungen/adresse.ts`). */
  useEinstellungsAdresse(ansicht === 'einstellungen', reiter)
  useEffect(() => {
    const zurueck = () => {
      const dort = bereichDerAdresse()
      if (dort) {
        setReiter('bereich' in dort ? dort.bereich : null)
        setAnsicht('einstellungen')
      } else {
        setAnsicht((a) => (a === 'einstellungen' ? einstellungenVon : a))
      }
    }
    window.addEventListener('popstate', zurueck)
    return () => window.removeEventListener('popstate', zurueck)
  }, [einstellungenVon])
  const [formularOffen, setFormularOffen] = useState(false)
  /* Das Fenster hinter der (+)-Kachel — die Weiche zwischen IMAP, Google und
     Microsoft. ⚠️ **Beim Rückweg vom Anbieter steht es sofort offen:** Die
     Zustimmung kostet eine ganze Seitennavigation, und ohne diesen Anfangswert
     landete man danach in der Mail-Ansicht statt dort, wo man war. */
  const [wahlOffen, setWahlOffen] = useState(RUECKWEG.weiter === 'postfach')
  const [regelvorlage, setRegelvorlage] = useState<RegelVorlage | null>(null)
  const regelvorlageGenommen = useCallback(() => setRegelvorlage(null), [])

  /* --- Laden ----------------------------------------------------------- */

  /* ⚠️ **Ein Fehler darf nicht wie Leere aussehen.**
   *
   * Am 01.09.2026 konnte der Server seine Datenbank kurz nicht öffnen
   * (`unable to open database file`). `kontenLaden()` warf, `void` schluckte
   * den Fehler, `konten` blieb auf seinem Anfangswert `[]` — und die
   * Oberfläche zeigte „Noch kein Postfach" und einen leeren Ordnerbaum.
   *
   * Gemeldet wurde ein Datenverlust. Es war nichts weg. Aber genau so sieht ein Datenverlust aus,
   * und das ist der Schrecken, den eine Anwendung niemandem machen darf.
   *
   * Deshalb drei Zustände statt zwei: **noch nicht geladen**, **geladen** und
   * **ging nicht** — und der dritte sagt es. */
  const [stammGeladen, setStammGeladen] = useState(false)
  const [stammFehler, setStammFehler] = useState('')

  const stammLaden = useCallback(async () => {
    try {
      const k = await kontenLaden()
      setKonten(k)
      // ⚠️ **Die Schlagworte haengen nicht an den Ordnern.** Nacheinander
      // waren es drei Umlaeufe hintereinander, und stammLaden laeuft nach
      // jedem Handgriff. Nur der Ordnerbaum braucht die Konten.
      const [baum, marken] = await Promise.all([ordnerLaden(k), schlagworteLaden()])
      setOrdner(baum)
      setSchlagworte(marken)
      setStammGeladen(true)
      setStammFehler('')
    } catch (f) {
      // ⚠️ Der alte Bestand bleibt stehen. Ihn zu leeren hieße, den Schrecken
      // erst recht zu erzeugen — und er stimmt ja noch.
      setStammFehler(servermeldung(f, t('stoerung.stamm')))
    }
  }, [t])

  useEffect(() => {
    void stammLaden()
  }, [stammLaden])

  /* Welche Postfächer das Schlagwort übrig lässt. Leer heißt: alle — auch
     dann, wenn das gemerkte Wort an keinem Postfach mehr hängt. Sonst stünde
     die Liste nach dem Entfernen eines Schlagworts leer da, ohne Grund. */
  const gefilterteKontoIds = gruppe
    ? konten
        .filter((k) => (k.tags ?? []).some((w) => w.toLowerCase() === gruppe.toLowerCase()))
        .map((k) => k.id)
    : []

  /* Der Schlagwort-Filter greift nur, solange es die Definition noch gibt.
     Ein gemerktes Atom, dessen Schlagwort gelöscht wurde, hieße sonst: leere
     Liste ohne sichtbaren Grund — dieselbe Regel wie beim gemerkten
     Postfach-Schlagwort. Und nicht bei „Markierte": Dort ist die Auswahl
     schon die Aussage, und die Filterzeile ist ausgeblendet — ein unsichtbar
     weiterwirkender Filter versteckte markierte Post. */
  const wirksamesSchlagwort = schlagworte.some(
    (s) => s.atom.toLowerCase() === schlagwortFilter.toLowerCase(),
  )
    ? schlagwortFilter
    : ''

  /* `grenze` setzt nur eine Handlung: Wer bis Zeile 100 nachgeladen hat und
     dort löscht, soll nicht auf 60 Zeilen zurückfallen. Sonst fehlte auch
     die nächste Mail, die danach aufgehen soll (siehe `lib/danach.ts`). */
  const listeLaden = useCallback(async (grenze = SEITE): Promise<Nachricht[]> => {
    // Der Ausgang ist keine Nachrichtenliste - er kommt aus der eigenen
    // Warteschlange, nicht aus einem Ordner. Hier gibt es nichts zu holen.
    if (ziel.typ === 'ausgang') return []
    const id = ziel.typ === 'ordner' ? Number(ziel.id) : null
    // ⚠️ Nur die Sammelansichten werden eingeschränkt. Wer einen bestimmten
    // Ordner anklickt, hat sein Postfach schon gewählt — dort noch einmal zu
    // filtern könnte eine leere Liste erzeugen, obwohl der Ordner voll ist.
    const nurDiese = ziel.typ === 'ordner' ? [] : gefilterteKontoIds
    const seite = await nachrichtenLaden(
      id,
      listenfilter,
      ziel.typ === 'markiert',
      nurDiese,
      '',
      grenze,
      // ⚠️ Nicht bei „Markierte": Dort ist die Auswahl die Aussage — ein
      // Gespräch daraus zu machen versteckte gerade die markierte Mail.
      gruppiert && ziel.typ !== 'markiert',
      ziel.typ === 'markiert' ? '' : wirksamesSchlagwort,
    )
    const sichtbar = seite.filter((n) => !unterwegsRef.current.has(n.id))
    setNachrichten(sichtbar)
    // ⚠️ **Am Ende ist man, wenn die Seite nicht voll war** — nicht erst, wenn
    // eine leere zurückkommt. Sonst braucht jedes Ende eine überflüssige
    // Anfrage, und der Fuß behauptet so lange, es gebe noch etwas.
    setAmEnde(seite.length < grenze)
    return sichtbar
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ziel, listenfilter, gruppiert, wirksamesSchlagwort, gefilterteKontoIds.join(',')])

  /* Ältere nachladen.
   *
   * ⚠️ **Über einen Merkpunkt, nicht über einen Versatz.** Zwischen zwei
   * Seiten kann Post eintreffen; dann rutscht alles nach unten und Seite 2
   * begänne mit der letzten Zeile von Seite 1. Doppelte Einträge sehen aus wie
   * ein Abgleichfehler — man sucht die Ursache dann im IMAP.
   */
  const mehrLaden = useCallback(async () => {
    if (mehrLaedtRef.current || amEnde || nachrichten.length === 0) return
    mehrLaedtRef.current = true
    setMehrLaedt(true)
    try {
      const id = ziel.typ === 'ordner' ? Number(ziel.id) : null
      const nurDiese = ziel.typ === 'ordner' ? [] : gefilterteKontoIds
      const weiter = await nachrichtenLaden(
        id,
        listenfilter,
        ziel.typ === 'markiert',
        nurDiese,
        merkpunkt(nachrichten[nachrichten.length - 1]),
        SEITE,
        // ⚠️ **Auch beim Nachladen gruppieren.** Sonst kippt die Liste ab
        // Zeile 61 in die flache Ansicht zurück — und dieselbe Mail steht
        // dann zweimal da: einmal im Strang, einmal einzeln.
        gruppiert && ziel.typ !== 'markiert',
        // ⚠️ Und auch beim Nachladen das Schlagwort — sonst mischt Seite 2
        // wieder alles darunter.
        ziel.typ === 'markiert' ? '' : wirksamesSchlagwort,
      )
      // ⚠️ Doppelte trotzdem aussieben: Ein Abgleich, der zwischendurch lief,
      // kann eine Zeile verschoben haben. Zwei gleiche Kennungen in der Liste
      // wären ein React-Schlüsselkonflikt — und sichtbar doppelte Post.
      setNachrichten((bisher) => {
        const bekannt = new Set(bisher.map((n) => n.id))
        return [
          ...bisher,
          ...weiter.filter((n) => !bekannt.has(n.id) && !unterwegsRef.current.has(n.id)),
        ]
      })
      if (weiter.length < SEITE) setAmEnde(true)
    } finally {
      mehrLaedtRef.current = false
      setMehrLaedt(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ziel, listenfilter, amEnde, gruppiert, nachrichten, wirksamesSchlagwort, gefilterteKontoIds.join(',')])

  useEffect(() => {
    void listeLaden()
  }, [listeLaden])

  /* Ohne Lesebereich markiert ein Klick nur; offen ist erst, was per
     Doppelklick aufging. Gemerkt wird die Kennung, nicht ein Ja/Nein: Mit
     der Eingabetaste kommen Wahl und Öffnen im selben Durchgang, und eine
     Wirkung „Wahl geändert, also zu" machte das Öffnen gleich wieder rückgängig. */
  const [geoeffnetId, setGeoeffnetId] = useState<string | null>(null)
  const geoeffnet = geoeffnetId !== null && geoeffnetId === gewaehlt
  useEffect(() => {
    // Wer woanders hinklickt, löscht oder den Ordner wechselt, hat die Mail
    // zugemacht — sonst ginge sie beim nächsten Klick auf dieselbe Zeile
    // von selbst wieder auf.
    if (geoeffnetId !== null && geoeffnetId !== gewaehlt) setGeoeffnetId(null)
  }, [gewaehlt, geoeffnetId])

  /* Spiegel der Auswahl für die Handlungen. Ein Menü, das vor dem Klick
     gebaut wurde, trägt sonst die Auswahl von damals mit. */
  const auswahlRef = useRef({ gewaehlt, geoeffnetId })
  useEffect(() => {
    auswahlRef.current = { gewaehlt, geoeffnetId }
  }, [gewaehlt, geoeffnetId])

  /** Vor einer Handlung, die Mails aus der Liste nimmt: was dastand und
   *  was offen war. */
  const vorDerHandlung = useCallback(() => {
    const { gewaehlt: offen, geoeffnetId: aufgemacht } = auswahlRef.current
    return {
      alt: nachrichtenRef.current.map((n) => n.id),
      offen,
      aufgemacht: offen !== null && aufgemacht === offen,
    }
  }, [])

  /** Danach: Liste neu holen und wählen, was die Einstellung sagt. Ohne
   *  Lesebereich geht die neue Mail nur auf, wenn die alte offen war; eine
   *  bloß markierte wird von der nächsten Markierung abgelöst. */
  const nachDerHandlung = useCallback(
    async (vorher: ReturnType<typeof vorDerHandlung>) => {
      // 500 ist die Grenze des Servers je Abruf.
      const neu = await listeLaden(Math.min(Math.max(SEITE, vorher.alt.length), 500))
      const ziel = danachWaehlen(
        danach,
        vorher.alt,
        neu.map((n) => n.id),
        vorher.offen,
      )
      setGewaehlt(ziel)
      if (ziel !== null && vorher.aufgemacht) setGeoeffnetId(ziel)
    },
    [danach, listeLaden],
  )

  const mitLesebereich = schmal || lesemodus === 'rechts'
  /** Welche Mails schon zum Vorladen angestoßen wurden (`lib/vorladen.ts`). */
  const vorgeladenRef = useRef(new Set<string>())
  /* ⚠️ **Geladen wird nur, was man sieht.** Eine bloß markierte Mail zu holen
     hieße, dass die Regel „nach zwei Sekunden gelesen" auf eine Mail zielt,
     die niemand vor sich hat. */
  const anzeigeId = mitLesebereich || geoeffnet ? gewaehlt : null

  useEffect(() => {
    if (anzeigeId === null) {
      setOffene(null)
      return
    }
    let abgebrochen = false
    setOffeneLaedt(true)
    nachrichtLaden(anzeigeId)
      .then((voll) => {
        // Wer weiterklickt, während die Mail noch lädt, soll nicht plötzlich
        // die vorige vor sich haben.
        if (!abgebrochen) setOffene(voll)
        // ⚠️ **Erst nach dem Öffnen**, damit der Anstoß der offenen Mail
        // nicht im Weg steht (`lib/vorladen.ts`).
        nachbarnVorladen(
          nachrichtenRef.current.map((n) => n.id),
          anzeigeId,
          vorgeladenRef.current,
          mailVorladen,
        )
      })
      .catch(() => {
        if (!abgebrochen) setOffene(null)
      })
      .finally(() => {
        if (!abgebrochen) setOffeneLaedt(false)
      })
    return () => {
      abgebrochen = true
    }
  }, [anzeigeId])

  /* --- Auswahl --------------------------------------------------------- */

  /** Wovon Umschalt-Klick zählt (`wahlNach`); kein Zustand, nichts wird davon gezeichnet. */
  const ankerRef = useRef<string | null>(null)

  const waehlen = useCallback(
    (id: string | null, strg = false, umschalt = false) => {
      // Die Regel steht in `lib/auswahl.ts` (`wahlNach`). ⚠️ Mit Strg kommt
      // die offene Mail beim ersten Klick mit (Issue #36).
      const neu = wahlNach(
        { gewaehlt, mehrfach, anker: ankerRef.current },
        id,
        strg,
        umschalt,
        nachrichten.map((n) => n.id),
        auswahlmodus,
      )
      ankerRef.current = neu.anker ?? null
      setGewaehlt(neu.gewaehlt)
      setMehrfach(neu.mehrfach)
    },
    [gewaehlt, mehrfach, nachrichten, auswahlmodus],
  )

  /** Worauf eine Aktion wirkt: die Mehrfachauswahl, sonst die offene Mail. */
  const betroffene = useCallback(
    (id?: string) => {
      if (id && mehrfach.includes(id)) return mehrfach
      if (id) return [id]
      return mehrfach.length > 0 ? mehrfach : gewaehlt ? [gewaehlt] : []
    },
    [mehrfach, gewaehlt],
  )

  /* --- Ordnerzähler ---------------------------------------------------- */

  /* ⚠️ **Die Zeitzone muss stehen, bevor das erste Datum gezeichnet wird.**
     Sonst blitzt einmal die Zone des Browsers auf und springt danach um. */
  useEffect(() => {
    void api
      .holen<{ zeitzone: string }>('/api/einstellungen')
      .then((e) => zeitzoneSetzen(e.zeitzone ?? ''))
      .catch(() => undefined)
  }, [])

  /* --- Suchen ----------------------------------------------------------- */

  // ⚠️ **Die Suche läuft im Server, nicht im Browser.** Die Liste im Browser
  // hält 200 Zeilen des aktuellen Ordners — eine Suche darin fände nichts von
  // dem, was jemand sucht. Der Volltextindex geht über alle Nachrichten.
  const suchen = useCallback(
    async (text: string, wo: Suchbereich, beimAnbieter = false) => {
      const marke = `${text}|${wo}|${beimAnbieter}`
      suchtFuer.current = marke
      setSuchtLaeuft(true)
      try {
        const ergebnis = await ladenSuchen(
          text,
          wo,
          ziel.typ === 'ordner' ? Number(ziel.id) : null,
          ziel.typ === 'ordner'
            ? (ordner.find((o) => o.id === ziel.id)?.kontoId ?? null)
            : null,
          beimAnbieter,
        )
        if (suchtFuer.current === marke) setBefund(ergebnis)
      } catch {
        if (suchtFuer.current === marke) setBefund({ treffer: [], vollstaendig: false })
      } finally {
        if (suchtFuer.current === marke) setSuchtLaeuft(false)
      }
    },
    [ziel, ordner],
  )

  useEffect(() => {
    window.clearTimeout(suchUhr.current)
    const text = suche.trim()
    if (!text) {
      suchtFuer.current = ''
      setBefund(null)
      setSuchtLaeuft(false)
      return
    }
    // Kurz warten: sonst eine Abfrage je Tastendruck.
    suchUhr.current = window.setTimeout(() => void suchen(text, bereich), 250)
    return () => window.clearTimeout(suchUhr.current)
  }, [suche, bereich, suchen])

  // Liegt die geöffnete Nachricht im Entwurfsordner? Dann ist sie zum
  // Weiterschreiben da, nicht zum Beantworten.
  const offeneIstEntwurf = useMemo(
    () => Boolean(offene && ordner.find((o) => o.id === offene.ordnerId)?.rolle === 'entwuerfe'),
    [offene, ordner],
  )

  const ordnerMitZaehlern = useMemo(() => {
    /* ⚠️ **Eine Quelle, nicht zwei.** Bis zum 02.09.2026 zählte die
       Oberfläche für den GEÖFFNETEN Ordner selbst nach — über `nachrichten`,
       also über die Liste, wie sie gerade gefiltert und auf eine Seite
       begrenzt ist. Der Baum zeigte 16, ein Klick in den Ordner machte 11
       daraus, ein Klick daneben wieder 16. Richtig waren 11.
       Bei einem Ordner mit mehr als einer Seite hätte dort obendrein
       die Seitengröße gestanden.

       Die Zahl kommt jetzt ausschließlich vom Server, der sie beim Abrufen
       zählt. Damit sie trotzdem sofort reagiert, wenn man eine Mail liest,
       bringt die Antwort auf `/flags` die neu gezählte Zahl mit (seit
       20.12.2026; davor wurde sie um eins verschoben) — siehe `flagsSetzen`.
       Eine örtliche Zählung ist es nicht. */
    return ordner
  }, [ordner])

  // Über **alle** Ordner: Der Reitertitel soll sagen, ob irgendwo Post
  // liegt — nicht, ob im gerade geöffneten Ordner welche liegt.
  const ungelesen = ordner
    .filter((o) => o.rolle === 'posteingang')
    .reduce((s, o) => s + o.ungelesen, 0)
  useEffect(() => {
    /* ⚠️ Das eigene Fenster (`?nachricht=`, `?mail=`) trägt den Betreff
       (20.12.2026): Die Ordner kamen nach der Mail und schrieben „(1888)
       nexmail“ darüber. */
    const suche = new URLSearchParams(window.location.search)
    if (suche.has('nachricht') || suche.has('mail')) return
    document.title = ungelesen > 0 ? `(${ungelesen}) nexmail` : 'nexmail'
  }, [ungelesen])

  /* --- Flags: erst der Server, dann die Anzeige ------------------------ */

  /** Gelesen oder markiert für eine Auswahl: **ein** Aufruf, nicht einer je Mail.
   *
   * ⚠️ Bis 20.12.2026 lief hier eine Schleife über `/flags` je Mail, und jeder
   * Aufruf meldete sich beim Postfach neu an: 50 Mails markieren dauerte 3 bis
   * 22 s. Jetzt sagt eine Antwort, was gesetzt ist, und je Ordner die gezählte
   * Zahl der Ungelesenen. Was liegen blieb, steht unten da. */
  const flagsSetzen = useCallback(
    async (ids: readonly string[], wunsch: Flagwunsch) => {
      if (ids.length === 0) return false
      let stand: Flagstand
      try {
        stand = await flagsSetzenAufDemServer([...ids], wunsch)
      } catch (f) {
        // Ging es auf dem Server nicht, bleibt es auch hier, wie es war. Bei
        // einer Auswahl sagt es die Leiste; eine einzelne Mail (etwa beim
        // Öffnen) bleibt still wie bisher.
        if (ids.length > 1) setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
        return false
      }
      setNachrichten((alle) => flagsAnwenden(alle, stand, wunsch))
      setOffene((o) => (o ? flagsAnwenden([o], stand, wunsch)[0] : o))
      // Der Baum zeigt die Zahl des Servers, sofort und nicht erst beim nächsten Abruf.
      setOrdner((alle) => zaehlerUebernehmen(alle, stand))
      if (stand.nicht_gesetzt.length > 0) {
        setStoerung(t('stoerung.flags_nicht_alle', { anzahl: stand.nicht_gesetzt.length }))
      }
      return stand.gesetzt.length > 0
    },
    [t],
  )

  const flagSetzen = useCallback(
    (id: string, wunsch: Flagwunsch) => flagsSetzen([id], wunsch),
    [flagsSetzen],
  )

  /* --- Schlagworte ------------------------------------------------------ */

  /** Ein Schlagwort an Mails setzen oder nehmen.
   *
   * ⚠️ **Erst der Server, dann die Anzeige** — der Endpunkt schreibt das
   * IMAP-Keyword zum Anbieter, bevor er lokal nachzieht; scheitert das,
   * bleibt auch hier alles, wie es war, und der Grund steht unten. Die
   * Kennungen des Servers werden übersetzt, kein roher Text.
   */
  const schlagwortSchalten = useCallback(
    async (ids: string[], atom: string, setzen: boolean) => {
      try {
        await schlagwortSetzen(ids, atom, setzen)
      } catch (f) {
        const detail = f instanceof ApiFehler ? f.detail : ''
        setStoerung(
          detail === 'schlagworte_nicht_unterstuetzt'
            ? t('schlagworte.fehler_nicht_unterstuetzt')
            : detail === 'schlagwort_ordner_veraltet'
              ? t('schlagworte.fehler_veraltet')
              : detail || t('anmeldung.fehler_allgemein'),
        )
        return
      }
      const anpassen = <T extends Nachricht>(n: T): T => {
        if (!ids.includes(n.id)) return n
        const ohne = (n.schlagworte ?? []).filter(
          (a) => a.toLowerCase() !== atom.toLowerCase(),
        )
        return { ...n, schlagworte: setzen ? [...ohne, atom] : ohne }
      }
      setNachrichten((alle) => alle.map(anpassen))
      setOffene((o) => (o ? anpassen(o) : o))
      // Die Zahl an der Definition (für die Lösch-Rückfrage) hängt daran.
      try {
        setSchlagworte(await schlagworteLaden())
      } catch {
        // Die Zahl ist Beiwerk — die Marken stimmen auch ohne sie.
      }
    },
    [t],
  )

  /** „Neues Schlagwort…": nach dem Namen fragen, anlegen, gleich setzen.
   *  Das Atom entsteht im Server aus dem Namen (Umlaute umgeschrieben,
   *  Kollision nummeriert). */
  const neuesSchlagwort = useCallback(
    async (ids: string[]) => {
      const name = await fragen({
        titel: t('schlagworte.neu_titel'),
        text: t('schlagworte.neu_text'),
        eingabe: {
          beschriftung: t('schlagworte.name'),
          platzhalter: t('schlagworte.name_platzhalter'),
        },
        knopf: t('schlagworte.anlegen'),
      })
      if (typeof name !== 'string' || !name.trim()) return
      let atom: string
      try {
        const definition = await schlagwortAnlegen(name.trim())
        atom = definition.atom
        setSchlagworte((v) => [...v, definition])
      } catch (f) {
        const detail = f instanceof ApiFehler ? f.detail : ''
        setStoerung(
          detail === 'schlagwort_name_vergeben'
            ? t('schlagworte.fehler_name_vergeben')
            : detail || t('anmeldung.fehler_allgemein'),
        )
        return
      }
      await schlagwortSchalten(ids, atom, true)
    },
    [fragen, schlagwortSchalten, t],
  )

  /** Das Untermenü „Schlagwort" — Kontextmenü der Liste und „Weitere
   *  Aktionen" im Lesebereich bauen es aus derselben Quelle. */
  const schlagwortUntermenue = useCallback(
    (n: Nachricht, ids: string[]): MenueEintrag[] => [
      ...schlagworte.map((s): MenueEintrag => {
        const gesetzt = (n.schlagworte ?? []).some(
          (a) => a.toLowerCase() === s.atom.toLowerCase(),
        )
        return {
          id: `schlagwort-${s.id}`,
          text: s.name,
          aktiv: gesetzt,
          symbol: <Schlagwortmarke farbe={s.farbe} />,
          tun: () => void schlagwortSchalten(ids, s.atom, !gesetzt),
        }
      }),
      {
        id: 'schlagwort-neu',
        text: t('schlagworte.neu'),
        symbol: <Plus />,
        trennerDavor: schlagworte.length > 0,
        tun: () => void neuesSchlagwort(ids),
      },
    ],
    [schlagworte, schlagwortSchalten, neuesSchlagwort, t],
  )

  /* --- Wiedervorlage ---------------------------------------------------- */

  /** Weglegen: Der Server verschiebt die Mail **erst per IMAP** in den
   *  Ordner „Wiedervorlage" und legt dann den Merker an — scheitert das
   *  Verschieben, entsteht keiner, und der Grund steht hier. */
  const wiedervorlegenAusfuehren = useCallback(
    async (ids: string[], wann: Date) => {
      const vorher = vorDerHandlung()
      try {
        for (const id of ids) await wiedervorlegen(id, wann.toISOString())
      } catch (f) {
        const detail = f instanceof ApiFehler ? f.detail : ''
        setStoerung(
          detail === 'wiedervorlage_ohne_kennung'
            ? t('wiedervorlage.fehler_ohne_kennung')
            : detail === 'wiedervorlage_kennung_unbrauchbar'
              ? t('wiedervorlage.fehler_kennung_unbrauchbar')
              : detail === 'wiedervorlage_ordner_fehlt'
                ? t('wiedervorlage.fehler_ordner')
                : detail || t('anmeldung.fehler_allgemein'),
        )
      }
      // Auch nach einem Fehlschlag mitten in einer Mehrfachauswahl: Baum
      // (neuer Ordner), Liste (Mail weg), Zahl und Marken sollen die
      // Wahrheit zeigen — dieselbe Reihenfolge wie nach jedem Zug.
      setGewaehlt(null)
      setMehrfach([])
      await stammLaden()
      await nachDerHandlung(vorher)
      await wiedervorlagenNachsehen()
    },
    [vorDerHandlung, stammLaden, nachDerHandlung, wiedervorlagenNachsehen, t],
  )

  /** „Eigener Zeitpunkt …": datetime-local über die Nachfrage — der Browser
   *  liest Ortszeit, hinausgeschickt wird ISO in UTC. */
  const wiedervorlageEigen = useCallback(
    async (ids: string[]) => {
      const wert = await fragen({
        titel: t('wiedervorlage.eigen_titel'),
        text: t('wiedervorlage.eigen_text'),
        eingabe: { beschriftung: t('wiedervorlage.eigen_feld'), typ: 'datetime-local' },
        knopf: t('wiedervorlage.weglegen'),
      })
      if (typeof wert !== 'string' || !wert) return
      const wann = new Date(wert)
      if (Number.isNaN(wann.getTime()) || wann.getTime() <= Date.now()) {
        // Ein Zeitpunkt in der Vergangenheit hieße: sofort wieder oben —
        // das hat niemand gemeint. Sagen statt stumm ausführen.
        setStoerung(t('wiedervorlage.vergangen'))
        return
      }
      await wiedervorlegenAusfuehren(ids, wann)
    },
    [fragen, wiedervorlegenAusfuehren, t],
  )

  /** Einen wartenden Merker wegnehmen — die Mail bleibt, wo sie liegt.
   *  Der Ausweg, wenn ein Eintrag nicht mehr zurückkommen soll oder sein
   *  Aufwecken dauerhaft scheitert. */
  const wiedervorlageAufheben = useCallback(
    async (ids: string[]) => {
      const betroffene = wiedervorlagen.filter(
        (w) => w.nachricht_id !== null && ids.includes(String(w.nachricht_id)),
      )
      try {
        for (const w of betroffene) {
          await api.loeschen(`/api/nachrichten/wiedervorlage/${w.id}`)
        }
      } catch {
        setStoerung(t('anmeldung.fehler_allgemein'))
      }
      await wiedervorlagenNachsehen()
    },
    [wiedervorlagen, wiedervorlagenNachsehen, t],
  )

  /** Das Untermenü „Wiedervorlage" — Kontextmenü der Liste und „Weitere
   *  Aktionen" im Lesebereich bauen es aus derselben Quelle. */
  const wiedervorlageUntermenue = useCallback(
    (ids: string[]): MenueEintrag[] => {
      const eintraege: MenueEintrag[] = [
        {
          id: 'wv-heute',
          text: t('wiedervorlage.heute_abend'),
          // Nach 18 Uhr läge „Heute Abend" in der Vergangenheit — der Eintrag
          // sagt es, statt die Mail auf der Stelle zurückkommen zu lassen.
          deaktiviert: heute18().getTime() <= Date.now(),
          tun: () => void wiedervorlegenAusfuehren(ids, heute18()),
        },
        {
          id: 'wv-morgen',
          text: t('wiedervorlage.morgen'),
          tun: () => void wiedervorlegenAusfuehren(ids, morgen8()),
        },
        {
          id: 'wv-montag',
          text: t('wiedervorlage.montag'),
          tun: () => void wiedervorlegenAusfuehren(ids, naechsterMontag8()),
        },
        {
          id: 'wv-eigen',
          text: t('wiedervorlage.eigen'),
          trennerDavor: true,
          tun: () => void wiedervorlageEigen(ids),
        },
      ]
      // Trägt eine der gewählten Mails schon eine Aufwach-Marke, lässt sie
      // sich hier auch wieder wegnehmen — nur der Merker fällt, die Mail
      // bleibt liegen.
      const wartet = wiedervorlagen.some(
        (w) => w.nachricht_id !== null && ids.includes(String(w.nachricht_id)),
      )
      if (wartet) {
        eintraege.push({
          id: 'wv-aufheben',
          text: t('wiedervorlage.aufheben'),
          trennerDavor: true,
          tun: () => void wiedervorlageAufheben(ids),
        })
      }
      return eintraege
    },
    [wiedervorlagen, wiedervorlegenAusfuehren, wiedervorlageEigen, wiedervorlageAufheben, t],
  )

  /* Was die Ordnerspalte und die Liste aus den Eintraegen brauchen: die Zahl
     je Postfach und der Aufwach-Zeitpunkt je (aktueller) Nachrichtzeile. */
  const wiedervorlageZahlen: Record<string, number> = {}
  const aufwachZeiten: Record<string, string> = {}
  for (const w of wiedervorlagen) {
    wiedervorlageZahlen[w.konto_id] = (wiedervorlageZahlen[w.konto_id] ?? 0) + 1
    if (w.nachricht_id !== null) aufwachZeiten[String(w.nachricht_id)] = w.aufwachen
  }

  /* --- Die Zwei-Sekunden-Regel ----------------------------------------- */

  /* ⚠️ **„Als ungelesen markieren" muss halten.**
   *
   * Die Regel unten markiert die offene Nachricht nach zwei Sekunden als
   * gelesen. Wer sie ausdrücklich auf ungelesen setzt, während sie offen ist,
   * bekam sie dadurch sofort wieder zurückgesetzt — die Handlung sah aus, als
   * hätte sie nicht gewirkt. Outlook lässt sie ungelesen, bis man etwas
   * anderes anklickt; genau so verhält sich nexmail jetzt.
   *
   * Zurückgesetzt wird der Vermerk beim Wechsel der Nachricht: Beim nächsten
   * Öffnen gilt die Regel wieder. */
  const alsUngelesenGewollt = useRef<string | null>(null)

  // Die Regel selbst steht in `lib/gelesenregel.ts`; das eigene Fenster
  // (`?nachricht=`, `?mail=`) ruft sie unten genauso auf.
  const alsGelesen = useCallback((id: string) => void flagSetzen(id, { gelesen: true }), [flagSetzen])
  useGelesenRegel(offene, gelesenNach, alsGelesen, alsUngelesenGewollt)

  // Beim Wechsel der Nachricht gilt die Regel wieder.
  useEffect(() => {
    if (alsUngelesenGewollt.current && alsUngelesenGewollt.current !== gewaehlt) {
      alsUngelesenGewollt.current = null
    }
  }, [gewaehlt])

  /* --- Handeln --------------------------------------------------------- */

  const merkeRueckweg = useCallback((text: string, weg: Rueckweg | null) => {
    if (!weg) return
    setRueckgaengig({ text, weg: Promise.resolve(weg), nr: ++rueckNr.current })
  }, [])

  /* Die 8 Sekunden der Rückgängig-Leiste. ⚠️ **Die Uhr läuft nur, solange
     die Leiste zu sehen ist.** Steht gerade die Sende-Leiste da, wird die
     Rückgängig-Leiste zurückgestellt — liefe ihre Uhr währenddessen weiter,
     verfiele der einzige Rückweg eines nachfragefreien Löschens unsichtbar
     hinter der Sende-Leiste. Erst wenn die verschwindet, beginnen die
     8 Sekunden. */
  useEffect(() => {
    if (!rueckgaengig || sendeRueck) return
    rueckUhr.current = window.setTimeout(() => setRueckgaengig(null), 8000)
    return () => window.clearTimeout(rueckUhr.current)
  }, [rueckgaengig, sendeRueck])

  /** Eine Handlung an Mails: löschen, archivieren, Junk, verschieben.
   *
   * ⚠️ **Was aus der Liste geht (`weg`), geht sofort.** Bis zum 22.11.2026
   * stand die Zeile da, bis der Server fertig war: neue Verbindung,
   * Verschieben, den Zielordner abgleichen, Liste neu laden, gemessen 1,4 s
   * am Testpostfach und mehr, wenn gerade ein Abgleich das Postfach hielt
   * (gemeldet: „Löschen dauert relativ lange, und man sieht nicht, was er
   * macht"). Jetzt verschwindet sie beim Klick, die nächste ist gewählt wie
   * nach `lib/danach.ts`, und der Server arbeitet dahinter. Scheitert er,
   * holt das Nachladen danach die Mails zurück, und die Meldung sagt warum.
   */
  const handeln = useCallback(
    async (
      tun: () => Promise<{ bewegt: number; nicht_bewegt?: number; rueckweg: Rueckweg | null }>,
      text: string,
      weg: readonly string[] = [],
    ) => {
      const vorher = vorDerHandlung()
      const sofort = weg.length > 0
      // Die Leiste gleich mit der Zeile, der Rückweg kommt nach (siehe oben).
      let rueckwegDa: (w: Rueckweg | null) => void = () => {}
      const nr = ++rueckNr.current
      if (sofort && text) {
        const versprochen = new Promise<Rueckweg | null>((fertig) => {
          rueckwegDa = fertig
        })
        setRueckgaengig({ text, weg: versprochen, nr })
      }
      // Ohne Rückweg (Absage, Ordner leeren) verschwindet genau diese Leiste
      // wieder; eine spätere Handlung hat ihre eigene.
      const ohneRueckweg = () => setRueckgaengig((jetzt) => (jetzt?.nr === nr ? null : jetzt))
      if (sofort) {
        for (const id of weg) unterwegsRef.current.add(id)
        const rest = nachrichtenRef.current.filter((n) => !weg.includes(n.id))
        // ⚠️ Auch den Spiegel gleich: Ein zweites Entf vor dem nächsten
        // Zeichnen soll schon die verkürzte Liste sehen.
        nachrichtenRef.current = rest
        setNachrichten(rest)
        const naechste = danachWaehlen(danach, vorher.alt, rest.map((n) => n.id), vorher.offen)
        setGewaehlt(naechste)
        setMehrfach([])
        if (naechste !== null && vorher.aufgemacht) setGeoeffnetId(naechste)
      } else {
        // ⚠️ **Erst leer, dann die nächste.** Stünde die alte Mail bis zum
        // Neuladen da, träfe ein zweites Entf dieselbe noch einmal.
        setGewaehlt(null)
        setMehrfach([])
      }
      try {
        const ergebnis = await tun()
        if (sofort && text) {
          rueckwegDa(ergebnis.rueckweg)
          if (!ergebnis.rueckweg) ohneRueckweg()
        } else {
          merkeRueckweg(text, ergebnis.rueckweg)
        }
        // ⚠️ Der Rest ist erledigt, also keine Absage. Aber was liegenblieb,
        // muss dastehen: Sonst steht „gelöscht" über Post, die noch da ist.
        if (ergebnis.nicht_bewegt) {
          setStoerung(t('stoerung.nicht_alle', { anzahl: ergebnis.nicht_bewegt }))
        }
      } catch (f) {
        // ⚠️ **Nicht schlucken.** Hier stand einmal ein leeres `catch` mit der
        // Begründung, es ändere sich ja nichts. Genau das war das Problem: Der
        // Betreiber klickt im Kontextmenü, nichts passiert, nichts steht da —
        // und die Anwendung wirkt kaputt, obwohl sie einen guten Grund hatte
        // („Die Nachricht liegt schon dort", „Dieses Postfach hat keinen
        // Archivordner"). Ein Grund, der nicht ankommt, ist kein Grund.
        setStoerung(
          servermeldung(f, t('anmeldung.fehler_allgemein')),
        )
        rueckwegDa(null)
        ohneRueckweg()
      } finally {
        if (sofort) for (const id of weg) unterwegsRef.current.delete(id)
      }
      if (sofort) {
        // Mit dem Server abgleichen, aber die Auswahl lassen, wo der Mensch
        // inzwischen ist: Er hat womöglich schon die nächste gelöscht.
        // Was der Server nicht bewegen konnte, steht danach wieder da.
        await listeLaden(Math.min(Math.max(SEITE, vorher.alt.length), 500))
      } else {
        await nachDerHandlung(vorher)
      }
      await stammLaden()
    },
    [vorDerHandlung, merkeRueckweg, nachDerHandlung, stammLaden, listeLaden, danach, t],
  )

  /* ⚠️ **Löschen im Papierkorb heißt endgültig löschen, nach einer Rückfrage**
     (20.12.2026, `lib/endgueltig.ts`). Gefragt wird wie beim Leeren, gelöscht
     über `/endgueltig`, ohne Rückgängig. Ein Weg für Entf, Kontextmenü,
     Kopfleiste, Wisch und Auswahlleiste. */
  /* `losgehen` läuft erst, wenn wirklich gelöscht wird, also nach einem Ja.
     ⚠️ Die Auswahlleiste (schmal) beendete den Auswahlmodus vorher, und nach
     „Abbrechen“ auf „Endgültig löschen?“ war die Auswahl weg (20.12.2026). */
  const loeschen = useCallback(
    async (ids: string[], losgehen?: () => void) => {
      if (ids.length === 0) return
      if (!endgueltigGemeint(ids, nachrichtenRef.current, ordner)) {
        losgehen?.()
        await handeln(() => zug('loeschen', ids), t('rueck.geloescht'), ids)
        return
      }
      const ja = await fragen({
        titel: t('aktion.endgueltig_titel'),
        text: t('aktion.endgueltig_text', { count: ids.length }),
        knopf: t('aktion.endgueltig_loeschen'),
        gefaehrlich: true,
      })
      if (ja !== true) return
      losgehen?.()
      await handeln(async () => {
        const ergebnis = await endgueltigLoeschen(ids)
        return { bewegt: ergebnis.bewegt, nicht_bewegt: ergebnis.nicht_bewegt, rueckweg: null }
      }, '', ids)
    },
    [ordner, handeln, fragen, t],
  )

  /* Was ein Wisch tut — dieselben Wege wie die Tasten Entf und E bzw. das
     Kontextmenue, samt der Rueckgaengig-Leiste. Der Wisch ist nur eine
     weitere Hand am selben Hebel, kein eigener. */
  const wischAusfuehren = useCallback(
    (n: Nachricht, aktion: WischAktion) => {
      if (aktion === 'loeschen') {
        void loeschen([n.id])
      } else if (aktion === 'archivieren') {
        void handeln(() => zug('archivieren', [n.id]), t('rueck.archiviert'), [n.id])
      } else if (aktion === 'gelesen') {
        void flagSetzen(n.id, { gelesen: !n.gelesen })
      }
    },
    [handeln, loeschen, flagSetzen, t],
  )

  async function zurueck() {
    if (!rueckgaengig) return
    const versprochen = rueckgaengig.weg
    setRueckgaengig(null)
    window.clearTimeout(rueckUhr.current)
    try {
      // Kam der Klick vor dem Server, wartet er hier auf den Rückweg. Ohne
      // Rückweg ist nichts verschoben worden (die Absage steht schon da).
      const weg = await versprochen
      if (!weg) return
      await zurueckholen(weg)
    } catch (f) {
      // Nicht schlucken, dieselbe Regel wie in `handeln`: Ein Rückgängig,
      // das still scheitert, sieht aus wie eines, das nichts tut.
      setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
    } finally {
      // So viele Zeilen wie vorher, wie nach jeder Handlung (lib/danach.ts).
      await listeLaden(Math.min(Math.max(SEITE, nachrichtenRef.current.length), 500))
      await stammLaden()
    }
  }

  /* --- Senden rückholen ------------------------------------------------- */

  /* Die ablaufende Zeit der Leiste. Läuft sie aus, ist die Nachricht fällig
     und der Versandplan schickt sie — die Leiste verschwindet, und der
     Ausgang zeigt den Rest der Wahrheit (bis zum Versand steht sie dort). */
  useEffect(() => {
    if (!sendeRueck) return
    const bis = sendeRueck.bis
    setSendeRest(Math.max(1, Math.ceil((bis - Date.now()) / 1000)))
    const takt = window.setInterval(() => {
      const rest = Math.ceil((bis - Date.now()) / 1000)
      if (rest <= 0) {
        setSendeRueck(null)
        void ausgangLaden()
        void listeLaden()
        void stammLaden()
      } else {
        setSendeRest(rest)
      }
    }, 250)
    return () => window.clearInterval(takt)
  }, [sendeRueck, ausgangLaden, listeLaden, stammLaden])

  /* ⚠️ Wenn der Versandplan eine geplante Mail hinausschickt, klickt niemand.
     Ohne dieses Nachsehen zeigte die offene Anwendung nach 18:00 weiter
     „Postausgang 1", und erst „Versand abbrechen" lieferte per 409 die
     Wahrheit. Deshalb: Liegt Geplantes, wird kurz nach der Planzeit neu
     geladen — und solange der Eintrag danach noch dasteht (der Versandplan
     greift im Minutentakt), alle 15 Sekunden wieder. Ohne geplante Einträge
     läuft hier gar nichts. */
  useEffect(() => {
    const geplant = ausgaenge.filter((a) => a.stand === 'wartet' && a.senden_ab)
    if (geplant.length === 0) return
    const naechste = Math.min(...geplant.map((a) => new Date(a.senden_ab as string).getTime()))
    const wartezeit = naechste <= Date.now() ? 15_000 : naechste - Date.now() + 5_000
    const uhr = window.setTimeout(() => {
      void ausgangLaden()
      // Die Mail kann jetzt draußen sein — dann gehören auch „Gesendet"
      // und die Zähler nachgezogen, ohne dass jemand von Hand abgleicht.
      void listeLaden()
      void stammLaden()
    }, wartezeit)
    return () => window.clearTimeout(uhr)
  }, [ausgaenge, ausgangLaden, listeLaden, stammLaden])

  async function sendenZurueckholen() {
    if (!sendeRueck) return
    const s = sendeRueck
    setSendeRueck(null)
    try {
      const ergebnis = await api.senden<{ entwurf_uid: number; entwurf_uidvalidity?: number }>(
        `/api/verfassen/ausgang/${s.ausgangId}/abbrechen`,
        {},
      )
      // Das Fenster geht mit dem Inhalt aus dem Speicher wieder auf — nicht
      // mit dem Entwurf, den der Abbruch als Sicherheitsnetz abgelegt hat.
      // ⚠️ Aber es hängt an dessen UID: Senden oder Speichern räumt diese
      // Fassung dann auf. Ohne die UID bliebe nach jedem „Rückgängig" ein
      // Entwurf für immer im Ordner liegen — auf allen Geräten.
      setVerfassen({
        offen: true,
        art: 'neu',
        bezug: null,
        wiederauf: {
          ...s.daten,
          entwurf_uid: ergebnis.entwurf_uid ?? 0,
          entwurf_uidvalidity: ergebnis.entwurf_uidvalidity ?? 0,
        },
      })
    } catch (f) {
      // ⚠️ Auch „schon unterwegs" (409) soll dastehen — der Satz des Servers,
      // nicht ein stilles Nichts. Das Fenster bleibt dann zu: Was draußen
      // ist, ist draußen.
      setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
    void ausgangLaden()
    void stammLaden()
    void listeLaden()
  }

  /* --- Tastatur -------------------------------------------------------- */

  useEffect(() => {
    function beiTaste(e: KeyboardEvent) {
      // Nicht zuschlagen, während jemand tippt.
      const ziel = e.target as HTMLElement | null
      if (ziel?.closest('input, textarea, select, [contenteditable="true"]')) return
      if (verfassen.offen || menue) return

      // Über der Liste geht die Mail mit Escape wieder zu. Das Fenster kann
      // das selbst.
      if (e.key === 'Escape' && !mitLesebereich && lesemodus === 'ganz' && geoeffnet) {
        setGeoeffnetId(null)
        return
      }

      /* Strg+A (Cmd+A) markiert alle Mails der Liste, wie in jedem Programm
         mit einer Liste (Notiz vom 22.11.2026). Danach wirken Entf, E und das
         Kontextmenü auf die ganze Auswahl.
         ⚠️ **Nur die geladenen Mails**, wie der Knopf „Alle" der schmalen
         Ansicht (`lib/auswahl.ts`, `alleUmschalten`): Die Liste lädt ältere
         Seiten beim Rollen nach, und „alle" meint, was man vor sich hat. Wer
         mehr will, rollt weiter und drückt noch einmal; still Mails zu löschen,
         die man nie gesehen hat, wäre schlimmer.
         ⚠️ **In Feldern und in der offenen Mail bleibt es Text markieren:**
         Felder fängt die Zeile oben ab, und eine Mail im Lesebereich steht in
         einem eigenen Rahmen, dessen Tasten hier gar nicht ankommen. Über
         einem Fenster tut es nichts. */
      if (istAllesWaehlen(e)) {
        if (ansicht !== 'mail' || document.querySelector('[aria-modal="true"]')) return
        if (nachrichten.length === 0) return
        e.preventDefault()
        setMehrfach(nachrichten.map((n) => n.id))
        if (schmal) setAuswahlmodus(true)
        return
      }

      const ids = betroffene()
      if (ids.length === 0) return

      // Über einem Fenster (etwa der Rückfrage zum endgültigen Löschen)
      // gelten Entf und E nicht der Liste dahinter.
      if (document.querySelector('[aria-modal="true"]')) return

      if (e.key === 'Delete') {
        e.preventDefault()
        void loeschen(ids)
      }
      if (e.key.toLowerCase() === 'e' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault()
        void handeln(() => zug('archivieren', ids), t('rueck.archiviert'), ids)
      }
      if (e.key === 'Escape' && mehrfach.length > 0) {
        setMehrfach([])
        setAuswahlmodus(false)
      }
    }
    document.addEventListener('keydown', beiTaste)
    return () => document.removeEventListener('keydown', beiTaste)
  }, [betroffene, handeln, loeschen, mehrfach.length, menue, t, verfassen.offen, mitLesebereich, lesemodus, geoeffnet, ansicht, nachrichten, schmal])

  /* ⚠️ **Strg+Umschalt+P, nicht mehr Strg+K** (seit 23.11.2026): Strg+K springt
     in allen nex-Apps in die Suche (`SearchField`); die Palette nimmt das Kürzel,
     das man aus Editoren kennt.
     ⚠️ **Eigener Zuhörer, und auch in Eingabefeldern.** Das Kürzel ist kein Zeichen,
     und wer gerade im Suchfeld steht, will genauso weiter. Ein offenes Fenster
     geht vor: Dort gehört die Tastatur dem Fenster, und die Palette hat keinen
     Weg, ein halb ausgefülltes Formular zu verlassen. */
  useEffect(() => {
    function beiTaste(e: KeyboardEvent) {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || !e.shiftKey || e.key.toLowerCase() !== 'p') return
      /* ⚠️ **Zuerst das Schließen, und nur hier.** Schlösse die Palette selbst,
         wäre sie schon weg, wenn die Taste hier ankommt, und ginge wieder auf. */
      if (paletteOffen) {
        e.preventDefault()
        setPaletteOffen(false)
        return
      }
      if (document.querySelector('[aria-modal="true"]')) return
      e.preventDefault()
      setPaletteOffen(true)
    }
    document.addEventListener('keydown', beiTaste)
    return () => document.removeEventListener('keydown', beiTaste)
  }, [paletteOffen])

  /* --- Abgleich -------------------------------------------------------- */

  /* ⚠️ **Der erste Abgleich eines echten Postfachs dauert Minuten.**
   *
   * Gemeldet am 01.09.2026: Es dauerte ewig, bis etwas angezeigt wurde, und die
   * Oberfläche gab keine Rückmeldung, dass noch etwas läuft. Ein sich drehendes
   * Symbol am Rand genügt dafür nicht — man sitzt vor einer leeren Liste und
   * weiß nicht, ob überhaupt etwas passiert.
   *
   * Deshalb zwei Dinge: ein Band, das sagt, was läuft und dass es beim ersten
   * Mal dauert — und ein Nachladen im Takt, damit die Liste **während** des
   * Abgleichs wächst statt am Ende auf einmal.
   */
  async function jetztAbgleichen() {
    setGleichtAb(true)
    const puls = window.setInterval(() => {
      void stammLaden()
      void listeLaden()
    }, 4000)
    try {
      await abgleichen()
      await stammLaden()
      await listeLaden()
      // Eine geplante Mail kann inzwischen hinausgegangen sein - dann soll
      // der Postausgang das zeigen, statt weiter „wartet" zu behaupten.
      await ausgangLaden()
    } finally {
      window.clearInterval(puls)
      setGleichtAb(false)
    }
  }

  /* Was der Server inzwischen geholt hat, kommt von selbst in die Liste.
   *
   * ⚠️ **Bis 0.24.7 lud die Liste nur nach einer eigenen Handlung neu.** Takt
   * und Wache legten neue Post in die Datenbank, und das offene Fenster
   * erfuhr nichts davon. Hier wartet eine Anfrage nach der anderen, bis der
   * Zähler sich ändert (`GET /api/nachrichten/ereignisse`).
   *
   * ⚠️ **Ein verborgener Reiter fragt nicht.** Sonst hielten zehn offene Reiter
   * zehn Leitungen fest, und bei HTTP/1.1 sind nur sechs je Adresse frei. Beim
   * Zurückkommen geht es sofort weiter, und der Zähler zeigt, was war.
   *
   * ⚠️ **Über Refs, nicht über die Abhängigkeiten.** `listeLaden` ändert sich
   * mit jedem Ordnerwechsel; die Schleife fing sonst jedes Mal von vorn an und
   * vergäße ihren Stand. */
  const listeLadenRef = useRef(listeLaden)
  listeLadenRef.current = listeLaden
  const stammLadenRef = useRef(stammLaden)
  stammLadenRef.current = stammLaden
  useEffect(() => {
    let vorbei = false
    let weiter: (() => void) | null = null
    const warten = (ms: number) =>
      new Promise<void>((fertig) => {
        const uhr = window.setTimeout(fertig, ms)
        weiter = () => {
          window.clearTimeout(uhr)
          fertig()
        }
      })
    const sichtbar = () => {
      if (!document.hidden) weiter?.()
    }
    document.addEventListener('visibilitychange', sichtbar)

    async function lauschen() {
      let stand = -1
      while (!vorbei) {
        if (document.hidden) {
          await warten(60_000)
          continue
        }
        try {
          const neu = await ereignisWarten(stand)
          if (vorbei) return
          if (stand !== -1 && neu.stand !== stand) {
            void stammLadenRef.current()
            void listeLadenRef.current(
              Math.min(Math.max(SEITE, nachrichtenRef.current.length), 500),
            )
          }
          stand = neu.stand
        } catch {
          // ⚠️ Ein Neustart des Servers ist kein Grund für eine Meldung; die
          // Handlungen sagen es selbst, wenn er wirklich weg ist.
          await warten(15_000)
        }
      }
    }
    void lauschen()

    return () => {
      vorbei = true
      weiter?.()
      document.removeEventListener('visibilitychange', sichtbar)
    }
  }, [])

  /* --- Postausgang: geplanten Versand abbrechen ------------------------- */

  async function ausgangAbbrechen(eintrag: Ausgangseintrag) {
    // ⚠️ Erst die Folgen, dann die Frage: Die Nachricht geht nicht hinaus,
    // aber ihr Inhalt landet als Entwurf im Postfach - nichts ist weg.
    const teilweise = Boolean(eintrag.gesendet)
    const ja = await fragen({
      titel: teilweise ? t('ausgang.als_entwurf') : t('ausgang.abbrechen'),
      text: teilweise ? t('ausgang.als_entwurf_frage') : t('ausgang.abbrechen_frage'),
      knopf: teilweise ? t('ausgang.als_entwurf') : t('ausgang.abbrechen'),
    })
    if (ja !== true) return
    try {
      await api.senden(`/api/verfassen/ausgang/${eintrag.id}/abbrechen`, {})
    } catch (f) {
      // Auch ein 409 („schon unterwegs") soll dastehen - danach wird trotzdem
      // neu geladen, denn genau dann stimmt die Liste nicht mehr.
      setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
    await ausgangLaden()
    // Der Entwurf liegt jetzt im Entwurfsordner - Baum und Liste sollen das
    // zeigen, ohne dass jemand von Hand abgleicht.
    await stammLaden()
    await listeLaden()
  }

  /* --- Auswahlmodus der schmalen Ansicht -------------------------------- */

  /* Der Modus fällt, sobald die Ansicht breit wird oder der Ordner wechselt:
     Breit gibt es ihn nicht, und in einem anderen Ordner zeigten die Kreise
     auf Zeilen, die nicht mehr da sind. Die Auswahl fällt mit — sonst wirkte
     die nächste Aktion auf Unsichtbares. */
  useEffect(() => {
    if (!schmal) setAuswahlmodus(false)
  }, [schmal])
  useEffect(() => {
    setAuswahlmodus(false)
  }, [ziel])

  const auswahlmodusSetzen = useCallback((an: boolean) => {
    setAuswahlmodus(an)
    if (!an) setMehrfach([])
  }, [])

  /** Langer Druck auf eine Zeile: Modus an, Zeile dazu. */
  const langdruck = useCallback((n: Nachricht) => {
    setAuswahlmodus(true)
    setMehrfach((alt) => (alt.includes(n.id) ? alt : [...alt, n.id]))
  }, [])

  /* --- Kontextmenü ----------------------------------------------------- */

  function nachrichtKontext(e: React.MouseEvent, n: Nachricht) {
    e.preventDefault()
    setMenue({ x: e.clientX, y: e.clientY, eintraege: nachrichtEintraege(n, betroffene(n.id)) })
  }

  /** Das Blatt von unten im Auswahlmodus: „Verschieben" zeigt die Ziele,
   *  „Mehr" den Rest des Kontextmenüs. ⚠️ **Dieselben Einträge wie am
   *  Rechner**, nur anders gezeigt — eine Quelle, zwei Formen. Die erste
   *  gewählte Nachricht steht stellvertretend für die Auswahl, so wie beim
   *  Rechtsklick die angeklickte. */
  function blattOeffnen(art: 'verschieben' | 'mehr') {
    const erste = nachrichten.find((n) => mehrfach.includes(n.id))
    if (!erste) return
    const eintraege = nachrichtEintraege(erste, mehrfach)
    if (art === 'verschieben') {
      const ziele = eintraege.find((e) => e.id === 'verschieben')?.unter ?? []
      setBlatt({ titel: t('aktion.verschieben'), eintraege: ziele })
    } else {
      setBlatt({
        titel: t('aktion.ausgewaehlt', { count: mehrfach.length }),
        eintraege: fuersMehrBlatt(eintraege),
      })
    }
  }

  /** Die Einträge des Kontextmenüs für eine Nachricht — `ids` ist, worauf
   *  sie wirken (die Mehrfachauswahl, sonst nur diese eine). Kontextmenü am
   *  Rechner und Blatt am Telefon bauen aus derselben Liste. */
  function nachrichtEintraege(n: Nachricht, ids: string[]): MenueEintrag[] {
    const mehrere = ids.length > 1

    /* Verschieben-Ziele. Zuerst die Ordner desselben Postfachs — das ist der
       Alltagsfall und soll einen Klick kosten. Darunter je ein Untermenü für
       die anderen Postfächer.

       ⚠️ **Über die Kontogrenze ist ein anderer Vorgang.** Zwei Server, und
       keiner kennt den anderen: holen, beim Ziel anhängen, nachsehen, dann
       bei der Quelle löschen. Das dauert länger und kann anders scheitern —
       deshalb steht es sichtbar getrennt und nicht in derselben Liste. */
    const brauchbar = (o: Ordner) => o.id !== n.ordnerId && o.rolle !== 'entwuerfe'
    const eintrag = (o: Ordner): MenueEintrag => ({
      id: o.id,
      text: ordnerName(o, t),
      tun: () => void handeln(() => verschieben(ids, o.id), t('rueck.verschoben'), ids),
    })

    const eigene = ordner.filter((o) => o.kontoId === n.kontoId && brauchbar(o))
    const fremde = konten
      .filter((k) => k.id !== n.kontoId)
      .map((k) => ({ konto: k, ordner: ordner.filter((o) => o.kontoId === k.id && brauchbar(o)) }))
      .filter((g) => g.ordner.length > 0)

    const ziele: MenueEintrag[] = [
      ...eigene.map(eintrag),
      ...fremde.map(({ konto, ordner: seine }, i) => ({
        id: `konto-${konto.id}`,
        text: konto.adresse,
        trennerDavor: i === 0 && eigene.length > 0,
        symbol: (
          <Postfachzeichen konto={konto} />
        ),
        unter: seine.map(eintrag),
      })),
    ]

    return [
        {
          id: 'antworten',
          text: t('aktion.antworten'),
          symbol: <CornerUpLeft />,
          deaktiviert: mehrere,
          tun: () => setVerfassen({ offen: true, art: 'antwort', bezug: n }),
        },
        {
          id: 'allen',
          text: t('aktion.allen_antworten'),
          symbol: <ReplyAll />,
          deaktiviert: mehrere,
          tun: () => setVerfassen({ offen: true, art: 'allen', bezug: n }),
        },
        {
          id: 'weiter',
          text: t('aktion.weiterleiten'),
          symbol: <CornerUpRight />,
          deaktiviert: mehrere,
          tun: () => setVerfassen({ offen: true, art: 'weiter', bezug: n }),
        },
        {
          // Weiterleiten als Anhang: Die Originalmail fährt unverändert als
          // Roh-.eml mit — für den Empfänger, der sie prüfen soll.
          id: 'anhang',
          text: t('aktion.als_anhang'),
          symbol: <Paperclip />,
          deaktiviert: mehrere,
          tun: () => setVerfassen({ offen: true, art: 'anhang', bezug: n }),
        },
        {
          // Druckt genau eine Nachricht — die Druckseite kommt vom Server,
          // den Druckdialog stößt `nachrichtDrucken` an.
          id: 'drucken',
          text: t('aktion.drucken'),
          symbol: <Printer />,
          deaktiviert: mehrere,
          tun: () => nachrichtDrucken(n.id, i18n.language),
        },
        {
          id: 'gelesen',
          trennerDavor: true,
          text: n.gelesen ? t('aktion.ungelesen') : t('aktion.gelesen'),
          symbol: n.gelesen ? <Mail /> : <MailOpen />,
          tun: () => {
            const neuerStand = !n.gelesen
            // ⚠️ Vermerken, damit die Zwei-Sekunden-Regel es nicht sofort
            // wieder umdreht — siehe oben.
            if (!neuerStand) alsUngelesenGewollt.current = n.id
            void flagsSetzen(ids, { gelesen: neuerStand })
          },
        },
        {
          id: 'markieren',
          text: n.markiert ? t('aktion.markierung_entfernen') : t('aktion.markieren'),
          symbol: <Flag />,
          tun: () => {
            void flagsSetzen(ids, { markiert: !n.markiert })
          },
        },
        {
          /* Das Schlagwort-Untermenü: Farbpunkt + Name, Häkchen wenn gesetzt,
             Klick schaltet um — plus „Neues Schlagwort…". Dieselben Einträge
             stehen im Lesebereich unter „Weitere Aktionen". */
          id: 'schlagwort',
          text: t('schlagworte.menue'),
          symbol: <Tag />,
          unter: schlagwortUntermenue(n, ids),
        },
        {
          /* ⚠️ **Hier, gleich hinter „Markieren".** Ein Fähnchen und eine
             Aufgabe beantworten dieselbe Frage — „das noch" —, nur trägt das
             Fähnchen der Mailserver und die Aufgabe nexmail. Sie gehören
             nebeneinander, sonst sucht man das eine beim anderen. */
          id: 'aufgabe',
          text: t('aufgaben.machen'),
          symbol: <ListChecks />,
          tun: () => {
            void (async () => {
              try {
                /* ⚠️ **Ohne verbundene Todo-App bleibt es ein Klick**, wie
                   vor den Todo-Apps. Erst mit einer Verbindung gibt es etwas
                   zu wählen, und erst dann kommt das Fenster. Gefragt wird
                   bei jedem Griff: Eine gerade in den Einstellungen
                   verbundene App soll sofort zählen. */
                const ziele = await api.holen<ZielStand>('/api/aufgabenziele')
                if (ziele.verbindungen.length) {
                  setAufgabeFuer(
                    ids.map((id) => ({
                      id: Number(id),
                      betreff: id === n.id ? n.betreff : '',
                    })),
                  )
                  return
                }
                for (const id of ids) {
                  await api.senden('/api/aufgaben', { nachricht_id: id })
                }
                await aufgabenZaehlen()
              } catch (f) {
                setStoerung(
                  servermeldung(f, t('anmeldung.fehler_allgemein')),
                )
              }
            })()
          },
        },
        ...(ids.length === 1
          ? [
              {
                /* MAIL-1 AC-17: neben „Zu Aufgabe machen“, weil beide aus
                   einer Mail etwas für später machen. Nur für eine Mail; aus
                   mehreren entsteht kein gemeinsamer Termin. */
                id: 'termin',
                text: t('termin.aus_mail'),
                symbol: <CalendarClock />,
                tun: () => setTerminAus({ id: String(n.id), betreff: n.betreff }),
              },
            ]
          : []),
        {
          /* Die Wiedervorlage direkt neben der Aufgabe: Beide beantworten
             „das noch, aber später" — die Aufgabe merkt es sich nur, die
             Wiedervorlage legt die Mail selbst weg und bringt sie zum
             gewählten Zeitpunkt ungelesen zurück. */
          id: 'wiedervorlage',
          text: t('wiedervorlage.menue'),
          symbol: <Clock />,
          unter: wiedervorlageUntermenue(ids),
        },
        {
          id: 'verschieben',
          trennerDavor: true,
          text: t('aktion.verschieben'),
          symbol: <FolderInput />,
          unter: ziele,
        },
        {
          id: 'archivieren',
          text: t('aktion.archivieren'),
          symbol: <Archive />,
          tun: () => void handeln(() => zug('archivieren', ids), t('rueck.archiviert'), ids),
        },
        {
          id: 'junk',
          text: t('aktion.junk'),
          symbol: <ShieldAlert />,
          tun: () => void handeln(() => zug('junk', ids), t('rueck.verschoben'), ids),
        },
        {
          /* Wie Outlook: aus der Mail eine Regel. Das Formular geht auf der
             Regelseite auf, vorbelegt mit Absender und Postfach; gespeichert
             wird erst dort. Bis 0.22.2 stand hier ein gesperrter Eintrag
             \u201ekommt sp\u00e4ter". */
          id: 'regel',
          trennerDavor: true,
          text: t('aktion.regel'),
          symbol: <SlidersHorizontal />,
          tun: () => {
            setRegelvorlage({ kontoId: n.kontoId, absender: n.von.adresse })
            setAnsicht('einstellungen')
            setReiter('rules')
            setSchubladeOffen(false)
          },
        },
        {
          id: 'loeschen',
          trennerDavor: true,
          text: t('aktion.loeschen'),
          symbol: <Trash2 />,
          gefaehrlich: true,
          tun: () => void loeschen(ids),
        },
      ]
  }

  function einklappenUmschalten(kontoId: string) {
    setEingeklappt(
      eingeklappt.includes(kontoId)
        ? eingeklappt.filter((id) => id !== kontoId)
        : [...eingeklappt, kontoId],
    )
  }

  /** Nach dem Namen fragen und den Ordner beim Anbieter anlegen.
   *
   * ⚠️ Der Name wird **gefragt**, nicht erfunden — und die Meldung des Servers
   * kommt zurück, wenn er ablehnt („Permission denied" statt „ging nicht").
   */
  async function neuerOrdner(kontoId: string, eltern: Ordner | null) {
    const frage = eltern
      ? t('ordner.neu_frage_unter', { name: eltern.name })
      : t('ordner.neu_frage')
    const name = await fragen({
      titel: t('ordner.neu'),
      text: frage,
      eingabe: { beschriftung: t('ordner.name'), platzhalter: t('ordner.name_platzhalter') },
      knopf: t('ordner.anlegen'),
    })
    if (typeof name !== 'string' || !name.trim()) return
    try {
      await ordnerAnlegen(kontoId, name.trim(), eltern ? Number(eltern.id) : null)
      await stammLaden()
    } catch (f) {
      setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
  }

  async function rolleZuweisen(o: Ordner, rolle: string) {
    if (rolle === o.rolle && o.rolleVonHand === rolle) return
    /* ⚠️ **Nur hier wird gefragt.** Papierkorb und Junk sind die beiden
       Rollen, deren Ordner das Aufraeumen endgueltig leert. Wer einen Ordner
       mit Bestand dazu macht, soll das vorher lesen und nicht hinterher. */
    if (rolle === 'papierkorb' || rolle === 'junk') {
      const ja = await fragen({
        titel: t('ordner.rolle_sicher_titel', { name: o.name, rolle: t(`ordner.${rolle}`) }),
        text: t('ordner.rolle_sicher_text', { name: o.name }),
        knopf: t('ordner.rolle_sicher_knopf'),
      })
      if (ja !== true) return
    }
    try {
      await ordnerRolleSetzen(o.kontoId, Number(o.id), rolle)
      await stammLaden()
    } catch (f) {
      setStoerung(servermeldung(f, t('anmeldung.fehler_allgemein')))
    }
  }

  /* Was man mit einem Ordner tun kann.
     ⚠️ **Eine Quelle, zwei Formen.** Am Schreibtisch steht die Liste im
     Kontextmenü, am Telefon im Blatt von unten; wer hier einen Eintrag
     ergänzt, gibt ihn beiden. Dieselbe Regel wie bei `nachrichtEintraege`
     und beim Kalender. */
  function ordnerEintraege(o: Ordner): MenueEintrag[] {
    const istFavorit = favoriten.includes(o.id)
    return [
    {
      id: 'favorit',
      text: istFavorit ? t('ordner.favorit_weg') : t('ordner.favorit_hinzu'),
      symbol: istFavorit ? <StarOff /> : <Star />,
      tun: () => favoritUmschaltenUndSpeichern(o.id),
    },
    {
      id: 'neu',
      trennerDavor: true,
      text: t('ordner.neu'),
      symbol: <FolderPlus />,
      tun: () => void neuerOrdner(o.kontoId, null),
    },
    /* ⚠️ **Nicht unter der Wurzel des Namensraums** (`INBOX` bei Dovecot mit
       `INBOX.`, Issue #12). Dort ist ein Unterordner ein Ordner der obersten
       Ebene und stünde danach gar nicht unter dem Posteingang. */
    ...(o.pfad === namensraumWurzel(o.namensraum)
      ? []
      : [
          {
            id: 'neu_unter',
            text: t('ordner.neu_unter'),
            symbol: <FolderPlus />,
            tun: () => void neuerOrdner(o.kontoId, o),
          },
        ]),
    {
      id: 'einklappen',
      trennerDavor: true,
      text: eingeklappt.includes(o.kontoId)
        ? t('ordner.postfach_ausklappen')
        : t('ordner.postfach_einklappen'),
      symbol: <ChevronsDownUp />,
      tun: () => einklappenUmschalten(o.kontoId),
    },
    /* Alle Unterordner des Postfachs auf einmal (Issue #32): Wer 80 Ordner
       hat, soll nicht 80-mal klicken. Nur, wenn es welche gibt. */
    ...(unterordnerKlappbar && mitKindern(elternKarte(ordner.filter((x) => x.kontoId === o.kontoId))).size > 0
      ? [
          {
            id: 'alle_zuklappen',
            text: t('ordner.alle_zuklappen'),
            symbol: <ChevronsDownUp />,
            tun: () =>
              setOffeneUnterordner(allesUmschalten(offeneUnterordner, ordner.filter((x) => x.kontoId === o.kontoId), false)),
          },
          {
            id: 'alle_aufklappen',
            text: t('ordner.alle_aufklappen'),
            symbol: <ChevronsUpDown />,
            tun: () =>
              setOffeneUnterordner(allesUmschalten(offeneUnterordner, ordner.filter((x) => x.kontoId === o.kontoId), true)),
          },
        ]
      : []),
    {
      id: 'alles_gelesen',
      trennerDavor: true,
      text: t('ordner.alles_gelesen'),
      symbol: <MailOpen />,
      // Nichts Ungelesenes: Dann wäre der Eintrag ein Klick ins Leere.
      deaktiviert: o.ungelesen === 0,
      tun: () =>
        void (async () => {
          try {
            await ordnerAlsGelesen(o.id)
            await stammLaden()
            await listeLaden()
          } catch (f) {
            setStoerung(
              servermeldung(f, t('anmeldung.fehler_allgemein')),
            )
          }
        })(),
    },
    {
      id: 'leeren',
      trennerDavor: true,
      text: t('ordner.leeren'),
      symbol: <Trash2 />,
      gefaehrlich: true,
      // ⚠️ Der einzige Vorgang ohne Rückweg - deshalb nur Papierkorb
      // und Junk, und deshalb wird gefragt.
      deaktiviert: o.rolle !== 'papierkorb' && o.rolle !== 'junk',
      tun: () =>
        void (async () => {
          const ja = await fragen({
            titel: t('ordner.leeren'),
            text: t('ordner.leeren_sicher', { name: o.name }),
            knopf: t('ordner.leeren'),
            gefaehrlich: true,
          })
          if (ja !== true) return
          await handeln(async () => {
            const ergebnis = await ordnerLeeren(o.id)
            return { bewegt: ergebnis.bewegt, rueckweg: null }
          }, '')
        })(),
    },
    /* ⚠️ **Die Rolle gehoert an den Ordner.** Erkannt wird sie am
       Kennzeichen des Servers und an einer kurzen Namensliste; ein Server
       ohne das eine und mit einem „Deleted" ausserhalb des anderen hatte
       bis 0.17.0 keinen Papierkorb, und „Löschen" endete in einer Absage.
       Der Haken steht an dem, was der Ordner gerade IST, egal ob erkannt
       oder zugewiesen. */
    {
      id: 'verwenden_als',
      trennerDavor: true,
      text: t('ordner.verwenden_als'),
      symbol: <FolderCog />,
      // Den Posteingang legt das Protokoll fest, nicht der Mensch davor.
      deaktiviert: o.rolle === 'posteingang',
      unter: [
        ...ZUWEISBARE_ROLLEN.map((rolle) => ({
          id: `rolle_${rolle}`,
          text: rolle === 'eigen' ? t('ordner.rolle_eigen') : t(`ordner.${rolle}`),
          aktiv: o.rolle === rolle,
          trennerDavor: rolle === 'eigen',
          tun: () => void rolleZuweisen(o, rolle),
        })),
        {
          id: 'rolle_selbst',
          trennerDavor: true,
          text: t('ordner.rolle_selbst'),
          // Ohne Zuweisung von Hand gibt es nichts zurueckzunehmen.
          deaktiviert: !o.rolleVonHand,
          tun: () => void rolleZuweisen(o, ''),
        },
      ],
    },
    /* ⚠️ **Der Umzug gehoert an den Ordner, nicht in die Einstellungen.**
       Beides fasst genau diesen einen Ordner an — eine Seite, auf der man
       ihn erst wieder auswaehlen muesste, waere ein Umweg. Thunderbird
       haelt es ebenso. */
    {
      id: 'einspielen',
      trennerDavor: true,
      text: t('umzug.einspielen'),
      symbol: <Upload />,
      tun: () => setUmzug({ ordner: o, art: 'ein' }),
    },
    {
      id: 'herunterladen',
      text: t('umzug.herunterladen'),
      symbol: <Download />,
      tun: () => setUmzug({ ordner: o, art: 'aus' }),
    },
    {
      id: 'umbenennen',
      trennerDavor: true,
      text: t('ordner.umbenennen'),
      symbol: <PenLine />,
      // ⚠️ Sonderordner nicht: Bei manchen Servern hängt ihre Rolle am
      // Namen, und ein umbenannter Papierkorb wäre danach keiner mehr.
      deaktiviert: o.rolle !== 'eigen',
      tun: () =>
        void (async () => {
          const name = await fragen({
            titel: t('ordner.umbenennen'),
            text: t('ordner.umbenennen_hinweis'),
            eingabe: { beschriftung: t('ordner.name'), vorgabe: o.name },
            knopf: t('ordner.umbenennen'),
          })
          if (typeof name !== 'string' || !name.trim() || name.trim() === o.name) return
          try {
            await ordnerUmbenennen(o.kontoId, Number(o.id), name.trim())
            await stammLaden()
          } catch (f) {
            setStoerung(
              servermeldung(f, t('anmeldung.fehler_allgemein')),
            )
          }
        })(),
    },
    {
      id: 'entfernen',
      text: t('ordner.entfernen'),
      symbol: <FolderX />,
      gefaehrlich: true,
      // ⚠️ Sonderordner nicht: Wer seinen Papierkorb löscht, kann danach
      // keine Mail mehr löschen — und die Meldung dabei bringt niemand
      // mit dieser Handlung in Verbindung.
      deaktiviert: o.rolle !== 'eigen',
      tun: () =>
        void (async () => {
          const drin = nachrichten.filter((n) => n.ordnerId === o.id).length
          const ja = await fragen({
            titel: t('ordner.entfernen'),
            text: t('ordner.entfernen_sicher', { name: o.name, count: drin }),
            knopf: t('ordner.entfernen'),
            gefaehrlich: true,
          })
          if (ja !== true) return
          try {
            await ordnerEntfernen(o.kontoId, Number(o.id))
            await stammLaden()
          } catch (f) {
            setStoerung(
              servermeldung(f, t('anmeldung.fehler_allgemein')),
            )
          }
        })(),
    },
    ]
  }

  function ordnerKontext(e: React.MouseEvent, o: Ordner) {
    e.preventDefault()
    setMenue({ x: e.clientX, y: e.clientY, eintraege: ordnerEintraege(o) })
  }

  /* ⚠️ **Am Telefon hatte ein Ordner bis 0.17.0 gar kein Menü.** Die Spalte
     kannte nur `onContextMenu`, und das gibt es dort nicht: Weder „Neuer
     Ordner" noch Favorit noch „Verwenden als" waren erreichbar. Der Weg ist
     ein sichtbares „…" je Ordner, kein langer Druck; der wäre ein Griff, den
     man nicht sieht. */
  function ordnerBlatt(o: Ordner) {
    setBlatt({
      titel: ordnerName(o, t),
      eintraege: ordnerEintraege(o),
    })
  }

  /* ⚠️ **„In eigenem Fenster öffnen" hatte nie eine Empfängerseite.** Der
     Knopf öffnete `?nachricht=<id>` — und niemand las den Parameter: Das neue
     Fenster zeigte die Startseite. Seit 0.1.0 so, aufgefallen erst am
     02.09.2026 beim Durchtesten. Hier ist die Empfängerseite: Steht der
     Parameter in der Adresse, zeigt dieses Fenster NUR die eine Nachricht —
     samt Antworten/Weiterleiten über dasselbe Verfassen-Fenster wie überall. */
  const soloId = useMemo(
    () => new URLSearchParams(window.location.search).get('nachricht'),
    [],
  )
  /* Der Link aus einer Todo-App: `?mail=<Message-ID>`. ⚠️ **Über die
     Message-ID, nicht die Zeilennummer**, weil die Zeile beim Verschieben
     wechselt und der Link monatelang in der App steht. Der Server sucht nur
     in der eigenen Post. */
  const soloMail = useMemo(
    () => new URLSearchParams(window.location.search).get('mail'),
    [],
  )
  const [soloNachricht, setSoloNachricht] = useState<VolleNachricht | null>(null)
  const [soloStand, setSoloStand] = useState<'laedt' | 'da' | 'fehlt' | 'weg'>('laedt')
  useEffect(() => {
    if (!soloId && !soloMail) return
    const kennung = soloId
      ? Promise.resolve(soloId)
      : api
          .holen<{ nachricht_id: number }>(
            `/api/aufgaben/mail?message_id=${encodeURIComponent(soloMail ?? '')}`,
          )
          .then((f) => String(f.nachricht_id))
    kennung
      .then(nachrichtLaden)
      .then((n) => {
        setSoloNachricht(n)
        setSoloStand('da')
        document.title = `${n.betreff || t('liste.kein_betreff')} — nexmail`
      })
      /* ⚠️ Ein 404 heißt: Die Mail gibt es nicht (mehr). Bis 20.12.2026 hieß
         jeder Fehler „Vielleicht ist die Anmeldung abgelaufen“. */
      .catch((f) => setSoloStand(f instanceof ApiFehler && f.status === 404 ? 'weg' : 'fehlt'))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [soloId, soloMail])
  /* ⚠️ **Auch das eigene Fenster markiert als gelesen** (17.12.2026). Bis dahin
     zeigte es die Mail und ließ sie ungelesen — in nexmail und überall, wo der
     Stand ankommt (gemeldet von einem Programm, das Mails so öffnet). Dieselbe
     Regel, dieselbe Einstellung wie im Hauptfenster. */
  const soloAlsGelesen = useCallback(
    async (id: string) => {
      if (await flagSetzen(id, { gelesen: true })) {
        setSoloNachricht((n) => (n && n.id === id ? { ...n, gelesen: true } : n))
      }
    },
    [flagSetzen],
  )
  useGelesenRegel(soloNachricht, gelesenNach, soloAlsGelesen)
  async function abmelden() {
    try {
      await api.senden('/api/auth/abmelden', {})
    } finally {
      aufAbmelden()
    }
  }

  function zuDenZugangsdaten() {
    // Zum Reiter Postfaecher - die betroffene Zeile traegt dort denselben
    // roten Hinweis, der Stift daneben oeffnet das Formular.
    setAnsicht('einstellungen')
    setReiter('mailboxes')
    setSchubladeOffen(false)
  }

  /* Die Profilzeile unten in der Ordnerspalte öffnet die Einstellungen beim
     Profil, wie „Name · Einstellungen" in nexnotes — immer, auch aus einem
     anderen Bereich der Einstellungen heraus (der Link dort führt ebenso auf
     die Einstellungsseite selbst). (Bis 23.11.2026 stand an der Stelle
     „Postfach hinzufügen"; das geht über die (+)-Kachel unter Postfächer.) */
  /* „Kalender hinzufügen" › nextime: zur nextime-Karte unter „Verbindungen"
     (Befund 2 vom 24.11.2026). Das Fenster kommt aus dem Kalender oder aus
     den Einstellungen; links bleibt stehen, woher man kam. */
  useEffect(() => {
    const zu = () => {
      setReiter('connections')
      if (ansicht !== 'einstellungen') setEinstellungenVon(ansicht)
      setAnsicht('einstellungen')
      setSchubladeOffen(false)
    }
    window.addEventListener(ZU_NEXTIME, zu)
    return () => window.removeEventListener(ZU_NEXTIME, zu)
  }, [ansicht])

  /* Aus dem Leerzustand der Liste (ohne Postfach): dasselbe Fenster wie die
     (+)-Kachel unter Einstellungen › Postfächer, links bleibt die Mail. */
  function postfachHinzufuegen() {
    setReiter('mailboxes')
    if (ansicht !== 'einstellungen') setEinstellungenVon(ansicht)
    setAnsicht('einstellungen')
    setWahlOffen(true)
    setSchubladeOffen(false)
  }

  function einstellungenOeffnen() {
    setReiter('profile')
    // ⚠️ Woher man kommt, bleibt links stehen (gemeldet am 23.11.2026: aus dem
    // Kalender heraus sprang die Spalte auf die Ordner der Mail).
    if (ansicht !== 'einstellungen') setEinstellungenVon(ansicht)
    setAnsicht('einstellungen')
    setSchubladeOffen(false)
  }

  /* Die Ansichten als Knopfgruppe in der Werkzeugleiste (bis 23.11.2026 die
     Leiste ganz links). Dieselbe Gruppe in jeder Ansicht, an derselben Stelle. */
  const ansichtswahl = (
    <Ansichtswahl
      ansicht={ansicht}
      aufAnsicht={setAnsicht}
      offeneAufgaben={offeneAufgaben}
      schmal={schmal}
    />
  )

  const profilzeile = (
    <Profilzeile ich={ich} aktiv={ansicht === 'einstellungen'} aufEinstellungen={einstellungenOeffnen} />
  )

  /* Leiste und Seitenspalte für Kalender, Aufgaben und Kontakte, gebaut wie in
     der Mail (seit 23.11.2026): Knopf der Seitenleiste, Ansichten, Hauptaktion,
     Suche; links die Spalte mit Griff und Profilzeile. */
  function rahmen(breite: number, aufBreite: (b: number) => void, eigene: Ansicht): Ansichtsrahmen {
    // Die Einstellungen stehen neben dieser Spalte: Die Leiste trägt dann keine
    // Hauptaktion und keine Suche der Ansicht, wie in der Mail.
    const mitEinstellungen = ansicht === 'einstellungen' && !schmal
    return {
      schmal,
      ersatz: mitEinstellungen ? einstellungenSeite : undefined,
      zeigen: () => setAnsicht(eigene),
      kopf: (teile) => (
        <Ansichtsleiste
          seitenleiste={
            schmal ? null : (
              <IconButton
                icon={<PanelLeft />}
                label={ordnerOffen ? t('nav.seitenleiste_zu') : t('nav.seitenleiste_auf')}
                active={ordnerOffen}
                onClick={() => setOrdnerOffen(!ordnerOffen)}
              />
            )
          }
          ansichtswahl={ansichtswahl}
          {...(mitEinstellungen ? {} : teile)}
        />
      ),
      spalte: (inhalt) =>
        schmal ? null : (
          <Seitenspalte
            offen={ordnerOffen}
            breite={breite}
            aufBreite={aufBreite}
            griffLabel={t('griff.spalte')}
            fuss={profilzeile}
          >
            {inhalt}
          </Seitenspalte>
        ),
    }
  }

  /* Die Einstellungen: breit neben der Ordnerspalte (als `ersatz` der
     Mail-Ansicht), schmal allein. */
  const einstellungenSeite = (
      <Suspense fallback={null}>
      <EinstellungenPage
        ich={ich}
        ichNeuLaden={ichNeuLaden}
        bereich={reiter}
        aufBereich={setReiter}
        aufAbmelden={abmelden}
        modus={modus}
        aufModus={aufModus}
        darstellung={darstellung}
        aufDarstellung={aufDarstellung}
        formularOffen={formularOffen}
        wahlOffen={wahlOffen}
        aufWahl={setWahlOffen}
        aufFormular={(offen) => {
          setFormularOffen(offen)
          if (!offen) void stammLaden()
        }}
        /* ⚠️ Der rote Zugangsdaten-Banner haengt an Apps eigener
           Kontenliste. Ohne diese Leitung blieb er nach dem
           Entfernen des Postfachs stehen (02.09.2026) - dieselbe
           Falle wie beim zweiten Faktor: Was ich aendere, muss
           ich auch sehen. */
        aufKontenGeaendert={() => void stammLaden()}
        /* Umbenennen, Farbwechsel und Löschen im Reiter Schlagworte
           müssen in Liste und Lesebereich ankommen — dieselbe Leitung
           wie beim Zugangsdaten-Banner. stammLaden holt auch die
           Definitionen; listeLaden die Marken an den Zeilen. */
        regelvorlage={regelvorlage}
        aufRegelvorlageGenommen={regelvorlageGenommen}
        aufSchlagworteGeaendert={() => {
          void stammLaden()
          void listeLaden()
        }}
      />
      </Suspense>
  )

  /* Nach saemtlichen Hooks, damit deren Reihenfolge in beiden Zweigen gleich
     bleibt. Das Fenster traegt bewusst weder Leisten noch Spalten: Es ist die
     eine Nachricht, sonst nichts — geschlossen wird es wie ein Fenster. */
  if (soloId || soloMail) {
    return (
      <div className="flex h-full flex-col bg-canvas">
        {soloStand === 'fehlt' || soloStand === 'weg' ? (
          <div className="flex flex-1 items-center justify-center p-6 text-sm text-fg-3">
            {t(soloStand === 'weg' ? 'fenster.nicht_gefunden' : 'fenster.nicht_ladbar')}
          </div>
        ) : (
          <Lesebereich
            dunkelmodus={modus === 'dark'}
            nachricht={soloNachricht}
            schlagworte={schlagworte}
            laedt={soloStand === 'laedt'}
            imEigenenFenster
            aufVerfassen={(art, n) => setVerfassen({ offen: true, art, bezug: n })}
            aufMailto={mailtoOeffnen}
            bildQuelle={absenderbilder ? bildQuelle : undefined}
            aufAbbestellen={abbestellenFragen}
            kiZusammenfassen={ich?.ki_fremde_post ?? false}
          />
        )}
        {nachfrage}

        {verfassenGebraucht && (
        <Suspense fallback={null}>
        <VerfassenFenster
          offen={verfassen.offen}
          art={verfassen.art}
          bezug={verfassen.bezug}
          konten={konten}
          wiederauf={verfassen.wiederauf ?? null}
          vorbelegt={verfassen.vorbelegt ?? null}
          aufRueckholbar={(ausgangId, bis, daten) => setSendeRueck({ ausgangId, bis, daten })}
          kiAktiv={ich?.ki_aktiv ?? false}
          kiAntworten={ich?.ki_fremde_post ?? false}
          aufSchliessen={() => setVerfassen((v) => ({ ...v, offen: false }))}
        />
        </Suspense>
        )}
        {sendeRueck && (
          <div
            role="status"
            className="fixed bottom-5 left-1/2 z-[70] flex -translate-x-1/2 items-center gap-3 rounded-lg bg-accent-press py-2 pr-2 pl-4 text-on-accent shadow-[var(--shadow-3)]"
          >
            <span className="text-[13px] font-medium tabular-nums">
              {t('rueck.wird_gesendet', { n: sendeRest })}
            </span>
            <button
              type="button"
              onClick={() => void sendenZurueckholen()}
              className="rounded-md bg-white/20 px-2.5 py-1 text-[13px] font-semibold text-on-accent transition-colors duration-[var(--dur-fast)] hover:bg-white/30"
            >
              {t('aktion.rueckgaengig')}
            </button>
          </div>
        )}
      </div>
    )
  }
  /** Was die Palette anbietet. Erst beim Öffnen gebaut: `nachrichtEintraege`
   *  rechnet alle Verschieben-Ziele aus. */
  function befehleBauen(): Befehl[] {
    const zu = (a: Ansicht) => () => setAnsicht(a)
    const offenerOrdner = (z: Ziel) => () => {
      setAnsicht('mail')
      setZiel(z)
    }
    const offen = ansicht === 'mail' ? nachrichten.find((n) => n.id === gewaehlt) : undefined
    return [
      {
        id: 'neu',
        gruppe: 'allgemein',
        text: t('aktion.neu'),
        symbol: <PenLine />,
        tun: () => setVerfassen({ offen: true, art: 'neu', bezug: null }),
      },
      {
        id: 'abgleichen',
        gruppe: 'allgemein',
        text: t('befehle.abgleichen'),
        symbol: <RefreshCw />,
        tun: () => void jetztAbgleichen(),
      },
      ...(offen ? ausMenue(nachrichtEintraege(offen, betroffene()), 'mail') : []),
      { id: 'nav-mail', gruppe: 'bereiche', text: t('nav.mail'), tun: zu('mail') },
      { id: 'nav-kalender', gruppe: 'bereiche', text: t('nav.kalender'), tun: zu('kalender') },
      { id: 'nav-aufgaben', gruppe: 'bereiche', text: t('nav.aufgaben'), tun: zu('aufgaben') },
      { id: 'nav-kontakte', gruppe: 'bereiche', text: t('nav.kontakte'), tun: zu('kontakte') },
      {
        id: 'nav-einstellungen',
        gruppe: 'bereiche',
        text: t('nav.einstellungen'),
        tun: zu('einstellungen'),
      },
      ...(ich?.ist_betreiber
        ? [
            {
              id: 'nav-verwaltung',
              gruppe: 'bereiche',
              text: t('nav.verwaltung'),
              // Seit dem 22.11.2026 die Gruppe „Server" der Einstellungen.
              tun: () => {
                setReiter('general')
                setAnsicht('einstellungen')
              },
            },
          ]
        : []),
      {
        id: 'ordner-alle',
        gruppe: 'ordner',
        text: t('ordner.alle_posteingaenge'),
        tun: offenerOrdner({ typ: 'alle' }),
      },
      {
        id: 'ordner-markiert',
        gruppe: 'ordner',
        text: t('ordner.markierte'),
        tun: offenerOrdner({ typ: 'markiert' }),
      },
      ...ordner.map((o) => {
        const konto = konten.find((k) => k.id === o.kontoId)
        return {
          id: `ordner-${o.id}`,
          gruppe: 'ordner',
          // Bei mehreren Postfächern gibt es jeden Posteingang mehrmals.
          text: konten.length > 1 ? `${ordnerName(o, t)} · ${konto?.anzeigename ?? ''}` : ordnerName(o, t),
          tun: offenerOrdner({ typ: 'ordner', id: o.id }),
        }
      }),
    ]
  }

  return (
    <div className="flex h-full flex-col">
      {paletteOffen && (
        <Befehlspalette
          befehle={befehleBauen()}
          nurGesucht={NUR_GESUCHT}
          gruppen={{
            allgemein: t('befehle.gruppe_allgemein'),
            mail: t('befehle.gruppe_mail'),
            bereiche: t('befehle.gruppe_bereiche'),
            ordner: t('befehle.gruppe_ordner'),
          }}
          aufSchliessen={() => setPaletteOffen(false)}
        />
      )}
      <Kopfbanner
        /* ⚠️ Erst wenn wirklich geladen wurde. Vorher hieße „keine
            Postfächer" nur „noch nichts gehört". */
        ohnePostfach={stammGeladen && konten.length === 0}
      />

      {/* „Was ist neu“ nach einem Update (Modul wasneu 0.1.0): der Banner unter dem Kopf, das Fenster erst auf Klick;
          Wegklicken und „Verstanden“ merken die laufende Version am Konto, ohne auf den Server zu warten. */}
      {ich && (
        <WhatsNewAfterUpdate
          app="nexmail"
          logo={appPfad('/favicon.svg?v=2')}
          fetcher={serverAbruf}
          language={i18n.language}
          onSeen={ichNeuLaden}
        />
      )}

      {/* ⚠️ **Abgewiesene Zugangsdaten muessen ins Gesicht.** Der Takt
          versuchte es bis zum 02.09.2026 alle zwei Minuten stumm neu; wer das
          Passwort beim Anbieter aendert, merkte nur, dass keine Post mehr
          kommt. Der Banner bleibt, bis eine Anmeldung wieder GELINGT - ein
          voruebergehend toter Server loest ihn absichtlich nicht aus. */}
      {konten.some((k) => k.stoerung === 'anmeldung') && (
        <div
          role="alert"
          className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-danger/40 bg-danger/15 px-4 py-2 text-[13px] text-fg-1"
        >
          <span className="font-medium">
            {t('stoerung.zugangsdaten', {
              namen: konten
                .filter((k) => k.stoerung === 'anmeldung')
                .map((k) => k.anzeigename)
                .join(', '),
            })}
          </span>
          <span className="text-fg-3">{t('stoerung.zugangsdaten_folge')}</span>
          <button
            type="button"
            onClick={zuDenZugangsdaten}
            className="ml-auto rounded-md px-2.5 py-1 font-medium text-danger transition-colors duration-[var(--dur-fast)] hover:bg-danger/20"
          >
            {t('stoerung.zugangsdaten_knopf')}
          </button>
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        <div className="flex min-w-0 flex-1 flex-col">
          {/* ⚠️ **Die Einstellungen gehen breit neben der Ordnerspalte auf**,
              wie in nexnotes neben der Seitenleiste: Die Profilzeile unten
              bleibt sichtbar und zeigt farbig, dass sie offen sind. Schmal
              stehen sie allein, die Ordnerspalte ist dort eine Schublade. */}
          {(ansicht === 'mail' || (ansicht === 'einstellungen' && !schmal && einstellungenVon === 'mail')) && (
            <>
              {ansicht === 'einstellungen' ? (
                <Ansichtsleiste
                  seitenleiste={
                    <IconButton
                      icon={<PanelLeft />}
                      label={ordnerOffen ? t('ordner.einklappen') : t('ordner.ausklappen')}
                      active={ordnerOffen}
                      onClick={() => setOrdnerOffen(!ordnerOffen)}
                    />
                  }
                  ansichtswahl={ansichtswahl}
                />
              ) : (
              <Kopfleiste
                ansichtswahl={ansichtswahl}
                suche={suche}
                aufSuche={setSuche}
                bereich={bereich}
                aufBereich={setBereich}
                aufNeu={() => setVerfassen({ offen: true, art: 'neu', bezug: null })}
                aufSchublade={() => setSchubladeOffen(true)}
                ordnerOffen={ordnerOffen}
                aufOrdnerOffen={setOrdnerOffen}
                schmal={schmal}
                aufAbgleichen={() => void jetztAbgleichen()}
                gleichtAb={gleichtAb}
                lesemodus={lesemodus}
                aufLesemodus={setLesemodus}
              />
              )}

              {/* Die Postfachgruppen als Reiter unter der Werkzeugleiste, direkt
                  über Ordnerspalte und Liste, die sie filtern (bis 22.11.2026
                  Pillen in der Ordnerspalte). */}
              {ansicht === 'mail' && (
              <Postfachgruppen
                konten={konten}
                ordner={ordnerMitZaehlern}
                gruppe={gruppe}
                aufGruppe={setGruppe}
                reihenfolge={gruppenReihe}
                aufReihenfolge={gruppenOrdnen}
              />
              )}

              <MailPage
                dunkelmodus={modus === 'dark'}
                ohnePostfach={stammGeladen && konten.length === 0}
                aufPostfachHinzufuegen={postfachHinzufuegen}
                konten={konten}
                ordner={ordnerMitZaehlern}
                nachrichten={nachrichten}
                offene={offene}
                offeneLaedt={offeneLaedt}
                ziel={ziel}
                aufZiel={(z) => {
                  setZiel(z)
                  // Ein Ordner, angeklickt neben den Einstellungen, führt in die Post.
                  if (ansicht !== 'mail') setAnsicht('mail')
                }}
                gewaehlt={gewaehlt}
                aufWahl={waehlen}
                suchbefund={befund}
                suchtLaeuft={suchtLaeuft}
                aufAnbietersuche={() => void suchen(suche.trim(), bereich, true)}
                mehrfach={mehrfach}
                suche={suche}
                ordnerBreite={ordnerBreite}
                aufOrdnerBreite={setOrdnerBreite}
                listeBreite={listeBreite}
                aufListeBreite={setListeBreite}
                ordnerOffen={ordnerOffen}
                schmal={schmal}
                schubladeOffen={schubladeOffen}
                aufSchublade={setSchubladeOffen}
                aufVerfassen={(art, n) => setVerfassen({ offen: true, art, bezug: n })}
                aufMailto={mailtoOeffnen}
                aufAbbestellen={abbestellenFragen}
                kiZusammenfassen={ich?.ki_fremde_post ?? false}
                istEntwurf={offeneIstEntwurf}
                kompakt={dichte === 'kompakt'}
                anreisserZeigen={anreisserZeigen}
                punkteZeigen={punkteZeigen}
                bildQuelle={absenderbilder ? bildQuelle : undefined}
                filter={listenfilter}
                aufFilter={setListenfilter}
                schlagworte={schlagworte}
                schlagwortFilter={wirksamesSchlagwort}
                aufSchlagwortFilter={setSchlagwortFilter}
                aufSchlagwort={(n, atom, setzen) =>
                  void schlagwortSchalten([n.id], atom, setzen)
                }
                aufNeuesSchlagwort={(n) => void neuesSchlagwort([n.id])}
                gruppe={gruppe}
                aufMehr={mehrLaden}
                mehrLaedt={mehrLaedt}
                amEnde={amEnde}
                gruppiert={gruppiert}
                aufGruppiert={setGruppiert}
                aufStrang={strangLaden}
                /* ⚠️ Nur schmal: Am Schreibtisch zieht die Maus Zeilen in
                   den Ordnerbaum — dort gibt es keinen Wisch. */
                wischen={
                  schmal
                    ? { links: wischLinks, rechts: wischRechts, ausfuehren: wischAusfuehren }
                    : undefined
                }
                aufZiehen={(n) => betroffene(n.id)}
                aufAblegen={(ordnerId, ids) => {
                  void handeln(() => verschieben(ids, ordnerId), t('rueck.verschoben'), ids)
                }}
                ordnerFuss={profilzeile}
                ersatz={ansicht === 'einstellungen' ? einstellungenSeite : undefined}
                aufNachrichtKontext={nachrichtKontext}
                aufOrdnerKontext={ordnerKontext}
                aufOrdnerMenue={ordnerBlatt}
                favoriten={favoriten}
                eingeklappt={eingeklappt}
                aufEinklappen={einklappenUmschalten}
                ausgaenge={ausgaenge}
                aufAusgangAbbrechen={(e) => void ausgangAbbrechen(e)}
                wiedervorlageZahlen={wiedervorlageZahlen}
                aufwachZeiten={aufwachZeiten}
                wiedervorlageMenue={(n) => wiedervorlageUntermenue([n.id])}
                /* Die Kopfleiste des Lesebereichs: dieselben Wege wie
                   Kontextmenü, Entf und E. Gemeint ist die offene Mail. */
                aufLeseAktion={(aktion, n) => {
                  if (aktion === 'markieren') {
                    void flagSetzen(n.id, { markiert: !n.markiert })
                  } else if (aktion === 'loeschen') {
                    void loeschen([n.id])
                  } else {
                    void handeln(() => zug('archivieren', [n.id]), t('rueck.archiviert'), [n.id])
                  }
                }}
                /* Der Auswahlmodus — nur schmal. Die Leiste wirkt über
                   dieselben Wege wie Tasten und Kontextmenü am Rechner. */
                auswahlmodus={schmal && auswahlmodus}
                aufAuswahlmodus={schmal ? auswahlmodusSetzen : undefined}
                aufLangdruck={schmal ? langdruck : undefined}
                alleGewaehlt={sindAlleGewaehlt(
                  nachrichten.map((n) => n.id),
                  mehrfach,
                )}
                aufAlleWaehlen={() =>
                  setMehrfach(
                    alleUmschalten(
                      nachrichten.map((n) => n.id),
                      mehrfach,
                    ),
                  )
                }
                lesemodus={lesemodus}
                geoeffnet={geoeffnet}
                aufOeffnen={(id) => {
                  setGewaehlt(id)
                  setMehrfach([])
                  setGeoeffnetId(id)
                }}
                aufSchliessen={() => {
                  // ⚠️ Escape schließt ein offenes Menü UND das Fenster
                  // darunter, beide hören am Dokument. Steht ein Menü, gilt
                  // die Taste nur ihm.
                  if (menue) return
                  setGeoeffnetId(null)
                }}
                auswahlleiste={
                  <Auswahlleiste
                    anzahl={mehrfach.length}
                    gelesenZiel={gelesenZiel(nachrichten.filter((n) => mehrfach.includes(n.id)))}
                    aufLoeschen={() => {
                      const ids = mehrfach
                      void loeschen(ids, () => setAuswahlmodus(false))
                    }}
                    aufArchivieren={() => {
                      const ids = mehrfach
                      setAuswahlmodus(false)
                      void handeln(() => zug('archivieren', ids), t('rueck.archiviert'), ids)
                    }}
                    aufVerschieben={() => blattOeffnen('verschieben')}
                    aufGelesen={() => {
                      const ziel = gelesenZiel(nachrichten.filter((n) => mehrfach.includes(n.id)))
                      void flagsSetzen(mehrfach, { gelesen: ziel === 'gelesen' })
                      auswahlmodusSetzen(false)
                    }}
                    aufMehr={() => blattOeffnen('mehr')}
                  />
                }
              />
            </>
          )}

          {/* ⚠️ **Noch eine Attrappe** — erfundene Termine, kein Backend. Wie
            Stufe A der Mail-Ansicht: erst die Ansicht abstimmen, dann die
            Datenquelle tauschen. */}
          {ansicht === 'einstellungen' && schmal && <Ansichtsleiste seitenleiste={null} ansichtswahl={ansichtswahl} />}

          {(ansicht === 'kalender' || (ansicht === 'einstellungen' && !schmal && einstellungenVon === 'kalender')) && (
            <Suspense fallback={null}>
              <KalenderPage rahmen={rahmen(kalenderBreite, setKalenderBreite, 'kalender')} />
            </Suspense>
          )}

          {(ansicht === 'aufgaben' || (ansicht === 'einstellungen' && !schmal && einstellungenVon === 'aufgaben')) && (
            <AufgabenPage
              rahmen={rahmen(aufgabenBreite, setAufgabenBreite, 'aufgaben')}
              konten={konten}
              aufAenderung={() => void aufgabenZaehlen()}
              /* ⚠️ Ein Klick führt zur **Mail**, nicht in ein Aufgabendetail.
                 Die Aufgabe ist ein Verweis; alles Weitere steht in der Mail. */
              aufMail={(nachrichtId: number) => {
                setAnsicht('mail')
                setGewaehlt(String(nachrichtId))
                // Ohne Lesebereich muss die Mail auch aufgehen, sonst führt
                // der Klick nur zu einer markierten Zeile.
                setGeoeffnetId(String(nachrichtId))
              }}
            />
          )}

          {(ansicht === 'kontakte' || (ansicht === 'einstellungen' && !schmal && einstellungenVon === 'kontakte')) && (
            <KontaktePage rahmen={rahmen(kontakteBreite, setKontakteBreite, 'kontakte')} />
          )}
          {ansicht === 'einstellungen' && schmal && einstellungenSeite}

        </div>
      </div>

      {umzug && (
        <Umzugsfenster
          ordner={umzug.ordner}
          art={umzug.art}
          onClose={() => setUmzug(null)}
          /* ⚠️ Nach dem Einspielen liegt die Post im Ordner, aber nicht in
             der Liste. Eine Handlung ist erst fertig, wenn man sie sieht. */
          onFertig={() => {
            void stammLaden()
            void listeLaden()
          }}
        />
      )}

      {/* ⚠️ **Über allem, nicht in der Kalenderansicht.** Eine Erinnerung
          erreicht einen auch dann, wenn man gerade Post liest — sonst wäre
          sie nur für die da, die ohnehin auf den Kalender sehen. */}
      <Erinnerungsfenster />

      {menue && (
        <Kontextmenue
          x={menue.x}
          y={menue.y}
          eintraege={menue.eintraege}
          aufSchliessen={() => setMenue(null)}
        />
      )}

      {/* Das Blatt des Auswahlmodus. Nach einer Handlung ist der Modus aus —
          wie in Outlook: Wer fünf Mails markiert hat, will nach „Junk" nicht
          fünf leere Kreise sehen. */}
      {blatt && (
        <Aktionsblatt
          titel={blatt.titel}
          eintraege={blatt.eintraege}
          aufSchliessen={() => setBlatt(null)}
          nachHandlung={() => auswahlmodusSetzen(false)}
        />
      )}

      {/* Das Band während eines Abgleichs. Oben, über der Liste: Dort schaut
          man hin, wenn man auf Post wartet. */}
      {gleichtAb && (
        <div
          role="status"
          className="fixed top-14 left-1/2 z-[69] flex -translate-x-1/2 items-center gap-2.5 rounded-pill border border-line bg-surface-1 py-1.5 pr-4 pl-3 shadow-[var(--shadow-3)]"
        >
          <span
            aria-hidden
            className="size-3 animate-spin rounded-full border-[1.5px] border-accent border-t-transparent"
          />
          <span className="text-[12px] text-fg-2">{t('abgleich.laeuft')}</span>
        </div>
      )}

      {/* Was nicht ging, und warum. Sitzt an derselben Stelle wie der
          Rückweg — dort schaut man nach einer Handlung ohnehin hin.
          ⚠️ **Deckender Grund, nicht `bg-danger-soft`.** Das sind 10 bis 14 %
          Deckkraft für Flächen im Fluss; über der Liste stand der Text darunter
          mitten in der Meldung. */}
      {stoerung && (
        <div
          role="alert"
          className="fixed bottom-5 left-1/2 z-[71] flex -translate-x-1/2 items-center gap-3 rounded-lg border border-danger bg-surface-1 px-4 py-2 shadow-[var(--shadow-3)]"
        >
          <span className="text-[13px] text-fg-1">{stoerung}</span>
        </div>
      )}

      {/* ⚠️ **Bleibt stehen, bis es wieder geht.** Anders als die Störung
          unten, die nach sechs Sekunden verschwindet: Wer seine Postfächer
          nicht sieht, soll nicht raten müssen, was er verpasst hat. Mit
          Knopf, damit man nicht die ganze Seite neu laden muss. */}
      {stammFehler && (
        <div
          role="alert"
          className="fixed top-[calc(var(--kopf-h,56px)+12px)] left-1/2 z-[71] flex max-w-[min(92vw,560px)] -translate-x-1/2 items-center gap-3 rounded-lg border border-danger bg-surface-1 px-4 py-2.5 shadow-[var(--shadow-3)]"
        >
          <span className="text-[13px] text-fg-1">{stammFehler}</span>
          <button
            type="button"
            onClick={() => void stammLaden()}
            className="shrink-0 rounded-md border border-line px-2.5 py-1 text-[12px] text-fg-1 transition-colors duration-[var(--dur-fast)] hover:border-accent"
          >
            {t('stoerung.nochmal')}
          </button>
        </div>
      )}

      {/* „Senden rückholen" — dieselbe Stelle und dasselbe Muster wie der
          Rückweg beim Verschieben/Löschen, nur mit ablaufender Zeit. Solange
          sie läuft, liegt die Nachricht noch im Ausgang und kommt zurück. */}
      {sendeRueck && (
        <div
          role="status"
          className="fixed bottom-5 left-1/2 z-[70] flex -translate-x-1/2 items-center gap-3 rounded-lg bg-accent-press py-2 pr-2 pl-4 text-on-accent shadow-[var(--shadow-3)]"
        >
          <span className="text-[13px] font-medium tabular-nums">
            {t('rueck.wird_gesendet', { n: sendeRest })}
          </span>
          <button
            type="button"
            onClick={() => void sendenZurueckholen()}
            className="rounded-md bg-white/20 px-2.5 py-1 text-[13px] font-semibold text-on-accent transition-colors duration-[var(--dur-fast)] hover:bg-white/30"
          >
            {t('aktion.rueckgaengig')}
          </button>
        </div>
      )}

      {/* ⚠️ **Grün, nicht weiß** (22.11.2026): Weiß auf der weißen Liste war die
          Leiste kaum zu sehen, und wer sie nicht sieht, hat kein Rückgängig.
          ⚠️ Das dunklere Grün (`accent-press`): Weiß auf dem Akzentgrün hat
          gemessen nur 3,6 : 1, auf `accent-press` 5,4 : 1. Gilt für beide
          Leisten (Senden rückholen und Rückweg). */}
      {/* Der Rückweg. Er ist der Grund, warum Löschen ohne Nachfrage
          auskommt: Nachfragen bei jeder Nachricht erzieht dazu, sie
          wegzuklicken - dann schützen sie nicht mehr. Steht gerade die
          Sende-Leiste da, wartet er - zwei Leisten übereinander liest niemand. */}
      {!sendeRueck && rueckgaengig && (
        <div
          role="status"
          className="fixed bottom-5 left-1/2 z-[70] flex -translate-x-1/2 items-center gap-3 rounded-lg bg-accent-press py-2 pr-2 pl-4 text-on-accent shadow-[var(--shadow-3)]"
        >
          <span className="text-[13px] font-medium">{rueckgaengig.text}</span>
          <button
            type="button"
            onClick={() => void zurueck()}
            className="rounded-md bg-white/20 px-2.5 py-1 text-[13px] font-semibold text-on-accent transition-colors duration-[var(--dur-fast)] hover:bg-white/30"
          >
            {t('aktion.rueckgaengig')}
          </button>
        </div>
      )}

      {/* Wie viele ausgewählt sind - sonst wirkt eine Aktion überraschend auf
          fünf Nachrichten statt auf eine. */}
      {/* Schmal im Auswahlmodus nicht: Dort steht die Zahl schon im Kopf der
          Liste, und die Pille läge auf der Leiste unten. */}
      {mehrfach.length > 1 && !(schmal && auswahlmodus) && (
        <div className="fixed bottom-5 left-5 z-[70] flex items-center gap-3 rounded-lg border border-line bg-surface-1 py-2 pr-2 pl-4 shadow-[var(--shadow-2)]">
          <span className="text-[13px] text-fg-1">
            {t('aktion.ausgewaehlt', { count: mehrfach.length })}
          </span>
          <button
            type="button"
            onClick={() => setMehrfach([])}
            className="rounded-md px-2.5 py-1 text-[13px] text-fg-3 transition-colors duration-[var(--dur-fast)] hover:bg-surface-3 hover:text-fg-1"
          >
            {t('aktion.auswahl_aufheben')}
          </button>
        </div>
      )}

      {nachfrage}

      <AufgabeAnlegen
        mails={aufgabeFuer}
        aufZu={() => setAufgabeFuer([])}
        aufFertig={() => void aufgabenZaehlen()}
      />

      <TerminAusMail mail={terminAus} aufZu={() => setTerminAus(null)} />

      {verfassenGebraucht && (
      <Suspense fallback={null}>
      <VerfassenFenster
        offen={verfassen.offen}
        art={verfassen.art}
        bezug={verfassen.bezug}
        konten={konten}
        wiederauf={verfassen.wiederauf ?? null}
        vorbelegt={verfassen.vorbelegt ?? null}
        aufRueckholbar={(ausgangId, bis, daten) => setSendeRueck({ ausgangId, bis, daten })}
        kiAktiv={ich?.ki_aktiv ?? false}
        kiAntworten={ich?.ki_fremde_post ?? false}
        aufSchliessen={() => setVerfassen((v) => ({ ...v, offen: false }))}
        aufGesendet={(hinweis) => {
          // Die gesendete Mail liegt jetzt in „Gesendet" - der Ordner soll
          // das auch zeigen, ohne dass man von Hand abgleicht. Und war es
          // ein geplanter Versand, steht er ab jetzt im Postausgang.
          void listeLaden()
          void stammLaden()
          void ausgangLaden()
          // Draußen, aber nicht bei allen: Das Fenster ist zu, also sagt es die
          // Störungsleiste; bleibend steht es im Postausgang.
          if (hinweis) setStoerung(hinweis)
        }}
      />
      </Suspense>
      )}
    </div>
  )
}
