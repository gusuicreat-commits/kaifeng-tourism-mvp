<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import PlanDays from '../components/PlanDays.vue'
import ExpenseEntry from '../components/ExpenseEntry.vue'
import PlanDetails from '../components/PlanDetails.vue'
import ProgressActions from '../components/ProgressActions.vue'
import { travel } from '../store'
import { planDays } from '../tripDetails'
const version = ref(''),
  ready = ref(false)
const itinerary = computed(() => travel.state.itinerary)
const days = computed(() => itinerary.value ? planDays(itinerary.value) : [])
const activities = computed(() => days.value.flatMap((day) => day.activities))
const current = computed(
  () => itinerary.value?.itinerary_version_id === travel.state.trip?.current_itinerary_version_id,
)
const lifecycleLabels: Record<string, string> = {
  confirmed: '待出发',
  in_progress: '旅行中',
  finished: '旅行已结束',
}
function changeLifecycle(action: 'start' | 'finish') {
  void travel.run(() => travel.lifecycle(action))
}
async function load() {
  await travel.ensureTrip()
  await travel.refresh()
  if (travel.state.trip?.current_itinerary_version_id) await travel.loadItinerary()
  ready.value = true
}
watch(version, (value) => {
  void travel.run(() => travel.loadItinerary(value ? Number(value) : undefined))
})
void load().catch((error) => {
  travel.state.error = error.message
})
</script>
<template>
  <div class="page v2-page v2-narrow">
    <div class="v2-heading">
      <div>
        <small>此行的脚步，逐一留存</small>
        <h1>我的行程</h1>
      </div>
      <RouterLink class="text-link" to="/trip/requirements">出行条件</RouterLink>
    </div>
    <template v-if="itinerary"
      ><section class="v2-panel">
        <div class="v2-heading">
          <h2>版本 {{ itinerary.version_no }}</h2>
          <span class="pill">{{ lifecycleLabels[itinerary.lifecycle] }}</span>
        </div>
        <p>{{ itinerary.date }} · {{ current ? '当前正式版本' : '历史版本（仅查看）' }}</p>
        <label
          >版本历史<select v-model="version" aria-label="版本历史">
            <option value="">当前版本</option>
            <option
              v-for="item in itinerary.versions"
              :key="item.version_no"
              :value="String(item.version_no)"
            >
              版本 {{ item.version_no }}
            </option>
          </select></label
        ><button
          v-if="current && itinerary.lifecycle === 'confirmed'"
          class="button primary"
          :disabled="travel.state.busy"
          @click="changeLifecycle('start')"
        >
          出发</button
        ><button
          v-if="current && itinerary.lifecycle === 'in_progress'"
          class="button"
          :disabled="travel.state.busy"
          @click="changeLifecycle('finish')"
        >
          结束旅行
        </button>
      </section>
      <PlanDays
        :days="days"
        :weather="itinerary.weather"
        :affected="itinerary.affected"
        ><template #default="{ activity }"
          ><ProgressActions
            :activity="activity"
            :enabled="!!current && itinerary!.lifecycle === 'in_progress'" /></template
      ></PlanDays>
      <div class="v2-map-placeholder">地图将在后续版本接入</div>
      <PlanDetails :plan="itinerary" :activities="activities" :historical="!current" />
      <ExpenseEntry v-if="current" />
    </template>
    <section v-else-if="ready" class="v2-panel journey-empty">
      <h2>还没有正式行程</h2>
      <p>先选兴趣点，再生成并确认一份方案。</p>
      <RouterLink
        v-if="travel.state.trip?.latest_job"
        class="button primary"
        :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
        >继续查看方案任务</RouterLink
      ><RouterLink v-else class="button primary" to="/basket">去素材篮</RouterLink>
    </section>
  </div>
</template>
