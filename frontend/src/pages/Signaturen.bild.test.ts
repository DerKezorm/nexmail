// @vitest-environment jsdom
/** Bilder in Signaturen (20.12.2026): am Inhalt geprüft, nicht an der Endung, und mit Grund abgelehnt. */
import { describe, expect, it, vi } from 'vitest'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k, i18n: { language: 'de' } }) }))

import { bildArt, signaturBild, SIGNATURBILD_KB } from './Signaturen'

const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13])

describe('signaturBild', () => {
  it('nimmt ein echtes PNG', async () => {
    const bild = await signaturBild(new File([PNG], 'logo.png', { type: 'image/png' }))
    expect(bild.grund).toBeUndefined()
    expect(bild.quelle).toMatch(/^data:image\/png;base64,/)
  })

  it('lehnt eine Textdatei mit der Endung .png ab, auch wenn der Browser image/png meldet', async () => {
    const bild = await signaturBild(new File(['das ist kein bild'], 'kein-bild.png', { type: 'image/png' }))
    expect(bild).toEqual({ grund: 'keine_bilddatei' })
  })

  it('lehnt ein zu großes Bild mit eigenem Grund ab', async () => {
    const gross = new Uint8Array(SIGNATURBILD_KB * 1024 + 1)
    gross.set(PNG)
    expect(await signaturBild(new File([gross], 'gross.png', { type: 'image/png' }))).toEqual({ grund: 'zu_gross' })
  })
})

describe('bildArt', () => {
  it('erkennt die vier Arten und sonst nichts', () => {
    expect(bildArt(PNG)).toBe('image/png')
    expect(bildArt(new Uint8Array([0xff, 0xd8, 0xff, 0xe0]))).toBe('image/jpeg')
    expect(bildArt(new TextEncoder().encode('GIF89a'))).toBe('image/gif')
    expect(bildArt(new TextEncoder().encode('RIFF\0\0\0\0WEBPVP8 '))).toBe('image/webp')
    expect(bildArt(new TextEncoder().encode('<svg xmlns='))).toBe('')
  })
})
