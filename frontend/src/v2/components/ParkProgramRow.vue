<script setup lang="ts">
import { computed } from 'vue'
import { MapPin } from 'lucide-vue-next'
import type { ParkProgram, ParkSession } from '../types'
import { timeOf } from '../utils'

const props = defineProps<{ program: ParkProgram; date: string; busy: boolean }>()
const emit = defineEmits<{ add: [itemId: string] }>()
const first = computed(() => props.program.sessions[0])
const stages = computed(() => [...new Set(props.program.sessions.map(stage))])

function stage(session: ParkSession) {
  return session.stage_name || props.program.stage_name || '舞台待补'
}
function timing(session: ParkSession) {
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
    </div>
    <button v-if="first" type="button" class="button" :disabled="busy"
      :aria-label="`加入素材篮：${program.name}`" @click="emit('add', program.item_id)">加入素材篮</button>
  </article>
</template>
