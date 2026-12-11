<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronDown, Thermometer } from 'lucide-vue-next'
import TripMap from './TripMap.vue'
import Timeline from './Timeline.vue'
import PlannedStayCard from './PlannedStayCard.vue'
import FreeTimeSuggestions from './FreeTimeSuggestions.vue'
import { tripMapStops } from '../tripMap'
import { weatherText } from '../tripDetails'
import type { AffectedActivity, PlanDay, PlanMeal, Weather, WeatherAssumption } from '../types'
const props = defineProps<{ days: PlanDay[]; weather?: Weather[]; lodgingRevision?: number;
  affected?: AffectedActivity[]; meals?: PlanMeal[]; adjustDurations?: boolean; addSuggestions?: boolean; adjustStops?: 'candidate' | 'itinerary';
  weatherNotes?: WeatherAssumption[]; initialDate?: string; itineraryView?: boolean }>()
const mealLabels = { breakfast: '早饭', lunch: '午饭', dinner: '晚饭' }
const activeDate = ref('')
watch(() => props.days, (days) => {
  if (!days.some((day) => day.date === activeDate.value)) {
    activeDate.value = days.find((day) => day.date === props.initialDate)?.date || days[0]?.date || ''
  }
}, { immediate: true })
const selected = computed(() => props.days.find((day) => day.date === activeDate.value) || props.days[0])
const weekday = new Intl.DateTimeFormat('zh-CN', { weekday: 'short', timeZone: 'UTC' })
function dayCaption(date?: string) {
  return date ? `${date.slice(5).replace('-', '/')} ${weekday.format(new Date(date))}` : ''
}
const nextStopId = computed(() => selected.value && props.initialDate && selected.value.date === props.initialDate
  ? tripMapStops(selected.value).find((stop) => stop.state === 'next')?.activityId : undefined)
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
        :aria-label="`第${index + 1}天 · ${day.date || ''}`" :aria-selected="selected?.date === day.date" :aria-controls="`day-panel-${day.date}`"
        :tabindex="selected?.date === day.date ? 0 : -1" @click="activeDate = day.date" @keydown="moveTab($event, index)">
        <strong>第{{ index + 1 }}天</strong>
        <time :datetime="day.date">{{ dayCaption(day.date) }}</time>
      </button>
    </div>
    <section v-if="selected" :id="`day-panel-${selected.date}`" role="tabpanel" :aria-labelledby="`day-tab-${selected.date}`">
      <TripMap :days="[selected]" collapsible jump-to-timeline @station="showActivity">
        <template #summary>
          <div class="v2-day-weather" data-testid="day-weather" role="group" aria-label="当日天气">
            <Thermometer :size="15" aria-hidden="true" />
            <div>
              <p v-if="!forecastRangeNote"><span class="v2-sr-only">天气 · </span>{{ weatherText(dayWeather) }}</p>
              <p v-if="dayWeatherNote && (dayWeatherNote.code !== 'weather_unavailable' || forecastRangeNote)">{{ dayWeatherNote.detail }}</p>
            </div>
          </div>
        </template>
      </TripMap>
      <Timeline :activities="selected.activities" :transfers="selected.transfers" :start="selected.start" :end="selected.end"
        :affected="affected" :adjust-durations="adjustDurations" :compact="itineraryView" :next-stop-id="nextStopId"
        :adjust-stops="adjustStops" :dates="days.map((day) => day.date)">
        <template #default="{ activity }"><slot :activity="activity" /></template>
      </Timeline>
      <p v-for="note in selected.diet_notes" :key="note" class="v2-notice">{{ note }}</p>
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
      <details v-if="selected.free_time_suggestions?.length" :key="`suggestions-${selected.date}`" class="v2-day-suggestions" :open="!itineraryView">
        <summary>空闲时段推荐 <span>{{ selected.free_time_suggestions.length }} 段</span><ChevronDown :size="16" aria-hidden="true" /></summary>
        <FreeTimeSuggestions :periods="selected.free_time_suggestions" :date="selected.date" :can-add="addSuggestions" />
      </details>
    </section>
  </div>
</template>
