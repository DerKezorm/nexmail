/**
 * The mark of Immich in both cards "Immich" (since 0.1.1, decided by the owner of the apps on 02.12.2026, in place of
 * the neutral photo symbol of B1): the card names the service it connects to, as the card of a partner app shows that
 * app's mark. The windmill is Immich's own logo (from the collection "dashboard-icons"), unchanged, on a neutral tile
 * of the module that follows the page's light or dark like the partners' marks (white with a faint rim, dark grey with
 * a light rim). It is Immich's trademark and only points to the service; nothing of Immich is rebuilt with it.
 *
 * Copied unchanged into frontend/src/vendor/neximmich/ by bauplaene/immich/tools/sync.py; changed only there.
 */
import { usePageDark } from '../nexui'

/** The five petals of Immich's windmill (viewBox 0 0 512 512), each with its colour. */
const PETALS: [string, string][] = [
  ['#fa2921', 'M238.8 155.5c33.5 29.7 60.5 61.5 77.9 91.5 29.9-53.4 49.8-116.9 50.1-157.3v-.8c0-59.8-59.7-83.1-111.1-83.1S144.6 29 144.6 88.8V92c28.7 12.8 62.6 35.6 94.2 63.5'],
  ['#ed79b5', 'M55.9 318.6c21-23.3 53.1-48.6 89.4-69.9 38.6-22.7 77.2-38.6 111.1-45.8-41.6-44.9-95.8-83.5-134.1-96.2-.3-.1-.5-.2-.7-.2-57-18.7-97.6 30.9-113.5 79.8S-4.1 299.1 52.8 317.6c.8.2 1.8.6 3.1 1'],
  ['#ffb400', 'M503.9 185.4C488 136.6 447.4 87 390.5 105.5c-.8.3-1.8.6-3.1 1-3.3 31.2-14.4 70.5-31.2 109.1-17.9 41.1-39.8 76.6-62.9 102.4 60 11.9 126.5 11.3 165.1-1 .3-.1.5-.2.7-.2 57-18.6 60.6-82.5 44.8-131.4'],
  ['#1e83f7', 'M205 366.3c-9.7-43.7-12.8-85.3-9.3-119.8-55.5 25.7-109 65.3-133 97.8-.2.2-.3.4-.5.6-35.2 48.4-.6 102.3 41 132.5s103.5 46.4 138.7-1.9c.5-.7 1.1-1.5 1.9-2.6-15.6-27.1-29.7-65.5-38.8-106.6'],
  ['#18c249', 'M448.8 341.9c-30.7 6.5-71.5 8.1-113.4 4-44.6-4.3-85.1-14.2-116.8-28.2 7.2 60.8 28.4 123.8 51.9 156.7.2.2.3.4.5.6 35.2 48.4 97.1 32.2 138.7 1.9 41.6-30.2 76.2-84.1 41-132.5-.5-.6-1.1-1.4-1.9-2.5'],
]

/** The neutral tile under the windmill, light and dark (the partners' marks: white, and a dark ground). */
const TILES = {
  light: { ground: '#ffffff', rim: '#000000', rimOpacity: 0.12 },
  dark: { ground: '#1d1d21', rim: '#ffffff', rimOpacity: 0.18 },
} as const

/** Immich's mark on the module's tile, 36 px like every mark of a card; `dark` overrides the page's own. */
export function ImmichMark({ dark, size = 36 }: { dark?: boolean; size?: number }) {
  const pageDark = usePageDark()
  const tile = TILES[(dark ?? pageDark) ? 'dark' : 'light']
  return (
    <svg
      viewBox="0 0 64 64"
      width={size}
      height={size}
      aria-hidden="true"
      focusable="false"
      data-part="immich-mark"
      data-theme={(dark ?? pageDark) ? 'dark' : 'light'}
      className="block shrink-0"
    >
      <rect x="2" y="2" width="60" height="60" rx="16" fill={tile.ground} />
      <rect x="2.75" y="2.75" width="58.5" height="58.5" rx="15.3" fill="none" stroke={tile.rim} strokeOpacity={tile.rimOpacity} strokeWidth="1.5" />
      <g transform="translate(12 12) scale(0.078125)">
        {PETALS.map(([colour, path]) => (
          <path key={colour} d={path} fill={colour} />
        ))}
      </g>
    </svg>
  )
}
