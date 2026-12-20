import { describe, expect, it } from 'vitest'

import { endgueltigGemeint } from './endgueltig'

const ordner = [
  { id: '1', rolle: 'posteingang' },
  { id: '2', rolle: 'papierkorb' },
  { id: '3', rolle: 'junk' },
  { id: '9', rolle: 'papierkorb' },
]
const mails = [
  { id: 'a', ordnerId: '2' },
  { id: 'b', ordnerId: '9' },
  { id: 'c', ordnerId: '1' },
  { id: 'd', ordnerId: '3' },
]

describe('endgültig löschen', () => {
  it('im Papierkorb, auch über zwei Postfächer', () => {
    expect(endgueltigGemeint(['a'], mails, ordner)).toBe(true)
    expect(endgueltigGemeint(['a', 'b'], mails, ordner)).toBe(true)
  })

  it('nicht, sobald eine woanders liegt, auch nicht in Junk', () => {
    expect(endgueltigGemeint(['a', 'c'], mails, ordner)).toBe(false)
    expect(endgueltigGemeint(['d'], mails, ordner)).toBe(false)
  })

  it('nicht ohne Auswahl und nicht für eine unbekannte Mail', () => {
    expect(endgueltigGemeint([], mails, ordner)).toBe(false)
    expect(endgueltigGemeint(['x'], mails, ordner)).toBe(false)
  })
})
