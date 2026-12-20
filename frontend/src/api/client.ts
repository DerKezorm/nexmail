/* Der Weg zum Server.
 *
 * Ein einziger Ort, an dem Adressen gebaut und Fehler gedeutet werden.
 * Zwei Dinge sind hier wichtig und leicht zu vergessen:
 *
 * 1. **`credentials: 'include'`** — ohne das faehrt das Sitzungs-Cookie im
 *    Entwicklungsbetrieb nicht mit (Oberflaeche auf 5175, Server auf 8000),
 *    und man sucht den Fehler in der Anmeldung statt im fetch-Aufruf.
 * 2. **Der Vorbau.** Laeuft nexmail unter einem Unterpfad
 *    (`https://mail.example.org/nexmail`), muss die Oberflaeche ihn mitschicken.
 *
 *    ⚠️ **Er kommt vom Server, nicht aus dem Bau.** Vite traegt `BASE_URL`
 *    beim Bauen ein — ein Abbild waere damit fuer **einen** Pfad gebaut, und
 *    wer nexmail unter `/mail` betreibt statt unter `/nexmail`, braeuchte ein
 *    eigenes. Deshalb schreibt der Server beim Start `window.__NEXMAIL_BASIS__`
 *    in die `index.html`, und hier gilt dieser Wert zuerst. `BASE_URL` bleibt
 *    der Rueckfall fuer den Entwicklungsbetrieb.
 */

export class ApiFehler extends Error {
  constructor(
    readonly status: number,
    /** Die **Kennung** des Fehlers, kein fertiger Satz. */
    readonly detail: string,
    /** Sekunden bis zum naechsten Versuch — nur bei 429. */
    readonly wartenSekunden?: number,
    /* ⚠️ **Die Zahlen und Namen aus der Meldung.** „Der Name ist laenger
       als 40 Zeichen" ist `ordner_name_zu_lang` mit `{ max: 40 }`; den Satz
       baut `lib/servermeldung.ts`. Sie reisen in einem eigenen Feld neben
       `detail`, damit dieses eine Zeichenkette bleibt — 73 Stellen lesen sie
       so, und sie alle auf einmal umzubauen waere der teurere Weg. */
    readonly werte: Record<string, unknown> = {},
  ) {
    super(detail)
  }
}

import i18next from 'i18next'
import { BASIS } from '../lib/basis'
import type { AccessRow, Enrolment, PasskeyRow, SecurityCalls, SessionRow } from '../vendor/nexkonten/SecurityBoxes'

/** Die Sprache, in der die Oberfläche gerade spricht, für den Server.
 *
 *  ⚠️ **Für Sätze, die der Server selbst baut** (Issue #27): die Fehler des
 *  Verbindungstests und der Kopf über einer Antwort oder Weiterleitung, der an
 *  Fremde hinausgeht. `Accept-Language` reicht dafür nicht: Es nennt die
 *  Sprache des Browsers, nicht die im Konto eingestellte. Der Server liest
 *  `X-Nex-Sprache` in `backend/app/anfragesprache.py`. */
export function sprachkopf(): Record<string, string> {
  const sprache = i18next.resolvedLanguage || i18next.language || ''
  return sprache ? { 'x-nex-sprache': sprache } : {}
}

