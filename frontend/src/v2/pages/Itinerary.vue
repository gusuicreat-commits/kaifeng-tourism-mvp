<script setup lang="ts">
import { releaseLanterns } from '../effects'
import { computed, ref, watch } from 'vue'
import { ArrowRight, MapPin, Route, Settings2, SlidersHorizontal } from 'lucide-vue-next'
import PlanDays from '../components/PlanDays.vue'
import ExpenseEntry from '../components/ExpenseEntry.vue'
import NoItinerary from '../components/NoItinerary.vue'
import PlanDetails from '../components/PlanDetails.vue'
import BudgetOverNotice from '../components/BudgetOverNotice.vue'
import ProgressActions from '../components/ProgressActions.vue'
import { localDate } from '../utils'
import { travel } from '../store'
import { planDays, weatherAssumptions } from '../tripDetails'
import type { Costs } from '../types'
defineEmits<{ 'open-assistant': [] }>()
const version = ref(''),
  ready = ref(false)
const itinerary = computed(() => travel.state.itinerary)
const days = computed(() => itinerary.value ? planDays(itinerary.value) : [])
const weatherNotes = computed(() => weatherAssumptions(itinerary.value?.assumptions))
const severeWeather = computed(() => weatherNotes.value.filter((row) => row.code === 'weather_severe' && row.warning))
const managementOpen = ref(false)
const monthLabel = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', timeZone: 'UTC' })
const tripMonths = computed(() => {
  const dates = days.value.map((day) => day.date).filter(Boolean)
  if (!dates.length) return ''
  const first = monthLabel.format(new Date(dates[0]))
  const last = monthLabel.format(new Date(dates[dates.length - 1]))
  return first === last ? first : `${first} – ${last}`
})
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
  <div class="page v2-page v2-narrow v2-itinerary-page">
    <template v-if="itinerary">
      <header class="v2-itinerary-header">
        <div class="v2-itinerary-title">
          <h1>我的行程</h1>
          <span class="v2-itinerary-status" :class="{ 'is-active': current && itinerary.lifecycle === 'in_progress' }">
            {{ current ? lifecycleLabels[itinerary.lifecycle] : '历史版本（仅查看）' }}
          </span>
          <button type="button" class="v2-itinerary-manage" :aria-expanded="managementOpen"
            aria-controls="itinerary-management" @click="managementOpen = !managementOpen">
            <Settings2 :size="15" aria-hidden="true" /> 行程管理
          </button>
        </div>
        <div class="v2-itinerary-meta">
          <p><span><MapPin :size="14" aria-hidden="true" />开封</span><span v-if="tripMonths">{{ tripMonths }}</span><span>{{ days.length }}天</span></p>
          <button v-if="current && itinerary.lifecycle === 'confirmed'" type="button"
            class="v2-itinerary-start" :disabled="travel.state.busy" @click="changeLifecycle('start')">
            出发 <ArrowRight :size="15" aria-hidden="true" />
          </button>
          <button v-if="current && itinerary.lifecycle !== 'finished' && itinerary.affected.length" type="button"
            class="v2-itinerary-replan" aria-label="可以让小汴梁重新安排今天后面的行程" @click="$emit('open-assistant')">
            <Route :size="14" aria-hidden="true" /> 调整后续行程
          </button>
        </div>
      </header>
      <section v-show="managementOpen" id="itinerary-management" class="v2-itinerary-management" aria-label="行程版本与操作">
        <div>
          <h2>版本 {{ itinerary.version_no }}</h2>
          <small>{{ current ? '当前正式版本' : '历史版本（仅查看）' }}</small>
        </div>
        <label>版本历史
          <select v-model="version" aria-label="版本历史" :disabled="travel.state.busy">
            <option value="">当前版本</option>
            <option v-for="item in itinerary.versions" :key="item.version_no" :value="String(item.version_no)">
              版本 {{ item.version_no }}
            </option>
          </select>
        </label>
        <div class="v2-itinerary-management-links">
          <RouterLink class="text-link" to="/trip/requirements">出行条件</RouterLink>
          <button v-if="current && itinerary.lifecycle === 'in_progress'" type="button"
            class="text-link" :disabled="travel.state.busy" @click="changeLifecycle('finish')">结束旅行</button>
        </div>
      </section>
      <RouterLink v-if="current && adjustment" class="v2-itinerary-adjustment" :to="`/trip/jobs/${adjustment.job_id}`">
        查看调整方案 <ArrowRight :size="15" aria-hidden="true" />
      </RouterLink>
      <section v-if="severeWeather.length" aria-label="恶劣天气提醒" class="v2-error" data-testid="severe-weather">
        <p v-for="row in severeWeather" :key="row.date"><strong>{{ row.warning }}</strong></p>
        <RouterLink class="button" to="/trip/requirements#dates">修改出游日期</RouterLink>
      </section>
      <BudgetOverNotice v-if="current && itinerary.lifecycle !== 'finished'"
        :candidate-id="itinerary.source_candidate_id" :items="(itinerary.costs as Costs | undefined)?.items" />
      <PlanDays
        itinerary-view
        :initial-date="current && itinerary.lifecycle === 'in_progress' ? localDate() : undefined"
        :days="days"
        :weather="itinerary.weather"
        :weather-notes="weatherNotes"
        :meals="itinerary.meals"
        :lodging-revision="current && itinerary.lifecycle === 'confirmed' ? travel.state.trip?.lodging_revision : undefined"
        :affected="itinerary.affected"
        :adjust-durations="!!current && itinerary.lifecycle !== 'finished'"
        :add-suggestions="!!current && itinerary.lifecycle !== 'finished'"
        :adjust-stops="current && itinerary.lifecycle !== 'finished' ? 'itinerary' : undefined"
      >
        <template #default="{ activity }">
          <ProgressActions :activity="activity" :enabled="!!current && itinerary!.lifecycle === 'in_progress'" />
        </template>
      </PlanDays>
      <PlanDetails :plan="itinerary" :activities="activities" :historical="!current">
        <ExpenseEntry v-if="current" />
      </PlanDetails>
    </template>
    <template v-else-if="ready">
      <div class="v2-heading">
        <h1>我的行程</h1>
        <RouterLink class="v2-round-action" to="/trip/requirements" aria-label="出行条件" title="出行条件">
          <SlidersHorizontal :size="20" aria-hidden="true" />
        </RouterLink>
      </div>
      <button type="button" class="v2-trip-assistant" @click="$emit('open-assistant')">
        <img src="/images/assistant/xiaobianliang-character-small.webp" alt="" />
        <span><small>小汴梁</small><strong>让小汴梁安排行程</strong></span>
        <ArrowRight :size="20" aria-hidden="true" />
      </button>
      <NoItinerary />
    </template>
  </div>
</template>
