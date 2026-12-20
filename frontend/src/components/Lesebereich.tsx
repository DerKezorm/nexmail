/* Der Lesebereich.
 *
 * ⚠️ **Bereinigt wurde im Server, nicht hier.** Was ankommt, ist bereits durch
 * `nh3` gegangen und hat ausgeklinkte Bilder. Das ist wichtig herum: Ein
 * Browser, der bereinigen soll, hat den gefährlichen Inhalt schon geladen —
 * ein Zählpixel hätte dann längst gemeldet, dass die Mail geöffnet wurde.
 *
 * Die zweite Schicht sitzt trotzdem hier: `<iframe sandbox>` ohne
 * `allow-scripts`. Zwei Verteidigungen, weil eine davon irgendwann eine Lücke
 * hat.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Archive,
  Check,
  Clock,
  CornerUpLeft,
  CornerUpRight,
  Download,
  Flag,
  ImageOff,
  Languages,
  MailOpen,
  MessageCircleQuestion,
  ExternalLink,
  FileDown,
  Moon,
  MoreHorizontal,
  Paperclip,
  PenLine,
  Plus,
  Printer,
  ReplyAll,
  Sparkles,
  Sun,
  Tag,
  Trash2,
} from 'lucide-react'
import type { Nachricht, Schlagwort } from '../daten/typen'
import { Absenderbild } from './Absenderbild'
import type { VolleNachricht } from '../api/laden'
import type { Einladung } from '../api/laden'
import {
  absenderVergessen,
  bilderAnzeigen,
  einladungLaden,
  frageStellen,
  uebersetzen,
  zusammenfassen,
} from '../api/laden'
import { KiKarte } from './KiKarte'
import type { KiArt } from './KiKarte'
import { Einladungskarte } from './Einladungskarte'
import { TermineAusMail } from './TerminAusMail'
import { anzeigename, empfaengerZeile, groesse, langesDatum } from '../lib/format'
import { Schlagwortmarke } from './Schlagwortmarke'
import { Button, EmptyState, IconButton } from '../ds'
import { Kontextmenue } from './Kontextmenue'
import { AnNexpaper } from './AnNexpaper'
import type { MenueEintrag } from './Kontextmenue'
import { appPfad } from '../lib/basis'
import { nachrichtDrucken } from '../lib/drucken'
import { lesegrund } from '../lib/lesegrund'
import type { Lesegrund } from '../lib/lesegrund'
import { leseseite, rahmenSchema } from '../lib/leserahmen'
import { ankername, linkart, mailtoLesen } from '../lib/leselinks'
import type { Vorbelegung } from '../lib/leselinks'
import { useGemerkt } from '../lib/haken'
import { servermeldung } from '../lib/servermeldung'

interface Props {
  nachricht: VolleNachricht | null
  laedt?: boolean
  aufVerfassen: (art: 'antwort' | 'allen' | 'weiter' | 'anhang' | 'entwurf', n: Nachricht) => void
  /** Liegt die Nachricht im Entwurfsordner? Dann ist sie zum Weiterschreiben da. */
  istEntwurf?: boolean
  /** Dieses Lesefenster IST schon das eigene Fenster - der Knopf dafuer
   *  entfaellt dann. Ein Fenster, das sich selbst noch einmal oeffnet,
   *  ergibt keinen Sinn - aufgefallen am 02.09.2026. */
  imEigenenFenster?: boolean
  /** Die Schlagwort-Definitionen — fuer die Marken im Kopf und das
   *  Untermenue unter „Weitere Aktionen". */
  schlagworte?: Schlagwort[]
  /** Ein Schlagwort an dieser Mail umschalten. Fehlt der Rueckruf (eigenes
   *  Fenster), gibt es das Untermenue nicht. */
  aufSchlagwort?: (n: Nachricht, atom: string, setzen: boolean) => void
  /** „Neues Schlagwort…" — fragt nach dem Namen und setzt es gleich. */
  aufNeuesSchlagwort?: (n: Nachricht) => void
  /** Das Untermenü „Wiedervorlage" — dieselben Einträge wie im Kontextmenü
   *  der Liste, aus derselben Quelle in `App` gebaut. Fehlt der Rückruf
   *  (eigenes Fenster), gibt es den Eintrag nicht. */
  wiedervorlageMenue?: (n: Nachricht) => MenueEintrag[]
  /** Archivieren, Löschen und Markieren aus der Kopfleiste — dieselben Wege
   *  wie Kontextmenü und Tasten, in `App` verdrahtet.
   *
   *  ⚠️ **Fehlt der Rückruf (eigenes Fenster), fehlen die Knöpfe.** Bis 0.18.0
   *  standen sie ohne `onClick` da und taten nichts (Issue #3); ein Knopf ohne
   *  Wirkung ist schlimmer als keiner. */
  aufAktion?: (aktion: 'archivieren' | 'loeschen' | 'markieren', n: Nachricht) => void
  /** Steht die Anwendung dunkel?
   *
   * ⚠️ **Als Eigenschaft, nicht aus dem DOM.** Der Modus wohnt als Zustand in
   * `Start` und wird von dort in einer Wirkung als `data-theme` ans Dokument
   * geschrieben — also NACH dem Rendern. Wer das Attribut beim Rendern liest,
   * bekommt beim Umschalten den vorigen Wert und danach keinen neuen mehr:
   * Am 04.09.2026 blieb die Mail deshalb umgekehrt, obwohl die Anwendung
   * schon hell stand. Ohne Vorgabewert, damit eine vergessene Stelle im Bau
   * auffällt und nicht im Betrieb. */
  dunkelmodus: boolean
  /** Ein Klick auf einen `mailto:`-Link in der Mail. Fehlt der Rückruf, tut
   *  der Link nichts, statt die Mail durch eine Fehlerseite zu ersetzen. */
  aufMailto?: (v: Vorbelegung, n: Nachricht) => void
  /** Die Bildadresse des Absenders, dieselbe wie in der Liste. Fehlt sie,
   *  stehen nur die Initialen da. */
  bildQuelle?: (n: Nachricht) => string
  /** Von dieser Liste abmelden: fragt nach und sagt, ob die Abmeldung
   *  hinausging. Fehlt der Rückruf, gibt es den Knopf nicht. */
  aufAbbestellen?: (n: VolleNachricht) => Promise<boolean>
  /** Darf diese Mail an den KI-Dienst? Alle Riegel und beide Schalter, aus
   *  `Ich.ki_fremde_post`. */
  kiZusammenfassen?: boolean
}

