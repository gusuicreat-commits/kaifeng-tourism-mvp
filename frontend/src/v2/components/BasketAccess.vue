<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ShoppingBasket } from 'lucide-vue-next'
import { useRoute } from 'vue-router'
import Cover from './Cover.vue'
import { basketFeedback, basketItems, pendingBasketItem } from '../basketFeedback'
import type { BasketItem, Media } from '../types'

interface Flight {
  id: number
  item: BasketItem
  media?: Media
  path: string
  must?: boolean
}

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
let dismiss: ReturnType<typeof setTimeout> | undefined

function land(id: number) {
  const flight = flights.value.find((entry) => entry.id === id)
  flights.value = flights.value.filter((entry) => entry.id !== id)
  if (flight && basketItems.value.has(flight.item.item_id)) {
    pulse.value = { id: pulse.value.id + 1, kind: flight.must ? 'landed-must' : 'landed' }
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

onBeforeUnmount(() => clearTimeout(dismiss))
</script>

<template>
  <RouterLink to="/basket" class="v2-basket-link" :aria-label="`旅行素材篮（${count} 项）`">
    <span ref="target" class="v2-basket-icon" aria-hidden="true">
      <ShoppingBasket :key="pulse.id" :size="18" :class="pulse.kind && `v2-basket-${pulse.kind}`" />
    </span>
    <span :key="badgePulse" class="v2-basket-badge" :class="{ 'v2-basket-highlight': badgePulse > 0 }"
      aria-hidden="true">{{ count }}</span>
  </RouterLink>
  <div v-for="flight in flights" :key="flight.id" class="v2-basket-flight" :class="{ 'v2-basket-flight-must': flight.must }"
    aria-hidden="true"
    :style="{ offsetPath: flight.path }" @animationend.self="land(flight.id)" @animationcancel.self="land(flight.id)">
    <Cover :media="flight.media" :title="flight.item.title" :type="flight.item.item_type" eager />
  </div>
  <div class="v2-basket-feedback" aria-live="polite" aria-atomic="true">
    <p v-if="basketFeedback" :key="announcement"
      :class="basketFeedback.kind === 'error' ? 'v2-error' : 'v2-notice'">{{ basketFeedback.message }}</p>
  </div>
</template>
