<script setup lang="ts">
import { releaseLanterns } from '../effects'
import { computed, ref, watch } from 'vue'
import { ArrowRight, SlidersHorizontal } from 'lucide-vue-next'
import PlanDays from '../components/PlanDays.vue'
import ExpenseEntry from '../components/ExpenseEntry.vue'
import NoItinerary from '../components/NoItinerary.vue'
import PlanDetails from '../components/PlanDetails.vue'
import ProgressActions from '../components/ProgressActions.vue'
import TripMap from '../components/TripMap.vue'
import { travel } from '../store'
import { planDays, weatherAssumptions } from '../tripDetails'
defineEmits<{ 'open-assistant': [] }>()
const version = ref(''),
  ready = ref(false)
const itinerary = computed(() => travel.state.itinerary)
const days = computed(() => itinerary.value ? planDays(itinerary.value) : [])
const weatherNotes = computed(() => weatherAssumptions(itinerary.value?.assumptions))
const severeWeather = computed(() => weatherNotes.value.filter((row) => row.code === 'weather_severe' && row.warning))
const timeline = ref<InstanceType<typeof PlanDays>>()
const activities = computed(() => days.value.flatMap((day) => day.activities))
const current = computed(
  () => itinerary.value?.itinerary_version_id === travel.state.trip?.current_itinerary_version_id,
)
const adjustment = computed(() => travel.state.trip?.latest_adjustment)
const lifecycleLabels: Record<string, string> = {
  confirmed: '待出发',
  in_progress: '旅行中',
  finished: '旅行已结束',
}
function changeLifecycle(action: 'start' | 'finish') {
  void travel.run(async () => {
    await travel.lifecycle(action)
    if (action === 'finish') releaseLanterns()
  })
}
async function load() {
  await travel.loadItineraryView()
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
    <div class="v2-heading" :class="{ 'v2-itinerary-heading': itinerary }">
      <div>
        <small>此行的脚步，逐一留存</small>
        <h1>我的行程</h1>
      </div>
      <RouterLink class="v2-round-action" to="/trip/requirements" aria-label="出行条件" title="出行条件">
        <SlidersHorizontal :size="20" aria-hidden="true" />
      </RouterLink>
    </div>
    <template v-if="itinerary">
      <section v-if="severeWeather.length" aria-label="恶劣天气提醒" class="v2-error" data-testid="severe-weather">
        <p v-for="row in severeWeather" :key="row.date"><strong>{{ row.warning }}</strong></p>
        <RouterLink class="button" to="/trip/requirements#dates">修改出游日期</RouterLink>
      </section>
      <section class="v2-itinerary-summary" aria-label="行程版本与操作">
        <div class="v2-itinerary-version">
          <div>
            <h2>版本 {{ itinerary.version_no }}</h2>
            <span class="pill">{{ lifecycleLabels[itinerary.lifecycle] }}</span>
          </div>
          <p>{{ itinerary.date }} · {{ current ? '当前正式版本' : '历史版本（仅查看）' }}</p>
        </div>
        <button
          v-if="current && itinerary.lifecycle === 'confirmed'"
          type="button"
          class="button primary"
          :disabled="travel.state.busy"
          @click="changeLifecycle('start')"
        >
          出发
        </button>
        <button
          v-if="current && itinerary.lifecycle === 'in_progress'"
          type="button"
          class="button"
          :disabled="travel.state.busy"
          @click="changeLifecycle('finish')"
        >
          结束旅行
        </button>
        <div class="v2-itinerary-version-actions">
          <label>
            版本历史
            <select v-model="version" aria-label="版本历史">
              <option value="">当前版本</option>
              <option v-for="item in itinerary.versions" :key="item.version_no" :value="String(item.version_no)">
                版本 {{ item.version_no }}
              </option>
            </select>
          </label>
          <RouterLink v-if="current && adjustment" class="button" :to="`/trip/jobs/${adjustment.job_id}`">
            查看调整方案
          </RouterLink>
        </div>
      </section>
      <button
        v-if="current && itinerary.lifecycle !== 'finished' && itinerary.affected.length"
        type="button"
        class="button v2-itinerary-replan"
        @click="$emit('open-assistant')"
      >
        可以让小汴梁重新安排今天后面的行程
      </button>
      <TripMap class="v2-itinerary-map" :days="days" collapsible jump-to-timeline @station="(date, id) => timeline?.showActivity(date, id)" />
      <PlanDays
        ref="timeline"
        :days="days"
        :weather="itinerary.weather"
        :weather-notes="weatherNotes"
        :meals="itinerary.meals"
        :lodging-revision="current && itinerary.lifecycle === 'confirmed' ? travel.state.trip?.lodging_revision : undefined"
        :affected="itinerary.affected"
        :adjust-durations="!!current && itinerary.lifecycle !== 'finished'"
        :add-suggestions="!!current && itinerary.lifecycle !== 'finished'"
        ><template #default="{ activity }"
          ><ProgressActions
            :activity="activity"
            :enabled="!!current && itinerary!.lifecycle === 'in_progress'" /></template
      ></PlanDays>
      <PlanDetails :plan="itinerary" :activities="activities" :historical="!current">
        <ExpenseEntry v-if="current" />
      </PlanDetails>
    </template>
    <template v-else-if="ready">
      <button type="button" class="v2-trip-assistant" @click="$emit('open-assistant')">
        <img src="/images/assistant/xiaobianliang-character.png" alt="" />
        <span><small>小汴梁</small><strong>让小汴梁安排行程</strong></span>
        <ArrowRight :size="20" aria-hidden="true" />
      </button>
      <NoItinerary />
    </template>
  </div>
</template>

<style scoped>
.v2-itinerary-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding-block: 12px;
  border-block: 1px solid var(--line);
}
.v2-itinerary-version { flex: 1; min-width: 0; }
.v2-itinerary-version > div,
.v2-itinerary-version-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
}
.v2-itinerary-version h2 { margin: 0; font-size: 20px; }
.v2-itinerary-version p { margin: 4px 0 0; color: var(--ink-soft); font-size: 13px; }
.v2-itinerary-version-actions label {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
}
.v2-itinerary-version-actions select { width: auto; }
.v2-itinerary-summary .button { min-height: 44px; }
.v2-itinerary-replan { margin-top: 12px; }
@media (max-width: 768px) {
  .v2-itinerary-heading { margin-bottom: 16px; }
  .v2-itinerary-summary { padding-block: 10px; }
  .v2-itinerary-version-actions { flex-basis: 100%; }
  .v2-itinerary-map { margin-block: 12px; padding: 12px 16px; }
}
</style>
