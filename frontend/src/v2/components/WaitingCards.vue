<script setup lang="ts">
// While a plan is being worked out, leaf through places and dishes already in the catalog (Design Spells #12).
// Content comes straight from published catalog summaries; nothing here is new or unsourced.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'
import Cover from './Cover.vue'
import { fallbackCover, mediaCoverPath } from '../coverFallback'
import { prefersReducedMotion } from '../effects'
import { travel } from '../store'
import { TYPE_LABELS } from '../utils'
import type { CatalogItem } from '../types'

const cards = ref<CatalogItem[]>([])
const index = ref(0)
const direction = ref<'next' | 'prev'>('next')
const paused = ref(false)
let timer: ReturnType<typeof setInterval> | undefined
const card = computed(() => cards.value[index.value])

function shuffle<T>(rows: T[]) {
  const copy = [...rows]
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1))
    ;[copy[i], copy[j]] = [copy[j], copy[i]]
  }
  return copy
}
function step(delta: number) {
  if (!cards.value.length) return
  direction.value = delta > 0 ? 'next' : 'prev'
  index.value = (index.value + delta + cards.value.length) % cards.value.length
}
onMounted(async () => {
  try {
    const pages = await Promise.all(['place', 'food'].map((type) =>
      travel.request<{ items: CatalogItem[] }>(`/catalog?type=${type}&limit=40`)))
    cards.value = shuffle(pages.flatMap((page) => page.items).filter((item) =>
      item.summary && (mediaCoverPath(item.cover) || fallbackCover(item.item_type, item.title)))).slice(0, 16)
  } catch {
    cards.value = []
  }
  if (!prefersReducedMotion()) timer = setInterval(() => { if (!paused.value) step(1) }, 6500)
})
onBeforeUnmount(() => clearInterval(timer))
</script>
<template>
  <section v-if="card" class="v2-panel v2-waiting-cards" aria-label="等待时翻翻开封" aria-roledescription="轮播"
    @pointerenter="paused = true" @pointerleave="paused = false" @focusin="paused = true" @focusout="paused = false">
    <div class="v2-waiting-head">
      <h2>趁这会儿，翻翻开封</h2>
      <span class="v2-muted">{{ index + 1 }} / {{ cards.length }}</span>
    </div>
    <Transition :name="`v2-leaf-${direction}`" mode="out-in">
      <article :key="card.item_id" class="v2-waiting-card" aria-live="polite">
        <Cover :media="card.cover" :title="card.title" :type="card.item_type" />
        <div>
          <small>{{ TYPE_LABELS[card.item_type] }}</small>
          <h3>{{ card.title }}</h3>
          <p>{{ card.summary }}</p>
        </div>
      </article>
    </Transition>
    <div class="v2-waiting-nav">
      <button class="v2-round-action" type="button" aria-label="上一张" @click="step(-1)">
        <ChevronLeft :size="18" aria-hidden="true" />
      </button>
      <button class="v2-round-action" type="button" aria-label="下一张" @click="step(1)">
        <ChevronRight :size="18" aria-hidden="true" />
      </button>
    </div>
  </section>
</template>
