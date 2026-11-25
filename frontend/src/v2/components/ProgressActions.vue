<script setup lang="ts">
import { ref } from 'vue'
import { releaseLanterns } from '../effects'
import { travel } from '../store'
import type { Activity } from '../types'
const props = defineProps<{ activity: Activity; enabled: boolean }>()
const correction = ref(false),
  corrected = ref('void')
const actions: Record<string, string> = {
  arrived: '到达',
  started: '开始',
  completed: '完成',
  skipped: '跳过',
}
const allowed: Record<string, string[]> = {
  pending: ['arrived', 'started', 'completed', 'skipped'],
  arrived: ['started', 'completed', 'skipped'],
  in_progress: ['completed', 'skipped'],
}
// Lanterns go up only on the step that finishes the trip: every tracked stop is done or skipped, at least one done.
function tripDone() {
  const tracked = (travel.state.itinerary?.days || []).flatMap((day) => day.activities || [])
    .filter((activity) => activity.progress)
  return tracked.length > 0 && tracked.some((activity) => activity.progress!.state === 'completed')
    && tracked.every((activity) => ['completed', 'skipped'].includes(activity.progress!.state))
}
function record(kind: string) {
  const before = tripDone()
  void travel.run(async () => {
    await travel.recordProgress(props.activity.activity_id, kind)
    if (!before && tripDone()) releaseLanterns()
  })
}
async function correct() {
  await travel.recordProgress(props.activity.activity_id, 'correction', {
    corrects_event_id: props.activity.progress!.last_event_id,
    corrected_kind: corrected.value,
  })
  correction.value = false
}
</script>
<template>
  <div v-if="enabled" class="v2-progress-actions">
    <div class="v2-inline">
      <button
        v-for="kind in allowed[activity.progress?.state || 'pending'] || []"
        :key="kind"
        class="button"
        :disabled="travel.state.busy"
        @click="record(kind)"
      >
        {{ actions[kind] }}</button
      ><button
        v-if="activity.progress?.last_event_id"
        class="text-link"
        :disabled="travel.state.busy"
        @click="correction = !correction"
      >
        更正上一条
      </button>
    </div>
    <div v-if="correction" class="v2-correction">
      <label
        >更正为<select v-model="corrected" :aria-label="`${activity.title}更正为`">
          <option value="void">撤销此条记录</option>
          <option v-for="[value, label] in Object.entries(actions)" :key="value" :value="value">
            {{ label }}
          </option>
        </select></label
      ><button class="button" :disabled="travel.state.busy" @click="travel.run(correct)">
        保存更正
      </button>
    </div>
  </div>
</template>
