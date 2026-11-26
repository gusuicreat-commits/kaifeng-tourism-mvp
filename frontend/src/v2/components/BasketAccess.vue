<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import Cover from './Cover.vue'
import { kiteSvg } from '../kite'
import { basketFeedback, basketItems, pendingBasketItem } from '../basketFeedback'
import type { BasketItem, Media } from '../types'

interface Flight {
  id: number
  item: BasketItem
  media?: Media
  path: string
  must?: boolean
}

const emit = defineEmits<{ navigate: [] }>()
const route = useRoute()
const target = ref<HTMLElement | null>(null)
const flights = ref<Flight[]>([])
const pulse = ref({ id: 0, kind: '' })
const badgePulse = ref(0)
const announcement = ref(0)
const count = computed(() => [...basketItems.value.keys()].filter((id) =>
  id !== pendingBasketItem.value && !flights.value.some((flight) => flight.item.item_id === id),
).length)
let flightId = 0
const KITE = kiteSvg(false)
let dismiss: ReturnType<typeof setTimeout> | undefined

function land(id: number) {
  const flight = flights.value.find((entry) => entry.id === id)
  flights.value = flights.value.filter((entry) => entry.id !== id)
  if (flight && basketItems.value.has(flight.item.item_id)) {
    pulse.value = { id: pulse.value.id + 1, kind: flight.must ? 'landed-must' : 'catch' }
    badgePulse.value++
  }
}

watch(() => route.path, () => { flights.value = [] })
watch(basketFeedback, (feedback) => {
  clearTimeout(dismiss)
  if (!feedback) return
  announcement.value++
  dismiss = setTimeout(() => { basketFeedback.value = null }, 2000)
  if (feedback.kind === 'error' || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  if (feedback.kind === 'duplicate') {
    pulse.value = { id: pulse.value.id + 1, kind: 'duplicate' }
    return
  }
  const origin = feedback.origin
  const destination = target.value?.getBoundingClientRect()
  const item = basketItems.value.get(feedback.itemId)
  if (!origin || !destination || !item) return
  const startX = origin.x + origin.width / 2
  const startY = origin.y + origin.height / 2
  if (startX < 0 || startX > window.innerWidth || startY < 0 || startY > window.innerHeight) return
  const endX = destination.x + destination.width / 2
  const endY = destination.y + destination.height / 2
  const bendX = (startX + endX) / 2 - Math.min(90, window.innerWidth * 0.16)
  const bendY = Math.max(0, endY - 64)
  flights.value.push({
    id: ++flightId, item, media: feedback.media, must: feedback.must,
    path: `path('M ${startX} ${startY} Q ${bendX} ${bendY} ${endX} ${endY}')`,
  })
}, { flush: 'sync' })

// The paper kite (effects.ts flyKite) drops into the basket: give it a little catch.
function catchKite() { pulse.value = { id: pulse.value.id + 1, kind: 'catch' } }
onMounted(() => window.addEventListener('v2-basket-catch', catchKite))
onBeforeUnmount(() => {
  clearTimeout(dismiss)
  if (dismiss) basketFeedback.value = null
  window.removeEventListener('v2-basket-catch', catchKite)
})
</script>

<template>
  <RouterLink to="/basket" class="v2-basket-link" @click="emit('navigate')" :aria-label="`旅行素材篮（${count} 项）`">
    <span ref="target" class="v2-basket-icon" aria-hidden="true">
      <!-- A woven bamboo basket with a red ribbon, drawn to match the paper kite. -->
      <svg :key="pulse.id" viewBox="0 0 28 28" width="26" height="26" class="v2-basket-art"
        :class="pulse.kind && `v2-basket-${pulse.kind}`">
        <path d="M6.5 12 C 7 3.5, 21 3.5, 21.5 12" fill="none" stroke="#7a4f27" stroke-width="1.7" stroke-linecap="round" />
        <path d="M18.6 6.2 l2.6 -1.6 l.2 2.4 z M18.6 6.2 l1 2.8 l-2.3 -.3 z" fill="#b23a2e" />
        <path d="M4.5 13 H23.5 L21.4 24 Q21.2 25 20.2 25 H7.8 Q6.8 25 6.6 24 Z" fill="#e6c78f" stroke="#7a4f27" stroke-width="1.2" stroke-linejoin="round" />
        <path d="M5.4 16.6 H22.6 M6 20.2 H22 M9 13 L9.8 25 M14 13 V25 M19 13 L18.2 25" stroke="#b07d3e" stroke-width=".9" fill="none" />
        <path d="M6.9 15 L9 13 M11 15 L13 13 M15 15 L17 13 M19 15 L21 13 M7.6 18.6 L9.6 16.6 M11.6 18.6 L13.6 16.6 M15.6 18.6 L17.6 16.6 M19.4 18.6 L21.4 16.6 M8.4 22.2 L10.4 20.2 M12.4 22.2 L14.4 20.2 M16.4 22.2 L18.4 20.2"
          stroke="#c89a5a" stroke-width=".7" fill="none" />
        <rect x="3.6" y="11.6" width="20.8" height="2.6" rx="1.3" fill="#c48a45" stroke="#7a4f27" stroke-width="1" />
      </svg>
    </span>
    <span :key="badgePulse" class="v2-basket-badge" :class="{ 'v2-basket-highlight': badgePulse > 0, 'v2-basket-empty': !count }"
      aria-hidden="true">{{ count }}</span>
  </RouterLink>
  <div v-for="flight in flights" :key="flight.id" class="v2-basket-flight" :class="{ 'v2-basket-flight-must': flight.must }"
    aria-hidden="true"
    :style="{ offsetPath: flight.path }" @animationend.self="land(flight.id)" @animationcancel.self="land(flight.id)">
    <!-- The item rides into the basket on a paper kite, its cover showing through a diamond window. -->
    <div class="v2-basket-kite">
      <span class="v2-basket-kite-art" v-html="KITE" />
      <span class="v2-basket-kite-window">
        <Cover :media="flight.media" :title="flight.item.title" :type="flight.item.item_type" eager />
      </span>
    </div>
  </div>
  <div class="v2-basket-feedback" aria-live="polite" aria-atomic="true">
    <p v-if="basketFeedback" :key="announcement"
      :class="basketFeedback.kind === 'error' ? 'v2-error' : 'v2-notice'">{{ basketFeedback.message }}</p>
  </div>
</template>
