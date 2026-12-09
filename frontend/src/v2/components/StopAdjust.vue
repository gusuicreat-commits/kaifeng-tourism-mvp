<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { SlidersHorizontal } from 'lucide-vue-next'
import { travel, type StopAdjustOp } from '../store'
import type { Activity } from '../types'

// 方案微调一期（对话理解总纲第 12 节）：删掉、挪天、停留时长、改时段，都交给后端同一个调整入口，点了就重排。
const props = defineProps<{ activity: Activity; dates: string[]; stage: 'candidate' | 'itinerary' }>()
const router = useRouter()
const open = ref(false)
const confirmRemove = ref(false)
const minutes = ref(Math.max(10, Math.round((props.activity.end - props.activity.start) / 10) * 10))
const moveTo = ref('')
const otherDates = computed(() =>
  props.dates.map((date, index) => ({ date, label: `第${index + 1}天（${Number(date.slice(5, 7))}月${Number(date.slice(8))}日）` }))
    .filter((row) => row.date !== props.activity.date),
)
const periods = [
  { value: 'morning', label: '上午' },
  { value: 'afternoon', label: '下午' },
  { value: 'evening', label: '晚上' },
] as const
const isSession = computed(() => props.activity.kind === 'session')
const note = computed(() => props.stage === 'candidate'
  ? '改动后会重新安排整份方案，其他安排也可能跟着变化，生成后可以先看再确认。'
  : '改动后只重新安排受影响的那几天，生成调整方案后请确认。')

function submit(op: StopAdjustOp, extra: { date?: string; minutes?: number; period?: 'morning' | 'afternoon' | 'evening' } = {}) {
  void travel.run(async () => {
    // 在篮子里的店吃篮子里的菜时，这一站同时算几项：删掉、挪天要一起处理（总纲第 6 节）。
    const companions = (props.activity.satisfies_items || []).filter((item) => item !== props.activity.item_id)
    const together = (op === 'remove' || op === 'move_day') && companions.length ? { with_item_ids: companions } : {}
    const result = await travel.adjustStop({ op, item_id: props.activity.item_id!, ...together, ...extra })
    open.value = confirmRemove.value = false
    if (result.job_id) await router.push(`/trip/jobs/${result.job_id}`)
  })
}
</script>

<template>
  <div class="v2-stop-adjust" data-testid="stop-adjust">
    <button type="button" class="v2-stop-adjust-toggle" :aria-expanded="open" :disabled="travel.state.busy"
      @click="open = !open; confirmRemove = false">
      <SlidersHorizontal :size="14" aria-hidden="true" /> 调整这一站
    </button>
    <div v-if="open" class="v2-stop-adjust-panel">
      <p class="v2-stop-adjust-note">{{ note }}</p>
      <div v-if="!isSession" class="v2-stop-adjust-row" role="group" aria-label="改到哪个时段">
        <span>改到</span>
        <button v-for="period in periods" :key="period.value" type="button" class="button" :disabled="travel.state.busy"
          @click="submit('period', { period: period.value, date: activity.date })">{{ period.label }}</button>
      </div>
      <form v-if="!isSession" class="v2-stop-adjust-row" @submit.prevent="submit('duration', { minutes })">
        <label>停留 <input v-model.number="minutes" type="number" min="10" max="600" step="10" inputmode="numeric"
          aria-label="停留分钟数" /> 分钟</label>
        <button type="submit" class="button" :disabled="travel.state.busy || !(minutes >= 10 && minutes <= 600)">改时长</button>
      </form>
      <form v-if="otherDates.length" class="v2-stop-adjust-row" @submit.prevent="moveTo && submit('move_day', { date: moveTo })">
        <label>挪到 <select v-model="moveTo" aria-label="挪到哪一天">
          <option value="" disabled>选一天</option>
          <option v-for="row in otherDates" :key="row.date" :value="row.date">{{ row.label }}</option>
        </select></label>
        <button type="submit" class="button" :disabled="travel.state.busy || !moveTo">挪过去</button>
      </form>
      <div class="v2-stop-adjust-row">
        <button v-if="!confirmRemove" type="button" class="button" :disabled="travel.state.busy" @click="confirmRemove = true">
          删掉这一站
        </button>
        <template v-else>
          <span>从素材篮移除「{{ activity.title }}」并重新安排？</span>
          <button type="button" class="button primary" :disabled="travel.state.busy" @click="submit('remove')">确认删掉</button>
          <button type="button" class="button" @click="confirmRemove = false">取消</button>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.v2-stop-adjust { margin-top: 8px; }
.v2-stop-adjust-toggle {
  display: inline-flex; align-items: center; gap: 4px; padding: 4px 0; border: 0; background: none;
  color: var(--accent, var(--ink)); font-size: 13px; cursor: pointer;
}
.v2-stop-adjust-panel { display: grid; gap: 8px; margin-top: 6px; padding: 10px; border: 1px solid var(--line); border-radius: 10px; }
.v2-stop-adjust-note { margin: 0; font-size: 12px; color: var(--ink-soft); }
.v2-stop-adjust-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 14px; }
.v2-stop-adjust-row .button { min-height: 36px; padding: 4px 12px; }
.v2-stop-adjust-row input { width: 5.5em; }
.v2-stop-adjust-row select, .v2-stop-adjust-row input { min-height: 36px; }
</style>