async function anfrage<T>(pfad: string, init?: RequestInit): Promise<T> {
  // ⚠️ **Bei FormData darf kein content-type gesetzt werden.** Der Browser
  // baut ihn selbst und hängt die `boundary` an, ohne die der Server den
  // Rumpf nicht zerlegen kann. Ein eigener Wert bricht den Upload — und der
  // Fehler kommt als „Feld fehlt", nicht als „Kopfzeile falsch".
  const istFormular = init?.body instanceof FormData
  const antwort = await fetch(`${BASIS}${pfad}`, {
    ...init,
    credentials: 'include',
    headers: istFormular
      ? { ...sprachkopf(), ...(init?.headers ?? {}) }
      : { 'content-type': 'application/json', ...sprachkopf(), ...(init?.headers ?? {}) },
  })

  if (antwort.status === 204) return undefined as T

  let daten: unknown = null
  try {
    daten = await antwort.json()
  } catch {
    // Eine Antwort ohne JSON ist bei einem Fehler normal (502 vom Proxy).
  }

  if (!antwort.ok) {
    const detail =
      (daten as { detail?: unknown } | null)?.detail
    const text =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? // Pydantic meldet Feldfehler als Liste. Fuer die Oberflaeche
            // zaehlt die erste Meldung; alles andere waere Fachchinesisch.
            String((detail[0] as { msg?: string })?.msg ?? '')
          : ''
    if (
      antwort.status === 401 &&
      (text === 'nicht_angemeldet' || text === 'zweiter_faktor_noetig') &&
      !/^\/api\/(auth|setup|oidc)\//.test(pfad)
    ) {
      // konten 0.3.5: Die Sitzung ist weg, während eine Seite offen ist: Dialog „Sitzung abgelaufen“
      // (`components/SitzungAbgelaufen`). Nur das 401 „nicht angemeldet“ zählt, nicht ein falsches Passwort, und
      // nicht die Anmeldewege selbst.
      window.dispatchEvent(new Event('nexmail:sitzung-weg'))
    }
    const warten = antwort.headers.get('retry-after')
    const werte = (daten as { werte?: Record<string, unknown> } | null)?.werte ?? {}
    throw new ApiFehler(
      antwort.status,
      text,
      warten ? Number(warten) : undefined,
      werte,
    )
  }

  return daten as T
}

export const api = {
  holen: <T>(pfad: string) => anfrage<T>(pfad),
  senden: <T>(pfad: string, koerper: unknown) =>
    anfrage<T>(pfad, { method: 'POST', body: JSON.stringify(koerper) }),
  aendern: <T>(pfad: string, koerper: unknown) =>
    anfrage<T>(pfad, { method: 'PUT', body: JSON.stringify(koerper) }),
  /** PATCH — nur die mitgegebenen Felder ändern. */
  flicken: <T>(pfad: string, koerper: unknown) =>
    anfrage<T>(pfad, { method: 'PATCH', body: JSON.stringify(koerper) }),
  /** PUT mit einer Datei als Rumpf (Profilbild), ohne Multipart. */
  datei: <T>(pfad: string, datei: Blob) =>
    anfrage<T>(pfad, {
      method: 'PUT',
      body: datei,
      headers: { 'content-type': datei.type || 'application/octet-stream' },
    }),
  formular: <T>(pfad: string, daten: FormData) =>
    anfrage<T>(pfad, { method: 'POST', body: daten }),
  /** DELETE — mit optionalem Rumpf: „Schlagwort von diesen Mails nehmen"
   *  braucht die Liste der Kennungen. */
  loeschen: <T>(pfad: string, koerper?: unknown) =>
    anfrage<T>(
      pfad,
      koerper === undefined
        ? { method: 'DELETE' }
        : { method: 'DELETE', body: JSON.stringify(koerper) },
    ),

  /** Eine Datei holen und im Browser speichern.
   *
   * ⚠️ **Kein GET.** Das Archivpasswort stuende sonst in der Adresszeile und
   * damit im Browserverlauf und in jedem Proxy-Protokoll. Deshalb POST, und
   * deshalb geht das nicht ueber `anfrage`: Dort wird JSON erwartet.
   */
  async herunterladen(pfad: string, koerper: unknown, name: string): Promise<void> {
    const antwort = await fetch(`${BASIS}${pfad}`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(koerper),
    })
    if (!antwort.ok) {
      let text = ''
      try {
        text = String(((await antwort.json()) as { detail?: string }).detail ?? '')
      } catch {
        // Eine Antwort ohne JSON ist bei einem Fehler normal.
      }
      throw new ApiFehler(antwort.status, text)
    }

    const blob = await antwort.blob()
    const adresse = URL.createObjectURL(blob)
    const verweis = document.createElement('a')
    verweis.href = adresse
    verweis.download = name
    document.body.appendChild(verweis)
    verweis.click()
    verweis.remove()
    // ⚠️ Erst nach dem Klick freigeben - sonst ist die Adresse tot, bevor der
    // Browser sie gelesen hat. Ein kurzer Aufschub genuegt.
    setTimeout(() => URL.revokeObjectURL(adresse), 1000)
  },
}

// --- Die Formen, die der Server liefert --------------------------------- //

export interface Stand {
  eingerichtet: boolean
  zwei_faktor_aus: boolean
  /** Ob die Einrichtung den Einrichtungscode verlangt (ohne Konto immer). */
  code_noetig?: boolean
  min_passwort?: number
}

