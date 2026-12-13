<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { finishOnboarding } from '../onboarding'

interface Step {
  // 按先后找第一个看得见的；都找不到就放在屏幕中间讲。
  target?: string[]
  title: string
  body: string
}

const steps: Step[] = [
  {
    title: '欢迎来到汴梁智游',
    body: '花半分钟看看怎么用：挑好想去的景点和美食，帮你排好 1 到 3 天的开封行程，出门后还能改剩下的安排。',
  },
  {
    target: ['nav[aria-label="主导航"]'],
    title: '四个主要页面',
    body: '「发现」挑景点、美食和演出；「行程」填出行条件、看排好的行程；「地图」在地图上看这趟行程；「我的」登录账号、看你的行程。',
  },
  {
    target: ['.catalog-card'],
    title: '挑喜欢的加进素材篮',
    body: '直接点卡片上的「加入素材篮」，就能记下想去的地方或想吃的美食。长按设为必去或必吃，点图片或标题看详情。',
  },
  {
    target: ['.v2-basket-link'],
    title: '整理素材篮',
    body: '挑好的都在这里，可以分必去、想去和候补，也能排先后。分好后点「确定此行兴趣点」，再点「填写出行条件」。',
  },
  {
    target: ['.home-banner-action a[href="/trip/arrange"]', 'nav[aria-label="主导航"] a[href="/trip/itinerary"]'],
    title: '开始排行程',
    body: '不想自己挑，就点「帮我安排」：说清日期、人数和出发地点，小汴梁先挑一组排得下的地点，满意就生成行程。确认后在「行程」里看。',
  },
  {
    target: ['.xiaobianliang-launcher'],
    title: '随时问小汴梁',
    body: '想问景点，或想一句话改需求、改行程，直接跟它说，比如“明天下午想去万岁山”。它改的内容要你点确认才算数。',
  },
]

const index = ref(0)
const step = computed(() => steps[index.value])
const last = computed(() => index.value === steps.length - 1)
const hole = ref<{ top: number; left: number; width: number; height: number } | null>(null)
const cardStyle = ref<Record<string, string>>({})
const card = ref<HTMLElement | null>(null)
const primary = ref<HTMLButtonElement | null>(null)
const HIGHLIGHT_PAD = 6
const GAP = 12
const MARGIN = 16
let waitTimer: ReturnType<typeof setTimeout> | undefined
let frame = 0

function visible(element: Element) {
  const rect = element.getBoundingClientRect()
  return rect.width > 0 && rect.height > 0
}

function usableHeight(target: Element) {
  const nav = document.querySelector('nav[aria-label="主导航"]')
  if (nav && !nav.contains(target) && getComputedStyle(nav).position === 'fixed' && visible(nav))
    return Math.min(window.innerHeight, nav.getBoundingClientRect().top)
  return window.innerHeight
}

function findTarget() {
  for (const selector of step.value.target ?? []) {
    const found = [...document.querySelectorAll(selector)].find(visible)
    if (!found) continue
    if (found.matches('.catalog-card') && card.value) {
      const needed = found.getBoundingClientRect().height + card.value.offsetHeight + GAP + 2 * (MARGIN + HIGHLIGHT_PAD)
      if (needed > usableHeight(found)) return found.querySelector('.v2-add-basket') ?? found
    }
    return found
  }
  return null
}

function place() {
  const target = findTarget()
  const box = card.value
  if (!box) return
  const width = window.innerWidth
  if (!target) {
    hole.value = null
    cardStyle.value = {}
    return
  }
  const height = usableHeight(target)
  if (target.matches('.catalog-card, .catalog-card .v2-add-basket')) {
    const { top, bottom } = target.getBoundingClientRect()
    const space = box.offsetHeight + GAP + MARGIN + HIGHLIGHT_PAD
    if (top < MARGIN || bottom > height - MARGIN || (top < space && height - bottom < space))
      window.scrollBy({ top: Math.floor(top - space), behavior: 'instant' })
  }
  const rect = target.getBoundingClientRect()
  const pad = HIGHLIGHT_PAD
  const top = Math.max(rect.top - pad, 4)
  const bottom = Math.min(rect.bottom + pad, height - 4)
  hole.value = { top, left: Math.max(rect.left - pad, 4), width: Math.min(rect.width + pad * 2, width - 8), height: bottom - top }
  const cardWidth = box.offsetWidth
  const cardHeight = box.offsetHeight
  let left = Math.min(Math.max(rect.left + rect.width / 2 - cardWidth / 2, MARGIN), width - cardWidth - MARGIN)
  let y: number
  // 先放在目标下方或上方；都放不下就放旁边；再不行贴屏幕底部。
  const besideY = Math.min(Math.max(rect.top, MARGIN), height - cardHeight - MARGIN)
  if (height - bottom - GAP >= cardHeight + MARGIN) y = bottom + GAP
  else if (top - GAP >= cardHeight + MARGIN) y = top - GAP - cardHeight
  else if (width - rect.right - GAP >= cardWidth + MARGIN) [left, y] = [rect.right + GAP, besideY]
  else if (rect.left - GAP >= cardWidth + MARGIN) [left, y] = [rect.left - GAP - cardWidth, besideY]
  else y = height - cardHeight - MARGIN
  cardStyle.value = { top: `${y}px`, left: `${left}px` }
}

