// @vitest-environment jsdom
/** Issue #32 Runde 2 (04.12.2026): Der Klapp-Zustand übersteht einen Browser, der beim Schließen seine Daten
 * löscht. Geprüft mit den echten `useGemerkt`-Schlüsseln; „Browser aufgeräumt“ heißt hier: `localStorage` leer. */
import { act, useEffect } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { useGemerkt } from './haken'
import { beimStart, gleich, useKlappzustandAmKonto, type Klappstand, type Klappweg, type Serverklappstand } from './klappzustand'
import { OFFEN_SCHLUESSEL } from './ordnerklappen'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const ZU_SCHLUESSEL = 'nexmail.eingeklappt'

/** Ein nachgebauter Server: merkt, was geschrieben wurde, und kann eine Anfrage scheitern lassen. */
function server(anfang: Serverklappstand) {
  const s = {
    stand: anfang,
    geschrieben: [] as Klappstand[],
    scheitern: false,
    weg: null as unknown as Klappweg,
  }
  s.weg = {
    holen: async () => s.stand,
    schreiben: async (stand) => {
      s.geschrieben.push(stand)
      if (s.scheitern) throw new Error('weg')
      s.stand = { ...stand, gespeichert: true }
      return s.stand
    },
  }
  return s
}

let box: HTMLDivElement
let root: Root
let griff: { offen: string[]; zu: string[]; setOffen: (w: string[]) => void } | null

function Probe({ weg }: { weg: Klappweg }) {
  const [offen, setOffen] = useGemerkt<string[]>(OFFEN_SCHLUESSEL, [])
  const [zu, setZu] = useGemerkt<string[]>(ZU_SCHLUESSEL, [])
  useKlappzustandAmKonto(weg, offen, setOffen, zu, setZu)
  useEffect(() => {
    griff = { offen, zu, setOffen }
  })
  return null
}

/** Eine zweite Stelle mit demselben Schlüssel, wie die Ordnerspalte: Sie muss den Stand des Kontos auch sehen. */
function Spalte() {
  const [offen] = useGemerkt<string[]>(OFFEN_SCHLUESSEL, [])
  return <span data-offen={offen.join(',')} />
}

async function starten(weg: Klappweg) {
  await act(async () => {
    root.render(
      <>
        <Probe weg={weg} />
        <Spalte />
      </>,
    )
  })
  // Holen und, falls nötig, Hinaufschicken laufen über Versprechen.
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
  })
}

beforeEach(() => {
  localStorage.clear()
  box = document.createElement('div')
  document.body.append(box)
  root = createRoot(box)
  griff = null
})

afterEach(() => {
  act(() => root.unmount())
  box.remove()
})

describe('beimStart', () => {
  it('nimmt den Stand des Kontos, sobald dort einer steht, auch „alles zu“', () => {
    expect(beimStart({ offen: [], zu: [], gespeichert: true }, { offen: ['7'], zu: ['k'] })).toEqual({
      gilt: { offen: [], zu: [] },
      hinauf: false,
    })
  })
  it('schickt den Stand des Browsers hinauf, wenn am Konto nie etwas stand', () => {
    expect(beimStart({ offen: [], zu: [], gespeichert: false }, { offen: ['7'], zu: [] })).toEqual({
      gilt: { offen: ['7'], zu: [] },
      hinauf: true,
    })
  })
  it('vergleicht ohne Reihenfolge', () => {
    expect(gleich({ offen: ['1', '2'], zu: [] }, { offen: ['2', '1'], zu: [] })).toBe(true)
    expect(gleich({ offen: ['1'], zu: [] }, { offen: ['1'], zu: ['k'] })).toBe(false)
  })
})

describe('useKlappzustandAmKonto', () => {
  it('der gemeldete Fall: Browser aufgeräumt, neu angemeldet, der Baum steht wie vorher', async () => {
    const s = server({ offen: ['12', '15'], zu: ['konto-b'], gespeichert: true })
    await starten(s.weg)

    expect(griff?.offen).toEqual(['12', '15'])
    expect(griff?.zu).toEqual(['konto-b'])
    expect(box.querySelector('span')?.getAttribute('data-offen')).toBe('12,15')
    expect(JSON.parse(localStorage.getItem(OFFEN_SCHLUESSEL) ?? '[]')).toEqual(['12', '15'])
    expect(s.geschrieben).toEqual([])
  })

  it('nach dem Update geht der Stand des Browsers einmal hinauf', async () => {
    localStorage.setItem(OFFEN_SCHLUESSEL, JSON.stringify(['3']))
    localStorage.setItem(ZU_SCHLUESSEL, JSON.stringify(['konto-a']))
    const s = server({ offen: [], zu: [], gespeichert: false })
    await starten(s.weg)

    expect(s.geschrieben).toEqual([{ offen: ['3'], zu: ['konto-a'] }])
    expect(griff?.offen).toEqual(['3'])
  })

  it('jeder Klick geht gleich mit dem ganzen Stand hinauf', async () => {
    const s = server({ offen: ['1'], zu: ['konto-a'], gespeichert: true })
    await starten(s.weg)

    await act(async () => griff?.setOffen(['1', '2']))
    expect(s.geschrieben).toEqual([{ offen: ['1', '2'], zu: ['konto-a'] }])
  })

  it('der eigene Stand vom Konto geht nicht wieder hinaus', async () => {
    localStorage.setItem(OFFEN_SCHLUESSEL, JSON.stringify(['2', '1']))
    const s = server({ offen: ['1', '2'], zu: [], gespeichert: true })
    await starten(s.weg)
    expect(s.geschrieben).toEqual([])
  })

  it('scheitert eine Anfrage, schickt die nächste Änderung wieder alles', async () => {
    const s = server({ offen: [], zu: [], gespeichert: true })
    await starten(s.weg)

    s.scheitern = true
    await act(async () => griff?.setOffen(['5']))
    s.scheitern = false
    await act(async () => griff?.setOffen(['5', '6']))
    expect(s.geschrieben.at(-1)).toEqual({ offen: ['5', '6'], zu: [] })
    expect(s.stand.offen).toEqual(['5', '6'])
  })

  it('ohne Server gilt der Browser, und eine Änderung versucht es wieder', async () => {
    localStorage.setItem(OFFEN_SCHLUESSEL, JSON.stringify(['9']))
    const s = server({ offen: [], zu: [], gespeichert: true })
    s.weg = { ...s.weg, holen: async () => Promise.reject(new Error('aus')) }
    await starten(s.weg)

    expect(griff?.offen).toEqual(['9'])
    await act(async () => griff?.setOffen(['9', '10']))
    expect(s.geschrieben).toEqual([{ offen: ['9', '10'], zu: [] }])
  })
})
