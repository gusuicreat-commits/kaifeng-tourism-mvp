// Small celebratory effects layered above the page. Every effect is decorative (aria-hidden), never blocks
// input for long, and is skipped entirely when the visitor prefers reduced motion.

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

const KITE_SVG = `<svg viewBox="0 0 60 104" width="60" height="104" aria-hidden="true">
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
  <rect x="23" y="27" width="14" height="14" rx="2" fill="#b23a2e" stroke="#fbefe0" stroke-width="1"/>
  <text x="30" y="38.2" text-anchor="middle" font-size="10" font-family="Songti SC, STSong, serif" fill="#fbefe0">汴</text>
</svg>`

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
  kite.innerHTML = KITE_SVG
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
export async function pressSeal(text = '已定'): Promise<() => void> {
  if (prefersReducedMotion() || typeof Element.prototype.animate !== 'function') return () => {}
  const overlay = layer('v2-fx-seal-layer')
  const seal = document.createElement('div')
  seal.className = 'v2-fx-seal'
  for (const char of text) {
    const span = document.createElement('span')
    span.textContent = char
    seal.append(span)
  }
  overlay.append(seal)
  overlay.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, fill: 'forwards' })
  await finished(seal.animate([
    { transform: 'scale(2.3) rotate(-16deg)', opacity: 0, filter: 'blur(3px)' },
    { transform: 'scale(.9) rotate(-5deg)', opacity: 1, filter: 'blur(0)', offset: 0.72 },
    { transform: 'scale(1) rotate(-6deg)', opacity: 1, filter: 'blur(0)' },
  ], { duration: 560, easing: 'cubic-bezier(.2,.9,.25,1)', fill: 'forwards' }))
  overlay.classList.add('v2-fx-seal-landed')
  await wait(420)
  return () => {
    void finished(overlay.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 460, fill: 'forwards' }))
      .then(() => overlay.remove())
  }
}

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