function schedule() {
  cancelAnimationFrame(frame)
  frame = requestAnimationFrame(place)
}

// 目标还没渲染出来（首页卡片在加载）时等一会儿；等不到就把这一步放在屏幕中间讲。
async function show(waited = 0) {
  clearTimeout(waitTimer)
  await nextTick()
  const target = findTarget()
  if (step.value.target && !target && waited < 3000) {
    waitTimer = setTimeout(() => void show(waited + 200), 200)
  }
  if (target) {
    const rect = target.getBoundingClientRect()
    if (rect.top < 0 || rect.bottom > window.innerHeight) target.scrollIntoView({ block: 'center', behavior: 'instant' })
  }
  place()
  primary.value?.focus({ preventScroll: true })
}

function next() {
  if (last.value) finishOnboarding()
  else index.value++
}
function back() {
  if (index.value > 0) index.value--
}
function key(event: KeyboardEvent) {
  if (event.key === 'Escape') finishOnboarding()
  else if (event.key === 'Tab' && card.value) {
    const buttons = [...card.value.querySelectorAll('button')]
    const first = buttons[0]
    const end = buttons[buttons.length - 1]
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault()
      end.focus()
    } else if (!event.shiftKey && document.activeElement === end) {
      event.preventDefault()
      first.focus()
    }
  }
}

watch(index, () => void show())
onMounted(() => {
  window.addEventListener('resize', schedule)
  window.addEventListener('scroll', schedule, true)
  void show()
})
onBeforeUnmount(() => {
  clearTimeout(waitTimer)
  cancelAnimationFrame(frame)
  window.removeEventListener('resize', schedule)
  window.removeEventListener('scroll', schedule, true)
})
</script>

<template>
  <div class="v2-tour" @keydown="key">
    <div class="v2-tour-shade" :class="{ open: !hole }" aria-hidden="true"></div>
    <div
      v-if="hole"
      class="v2-tour-hole"
      aria-hidden="true"
      :style="{ top: `${hole.top}px`, left: `${hole.left}px`, width: `${hole.width}px`, height: `${hole.height}px` }"
    ></div>
    <section
      ref="card"
      class="v2-tour-card"
      :class="{ centered: !hole }"
      :style="cardStyle"
      role="dialog"
      aria-modal="true"
      aria-labelledby="v2-tour-title"
      aria-describedby="v2-tour-body"
    >
      <small class="v2-tour-count">{{ index + 1 }} / {{ steps.length }}</small>
      <h2 id="v2-tour-title">{{ step.title }}</h2>
      <p id="v2-tour-body">{{ step.body }}</p>
      <div class="v2-tour-actions">
        <button v-if="!last" type="button" class="v2-text-button" @click="finishOnboarding()">跳过</button>
        <span class="v2-tour-spacer"></span>
        <button v-if="index > 0" type="button" class="button" @click="back">上一步</button>
        <button ref="primary" type="button" class="button primary" @click="next">
          {{ last ? '完成引导' : '下一步' }}
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.v2-tour {
  position: fixed;
  inset: 0;
  z-index: 200;
}
.v2-tour-shade {
  position: absolute;
  inset: 0;
}
.v2-tour-shade.open {
  background: #1f2f2799;
}
.v2-tour-hole {
  position: fixed;
  border-radius: 14px;
  box-shadow: 0 0 0 9999px #1f2f2799, 0 0 0 3px #e9c98f inset;
  pointer-events: none;
  transition: top 0.25s ease, left 0.25s ease, width 0.25s ease, height 0.25s ease;
}
.v2-tour-card {
  position: fixed;
  width: min(360px, calc(100vw - 32px));
  padding: 20px 20px 16px;
  background: #fffcf6;
  border: 1px solid #dfd2bd;
  border-radius: 3px 20px 3px 20px;
  box-shadow: 0 18px 40px #2b1f1340;
  color: #253f35;
}
.v2-tour-card.centered {
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
}
.v2-tour-count {
  display: block;
  margin-bottom: 6px;
  color: #9a7a4f;
  letter-spacing: 1px;
}
.v2-tour-card h2 {
  margin-bottom: 8px;
  font-size: 20px;
}
.v2-tour-card p {
  margin-bottom: 16px;
  font-size: 14px;
  line-height: 1.75;
}
.v2-tour-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.v2-tour-spacer {
  flex: 1;
}
.v2-tour-actions .button {
  min-height: 40px;
  padding: 8px 16px;
}
.v2-tour-actions .v2-text-button {
  min-height: 40px;
  padding: 8px 4px;
  color: #7a857c;
}
@media (prefers-reduced-motion: reduce) {
  .v2-tour-hole {
    transition: none;
  }
}
</style>
