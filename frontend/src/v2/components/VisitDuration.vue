<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { travel } from '../store'
import { MEAL_MINUTES } from '../requirements'
import type { VisitDuration } from '../types'

const props = defineProps<{ estimate?: VisitDuration | null; mealAdvice?: boolean; itemId?: string | null; adjust?: boolean; scheduled?: number;
  kind?: string; date?: string; suggestProjects?: boolean }>()
const showEstimated = computed(() => props.kind === 'session' && props.estimate?.basis !== 'session')
// 点按钮时已保存的时长，条件页据此判断别处是否改过；没存过记为 none。
const savedBase = computed(() => String(travel.state.requirements?.fields.visit_durations?.value?.[props.itemId || '']?.minutes ?? 'none'))
const basis = computed(() => {
  if (!props.estimate) return ''
  const { min, max, basis } = props.estimate
  if (props.estimate.capped) return '未选园内项目时的时长上限'
  if (basis === 'data') {
    const hourly = min % 60 === 0 && max % 60 === 0
    const divisor = hourly ? 60 : 1
    return `景区建议 ${min / divisor}${min === max ? '' : `–${max / divisor}`}${hourly ? ' 小时' : ' 分钟'}`
  }
  return { user: '你填写的时长', model_estimate: '小汴梁估计', meal_default: '用餐安排',
    type_default: showEstimated.value ? '按节目类型' : '默认值', session: '该场次起止时间',
    program_evidence: '参照同一节目', similar_programs: '参照同类节目', park_projects: '所选园内项目' }[basis]
})
</script>

<template>
  <p class="v2-visit-duration" data-testid="visit-duration">
    <template v-if="estimate">
      <template v-if="showEstimated">约 {{ estimate.minutes }} 分钟（估计：{{ basis }}）</template>
      <template v-else>{{ kind === 'session' ? '演出' : '停留' }}{{ ['user', 'session'].includes(estimate.basis) ? '' : '约' }} {{ estimate.minutes }} 分钟（依据：{{ basis }}）</template>
      <span v-if="scheduled !== undefined && scheduled !== estimate.minutes"> · 本次排入 {{ scheduled }} 分钟</span>
      <RouterLink v-if="adjust && itemId && kind !== 'session'" class="text-link"
        :to="{ path: '/trip/requirements', hash: '#visit_durations', query: { duration_item: itemId, duration_minutes: estimate.minutes } }"
      >调整</RouterLink>
      <small v-if="estimate.capped || showEstimated || ['model_estimate', 'meal_default', 'park_projects'].includes(estimate.basis)" class="v2-block">{{ estimate.explanation }}</small>
      <small v-if="showEstimated" class="v2-block">演出时长为估计值，以现场为准</small>
    </template>
    <template v-if="mealAdvice && adjust">
      <span class="v2-block">多人用餐建议留 75–90 分钟</span>
      <span v-if="itemId" class="v2-meal-presets">
        <RouterLink v-for="minutes in MEAL_MINUTES" :key="minutes" class="text-link"
          :to="{ path: '/trip/requirements', hash: '#visit_durations', query: { duration_item: itemId, duration_minutes: minutes, duration_preset: '1', duration_trip_id: travel.state.trip?.trip_id, duration_base: savedBase } }"
        >{{ minutes }} 分钟</RouterLink>
      </span>
      <RouterLink v-else class="text-link" to="/trip/requirements#meal_authorizations">调整用餐时段</RouterLink>
    </template>
    <RouterLink v-if="suggestProjects && itemId" class="v2-block text-link"
      :to="{ path: `/item/${encodeURIComponent(itemId)}`, query: date ? { date } : {}, hash: '#v2-program-heading' }"
    >选几个想看的演出或景点，我按项目帮你算时间</RouterLink>
  </p>
</template>

<style scoped>
.v2-visit-duration { overflow-wrap: anywhere; }
</style>
