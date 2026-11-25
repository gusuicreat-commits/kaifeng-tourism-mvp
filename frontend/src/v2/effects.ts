// Small celebratory effects layered above the page. Every effect is decorative (aria-hidden), never blocks
// input for long, and is skipped entirely when the visitor prefers reduced motion.

import { kiteSvg } from './kite'

export function prefersReducedMotion() {
  return typeof window === 'undefined' || !window.matchMedia
    || window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

function layer(className: string) {
  const element = document.createElement('div')
  element.className = `v2-fx ${className}`
  element.setAttribute('aria-hidden', 'true')
  document.body.append(element)
  return element
}

async function finished(animation: Animation) {
  try { await animation.finished } catch { /* cancelled when the page goes away */ }
}

/** Where the basket icon sits, so things can fly into it. */
function basketTarget() {
  const icon = document.querySelector('.v2-basket-icon')
  const rect = icon?.getBoundingClientRect()
  if (!rect || !rect.width || rect.bottom < 0 || rect.top > window.innerHeight) return null
  return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
}

/**
 * The clicked button folds into a Song-style paper kite that sways up into the basket (Design Spells #1).
 * Resolves once the kite has dropped into the basket.
 */
export interface KiteOrigin { rect: DOMRect; color: string }
/** Record where the clicked button is now; it may be replaced by the time the kite takes off. */
export function kiteOrigin(from: Element | null | undefined): KiteOrigin | null {
  if (!from?.isConnected) return null
  return { rect: from.getBoundingClientRect(), color: getComputedStyle(from).backgroundColor || '#26352f' }
}
export async function flyKite(from: Element | KiteOrigin | null | undefined) {
  if (prefersReducedMotion() || typeof Element.prototype.animate !== 'function') return
  const origin = from instanceof Element ? kiteOrigin(from) : from
  if (!origin) return
  const { rect } = origin
  if (!rect.width || rect.bottom < 0 || rect.top > window.innerHeight) return
  const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2
  // 1. the button collapses into a point
  const ghost = layer('v2-fx-kite-ghost')
  Object.assign(ghost.style, { left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px`,
    height: `${rect.height}px`, background: origin.color })
  void finished(ghost.animate([
    { transform: 'none', opacity: 1, borderRadius: '8px' },
    { transform: `scale(${30 / rect.width}, ${30 / rect.height}) rotate(45deg)`, opacity: 0, borderRadius: '4px' },
  ], { duration: 260, easing: 'cubic-bezier(.5,0,.6,1)', fill: 'forwards' })).then(() => ghost.remove())
  // 2. the kite unfolds there and sways along an arc into the basket
  const kite = layer('v2-fx-kite')
  kite.innerHTML = kiteSvg(true)
  const target = basketTarget() ?? { x: window.innerWidth - 30, y: -60 }
  const w = 60, anchorY = 34 // the kite's centre of the diamond within the 60×104 box
  // Climb from the lower left on a bow that stays on screen, hover just above the basket, then drop in.
  const hover = { x: target.x - 4, y: Math.max(target.y - 16, 30) }
  const peakX = Math.max(48, Math.min(cx, hover.x) - Math.min(90, window.innerWidth * 0.18))
  const peakY = Math.max(90, Math.min(cy - 40, (cy + hover.y) / 2))
  const frames: Keyframe[] = []
  const steps = 16
  for (let i = 0; i <= steps; i++) {
    const t = i / steps
    const x = (1 - t) ** 2 * cx + 2 * (1 - t) * t * peakX + t ** 2 * hover.x
    const y = (1 - t) ** 2 * cy + 2 * (1 - t) * t * peakY + t ** 2 * hover.y
    const scale = i === 0 ? 0.35 : t < 0.12 ? 1.25 : 1.25 - (t - 0.12) * 0.8
    const sway = Math.sin(t * Math.PI * 3) * 12 * (1 - t * 0.6)
    frames.push({ transform: `translate(${x - w / 2}px, ${y - anchorY}px) rotate(${sway}deg) scale(${scale})`,
      opacity: 1, offset: t * 0.84 })
  }
  frames.push({ transform: `translate(${target.x - w / 2}px, ${target.y + 4 - anchorY}px) rotate(0deg) scale(.24)`,
    opacity: 0, offset: 1 })
  await finished(kite.animate(frames, { duration: 1300, easing: 'linear', fill: 'forwards' }))
  kite.remove()
  window.dispatchEvent(new CustomEvent('v2-basket-catch'))
}

/**
 * A vermilion seal reading 已定 is pressed onto the page (Design Spells #2). Resolves once the seal has landed;
 * call the returned function after navigating to lift the overlay.
 */
export async function pressSeal(text = '已定', caption = ''): Promise<() => void> {
  if (prefersReducedMotion() || typeof Element.prototype.animate !== 'function') return () => {}
  const overlay = layer('v2-fx-seal-layer')
  overlay.innerHTML = `
    <div class="v2-fx-seal-paper">
      <p class="v2-fx-seal-head">汴梁游记 · 行程</p>
      ${caption ? `<p class="v2-fx-seal-caption"></p>` : ''}
      <div class="v2-fx-seal-spot">
        <span class="v2-fx-seal-shadow"></span>
        ${sealImprint(text)}
        ${[...Array(7)].map((_, i) => `<i class="v2-fx-seal-ink" style="--s:${3 + (i % 3)}px"></i>`).join('')}
        <span class="v2-fx-seal-stamp">${STAMP_SVG}</span>
      </div>
    </div>`
  const caption_ = overlay.querySelector<HTMLElement>('.v2-fx-seal-caption')
  if (caption_) caption_.textContent = caption
  const paper = overlay.querySelector<HTMLElement>('.v2-fx-seal-paper')!
  const stamp = overlay.querySelector<HTMLElement>('.v2-fx-seal-stamp')!
  const shadow = overlay.querySelector<HTMLElement>('.v2-fx-seal-shadow')!
  const imprint = overlay.querySelector<HTMLElement>('.v2-fx-seal')!
  const inks = [...overlay.querySelectorAll<HTMLElement>('.v2-fx-seal-ink')]

  overlay.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, fill: 'forwards' })
  paper.animate([{ opacity: 0, transform: 'translateY(14px)' }, { opacity: 1, transform: 'none' }],
    { duration: 320, easing: 'cubic-bezier(.2,.8,.3,1)', fill: 'forwards' })
  // the seal falls, picking up speed; its shadow gathers under it
  const fall = 420
  shadow.animate([{ opacity: 0, transform: 'scale(1.7)', filter: 'blur(10px)' },
    { opacity: .42, transform: 'scale(1)', filter: 'blur(3px)' }], { duration: fall, delay: 240, easing: 'ease-in', fill: 'forwards' })
  await finished(stamp.animate([
    { transform: 'translateY(-300px) rotate(-9deg)', opacity: 0 },
    { opacity: 1, offset: .3 },
    { transform: 'translateY(0) rotate(-6deg)', opacity: 1 },
  ], { duration: fall, delay: 240, easing: 'cubic-bezier(.55,0,.9,.4)', fill: 'forwards' }))
  // contact: the seal squashes, the paper gives a little, ink flecks out from the edge
  imprint.style.opacity = '1'
  paper.animate([{ transform: 'none' }, { transform: 'translateY(2px) scale(.996)' }, { transform: 'none' }],
    { duration: 220, easing: 'ease-out' })
  inks.forEach((ink, i) => {
    const angle = i * 51 + 18, reach = 70 + (i % 3) * 9
    ink.animate([{ transform: `rotate(${angle}deg) translateX(46px) scale(0)`, opacity: 0 },
      { transform: `rotate(${angle}deg) translateX(${reach}px) scale(1)`, opacity: .85 }],
    { duration: 260, easing: 'cubic-bezier(.2,.8,.3,1)', fill: 'forwards' })
  })
  await finished(stamp.animate([
    { transform: 'rotate(-6deg)' }, { transform: 'rotate(-6deg) translateY(4px) scale(1.03, .95)', offset: .45 }, { transform: 'rotate(-6deg)' },
  ], { duration: 200, easing: 'ease-out' }))
  await wait(90)
  // lift away: the fresh imprint is revealed as the seal leaves
  shadow.animate([{ opacity: .42 }, { opacity: 0, transform: 'scale(1.5)' }], { duration: 360, fill: 'forwards' })
  imprint.animate([{ filter: 'saturate(1.5) brightness(.92)' }, { filter: 'none' }], { duration: 700, easing: 'ease-out' })
  await finished(stamp.animate([
    { transform: 'rotate(-6deg)', opacity: 1 },
    { transform: 'translateY(-36px) rotate(-2deg)', opacity: 1, offset: .35 },
    { transform: 'translate(40px, -320px) rotate(14deg)', opacity: 0 },
  ], { duration: 480, easing: 'cubic-bezier(.3,.1,.5,1)', fill: 'forwards' }))
  overlay.classList.add('v2-fx-seal-landed')
  await wait(440)
  return () => {
    void finished(overlay.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 460, fill: 'forwards' }))
      .then(() => overlay.remove())
  }
}

/** The vermilion imprint: double border, characters read top to bottom, a little ink wear. */
function sealImprint(text: string) {
  const chars = [...text].slice(0, 2)
  const glyphs = chars.map((char, index) =>
    `<text x="56" y="${chars.length > 1 ? 58 + index * 52 : 84}" text-anchor="middle">${char}</text>`).join('')
  return `<svg class="v2-fx-seal" viewBox="0 0 112 132" aria-hidden="true">
    <defs><filter id="v2-fx-seal-worn" x="-5%" y="-5%" width="110%" height="110%">
      <feTurbulence type="fractalNoise" baseFrequency=".32" numOctaves="2" seed="5" result="n"/>
      <feColorMatrix in="n" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 -16 11.4" result="m"/>
      <feComposite in="SourceGraphic" in2="m" operator="in" result="c"/>
      <feTurbulence type="fractalNoise" baseFrequency=".04" numOctaves="1" seed="9" result="w"/>
      <feDisplacementMap in="c" in2="w" scale="2.2"/>
    </filter></defs>
    <g filter="url(#v2-fx-seal-worn)" fill="#b23a2e">
      <rect x="3" y="3" width="106" height="126" rx="5" fill="none" stroke="#b23a2e" stroke-width="5"/>
      <rect x="11" y="11" width="90" height="110" rx="2" fill="none" stroke="#b23a2e" stroke-width="1.6"/>
      <g font-family="STKaiti, Kaiti SC, Songti SC, serif" font-weight="700" font-size="48">${glyphs}</g>
    </g>
  </svg>`
}

/** A tianhuang-stone seal seen from the side: round knob with a red cord and tassel, inked face below. */
const STAMP_SVG = `<svg viewBox="0 0 120 190" aria-hidden="true">
  <defs>
    <linearGradient id="v2-fx-stone" x1="0" x2="1">
      <stop offset="0" stop-color="#f0d9a4"/><stop offset=".35" stop-color="#d9b36c"/>
      <stop offset=".75" stop-color="#b98a45"/><stop offset="1" stop-color="#8c6430"/>
    </linearGradient>
    <radialGradient id="v2-fx-knob" cx=".35" cy=".3" r=".8">
      <stop offset="0" stop-color="#f6e3b5"/><stop offset=".6" stop-color="#c99a52"/><stop offset="1" stop-color="#8c6430"/>
    </radialGradient>
  </defs>
  <path d="M60 14 C44 14 36 26 36 38 C36 46 41 50 46 52 L74 52 C79 50 84 46 84 38 C84 26 76 14 60 14Z" fill="url(#v2-fx-knob)"/>
  <ellipse cx="60" cy="33" rx="5" ry="4" fill="#6e4b22" opacity=".55"/>
  <path d="M64 33 C82 30 92 44 88 62 C86 72 84 80 86 88" fill="none" stroke="#b23a2e" stroke-width="2.4" stroke-linecap="round"/>
  <g stroke="#b23a2e" stroke-width="1.3" stroke-linecap="round"><path d="M86 88 L83 112"/><path d="M86 88 L86 114"/><path d="M86 88 L89 112"/></g>
  <rect x="82.5" y="85" width="7" height="6" rx="2" fill="#8f2a21"/>
  <rect x="44" y="50" width="32" height="10" rx="2" fill="#b98a45"/>
  <rect x="14" y="58" width="92" height="116" rx="5" fill="url(#v2-fx-stone)"/>
  <rect x="14" y="58" width="92" height="7" rx="3" fill="#fbe9bd" opacity=".55"/>
  <path d="M30 70 C40 96 26 120 38 150 M72 64 C66 92 80 112 70 168" fill="none" stroke="#fff4d6" stroke-width="1.2" opacity=".35"/>
  <path d="M14 63 Q14 58 19 58 L26 58 L26 174 L19 174 Q14 174 14 169Z" fill="#fff6dc" opacity=".22"/>
  <rect x="14" y="168" width="92" height="10" rx="3" fill="#a8322a"/>
  <rect x="14" y="168" width="92" height="3" fill="#7d2018" opacity=".5"/>
</svg>`

/** Sky lanterns drift up when the last stop of the trip is done (Design Spells #3). */
export function releaseLanterns(message = '这趟汴梁之行，圆满了') {
  if (typeof document === 'undefined') return
  const reduced = prefersReducedMotion()
  const overlay = layer('v2-fx-lanterns')
  const note = document.createElement('p')
  note.className = 'v2-fx-lantern-note'
  note.textContent = message
  overlay.append(note)
  if (!reduced) {
    for (let index = 0; index < 9; index++) {
      const lantern = document.createElement('span')
      lantern.className = 'v2-fx-lantern'
      const size = 22 + Math.round(Math.random() * 24)
      lantern.style.setProperty('--size', `${size}px`)
      lantern.style.setProperty('--x', `${6 + Math.random() * 86}%`)
      lantern.style.setProperty('--drift', `${Math.round((Math.random() - 0.5) * 120)}px`)
      lantern.style.setProperty('--delay', `${(Math.random() * 1.6).toFixed(2)}s`)
      lantern.style.setProperty('--duration', `${(5 + Math.random() * 2.5).toFixed(2)}s`)
      overlay.append(lantern)
    }
  }
  const remove = () => overlay.remove()
  overlay.addEventListener('click', remove)
  setTimeout(remove, reduced ? 2600 : 8200)
}

/** A few petals drift from the brand mark on hover (Design Spells #15). */
let lastPetals = 0
export function scatterPetals(from: Element | null | undefined) {
  if (prefersReducedMotion() || !from?.isConnected) return
  const now = Date.now()
  if (now - lastPetals < 1400) return
  lastPetals = now
  const rect = from.getBoundingClientRect()
  const field = layer('v2-fx-petals')
  for (let index = 0; index < 7; index++) {
    const petal = document.createElement('span')
    petal.className = 'v2-fx-petal'
    petal.style.left = `${rect.left + rect.width * (0.2 + Math.random() * 0.6)}px`
    petal.style.top = `${rect.top + rect.height * 0.4}px`
    petal.style.setProperty('--fall', `${70 + Math.random() * 90}px`)
    petal.style.setProperty('--sway', `${Math.round(30 + Math.random() * 70)}px`)
    petal.style.setProperty('--spin', `${Math.round(120 + Math.random() * 300)}deg`)
    petal.style.setProperty('--delay', `${(Math.random() * 0.35).toFixed(2)}s`)
    field.append(petal)
  }
  setTimeout(() => field.remove(), 2600)
}
