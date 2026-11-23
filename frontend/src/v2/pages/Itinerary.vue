<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowRight, MapPin, SlidersHorizontal } from 'lucide-vue-next'
import PlanDays from '../components/PlanDays.vue'
import ExpenseEntry from '../components/ExpenseEntry.vue'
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
      <RouterLink class="v2-round-action" to="/trip/requirements" aria-label="出行条件" title="出行条件">
        <SlidersHorizontal :size="20" aria-hidden="true" />
      </RouterLink>
    </div>
    <template v-if="itinerary"
      >
      <section v-if="severeWeather.length" aria-label="恶劣天气提醒" class="v2-error" data-testid="severe-weather">
        <p v-for="row in severeWeather" :key="row.date"><strong>{{ row.warning }}</strong></p>
        <RouterLink class="button" to="/trip/requirements#dates">修改出游日期</RouterLink>
      </section>
      <section class="v2-panel">
        <div class="v2-heading">
          <h2>版本 {{ itinerary.version_no }}</h2>
          <span class="pill">{{ lifecycleLabels[itinerary.lifecycle] }}</span>
        </div>
        <p>{{ itinerary.date }} · {{ current ? '当前正式版本' : '历史版本（仅查看）' }}</p>
        <RouterLink v-if="current && adjustment" class="button" :to="`/trip/jobs/${adjustment.job_id}`">
          查看调整方案
        </RouterLink>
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
      <button
        v-if="current && itinerary.lifecycle !== 'finished' && itinerary.affected.length"
        type="button"
        class="button"
        @click="$emit('open-assistant')"
      >
        可以让小汴梁重新安排今天后面的行程
      </button>
      <TripMap :days="days" collapsible jump-to-timeline @station="(date, id) => timeline?.showActivity(date, id)" />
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
      <section class="v2-empty">
        <MapPin :size="30" aria-hidden="true" />
        <h2>还没有正式行程</h2>
        <p>先选兴趣点，再生成并确认一份方案。</p>
        <RouterLink
          v-if="travel.state.trip?.latest_job"
          class="button"
          :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
          >继续查看方案任务</RouterLink
        ><RouterLink v-else class="button" to="/basket">去素材篮</RouterLink>
      </section>
    </template>
  </div>
</template>