export function Lesebereich({
  nachricht,
  laedt = false,
  aufVerfassen,
  istEntwurf = false,
  imEigenenFenster = false,
  schlagworte = [],
  aufSchlagwort,
  aufNeuesSchlagwort,
  wiedervorlageMenue,
  aufAktion,
  dunkelmodus,
  aufMailto,
  bildQuelle,
  aufAbbestellen,
  kiZusammenfassen = false,
}: Props) {
  const { t, i18n } = useTranslation()
  const [abbestellt, setAbbestellt] = useState(false)
  const [meldetAb, setMeldetAb] = useState(false)
  /* ⚠️ **Nur hier, nirgends gespeichert.** Die Antwort eines Modells gehört
     nicht dauerhaft neben eine Mail, als wäre sie ein Teil davon. */
  const [kiArt, setKiArt] = useState<KiArt | null>(null)
  const [kiErgebnis, setKiErgebnis] = useState<{ text: string; gekuerzt: boolean } | null>(null)
  const [kiLaeuft, setKiLaeuft] = useState(false)
  const [kiFehler, setKiFehler] = useState('')
  // Das Menü hinter dem KI-Knopf, gebaut wie „Weitere Aktionen".
  const [kiMenue, setKiMenue] = useState<{ x: number; y: number } | null>(null)
  const [freigegeben, setFreigegeben] = useState<string | null>(null)
  /* Die Adresse, die gerade dauerhaft freigegeben wurde — für die
     Bestätigungszeile samt „Rückgängig". `null` heißt: nichts gemerkt. */
  const [gemerkt, setGemerkt] = useState<string | null>(null)
  const [bilderFehler, setBilderFehler] = useState(false)
  /* ⚠️ **Der Ausschalter je Mail.** Die Erkennung ist absichtlich grob; wo sie
     danebenliegt, soll man es von Hand richten können — und zwar nur für diese
     eine Mail, nicht als Einstellung, die man später nicht mehr findet. */
  const [eigenerGrund, setEigenerGrund] = useState(false)
  /* ⚠️ **Im Browser, nicht im Server.** Ob eine fremde Mail eingedunkelt
     wird, ist eine Frage des Bildschirms — dieselbe Familie wie Dichte und
     Anreißer. „Bilder immer laden" liegt daneben im Server, weil der Server
     danach handelt; hier handelt niemand als der Browser. */
  const [eindunkeln] = useGemerkt<boolean>('nexmail.mails_eindunkeln', false)
  /* Die Termin-Einladung dieser Nachricht, falls eine darin steckt.
     ⚠️ Nachgeladen, nicht mitgeliefert: Die allermeisten Mails tragen keine,
     und der Lesebereich soll nicht bei jeder Mail eine .ics zerlegen. */
  const [einladung, setEinladung] = useState<Einladung | null>(null)
  const rahmen = useRef<HTMLIFrameElement>(null)
  /** Welche Nachricht gerade offen ist — für Antworten, die zu spät kommen. */
  const aktuelleId = useRef<string | null>(null)
  aktuelleId.current = nachricht?.id ?? null
  /** Die gemessene Höhe der Mail. `0` heißt „noch nicht gemessen". */
  const [hoehe, setHoehe] = useState(0)
  // Das Menü hinter „Weitere Aktionen" — dieselbe Kontextmenü-Zutat wie beim
  // Rechtsklick in der Liste, nur unter dem Knopf aufgeklappt.
  const [mehrMenue, setMehrMenue] = useState<{ x: number; y: number } | null>(null)

  // Beim Wechsel der Nachricht sind Bilder wieder geblockt. Alles andere wäre
  // eine Erlaubnis, die man einmal gibt und danach nie wieder sieht.
  useEffect(() => {
    setFreigegeben(null)
    setGemerkt(null)
    setBilderFehler(false)
    setHoehe(0)
    setEinladung(null)
    setEigenerGrund(false)
    setAbbestellt(false)
    setMeldetAb(false)
    setKiArt(null)
    setKiErgebnis(null)
    setKiLaeuft(false)
    setKiFehler('')
  }, [nachricht?.id])

  async function abmelden() {
    if (!nachricht || !aufAbbestellen) return
    const fuer = nachricht.id
    setMeldetAb(true)
    try {
      const ging = await aufAbbestellen(nachricht)
      if (ging && aktuelleId.current === fuer) setAbbestellt(true)
    } finally {
      if (aktuelleId.current === fuer) setMeldetAb(false)
    }
  }

  /* ⚠️ **Dieselbe Wache wie bei den Bildern.** Die Antwort braucht Sekunden, und
     wer weiterklickt, soll nicht die Zusammenfassung der vorigen Mail über der
     nächsten stehen haben. */
  async function kiLos(art: KiArt, frage = '') {
    if (!nachricht) return
    const fuer = nachricht.id
    setKiArt(art)
    setKiFehler('')
    setKiErgebnis(null)
    setKiLaeuft(true)
    try {
      const raus =
        art === 'frage'
          ? await frageStellen(fuer, frage, i18n.language)
          : art === 'uebersetzen'
            ? await uebersetzen(fuer, i18n.language)
            : await zusammenfassen(fuer, i18n.language)
      if (aktuelleId.current === fuer) setKiErgebnis(raus)
    } catch (f) {
      if (aktuelleId.current === fuer) {
        setKiFehler(servermeldung(f, t('anmeldung.fehler_allgemein')))
      }
    } finally {
      if (aktuelleId.current === fuer) setKiLaeuft(false)
    }
  }

  /* ⚠️ **Mit Wache gegen die späte Antwort.** Wer weiterklickt, während die
     Einladung noch geladen wird, soll nicht die des vorigen Termins vor sich
     haben — dieselbe Regel wie beim Nachladen der Nachricht selbst. */
  useEffect(() => {
    const fuer = nachricht?.id
    if (!fuer) return
    let abgebrochen = false
    void einladungLaden(fuer)
      .then((e) => {
        if (!abgebrochen) setEinladung(e)
      })
      .catch(() => {
        // Eine Einladung ist Beiwerk — die Mail steht auch ohne sie da.
      })
    return () => {
      abgebrochen = true
    }
  }, [nachricht?.id])

  /* ⚠️ **Der Balken bleibt stehen und sagt es, wenn es schiefgeht.** Ein
     geschluckter Fehler und ein Knopf ohne Wirkung sind derselbe Fehler — und
     genau der stand hier drei Fassungen lang. */
  const bilderZeigen = async (merken: boolean) => {
    if (!nachricht) return
    const fuer = nachricht.id
    setBilderFehler(false)
    try {
      const html = await bilderAnzeigen(fuer, merken)
      /* ⚠️ **Die Antwort gehört zu EINER Nachricht.** Wer während des Holens
         weiterklickt, bekam bis zum 02.09.2026 den fremden Rumpf in den
         Rahmen gesetzt — der Kopf zeigte die neue Mail, der Rahmen die alte.
         Dieselbe Regel wie beim Laden der Nachricht selbst, nur fehlte sie
         hier. */
      if (aktuelleId.current !== fuer) return
      setFreigegeben(html)
      if (merken) setGemerkt(nachricht.von.adresse)
    } catch {
      if (aktuelleId.current !== fuer) return
      setBilderFehler(true)
    }
  }

  const inhalt = freigegeben ?? nachricht?.koerper ?? ''
  /* Auf welchem Grund die Mail steht — die Entscheidung liegt in
     `lib/lesegrund.ts`, damit sie ohne Browser prüfbar ist. */
  const grund = lesegrund({
    faerbtSichSelbst: nachricht?.faerbtSichSelbst ?? false,
    umgeschaltet: eigenerGrund,
    dunkelmodus,
    eindunkeln,
  })
  const seite = useMemo(
    () => (nachricht ? rahmenInhalt(inhalt, grund, dunkelmodus) : ''),
    [nachricht, inhalt, grund, dunkelmodus],
  )

  /* Die Höhe des Rahmens folgt der Mail.
   *
   * ⚠️ **Gemessen wird der `body`, nicht das `documentElement`.** Dessen Höhe
   * ist die des Rahmens selbst; wer die nimmt, setzt sie zurück in den Rahmen
   * und dreht sich im Kreis. Der `body` hat `margin: 0` und trägt damit genau
   * die Höhe seines Inhalts — am 02.09.2026 nachgemessen: setzen und noch
   * einmal messen ergibt denselben Wert. */
  const hoeheNachziehen = useCallback(() => {
    const d = rahmen.current?.contentDocument
    if (!d?.body) return
    const gemessen = Math.max(d.body.scrollHeight, Math.ceil(d.body.getBoundingClientRect().height))
    setHoehe((vorher) => (Math.abs(vorher - gemessen) > 1 ? gemessen : vorher))
  }, [])

  /* Die Links der Mail, verdrahtet, sobald der Rahmen geladen ist
   * (Issue #5; was vorher geschah, steht in `lib/leselinks.ts`).
   *
   * ⚠️ **Eine Seite draußen öffnet der Browser selbst**, mit `target` und
   * `rel` an jedem Link. So gehen auch Mittelklick, Strg-Klick und die
   * Eingabetaste den gewohnten Weg; ein nachgebautes `window.open` kennte nur
   * den einen Klick. `rel` steht schon aus der Bereinigung im Server da und
   * wird hier trotzdem gesetzt: Ohne `noreferrer` erführe der Absender die
   * Adresse dieser nexmail-Installation.
   *
   * ⚠️ **Der Rest wird abgefangen, auch beim Mittelklick.** Eine Sprungmarke
   * oder eine relative Adresse löst sich in einem `srcdoc` gegen nexmail
   * selbst auf; ungebremst stünde nexmail im Rahmen oder in einem neuen
   * Reiter.
   *
   * ⚠️ **Die Zuhörer hängen am Dokument des Rahmens**, und das funktioniert
   * ohne `allow-scripts`: Sie gehören dem Elternfenster, genau wie die
   * `load`-Zuhörer an den Bildern unten. Ein neues Dokument (etwa nach
   * „Bilder anzeigen") löst ein neues `load` aus und wird neu verdrahtet. */
  const mailtoRef = useRef(aufMailto)
  mailtoRef.current = aufMailto
  const nachrichtRef = useRef(nachricht)
  nachrichtRef.current = nachricht
  const linksVerdrahten = useCallback(() => {
    const d = rahmen.current?.contentDocument
    if (!d?.body) return
    for (const a of Array.from(d.querySelectorAll('a[href]'))) {
      if (linkart(a.getAttribute('href')) === 'extern') {
        a.setAttribute('target', '_blank')
        a.setAttribute('rel', 'noopener noreferrer nofollow')
      } else {
        a.removeAttribute('target')
      }
    }
    const abfangen = (e: MouseEvent) => {
      const a = (e.target as Element | null)?.closest?.('a[href]')
      if (!a) return
      const href = a.getAttribute('href') ?? ''
      const art = linkart(href)
      if (art === 'extern') return
      e.preventDefault()
      if (e.type !== 'click') return
      if (art === 'anker') {
        const name = ankername(href)
        const ziel = d.getElementById(name) ?? d.getElementsByName(name)[0]
        ziel?.scrollIntoView({ block: 'start' })
      } else if (art === 'mail') {
        const v = mailtoLesen(href)
        const n = nachrichtRef.current
        if (v && n) mailtoRef.current?.(v, n)
      }
    }
    d.addEventListener('click', abfangen)
    d.addEventListener('auxclick', abfangen)
  }, [])

  /* ⚠️ **Einmal beim Laden reicht nicht.** Die Bilder kommen nach — jedes
   * geladene Bild macht die Mail höher, und ohne Nachmessen bliebe der Rest
   * abgeschnitten. Dasselbe beim Ändern der Fensterbreite: Eine schmalere
   * Spalte bricht den Text um und macht ihn höher. */
  useEffect(() => {
    const r = rahmen.current
    const d = r?.contentDocument
    if (!d?.body) return
    hoeheNachziehen()

    const beobachter = new ResizeObserver(hoeheNachziehen)
    beobachter.observe(d.body)
    const bilder = Array.from(d.images)
    for (const bild of bilder) {
      bild.addEventListener('load', hoeheNachziehen)
      bild.addEventListener('error', hoeheNachziehen)
    }
    return () => {
      beobachter.disconnect()
      for (const bild of bilder) {
        bild.removeEventListener('load', hoeheNachziehen)
        bild.removeEventListener('error', hoeheNachziehen)
      }
    }
  }, [seite, hoeheNachziehen])

  if (laedt) {
    return <div className="h-full bg-canvas" />
  }

  if (!nachricht) {
    return (
      <div className="flex h-full items-center justify-center bg-canvas">
        <EmptyState
          icon={<MailOpen />}
          title={t('liste.keine_auswahl_titel')}
          description={t('liste.keine_auswahl_text')}
        />
      </div>
    )
  }

  const anhaenge = nachricht.echteAnhaenge ?? []
  const an = empfaengerZeile(nachricht.an)
  const kopie = empfaengerZeile(nachricht.kopie)

  return (
    <article className="flex h-full min-h-0 flex-col bg-canvas">
      <div className="flex h-10 shrink-0 items-center gap-1 border-b border-line-subtle px-2">
        {/* ⚠️ **Auf einen Entwurf antwortet man nicht.** Er ist die eigene,
            halbfertige Nachricht — die einzige sinnvolle Handlung ist
            weiterschreiben. Antworten und Weiterleiten stünden hier nur
            herum und würden Unsinn erzeugen. */}
        {istEntwurf ? (
          <Button
            size="sm"
            variant="primary"
            iconLeft={<PenLine className="size-4" />}
            onClick={() => aufVerfassen('entwurf', nachricht)}
          >
            {t('aktion.weiterschreiben')}
          </Button>
        ) : (
          <>
            <IconButton icon={<CornerUpLeft />} label={t('aktion.antworten')} onClick={() => aufVerfassen('antwort', nachricht)} />
            <IconButton icon={<ReplyAll />} label={t('aktion.allen_antworten')} onClick={() => aufVerfassen('allen', nachricht)} />
            <IconButton icon={<CornerUpRight />} label={t('aktion.weiterleiten')} onClick={() => aufVerfassen('weiter', nachricht)} />
          </>
        )}
        {aufAktion && (
          <>
            <span aria-hidden className="mx-1 h-5 w-px bg-line" />
            <IconButton icon={<Archive />} label={t('aktion.archivieren')} onClick={() => aufAktion('archivieren', nachricht)} />
            <IconButton icon={<Trash2 />} label={t('aktion.loeschen')} onClick={() => aufAktion('loeschen', nachricht)} />
            <IconButton
              icon={<Flag />}
              label={nachricht.markiert ? t('aktion.markierung_entfernen') : t('aktion.markieren')}
              active={nachricht.markiert}
              aria-pressed={nachricht.markiert}
              onClick={() => aufAktion('markieren', nachricht)}
            />
          </>
        )}
        <span className="flex-1" />

        {kiZusammenfassen && !istEntwurf && (
          <IconButton
            icon={<Sparkles />}
            label={t('ki.menue')}
            aria-haspopup="menu"
            aria-expanded={kiMenue !== null}
            disabled={kiLaeuft}
            onClick={(e) => {
              const kasten = e.currentTarget.getBoundingClientRect()
              setKiMenue({ x: kasten.right, y: kasten.bottom + 4 })
            }}
          />
        )}
        {kiMenue && (
          <Kontextmenue
            x={kiMenue.x}
            y={kiMenue.y}
            eintraege={[
              {
                id: 'ki-zusammenfassen',
                text: t('ki.zusammenfassen'),
                symbol: <Sparkles />,
                tun: () => void kiLos('zusammenfassen'),
              },
              {
                id: 'ki-uebersetzen',
                text: t('ki.uebersetzen'),
                symbol: <Languages />,
                tun: () => void kiLos('uebersetzen'),
              },
              {
                id: 'ki-frage',
                text: t('ki.frage_menue'),
                symbol: <MessageCircleQuestion />,
                tun: () => {
                  setKiArt('frage')
                  setKiErgebnis(null)
                  setKiFehler('')
                },
              },
            ]}
            aufSchliessen={() => setKiMenue(null)}
          />
        )}

        {/* ⚠️ **Beides führt an nexmail vorbei — mit Absicht.**
            Die `.eml` ist die Mail, wie sie ankam: alles drin, nichts
            bereinigt. Genau das braucht man, um sie aufzubewahren oder
            jemandem zu zeigen, der sie prüfen soll. Und das eigene Fenster
            zeigt sie groß — in derselben abgeschotteten Umgebung, nicht
            roher. */}
        <IconButton
          icon={<FileDown />}
          label={t('aktion.herunterladen')}
          onClick={() => {
            window.location.href = appPfad(`/api/nachrichten/${nachricht.id}/roh`)
          }}
        />
        {/* Die Druckseite kommt vom Server: eigenständig, skriptfrei, ohne
            die ausgeklinkten Bildadressen. Der Druckdialog wird von hier
            angestoßen, weil das Dokument selbst nichts ausführen darf. */}
        <IconButton
          icon={<Printer />}
          label={t('aktion.drucken')}
          onClick={() => nachrichtDrucken(nachricht.id, i18n.language)}
        />
        {!imEigenenFenster && (
        <IconButton
          icon={<ExternalLink />}
          label={t('aktion.im_fenster')}
          onClick={() => {
            window.open(
              `${window.location.pathname}?nachricht=${nachricht.id}`,
              '_blank',
              'noopener,width=900,height=800',
            )
          }}
        />
        )}
        {/* „Weitere Aktionen": klappt ein Menü unter dem Knopf auf. Bei einem
            Entwurf gibt es den Knopf nicht — sein einziger Eintrag leitet
            weiter, und auf einen Entwurf antwortet oder leitet man nicht. */}
        {!istEntwurf && (
          <IconButton
            icon={<MoreHorizontal />}
            label={t('aktion.mehr')}
            aria-haspopup="menu"
            aria-expanded={mehrMenue !== null}
            onClick={(e) => {
              const kasten = e.currentTarget.getBoundingClientRect()
              setMehrMenue({ x: kasten.right, y: kasten.bottom + 4 })
            }}
          />
        )}
        {mehrMenue && (
          <Kontextmenue
            x={mehrMenue.x}
            y={mehrMenue.y}
            eintraege={[
              {
                id: 'anhang',
                text: t('aktion.als_anhang'),
                symbol: <Paperclip />,
                tun: () => aufVerfassen('anhang', nachricht),
              },
              /* ⚠️ **Der Umschalter steht nur da, wenn er etwas tut.** Im
                 hellen Modus der Anwendung sieht jede Mail ohnehin hell aus;
                 ein Eintrag, der dann nichts ändert, ist schlimmer als
                 keiner. */
              ...(dunkelmodus
                ? [
                    {
                      id: 'grund',
                      /* ⚠️ Der Knopf nennt das ZIEL, nicht den Zustand. Steht
                         die Mail hell, führt er ins Dunkle — und umgekehrt. */
                      text:
                        grund === 'hell' ? t('lesen.dunkel_zeigen') : t('lesen.hell_zeigen'),
                      symbol: grund === 'hell' ? <Moon /> : <Sun />,
                      tun: () => setEigenerGrund((v) => !v),
                    } satisfies MenueEintrag,
                  ]
                : []),
              // „Wiedervorlage" — dieselben Zeitpunkte wie im Kontextmenü
              // der Liste, aus derselben Quelle gebaut.
              ...(wiedervorlageMenue
                ? [
                    {
                      id: 'wiedervorlage',
                      text: t('wiedervorlage.menue'),
                      symbol: <Clock />,
                      unter: wiedervorlageMenue(nachricht),
                    } satisfies MenueEintrag,
                  ]
                : []),
              // Das Schlagwort-Untermenue — dieselben Eintraege wie im
              // Kontextmenue der Liste: Farbpunkt + Name, Haekchen wenn
              // gesetzt, Klick schaltet um.
              ...(aufSchlagwort
                ? [
                    {
                      id: 'schlagwort',
                      text: t('schlagworte.menue'),
                      symbol: <Tag />,
                      unter: [
                        ...schlagworte.map((s): MenueEintrag => {
                          const gesetzt = (nachricht.schlagworte ?? []).some(
                            (a) => a.toLowerCase() === s.atom.toLowerCase(),
                          )
                          return {
                            id: `schlagwort-${s.id}`,
                            text: s.name,
                            aktiv: gesetzt,
                            symbol: <Schlagwortmarke farbe={s.farbe} />,
                            tun: () => aufSchlagwort(nachricht, s.atom, !gesetzt),
                          }
                        }),
                        ...(aufNeuesSchlagwort
                          ? [
                              {
                                id: 'schlagwort-neu',
                                text: t('schlagworte.neu'),
                                symbol: <Plus />,
                                trennerDavor: schlagworte.length > 0,
                                tun: () => aufNeuesSchlagwort(nachricht),
                              } satisfies MenueEintrag,
                            ]
                          : []),
                      ],
                    } satisfies MenueEintrag,
                  ]
                : []),
            ]}
            aufSchliessen={() => setMehrMenue(null)}
          />
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <header className="border-b border-line-subtle px-6 py-4">
          <h1 className="mb-3 font-display text-[20px] leading-snug font-medium text-fg-1">
            {/* ⚠️ Nicht nur Farbe: das Zeichen plus ein vorlesbarer Name. */}
            {nachricht.wichtigkeit === 'hoch' && (
              <span role="img" aria-label={t('lesen.wichtig_hoch')} className="mr-2 font-bold text-danger">
                !
              </span>
            )}
            {nachricht.betreff || t('liste.kein_betreff')}
          </h1>

          {/* Die Schlagworte — hier beschriftet, nicht nur als Punkt: Im
              Lesebereich ist Platz, und der Name IST die Auskunft. */}
          {(nachricht.schlagworte ?? []).length > 0 && (
            <ul className="mb-3 flex list-none flex-wrap gap-1.5 p-0">
              {(nachricht.schlagworte ?? []).map((atom) => {
                const def = schlagworte.find(
                  (s) => s.atom.toLowerCase() === atom.toLowerCase(),
                )
                return (
                  <li
                    key={atom}
                    className="flex items-center gap-1.5 rounded-pill border border-line bg-surface-2 px-2 py-0.5 text-[11px] text-fg-2"
                  >
                    <Schlagwortmarke farbe={def?.farbe ?? 1} />
                    {def?.name ?? atom}
                  </li>
                )
              })}
            </ul>
          )}

          {/* Niedrig ist im Lesebereich ein Satz, kein Zeichen — wer die Mail
              schon offen hat, braucht keinen Alarm, nur die Auskunft. */}
          {nachricht.wichtigkeit === 'niedrig' && (
            <p className="mb-3 text-[12px] text-fg-4">{t('lesen.wichtig_niedrig')}</p>
          )}

          {/* ⚠️ **Am Telefon rutscht das Datum in die nächste Zeile.** Es
              ist lang („Samstag, 10. Oktober 2026 um 14:32") und schrumpft
              nicht; bei 390 px blieben dem Absender daneben rund 60 px, und
              Name und Adresse liefen über das Datum. Die Spalte verlangt
              deshalb 12rem, und reicht der Platz nicht, bricht die Zeile um. */}
          <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
            <Absenderbild person={nachricht.von} quelle={bildQuelle?.(nachricht)} groesse="gross" />
            <div className="min-w-[12rem] flex-1">
              {/* ⚠️ **Die Adresse darf überall umbrechen.** Sie ist ein Wort
                  ohne Leerzeichen und sonst breiter als die Spalte. */}
              <div className="flex flex-wrap items-baseline gap-x-2">
                {/* Ohne From stand hier eine leere Zeile und „<>“ (20.12.2026). */}
                <span className="min-w-0 text-sm font-medium break-words text-fg-1">
                  {anzeigename(nachricht.von) || t('liste.kein_absender')}
                </span>
                {nachricht.von.adresse && (
                  <span className="min-w-0 font-mono text-[12px] break-all text-fg-4">
                    &lt;{nachricht.von.adresse}&gt;
                  </span>
                )}
              </div>
              {(an || kopie) && (
                <div className="mt-0.5 text-[12px] text-fg-3">
                  {an && (
                    <>
                      <span className="text-fg-4">{t('lesen.an')}: </span>
                      {an}
                    </>
                  )}
                  {kopie && (
                    <>
                      <span className="text-fg-4">{an ? ' · ' : ''}{t('lesen.kopie')}: </span>
                      {kopie}
                    </>
                  )}
                </div>
              )}
            </div>
            <time className="ml-auto shrink-0 text-[12px] text-fg-4" dateTime={nachricht.datum}>
              {langesDatum(nachricht.datum, i18n.language)}
            </time>
          </div>

          {/* ⚠️ **Eine eigene Zeile, nicht in der Leiste oben.** Der Knopf
              gehört zu dieser Mail und trägt den Namen des Absenders auf dem
              Weg zur Rückfrage; zwischen Löschen und Drucken wäre er ein
              Fehlklick von einer Handlung nach draußen entfernt. */}
          {nachricht.abbestellen && aufAbbestellen && !istEntwurf && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {abbestellt || nachricht.abbestellen.erledigt ? (
                <>
                  <Check className="size-4 shrink-0 text-success" aria-hidden />
                  <p className="mb-0 min-w-0 flex-1 text-[12px] text-fg-4">
                    {t('lesen.abbestellt', { stelle: nachricht.abbestellen.stelle })}
                  </p>
                </>
              ) : (
                <>
                  <p className="mb-0 text-[12px] text-fg-4">{t('lesen.abbestellen_hinweis')}</p>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={meldetAb}
                    onClick={() => void abmelden()}
                  >
                    {t('lesen.abbestellen')}
                  </Button>
                </>
              )}
            </div>
          )}
        </header>

        {kiArt && (
          <KiKarte
            /* ⚠️ **Nicht die blosse Kennung.** Der Mailrahmen trägt sie im selben
               Elternteil; zwei gleiche Schlüssel, und React lässt die Karte beim
               Wechsel der Mail stehen. Der Schlüssel leert die Frage. */
            key={`ki-${nachricht.id}`}
            art={kiArt}
            laeuft={kiLaeuft}
            ergebnis={kiErgebnis}
            fehler={kiFehler}
            aufFrage={(frage) => void kiLos('frage', frage)}
            aufSchliessen={() => {
              setKiArt(null)
              setKiErgebnis(null)
              setKiFehler('')
            }}
          />
        )}

        {einladung && (
          <Einladungskarte
            nachrichtId={nachricht.id}
            einladung={einladung}
            aufAntwort={setEinladung}
          />
        )}

        {/* MAIL-1 AC-17: Was aus dieser Mail schon an Terminen entstanden ist. */}
        <TermineAusMail nachrichtId={nachricht.id} />

        {nachricht.geblockteBilder > 0 && freigegeben === null && (
          /* ⚠️ **Text oben, Knöpfe darunter** (gemeldet am 23.11.2026): Nebeneinander
             blieb dem Satz bei schmalem Lesebereich eine Spalte von fünf Wörtern
             je Zeile, und die Knöpfe standen mitten im Kasten. Die Knöpfe
             rücken unter den Text, bündig mit ihm, nicht mit dem Symbol. */
          <div className="mx-6 mt-4 rounded-lg border border-warning/40 bg-warning-soft px-4 py-3">
            <div className="flex items-start gap-3">
              <ImageOff className="mt-0.5 size-4 shrink-0 text-warning" />
              <p className="mb-0 min-w-0 flex-1 text-[13px] text-fg-2">
                {bilderFehler ? t('lesen.bilder_ging_nicht') : t('lesen.bilder_geblockt')}
              </p>
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-2 pl-7">
              <Button size="sm" onClick={() => void bilderZeigen(false)}>
                {t('lesen.bilder_anzeigen')}
              </Button>
              {/* ⚠️ **Nur, wenn der Absender noch nicht freigegeben ist.** Sonst
                  stünde hier ein Knopf, der nichts ändert — und der Balken
                  erscheint bei einem freigegebenen Absender ohnehin nicht.
                  Der kurze Name braucht den langen im Hinweis: „Immer" heißt
                  „von diesem Absender", nicht „von allen". */}
              {!nachricht.absenderFreigegeben && (
                <Button
                  size="sm"
                  variant="ghost"
                  title={t('lesen.bilder_immer_titel')}
                  onClick={() => void bilderZeigen(true)}
                >
                  {t('lesen.bilder_immer')}
                </Button>
              )}
            </div>
          </div>
        )}

        {/* ⚠️ **Eine Handlung, die man nicht sieht, gibt es nicht.** „Immer
            laden" ändert etwas Dauerhaftes an einem Ort, den man sonst nur in
            den Einstellungen wiederfindet — also sagt es die Anwendung hier,
            und der Fehlklick ist im selben Atemzug zurückzunehmen. */}
        {gemerkt && (
          <div className="mx-6 mt-4 flex flex-wrap items-center gap-2">
            <Check className="size-4 shrink-0 text-success" />
            <p className="mb-0 min-w-[140px] flex-1 text-[12px] text-fg-4">
              {t('lesen.bilder_immer_gemerkt', { adresse: gemerkt })}
            </p>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                const adresse = gemerkt
                setGemerkt(null)
                void absenderVergessen(adresse).catch(() => setGemerkt(adresse))
              }}
            >
              {t('aktion.rueckgaengig')}
            </Button>
          </div>
        )}

        {/* ⚠️ **`allow-popups` samt `allow-popups-to-escape-sandbox`** lassen
            einen Link einen neuen Reiter öffnen (Issue #5). Ohne das erste
            verwarf der Browser jeden Link stumm; ohne das zweite erbte die
            geöffnete Seite die Abschottung und liefe ohne Skripte, also
            kaputt. Skripte in der Mail bleiben aus, und einen Reiter öffnet
            nur ein Klick: Ohne Skript kann die Mail keinen selbst aufmachen.
            Am 24.09.2026 gemessen: neuer Reiter, `window.opener` leer, kein
            Referrer. */}
        {/* ⚠️ **`allow-same-origin`, aber weiterhin ohne `allow-scripts`.**
            Der Rahmen muss dem Elternfenster seine Höhe sagen können, sonst
            steckt jede Mail in einem 420-px-Fenster mit eigenem Rollbalken und
            darunter steht toter Raum — am 02.09.2026 gemeldet und gemessen:
            Rahmen 420 px, Mail 1432 px, äußerer Bereich rollte gar nicht.

            Was das kostet, ist gemessen und nicht geschätzt: Ein Rahmen mit
            `allow-same-origin` und ohne `allow-scripts` führt **nichts** aus,
            weder ein `<script>` noch ein `onerror`. Beides am 02.09.2026 im
            echten Chromium nachgestellt. Wer hier je `allow-scripts` ergänzt,
            reißt beide Verteidigungslinien auf einmal ein. */}
        {/* ⚠️ **Der `key` ist kein Beiwerk.** Ohne ihn behält React dasselbe
            Rahmen-Element über alle Nachrichten hinweg und tauscht nur das
            `srcdoc`-Attribut. Am 02.09.2026 aus dem Betrieb gemeldet: Der Kopf
            zeigte eine Mail, der Rahmen darunter eine andere — und die
            Druckansicht bewies, dass der gespeicherte Rumpf richtig war. Ein
            frisches Element kann kein altes Dokument mehr zeigen. */}
        <iframe
          key={nachricht.id}
          ref={rahmen}
          title={nachricht.betreff}
          sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"
          srcDoc={seite}
          onLoad={() => {
            hoeheNachziehen()
            linksVerdrahten()
          }}
          /* ⚠️ Dasselbe Schema wie innen (Issue #22): Weichen beide ab, malt
             der Browser einen deckenden Grund unter die Mail. */
          style={{ height: hoehe ? `${hoehe}px` : undefined, colorScheme: rahmenSchema(grund, dunkelmodus) }}
          className="w-full border-0 bg-transparent px-2"
        />

        {anhaenge.length > 0 && (
          <div className="border-t border-line-subtle px-6 py-4">
            <div className="mb-2 flex items-center gap-2 text-[12px] font-semibold tracking-[0.06em] text-fg-3 uppercase">
              <Paperclip className="size-3.5" />
              {anhaenge.length === 1
                ? t('lesen.anhaenge_eine')
                : t('lesen.anhaenge_viele', { count: anhaenge.length })}
            </div>
            <ul className="flex list-none flex-wrap gap-2 p-0">
              {anhaenge.map((a) => (
                <li key={a.id} className="flex items-center gap-1">
                  {/* Immer als Download, nie zur Anzeige: Ein HTML-Anhang, den
                      der Browser rendert, liefe unter nexmails eigener
                      Herkunft — also an der ganzen Bereinigung vorbei. */}
                  <a
                    href={`/api/nachrichten/${nachricht.id}/anhang/${a.id}`}
                    download={a.dateiname}
                    className="flex items-center gap-2 rounded-md border border-line bg-surface-1 px-3 py-2 text-left transition-colors duration-[var(--dur-fast)] hover:border-line-strong hover:bg-surface-3"
                  >
                    <Download className="size-4 shrink-0 text-fg-4" />
                    <span className="min-w-0">
                      {/* `data-dateiname`: Ein Dateiname („unterlagen.txt“) ist kein Übersetzungsschlüssel (Wächter in
                          tests/hilfen.ts). */}
                      <span data-dateiname className="block max-w-[22ch] truncate text-[13px] text-fg-1">
                        {a.dateiname}
                      </span>
                      <span className="block text-[11px] tabular-nums text-fg-4">
                        {groesse(a.groesse, i18n.language)}
                      </span>
                    </span>
                  </a>
                  <AnNexpaper nachrichtId={nachricht.id} anhangId={a.id} />
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </article>
  )
}

/* Die Seite im Rahmen.
 *
 * ⚠️ **Der Bau selbst wohnt in `lib/leserahmen.ts`, ohne Browser.** Hier
 * bleibt nur das Ablesen der vier Farbwerte — ein `<iframe srcdoc>` sieht die
 * Variablen des Elternfensters nicht, also müssen sie hineingeschrieben
 * werden. Getrennt ist es, damit die schnelle Prüfebene den Bau überhaupt
 * laden kann; siehe den Kopf jener Datei.
 */
function rahmenInhalt(koerper: string, grund: Lesegrund, dunkel: boolean): string {
  const wurzel = getComputedStyle(document.documentElement)
  return leseseite(koerper, grund, {
    dunkel,
    sans: wurzel.getPropertyValue('--font-sans'),
    mono: wurzel.getPropertyValue('--font-mono'),
    text: wurzel.getPropertyValue('--text-2'),
    stark: wurzel.getPropertyValue('--text-1'),
    akzent: wurzel.getPropertyValue('--text-accent'),
  })
}