export interface Ich {
  id: string
  benutzername: string
  anzeigename: string
  ist_betreiber: boolean
  zwei_faktor_aktiv: boolean
  offene_codes: number
  /** konten 0.3.6: `none` | `required` | `active` | `passkey` (`SECOND_FACTOR_STATE`). */
  zweiter_faktor?: string
  /** Wie viele Passkeys das Konto hat (`SecurityAccount.passkeys`, konten 1.4.0). */
  passkeys?: number
  /** Wohin ein Rücksetz-Link ginge. Leer heißt: **kein Weg zurück**. */
  kontaktadresse: string
  /** Ob der KI-Dienst eingeschaltet ist — daran hängt der Knopf im Editor.
   *  Enthält den Riegel des Betreibers schon: Der Server gibt hier `false`,
   *  wenn die Installation oder das Konto gesperrt ist. */
  ki_aktiv: boolean
  /** Ob dieses Konto KI-Dienste überhaupt benutzen darf. Daran hängt der
   *  Punkt in der Leiste — er muss auch dastehen, wenn noch nichts
   *  eingeschaltet ist. */
  ki_erlaubt: boolean
  /** Ob eine eingegangene Mail zusammengefasst werden darf: alle Riegel und
   *  beide Schalter. Daran hängt der Knopf im Lesebereich. */
  ki_fremde_post: boolean
  /** Ob Logos der Absenderdomains geholt werden (Darstellung → Bilder).
   *  Die Bildadresse trägt den Stand, damit Umschalten ohne F5 wirkt. */
  absenderlogos: boolean
  /** Ob es ein Passwort gibt. Ein Konto aus OIDC hat keins. */
  hat_kennwort?: boolean
  /** konten 0.3.10: wann das Passwort zuletzt gesetzt wurde; `null` unbekannt (Konten von vorher). */
  passwort_geaendert?: string | null
  /** Die laufende Version. Die `package.json` kennt sie nicht, nur der Server. */
  version: string
  /** Bis zu welcher Version dieses Konto „Was ist neu“ gesehen hat. */
  wasneu_gesehen: string
  /** Wann das Profilbild gesetzt wurde, der Stand in seiner Adresse;
   *  `null` ohne Bild (dann stehen die Initialen da). */
  profilbild?: string | null
  /** Die eigene Reihenfolge der Postfachgruppen-Reiter; leer = wie die Postfächer. */
  gruppen_reihenfolge?: string[]
  /** Kontenmodul: ob die Adresse zählt, welche auf ihren Link wartet, die Sprache des Kontos ("" die des Browsers),
   *  und nach einem neuen Passwort über einen Link, wer ihn machte ("" nichts zu zeigen). */
  kontaktadresse_zaehlt?: boolean
  kontaktadresse_wartet?: string
  /** konten 0.3.3: die Adresse, die ein Anbieter nur anbietet, und sein Name („Adresse von … übernehmen?“). */
  angebotene_adresse?: string
  angebotene_adresse_von?: string
  /** Der Nothammer ist unten: niemand wird nach einem zweiten Faktor gefragt (`account.secondFactorOff`). */
  zwei_faktor_aus?: boolean
  sprache?: string
  neues_passwort?: string
  /** Kontenmodul Teil 2: die Mail „Neue Anmeldung“, im Profil abschaltbar. */
  mail_neue_anmeldung?: boolean
  /** konten 1.1.0: hell, dunkel oder wie das System, am Konto; `""` noch nicht gewählt. */
  theme?: string
  /** konten 1.1.0 (E23): die Box „Adresse noch nicht bestätigt“ zeigen. */
  adresse_unbestaetigt?: boolean
}

export interface Schritt {
  /** Nach dem Einrichten beim Anmelden: die Wiederherstellungscodes, einmal. */
  codes?: string[]
  /** Wort des Kontenmoduls (`Confirmed.next`): `show_codes` erst die Codes, sonst `session`. */
  weiter?: string
  /** "fertig" | "code" | "einrichten" | "passkey" */
  schritt: string
  /** `false` nur, wo ein Passkey der zweite Schritt ist und kein Wiederherstellungscode übrig ist; sonst nimmt der
   *  Code-Schritt einen (konten 1.4.0). */
  code?: boolean
}

