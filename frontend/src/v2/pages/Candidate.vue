<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import Timeline from '../components/Timeline.vue'
import PlanDetails from '../components/PlanDetails.vue'
import { travel } from '../store'
import type { Job } from '../types'
const route = useRoute(),
  router = useRouter(),
  id = String(route.params.id)
const key = crypto.randomUUID(),
  base = ref<string | null>(null),
  progress = ref(0),
  ready = ref(false),
  submitting = ref(false)
const candidate = computed(() =>
  travel.state.candidate?.candidate_id === id ? travel.state.candidate : null,
)
const confirmable = computed(
  () =>
    ready.value &&
    candidate.value?.status === 'confirmable' &&
    candidate.value.is_current_input &&
    candidate.value.confirmable,
)
async function load() {
  await travel.loadCandidate(id)
  const job = await travel.request<Job>(`/planning-jobs/${candidate.value!.job_id}`)
  base.value = job.input.base_itinerary_version_id
  progress.value = job.input.progress_version
  ready.value = true
}
async function confirm() {
  if (submitting.value || !confirmable.value) return
  submitting.value = true
  try {
    await travel.confirmCandidate(candidate.value!, key, base.value, progress.value)
    await router.push('/trip/itinerary')
  } finally {
    submitting.value = false
  }
}
void load().catch((error) => {
  travel.state.error = error.message
})
</script>
<template>
  <div class="page v2-page v2-narrow">
    <div class="v2-heading">
      <div>
        <small>确认之前，先看这一程</small>
        <h1>方案预览</h1>
      </div>
      <RouterLink class="text-link" to="/trip/requirements">查看条件</RouterLink>
    </div>
    <template v-if="candidate"
      ><p>{{ candidate.day.date }}</p>
      <p v-if="!candidate.is_current_input" class="v2-error">条件已变化，此结果作废</p>
      <p v-else-if="candidate.status === 'draft'" class="v2-notice">这是草案，复核问题仍阻塞确认</p>
      <p v-else-if="candidate.status !== 'confirmable'" class="v2-notice">
        {{ candidate.status === 'confirmed' ? '此方案已确认' : '此方案已被替代' }}
      </p>
      <Timeline :activities="candidate.day.activities" :transfers="candidate.day.transfers" /><PlanDetails
        :plan="candidate"
        :activities="candidate.day.activities"
      />
      <div class="v2-map-placeholder">地图将在后续版本接入</div>
      <section class="v2-panel">
        <button
          v-if="confirmable"
          class="button primary"
          :disabled="travel.state.busy || submitting"
          @click="travel.run(confirm)"
        >
          {{ submitting ? '正在确认' : '确认这个方案' }}</button
        ><RouterLink
          v-if="candidate.status === 'confirmed'"
          class="button primary"
          to="/trip/itinerary"
          >查看正式行程</RouterLink
        >
        <p v-if="!confirmable && candidate.status !== 'confirmed'">
          当前方案不可确认，请查看阻塞原因或重新生成。
        </p>
      </section></template
    >
  </div>
</template>
