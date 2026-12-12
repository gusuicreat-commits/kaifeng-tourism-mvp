<script setup lang="ts">
import { RouterLink, useRouter } from 'vue-router'
import { basketItems } from '../basketFeedback'
import { travel } from '../store'
import type { FreeTimePeriod } from '../types'
import { localDate, minuteToClock, timeOf } from '../utils'

const props = defineProps<{ periods: FreeTimePeriod[]; date: string; canAdd?: boolean }>()
const router = useRouter()
// 已经过去的空闲时段不能再加；素材篮还有没确认的改动时先去确认（下面有入口），不能单点一项把别的改动一起生效。
function open(period: FreeTimePeriod) {
  if (travel.state.trip?.needs_interest_confirmation) return false
  // 自由活动日不排素材篮的目标，加了也排不进这天。
  if ((travel.state.requirements?.fields.free_days?.value as string[] | null)?.includes(props.date)) return false
  const today = localDate()
  return props.date > today || (props.date === today && minuteToClock(period.end) > timeOf(new Date().toISOString()))
}
// 一点就把推荐的地方加进这段空闲（希望在这段时间里开始），并按新的素材篮重新安排。
function addInto(period: FreeTimePeriod, itemId: string) {
  void travel.run(async () => {
    const result = await travel.adjustStop({ op: 'free_time', item_id: itemId, date: props.date,
      start: minuteToClock(period.start), end: minuteToClock(period.end) })
    if (result.job_id) await router.push(`/trip/jobs/${result.job_id}`)
  })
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
        <button v-if="canAdd && open(period) && !basketItems.has(item.item_id)" type="button" class="button" :disabled="travel.state.busy"
          @click="addInto(period, item.item_id)">加入并重新安排</button>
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