export interface Einrichtung {
  /** Leer bei einem Konto ohne Passwort: keine Authenticator-App, sein Weg ist ein Passkey (konten 1.4.0). */
  geheimnis: string
  otpauth: string
  qr_svg: string
  /** Ob das Konto ein Passwort hat; ohne zeigt die Anmeldeseite nur den Kasten „Passkeys“. */
  hat_kennwort?: boolean
  /** Für die Datei der Wiederherstellungscodes. */
  benutzername?: string
}

export interface KontoAntwort {
  benutzername: string
}

// --- Postfächer ---------------------------------------------------------- //

export interface Serverteil {
  server: string
  port: number
  sicherheit: string
  benutzer: string
}

export interface Vorschlag {
  gefunden: boolean
  quelle: string
  anbietername: string
  app_passwort_noetig: boolean
  app_passwort_wo: string
  imap: Serverteil
  smtp: Serverteil
}

export interface OrdnerZeile {
  /** Vom Server gezählt — die Oberfläche kennt nur den offenen Ordner. */
  anzahl?: number
  ungelesen?: number
  /** 0 beim Verbindungstest — dort gibt es den Ordner noch nicht. */
  id: number
  pfad: string
  name: string
  rolle: string
  /** Von Hand zugewiesen; leer heisst „selbst erkannt". Fehlt beim
   *  Verbindungstest. */
  rolle_von_hand?: string
  waehlbar: boolean
  abonniert: boolean
  /** Präfix des persönlichen Namensraums, etwa `INBOX.` bei Dovecot. */
  namensraum?: string
  /** Ob das der Wiedervorlage-Ordner ist; sein Pfad hängt am Namensraum. */
  wiedervorlage?: boolean
}

export interface Teilbefund {
  ok: boolean
  art: string
  text: string
}

export interface Befund {
  ok: boolean
  imap: Teilbefund
  smtp: Teilbefund
  ordner: OrdnerZeile[]
  kann_move: boolean
}

export interface KontoZeile {
  /** 'anmeldung', wenn der Mailserver die Zugangsdaten ablehnt. */
  stoerung?: string
  id: string
  /** Wie das Postfach in der Ordnerspalte heißt. */
  anzeigename: string
  /** Wie der Empfänger den Absender sieht. Leer = wie `anzeigename`. */
  absendername: string
  adresse: string
  farbe: number
  /** Farbe wie nextasks (Name oder `#rrggbb`); leer = `farbe`. */
  farbton?: string
  /** Symbol aus nextasks' Liste; leer = Punkt. */
  symbol?: string
  aktiv: boolean
  imap_server: string
  smtp_server: string
  imap_port: number
  imap_sicherheit: string
  imap_benutzer: string
  smtp_port: number
  smtp_sicherheit: string
  smtp_benutzer: string
  zuletzt_geprueft: string | null
  letzter_fehler: string
  /** Kennung dazu (z. B. 'anmeldung') — die Oberfläche übersetzt sie. */
  letzter_fehler_art?: string
  anzahl_ordner: number
  /** Freie Schlagworte zum Gruppieren der Postfächer. */
  tags: string[]
  /** Zusätzliche Absenderadressen dieses Postfachs. */
  aliase?: { adresse: string; name: string }[]
  /** 'google', 'microsoft' — oder leer bei einem gewöhnlichen IMAP-Postfach. */
  oauth_art?: string
  /** Die Zustimmung, über die sich das Postfach anmeldet; leer heißt Passwort. */
  oauth_zugang_id?: string
  /** Wie viele Kalender an derselben Zustimmung hängen. */
  oauth_kalender?: number
  /** Hält nexmail eine zweite Verbindung für neue Post offen (IMAP IDLE)? */
  idle_aktiv?: boolean
  /** Was die Wache gerade tut: 'lauscht', 'getrennt', 'kein_idle' oder leer. */
  idle_zustand?: string
}

// --- Der Weg der gemeinsamen Module (log, sicherung, post, schluessel) --- //

/** Eine Ablehnung, wie die Karten der Module sie lesen: `status`, `code` (aus `detail.code` oder dem Wort in
 *  `detail`), dazu `detail` roh. Zugleich ein `ApiFehler`, damit nexmails eigene Meldungen sie verstehen. */
