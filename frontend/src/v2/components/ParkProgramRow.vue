<script setup lang="ts">
import { computed } from 'vue'
import { MapPin } from 'lucide-vue-next'
import AddBasketButton from './AddBasketButton.vue'
import type { ParkProgram, ParkSession, Priority } from '../types'
import { timeOf } from '../utils'

const props = defineProps<{ program: ParkProgram; date: string; priority: Priority }>()
const first = computed(() => props.program.sessions[0])
const stages = computed(() => [...new Set(props.program.sessions.map(stage))])

function stage(session: ParkSession) {
  return session.stage_name || props.program.stage_name || '舞台待补'
}
function timing(session: ParkSession) {
  const text = clock(session)
  return session.schedule_basis === 'regular' ? `${text} · 常规场次` : text
}
function clock(session: ParkSession) {
  const start = timeOf(session.starts_at)
  if (session.ends_at) {
    const minutes = (Date.parse(session.ends_at) - Date.parse(session.starts_at)) / 60_000
    const tomorrow = session.ends_at.slice(0, 10) > session.business_date ? '（次日）' : ''
    const duration = minutes > 0 ? ` · ${Math.round(minutes)} 分钟` : ''
    return `${start} — ${timeOf(session.ends_at)}${tomorrow}${duration}`
  }
  return session.estimated_minutes
    ? `${start} · 约 ${session.estimated_minutes} 分钟（估计）`
    : `${start} · 结束时间待补`
}
</script>

<template>
  <article class="v2-related-card v2-park-program">
    <div>
      <h3><RouterLink class="text-link" :to="{ path: `/item/${program.item_id}`, query: { date } }">{{ program.name }}</RouterLink></h3>
      <p class="v2-related-meta"><MapPin :size="14" aria-hidden="true" /> {{ stages.join('、') || program.stage_name || '舞台待补' }}</p>
      <details v-if="first && program.sessions.length > 1" class="v2-program-times">
        <summary>{{ timeOf(first.starts_at) }} 起 {{ program.sessions.length }} 场</summary>
        <ul>
          <li v-for="session in program.sessions" :key="session.session_id">
            {{ timing(session) }}<template v-if="stages.length > 1"> · {{ stage(session) }}</template>
          </li>
        </ul>
      </details>
      <p v-else-if="first" class="v2-program-times">{{ timing(first) }}</p>
      <p v-if="program.sessions.some((session) => session.schedule_basis === 'regular')" class="v2-muted"
        data-testid="regular-show-note">{{ program.sessions.find((session) => session.schedule_note)?.schedule_note || '按常规场次安排，出发前核实' }}</p>
    </div>
    <AddBasketButton v-if="first" :item-id="program.item_id" :priority="priority"
      :accessible-name="program.name" />
  </article>
</template>
