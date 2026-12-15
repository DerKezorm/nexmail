import { describe, expect, it, vi } from 'vitest'
import { nachbarn, nachbarnVorladen } from './vorladen'

const LISTE = ['a', 'b', 'c', 'd']

describe('Die Nachbarn der offenen Mail vorausladen', () => {
  it('erst die nächste, dann die vorige', () => {
    expect(nachbarn(LISTE, 'b')).toEqual(['c', 'a'])
  })

  it('am Rand nur der eine Nachbar, und nichts, wenn die Mail nicht in der Liste steht', () => {
    expect(nachbarn(LISTE, 'a')).toEqual(['b'])
    expect(nachbarn(LISTE, 'd')).toEqual(['c'])
    expect(nachbarn(LISTE, 'x')).toEqual([])
    expect(nachbarn(['a'], 'a')).toEqual([])
  })

  it('jede Mail wird nur einmal angefragt', () => {
    const anstossen = vi.fn(() => Promise.resolve())
    const gefragt = new Set<string>()
    nachbarnVorladen(LISTE, 'b', gefragt, anstossen)
    nachbarnVorladen(LISTE, 'c', gefragt, anstossen)
    expect(anstossen.mock.calls.map((a) => (a as unknown[])[0])).toEqual(['c', 'a', 'd', 'b'])
    nachbarnVorladen(LISTE, 'b', gefragt, anstossen)
    expect(anstossen).toHaveBeenCalledTimes(4)
  })

  it('ein gescheiterter Anstoß bleibt still', async () => {
    const gescheitert = Promise.reject(new Error('weg'))
    const fangen = vi.spyOn(gescheitert, 'catch')
    const anstossen = vi.fn(() => gescheitert)
    expect(() => nachbarnVorladen(LISTE, 'b', new Set(), anstossen)).not.toThrow()
    expect(fangen).toHaveBeenCalled()
    await gescheitert.catch(() => undefined)
  })
})
