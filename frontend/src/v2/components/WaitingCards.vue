<script setup lang="ts">
// While a plan is being worked out, tell a short Kaifeng story (Design Spells #12, reworked 11-25).
// Stories live in data/kaifengStories.json, collected with sources (D17); legends are marked 相传.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'
import { KAIFENG_STORIES, type KaifengStory } from '../stories'
import { fallbackCover, mediaCoverPath } from '../coverFallback'
import { prefersReducedMotion } from '../effects'
import { travel } from '../store'
import type { CatalogItem } from '../types'


const DWELL_MS = 14000
const deck = ref<KaifengStory[]>(shuffle(KAIFENG_STORIES))
const places = ref(new Map<string, CatalogItem>())
const index = ref(0)
const direction = ref<'next' | 'prev'>('next')
const paused = ref(false)
const reduced = ref(true)
const story = computed(() => deck.value[index.value])
const place = computed(() => story.value?.place_item_id ? places.value.get(story.value.place_item_id) : undefined)
// Prefer the Song-style illustrations; fall back to the place's catalog photo.
const art = computed(() => {
  const row = story.value
  if (!row) return null
  if (row.food) return fallbackCover('food', row.food)
  if (!place.value) return null
  return fallbackCover('place', place.value.title) || mediaCoverPath(place.value.cover)
})

function shuffle<T>(rows: T[]) {
  const copy = [...rows]
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1))
    ;[copy[i], copy[j]] = [copy[j], copy[i]]
  }
  return copy
}
function step(delta: number) {
  if (!deck.value.length) return
  direction.value = delta > 0 ? 'next' : 'prev'
  index.value = (index.value + delta + deck.value.length) % deck.value.length
}
let swipeX: number | null = null
function swipeStart(event: PointerEvent) { swipeX = event.pointerType === 'mouse' ? null : event.clientX }
function swipeEnd(event: PointerEvent) {
  if (swipeX === null) return
  const dx = event.clientX - swipeX
  swipeX = null
  if (Math.abs(dx) > 48) step(dx < 0 ? 1 : -1)
}
let resumeTimer: ReturnType<typeof setTimeout> | undefined
function holdOnTouch() {
  paused.value = true
  clearTimeout(resumeTimer)
  resumeTimer = setTimeout(() => { paused.value = false }, 6000)
}

onMounted(async () => {
  reduced.value = prefersReducedMotion()
  try {
    const page = await travel.request<{ items: CatalogItem[] }>('/catalog?type=place&limit=60')
    places.value = new Map(page.items.map((item) => [item.item_id, item]))
  } catch {
    places.value = new Map()
  }
})
onBeforeUnmount(() => clearTimeout(resumeTimer))
</script>
<template>
  <section v-if="story" class="v2-panel v2-story" aria-label="等待时听个开封小故事" aria-roledescription="轮播"
    @pointerenter="paused = true" @pointerleave="paused = false" @focusin="paused = true" @focusout="paused = false"
    @touchstart.passive="holdOnTouch" @pointerdown="swipeStart" @pointerup="swipeEnd">
    <div class="v2-story-head">
      <h2>趁这会儿，听个开封小故事</h2>
      <span class="v2-story-count">{{ index + 1 }} / {{ deck.length }}</span>
    </div>
    <div class="v2-story-mount">
      <span v-if="!reduced" :key="story.id" class="v2-story-timer" aria-hidden="true"
        :style="{ animationDuration: `${DWELL_MS}ms`, animationPlayState: paused ? 'paused' : 'running' }"
        @animationend="step(1)" />
      <Transition :name="`v2-leaf-${direction}`" mode="out-in">
        <article :key="story.id" class="v2-story-leaf" :data-kind="story.kind" aria-live="polite">
          <div class="v2-story-art" :class="{ 'is-pattern': !art }" aria-hidden="true">
            <img v-if="art" :src="art" alt="" referrerpolicy="no-referrer" />
            <span v-else class="v2-story-art-title">{{ story.title }}</span>
          </div>
          <div class="v2-story-seal" :title="`朝代：${story.era}`">{{ story.era }}</div>
          <div class="v2-story-text">
            <p class="v2-story-tags">
              <span class="v2-story-kind">{{ story.kind }}</span>
              <span v-if="story.legend" class="v2-story-legend">相传</span>
            </p>
            <h3>{{ story.title }}</h3>
            <p class="v2-story-body" :class="{ 'has-dropcap': !/^[《「“‘（(]/.test(story.body) }">{{ story.body }}</p>
            <footer class="v2-story-foot">
              <small class="v2-story-source">出处：<template v-for="(source, i) in story.sources" :key="source.url"
                ><template v-if="i">、</template><a :href="source.url" target="_blank" rel="noopener noreferrer"
                >{{ source.name }}</a></template></small>
              <RouterLink v-if="place" class="v2-story-visit" :to="`/item/${place.item_id}`"
                >去看看{{ place.title }} →</RouterLink>
            </footer>
          </div>
        </article>
      </Transition>
    </div>
    <div class="v2-story-nav">
      <button class="v2-round-action" type="button" aria-label="上一个故事" @click="step(-1)">
        <ChevronLeft :size="18" aria-hidden="true" />
      </button>
      <button class="v2-round-action" type="button" aria-label="下一个故事" @click="step(1)">
        <ChevronRight :size="18" aria-hidden="true" />
      </button>
    </div>
  </section>
</template>