export class ModulFehler extends ApiFehler {
  constructor(
    status: number,
    readonly code: string,
    readonly rohdetail: unknown,
    werte: Record<string, unknown> = {},
  ) {
    super(status, code, undefined, werte)
  }
}

export interface ModulInit {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  query?: Record<string, string | number | boolean | undefined | null>
  body?: unknown
  headers?: Record<string, string>
}

/** Der Client für die Karten der Module: `<T>(path, {method, query, body}) => Promise<T>`, JSON hin und zurück. */
export async function modulAnfrage<T>(pfad: string, init: ModulInit = {}): Promise<T> {
  const frage = new URLSearchParams()
  for (const [schluessel, wert] of Object.entries(init.query ?? {})) {
    if (wert !== undefined && wert !== null && wert !== '') frage.set(schluessel, String(wert))
  }
  const ziel = frage.toString() ? `${pfad}?${frage}` : pfad
  const roh = init.body instanceof Blob || init.body instanceof FormData
  const antwort = await fetch(`${BASIS}${ziel}`, {
    method: init.method ?? 'GET',
    credentials: 'include',
    headers: roh
      ? { ...sprachkopf(), ...(init.headers ?? {}) }
      : { 'content-type': 'application/json', ...sprachkopf(), ...(init.headers ?? {}) },
    body: init.body === undefined ? undefined : roh ? (init.body as BodyInit) : JSON.stringify(init.body),
  })
  if (antwort.status === 204) return undefined as T
  let daten: unknown = null
  try {
    daten = await antwort.json()
  } catch {
    // Ohne JSON bei einem Fehler (502 vom Proxy).
  }
  if (!antwort.ok) {
    const detail = (daten as { detail?: unknown } | null)?.detail
    const code =
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && 'code' in detail
          ? String((detail as { code: unknown }).code)
          : ''
    if (antwort.status === 401 && (code === 'nicht_angemeldet' || code === 'zweiter_faktor_noetig')) {
      window.dispatchEvent(new Event('nexmail:sitzung-weg'))
    }
    const werte = (daten as { werte?: Record<string, unknown> } | null)?.werte ?? {}
    throw new ModulFehler(antwort.status, code, detail, werte)
  }
  return daten as T
}

// --- Die Kästen „Anmeldung und Sicherheit“ des Kontenmoduls (konten 1.4.0) --- //

/** `GET /api/auth/passkeys`: die eigenen Passkeys und was der Betreiber und diese Adresse erlauben. */
export interface PasskeyStand {
  /** Der Betreiber erlaubt Passkeys (ältere Server schicken das Feld nicht; dann gilt ``erlaubt``). */
  eingeschaltet?: boolean
  /** konten 1.1.0 (E49): ob „Passkey hinzufügen“ hier gehen kann. */
  passkeys_can_add?: boolean
  erlaubt: boolean
  grund: string
  passkeys: PasskeyRow[]
}

/** `GET /api/auth/zugaenge`: was ein neues Passwort über einen Link nicht beendet hat, und wer den Link machte. */
export interface Zugaenge {
  herkunft: string
  zugaenge: Array<{ id: string; art: string; name: string; zuletzt: string | null }>
}

interface Einrichtungsantwort {
  geheimnis: string
  otpauth: string
  qr_svg: string
  gilt_bis?: string | null
}

function alsEnrolment(e: Einrichtungsantwort): Enrolment {
  return { secret: e.geheimnis, qr_svg: e.qr_svg, uri: e.otpauth, expires_at: e.gilt_bis ?? null }
}

/** Die Zugänge als Zeilen des Moduls: der Name und, ob Gerät oder API-Schlüssel. */
export function zugangszeilen(z: Zugaenge): AccessRow[] {
  return z.zugaenge.map((e) => {
    const art = i18next.t(e.art === 'api_key' ? 'profil.zugang_schluessel' : 'profil.zugang_geraet')
    return { kind: e.art, id: e.id, label: e.name ? `${e.name} · ${art}` : art }
  })
}

