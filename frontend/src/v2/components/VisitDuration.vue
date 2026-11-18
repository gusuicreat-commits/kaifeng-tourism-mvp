<script setup lang="ts">
import { computed } from 'vue'
import type { VisitDuration } from '../types'

const props = defineProps<{ estimate: VisitDuration; itemId?: string | null; adjust?: boolean; scheduled?: number }>()
const basis = computed(() => {
  const { min, max, basis } = props.estimate
  if (basis === 'data') {
    const hourly = min % 60 === 0 && max % 60 === 0
    const divisor = hourly ? 60 : 1
    return `景区建议 ${min / divisor}${min === max ? '' : `–${max / divisor}`}${hourly ? ' 小时' : ' 分钟'}`
  }
  return { user: '你填写的时长', model_estimate: '小汴梁估计', meal_default: '用餐安排', type_default: '默认值' }[basis]
})
</script>

<template>
  <p class="v2-visit-duration" data-testid="visit-duration">
    停留{{ estimate.basis === 'user' ? '' : '约' }} {{ estimate.minutes }} 分钟（依据：{{ basis }}）
    <span v-if="scheduled !== undefined && scheduled !== estimate.minutes"> · 本次排入 {{ scheduled }} 分钟</span>
    <RouterLink v-if="adjust && itemId" class="text-link"
      :to="{ path: '/trip/requirements', hash: '#visit_durations', query: { duration_item: itemId, duration_minutes: estimate.minutes } }"
    >调整</RouterLink>
    <small v-if="['model_estimate', 'meal_default'].includes(estimate.basis)" class="v2-block">{{ estimate.explanation }}</small>
  </p>
</template>

<style scoped>
.v2-visit-duration { overflow-wrap: anywhere; }
</style>
