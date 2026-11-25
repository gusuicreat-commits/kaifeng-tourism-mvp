// The Song-style paper kite shared by the plan kite (effects.ts) and the add-to-basket flight.
// 60×104 box; the diamond's centre is at (30, 34) and the ribbon tail hangs below it.
const BODY = `<svg viewBox="0 0 60 104" width="60" height="104" aria-hidden="true">
  <g class="v2-fx-kite-tail">
    <path d="M30 70 C 24 78, 36 84, 30 92 S 26 100, 31 104" fill="none" stroke="#b23a2e" stroke-width="1.6"/>
    <path d="M30 79 l-6 -3 v6 z M30 79 l6 -3 v6 z" fill="#c99b5a"/>
    <path d="M29 91 l-6 -3 v6 z M29 91 l6 -3 v6 z" fill="#b23a2e"/>
    <path d="M31 101 l-5 -2.5 v5 z M31 101 l5 -2.5 v5 z" fill="#c99b5a"/>
  </g>
  <path d="M30 2 L56 34 L30 34 Z" fill="#f6ead2"/>
  <path d="M30 2 L4 34 L30 34 Z" fill="#c8402f"/>
  <path d="M4 34 L30 70 L30 34 Z" fill="#f6ead2"/>
  <path d="M56 34 L30 70 L30 34 Z" fill="#2f6b5a"/>
  <path d="M30 6 L52 34 L30 66 L8 34 Z" fill="none" stroke="#c99b5a" stroke-width=".8" stroke-dasharray="2 2"/>
  <path d="M30 2 L56 34 L30 70 L4 34 Z" fill="none" stroke="#5b3d22" stroke-width="1.4" stroke-linejoin="round"/>
  <path d="M30 2 V70 M4 34 Q30 26 56 34" fill="none" stroke="#5b3d22" stroke-width="1.1"/>
`
const EMBLEM = `  <rect x="23" y="27" width="14" height="14" rx="2" fill="#b23a2e" stroke="#fbefe0" stroke-width="1"/>
  <text x="30" y="38.2" text-anchor="middle" font-size="10" font-family="Songti SC, STSong, serif" fill="#fbefe0">汴</text>
`

/** With an emblem the kite carries a 汴 seal; without one its centre is left for a cover window. */
export function kiteSvg(emblem: boolean) {
  return `${BODY}${emblem ? EMBLEM : ''}</svg>`
}