/**
 * Was die Kästen des Moduls (`SecurityBoxes`) über nexmails Routen rufen; die Routen bleiben nexmails.
 *
 * ⚠️ **Einmal bauen, nicht bei jedem Zeichnen.** Die Kästen laden neu, sobald sich ein Aufruf ändert; neu gebaut
 * je Zeichnen hieße ohne Ende laden (`useMemo`/`useState` beim Aufrufer).
 *
 * `beiPasskeys` erfährt bei jedem Laden der Passkeys, was Betreiber und Adresse erlauben (der Kasten braucht es
 * neben der Liste); `nachAenderung` lädt `ich` neu, wo das Modul es nicht selbst anstößt (ein Gerät abmelden).
 */
export function sicherheitsAufrufe(beiPasskeys?: (stand: PasskeyStand) => void, nachAenderung?: () => void): SecurityCalls {
  return {
    /* konten 0.3.4: Wartet schon eine Einrichtung (Seite neu geladen, anderer Reiter), kommt derselbe QR-Code noch
       einmal; 204 heißt, nichts wartet (seit 20.12.2026, vorher 410), 410, sie wartete zu lange, 409, der Faktor ist
       schon an. */
    totpWaiting: () =>
      api.holen<Einrichtungsantwort | undefined>('/api/auth/zwei-faktor/einrichtung').then((e) => (e ? alsEnrolment(e) : null), (f: unknown) => {
        if (f instanceof ApiFehler && (f.status === 410 || f.status === 409)) return null
        throw f
      }),
    totpBegin: () => api.senden<Einrichtungsantwort>('/api/auth/zwei-faktor/starten', {}).then(alsEnrolment),
    totpConfirm: (code, passwort) =>
      api.senden<{ codes: string[] }>('/api/auth/zwei-faktor/bestaetigen', { code, passwort }).then((a) => ({ recovery_codes: a.codes })),
    totpDisable: (passwort) => api.senden('/api/auth/zwei-faktor/aus', { passwort }),
    recoveryCodes: (passwort) =>
      api.senden<{ codes: string[] }>('/api/auth/zwei-faktor/codes', { passwort }).then((a) => ({ recovery_codes: a.codes })),
    passkeys: () =>
      api.holen<PasskeyStand>('/api/auth/passkeys').then((stand) => {
        beiPasskeys?.(stand)
        return stand.passkeys
      }),
    // Der Schritt liegt in einem Cookie des Servers, kein Token in der Antwort; das Passwort prüft schon der Start,
    // der Abschluss nimmt keins.
    passkeyBegin: (passwort) => api.senden<Record<string, unknown>>('/api/auth/passkeys/start', { passwort }).then((options) => ({ options })),
    // Die Antwort trägt `recovery_codes`, wo ein erster Passkey Codes brachte (konten 1.4.0); der Kasten zeigt sie.
    passkeyFinish: (_schritt, credential, name) => api.senden('/api/auth/passkeys', { credential, name }),
    passkeyRemove: (uid, passwort) => api.senden(`/api/auth/passkeys/${encodeURIComponent(uid)}/entfernen`, { passwort }),
    sessions: () =>
      api
        .holen<Array<{ id: string; geraet: string; adresse: string; angelegt: string; zuletzt_gesehen: string; aktuell: boolean }>>(
          `/api/sitzungen?sprache=${encodeURIComponent(i18next.language || '')}`,
        )
        .then((liste): SessionRow[] =>
          // konten 1.4.0: die Netzadresse steht hinter der Zeit. Ob ein Browser auf einem Handy läuft, sagt die Route
          // nicht (kein `phone`).
          liste.map((g) => ({
            uid: g.id,
            label: g.geraet || i18next.t('sicherheit.unbekanntes_geraet'),
            current: g.aktuell,
            created_at: g.angelegt,
            last_seen_at: g.zuletzt_gesehen,
            address: g.adresse || null,
          })),
        ),
    endSession: (uid) =>
      api.loeschen(`/api/sitzungen/${encodeURIComponent(uid)}`).then((antwort) => {
        // ⚠️ Auch `ich` neu: Die Oberfläche zeigt sonst den alten Stand bis zum nächsten F5 (durchtragen.spec.ts).
        nachAenderung?.()
        return antwort
      }),
    access: () => api.holen<Zugaenge>('/api/auth/zugaenge').then(zugangszeilen),
    disconnectAll: () => api.senden('/api/auth/zugaenge/trennen', {}),
    accessSeen: () => api.senden('/api/auth/zugaenge/gesehen', {}),
  }
}
