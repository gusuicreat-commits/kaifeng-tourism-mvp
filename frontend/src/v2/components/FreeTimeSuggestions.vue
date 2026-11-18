<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { travel } from '../store'
import type { FreeTimeItem, FreeTimePeriod } from '../types'
import { minuteToClock } from '../utils'

defineProps<{ periods: FreeTimePeriod[]; canAdd?: boolean }>()
const basket = computed(() => new Set(Object.values(travel.state.trip?.basket || {})
  .flatMap((group) => Object.values(group).flat().map((item) => item.item_id))))

function add(item: FreeTimeItem) {
  if (basket.value.has(item.item_id)) return
  void travel.run(() => travel.basketWrite(item.item_id, {
    priority: 'want', rank: null, expression: { channel: 'card', quote: '来自空闲建议' },
  }))
}

function duration(minutes: number) {
  const hours = Math.floor(minutes / 60)
  const remainder = minutes % 60
  return [hours ? `${hours} 小时` : '', remainder ? `${remainder} 分钟` : ''].filter(Boolean).join(' ')
}
</script>

<template>
  <section v-for="period in periods" :key="period.start" class="v2-notice free-time" data-testid="free-time-suggestions">
    <h3>可选 · 附近可以去</h3>
    <p>这天 {{ minuteToClock(period.start) }}–{{ minuteToClock(period.end) }} 有约 {{ duration(period.minutes) }} 空闲</p>
    <ul>
      <li v-for="item in period.items" :key="item.item_id">
        <strong>{{ item.title }}</strong>
        <p>{{ item.category_label }}<template v-if="item.venue && item.venue !== item.title"> · {{ item.venue }}</template>
          · 距{{ item.anchor }}直线 {{ item.distance_m }} 米</p>
        <p>开放 {{ minuteToClock(item.opening.start) }}–{{ minuteToClock(item.opening.end) }}<template v-if="item.opening.last_entry !== null">，最晚入场 {{ minuteToClock(item.opening.last_entry) }}</template>。{{ item.opening.note }}</p>
        <p>建议停留 {{ duration(item.visit_duration.minutes) }}。{{ item.visit_duration.explanation }}{{ item.supply_note }}</p>
        <p>{{ item.reason }}</p>
        <button v-if="canAdd" type="button" class="button" :disabled="travel.state.busy || basket.has(item.item_id)" @click="add(item)">
          {{ basket.has(item.item_id) ? '已在素材篮' : item.item_type === 'place' ? '加入想去' : '加入想吃' }}
        </button>
      </li>
    </ul>
  </section>
  <p v-if="canAdd && periods.length && travel.state.trip?.needs_interest_confirmation" class="v2-notice">
    素材有变化，确认兴趣后重新生成。<RouterLink class="button" to="/basket">去确认兴趣</RouterLink>
  </p>
</template>

<style scoped>
.free-time { min-width: 0; margin-top: 1rem; overflow-wrap: anywhere; }
.free-time ul { display: grid; gap: 0.75rem; list-style: none; margin: 0; padding: 0; }
.free-time li { min-width: 0; }
.free-time p { margin-block: 0.35rem; }
</style>
