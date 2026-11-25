<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import Timeline from './Timeline.vue'
import PlannedStayCard from './PlannedStayCard.vue'
import FreeTimeSuggestions from './FreeTimeSuggestions.vue'
import { weatherText } from '../tripDetails'
import type { AffectedActivity, PlanDay, PlanMeal, Weather, WeatherAssumption } from '../types'
const props = defineProps<{ days: PlanDay[]; weather?: Weather[]; lodgingRevision?: number;
  affected?: AffectedActivity[]; meals?: PlanMeal[]; adjustDurations?: boolean; addSuggestions?: boolean;
  weatherNotes?: WeatherAssumption[] }>()
const mealLabels = { breakfast: '早饭', lunch: '午饭', dinner: '晚饭' }
const activeDate = ref(props.days[0]?.date || '')
watch(() => props.days, (days) => {
  if (!days.some((day) => day.date === activeDate.value)) activeDate.value = days[0]?.date || ''
})
const selected = computed(() => props.days.find((day) => day.date === activeDate.value) || props.days[0])
// Tear-off almanac sheet (Design Spells #14): moving to a later day tears the current sheet away.
const tear = ref<'forward' | 'back'>('forward')
watch(activeDate, (next, previous) => { tear.value = next >= previous ? 'forward' : 'back' })
const sheet = computed(() => {
  const date = selected.value?.date
  if (!date) return null
  const [, month, day] = date.split('-').map(Number)
  const weekday = '日一二三四五六'[new Date(`${date}T00:00:00`).getDay()]
  const index = props.days.findIndex((row) => row.date === date)
  return { date, month: `${month}月`, day, caption: `第${index + 1}天 · 周${weekday}` }
})
const dayWeather = computed(() => props.weather?.find((row) => row.date === selected.value?.date))
const dayWeatherNote = computed(() => props.weatherNotes?.find((row) => row.date === selected.value?.date))
const forecastRangeNote = computed(() => ['out_of_range', 'date_out_of_range'].includes(dayWeatherNote.value?.reason || ''))
const omittedMeals = computed(() => props.meals?.filter((meal) => meal.date === selected.value?.date && meal.satisfied === false) ?? [])
async function showActivity(date: string, activityId: string) {
  activeDate.value = date
  await nextTick()
  const row = document.getElementById(`activity-${activityId}`)
  row?.focus({ preventScroll: true })
  row?.scrollIntoView({ block: 'center' })
}
defineExpose({ showActivity })
function moveTab(event: KeyboardEvent, index: number) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const count = props.days.length
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? count - 1 :
    (index + (event.key === 'ArrowRight' ? 1 : -1) + count) % count
  activeDate.value = props.days[next].date
  const list = (event.target as HTMLElement).closest('[role=tablist]')
  ;(list?.querySelectorAll('button')[next] as HTMLButtonElement | undefined)?.focus()
}
</script>
<template>
  <div class="v2-plan-days" data-testid="plan-days">
    <div class="v2-date-tabs" role="tablist" aria-label="行程日期">
      <button v-for="(day, index) in days" :id="`day-tab-${day.date}`" :key="day.date" role="tab"
        :aria-selected="selected?.date === day.date" :aria-controls="`day-panel-${day.date}`"
        :tabindex="selected?.date === day.date ? 0 : -1" @click="activeDate = day.date" @keydown="moveTab($event, index)">
        第{{ index + 1 }}天 · {{ day.date }}
      </button>
    </div>
    <section v-if="selected" :id="`day-panel-${selected.date}`" role="tabpanel" :aria-labelledby="`day-tab-${selected.date}`">
      <div v-if="days.length > 1 && sheet" class="v2-almanac" aria-hidden="true">
        <Transition :name="`v2-almanac-${tear}`">
          <div :key="sheet.date" class="v2-almanac-sheet">
            <span class="v2-almanac-month">{{ sheet.month }}</span>
            <strong>{{ sheet.day }}</strong>
            <span class="v2-almanac-caption">{{ sheet.caption }}</span>
          </div>
        </Transition>
      </div>
      <div class="v2-weather v2-notice" data-testid="day-weather">
        <strong>{{ selected.date }} 天气</strong>
        <p v-if="!forecastRangeNote">{{ weatherText(dayWeather) }}</p>
        <p v-if="dayWeatherNote && (dayWeatherNote.code !== 'weather_unavailable' || forecastRangeNote)">{{ dayWeatherNote.detail }}</p>
      </div>
      <Timeline :activities="selected.activities" :transfers="selected.transfers" :start="selected.start" :end="selected.end"
        :affected="affected" :adjust-durations="adjustDurations">
        <template #default="{ activity }"><slot :activity="activity" /></template>
      </Timeline>
      <div v-if="omittedMeals.length" class="v2-notice" data-testid="omitted-meals">
        <strong>未安排的餐次：</strong>
        <ul>
          <li v-for="meal in omittedMeals" :key="meal.need_id">
            {{ mealLabels[meal.meal] }}<template v-if="meal.reason_text">（{{ meal.reason_text }}）</template>
          </li>
        </ul>
      </div>
      <PlannedStayCard v-if="selected.overnight" :key="selected.date" :stay="selected.overnight"
        :lodging-revision="lodgingRevision" />
      <FreeTimeSuggestions :periods="selected.free_time_suggestions || []" :can-add="addSuggestions" />
    </section>
  </div>
</template>
