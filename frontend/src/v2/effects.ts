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

/** The clicked button folds into a sealed letter and flies off toward the top of the screen (Design Spells #1). */
export async function sendLetter(from: Element | null | undefined) {
  if (prefersReducedMotion() || !from?.isConnected || typeof Element.prototype.animate !== 'function') return
  const rect = from.getBoundingClientRect()
  if (!rect.width || rect.bottom < 0 || rect.top > window.innerHeight) return
  const letter = layer('v2-fx-letter')
  letter.innerHTML = '<span class="v2-fx-letter-flap"></span><span class="v2-fx-letter-seal">汴</span>'
  const fromColor = getComputedStyle(from).backgroundColor || '#26352f'
  const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2
  const w = 58, h = 40
  const dx = Math.min(window.innerWidth - cx - w, 200), dy = cy + h + 40
  const box = (left: number, top: number, width: number, height: number) =>
    ({ left: `${left}px`, top: `${top}px`, width: `${width}px`, height: `${height}px` })
  const flight = letter.animate([
    { ...box(rect.left, rect.top, rect.width, rect.height), borderRadius: '8px', transform: 'none', opacity: 1,
      backgroundColor: fromColor },
    { ...box(cx - w / 2, cy - h / 2, w, h), borderRadius: '3px', transform: 'rotate(0deg)', opacity: 1,
      backgroundColor: '#f8f1e2', offset: 0.32 },
    { ...box(cx - w / 2, cy - h / 2, w, h), borderRadius: '3px', transform: 'translateY(4px) rotate(-6deg)', opacity: 1,
      backgroundColor: '#f8f1e2', offset: 0.45 },
    { ...box(cx - w / 2, cy - h / 2, w, h), borderRadius: '3px',
      transform: `translate(${dx}px, ${-dy}px) rotate(-28deg) scale(.45)`, opacity: 0, backgroundColor: '#f8f1e2' },
  ], { duration: 980, easing: 'cubic-bezier(.45,.05,.3,1)', fill: 'forwards' })
  await finished(flight)
  letter.remove()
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
