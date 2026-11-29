import { describe, expect, it } from 'vitest'
import {
  FAVORITEN_SCHLUESSEL,
  UEBERNOMMEN_MARKE,
  browserListe,
  favoritUmschalten,
  favoritenLaden,
  uebernahmeListe,
} from './favoriten'
import type { Favoritenspeicher } from './favoriten'

function speicher(anfang: Record<string, string> = {}): Favoritenspeicher & { daten: Record<string, string> } {
  const daten = { ...anfang }
  return {
    daten,
    lesen: (k) => (k in daten ? daten[k] : null),
    setzen: (k, v) => {
      daten[k] = v
    },
    entfernen: (k) => {
      delete daten[k]
    },
  }
}

describe('Die Browser-Liste lesen', () => {
  it('nimmt nur Zeichenketten aus einer JSON-Liste, Kaputtes ist leer', () => {
    expect(browserListe(null)).toEqual([])
    expect(browserListe('')).toEqual([])
    expect(browserListe('{kaputt')).toEqual([])
    expect(browserListe('{"a": 1}')).toEqual([])
    expect(browserListe('["12", 57, "", "  ", "8"]')).toEqual(['12', '8'])
  })
})

describe('Wann die Browser-Liste hinaufgeht', () => {
  it('nur bei leerer Liste am Konto, vorhandener Browser-Liste und ohne Marke', () => {
    expect(uebernahmeListe([], ['12', '57'], false)).toEqual(['12', '57'])
    expect(uebernahmeListe(['3'], ['12', '57'], false)).toBeNull()
    expect(uebernahmeListe([], [], false)).toBeNull()
    expect(uebernahmeListe([], ['12'], true)).toBeNull()
  })

  it('ohne Doppelte, in der Reihenfolge des Browsers', () => {
    expect(uebernahmeListe([], ['57', '12', '57'], false)).toEqual(['57', '12'])
  })
})

describe('Stern umschalten', () => {
  it('hängt hinten an oder nimmt heraus, der Rest bleibt in seiner Reihenfolge', () => {
    expect(favoritUmschalten(['3', '1'], '2')).toEqual(['3', '1', '2'])
    expect(favoritUmschalten(['3', '1', '2'], '1')).toEqual(['3', '2'])
  })
})

describe('Beim Start', () => {
  it('lädt die Browser-Liste einmal hoch, nimmt die Antwort und räumt den Browser auf', async () => {
    const s = speicher({ [FAVORITEN_SCHLUESSEL]: '["12","57"]' })
    const hoch: string[][] = []
    const liste = await favoritenLaden(
      async () => [],
      async (l) => {
        hoch.push(l)
        return ['12'] // 57 gehört der Person nicht mehr
      },
      s,
    )
    expect(hoch).toEqual([['12', '57']])
    expect(liste).toEqual(['12'])
    expect(s.daten).toEqual({ [UEBERNOMMEN_MARKE]: '1' })
  })

  it('kommt danach nicht wieder hoch, auch wenn die Liste am Konto leer geworden ist', async () => {
    const s = speicher({ [FAVORITEN_SCHLUESSEL]: '["12"]' })
    await favoritenLaden(async () => [], async (l) => l, s)
    // Ein alter Reiter schreibt den Schlüssel noch einmal hin, am Konto ist alles abgewählt.
    s.setzen(FAVORITEN_SCHLUESSEL, '["12"]')
    let hochgeladen = false
    const liste = await favoritenLaden(
      async () => [],
      async (l) => {
        hochgeladen = true
        return l
      },
      s,
    )
    expect(hochgeladen).toBe(false)
    expect(liste).toEqual([])
  })

  it('eine schon gepflegte Liste am Konto gewinnt, die des Browsers wird verworfen', async () => {
    const s = speicher({ [FAVORITEN_SCHLUESSEL]: '["12","57"]' })
    let hochgeladen = false
    const liste = await favoritenLaden(
      async () => ['3'],
      async (l) => {
        hochgeladen = true
        return l
      },
      s,
    )
    expect(hochgeladen).toBe(false)
    expect(liste).toEqual(['3'])
    expect(s.daten).toEqual({ [UEBERNOMMEN_MARKE]: '1' })
  })

  it('scheitert das Hochladen, bleibt der Browser-Schlüssel für den nächsten Start', async () => {
    const s = speicher({ [FAVORITEN_SCHLUESSEL]: '["12"]' })
    await expect(
      favoritenLaden(
        async () => [],
        async () => {
          throw new Error('offline')
        },
        s,
      ),
    ).rejects.toThrow('offline')
    expect(s.daten).toEqual({ [FAVORITEN_SCHLUESSEL]: '["12"]' })
  })

  it('ohne Browser-Liste fragt er nur und setzt die Marke', async () => {
    const s = speicher()
    let hochgeladen = false
    const liste = await favoritenLaden(
      async () => ['8', '9'],
      async (l) => {
        hochgeladen = true
        return l
      },
      s,
    )
    expect(hochgeladen).toBe(false)
    expect(liste).toEqual(['8', '9'])
    expect(s.daten).toEqual({ [UEBERNOMMEN_MARKE]: '1' })
  })
})
