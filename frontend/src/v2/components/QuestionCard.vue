<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import FieldCard from './FieldCard.vue'
import QuestionField from './QuestionField.vue'
import {
  dateRange,
  draftState,
  emptyFormFields,
  fieldChange,
  isRequiredField,
  MEAL_SUGGESTIONS,
  UNLIMITED_LABELS,
  validFieldValue,
  VARIABLE_STRENGTH,
} from '../requirements'
import { travel } from '../store'
import type { FieldValue, Json, Question } from '../types'
const props = defineProps<{ question: Question }>()
const fields = reactive<Record<string, FieldValue>>({})
const expanded = reactive(new Set<string>())
const days = computed(() => {
  const dates = fields.dates ?? travel.state.requirements?.fields.dates
  return dates?.state === 'value' ? dateRange(dates.value.start_date, dates.value.end_date) : []
})
const isReplan = computed(() => ['replan_location', 'replan_dates'].includes(props.question.card.purpose))
const staleFields = computed(() => props.question.card.purpose === 'requirement_gap'
  ? (travel.state.requirements?.needs_recheck || []).map((entry) => entry.field)
    .filter((field) => props.question.fields.includes(field))
  : [])
const optionLabels = computed(() =>
  (props.question.card.options || [])
    .map((option: string | Json) =>
      typeof option === 'string' ? option : option.label || option.text || '',
    )
    .filter(Boolean),
)
function emptyField(name: string): FieldValue {
  return emptyFormFields()[name] || { state: 'unset', value: name === 'session_preferences' ? {} : null, strength: null }
}
watch(
  () => props.question,
  () => {
    for (const name of Object.keys(fields)) delete fields[name]
    expanded.clear()
    for (const name of props.question.fields) {
      const saved = travel.state.requirements?.fields[name]
      const field = saved?.state === 'value' ? JSON.parse(JSON.stringify(saved)) as FieldValue : emptyField(name)
      fields[name] = field
      if (saved?.state === 'unlimited') field.state = 'unlimited'
      if (field.state === 'value' && !isRequiredField(name)) expanded.add(name)
      if (name === 'day_windows' && field.state === 'unset' && props.question.card.day_windows_prefill) {
        const { default: defaultWindow, overrides } = props.question.card.day_windows_prefill
        Object.assign(field.value.default, defaultWindow)
        for (const [day, window] of Object.entries<Json>(overrides || {}))
          field.value.overrides[day] = { start: '', end: '', ...window }
      }
      if (name === 'meal_authorizations')
        field.value.meals = field.value.meals.map((meal: Json) => {
          const suggestion = MEAL_SUGGESTIONS[meal.meal as keyof typeof MEAL_SUGGESTIONS]
          return {
            ...meal,
            window: meal.window || { ...suggestion.window },
            stay_min: meal.stay_min || suggestion.stay_min,
          }
        })
      if (name === 'budget') {
        const { prefill, missing_parts: missingParts, strength } = props.question.card
        Object.assign(field.value, prefill || {})
        for (const part of missingParts || []) field.value[part] = ''
        if (prefill || missingParts?.length) field.state = draftState(name, field.value)
        field.strength = strength || field.strength || 'soft'
      }
    }
  },
  { immediate: true },
)
function edit(name: string) {
  const field = fields[name]
  if (UNLIMITED_LABELS[name] && field.state === 'unlimited') return
  field.state = draftState(name, field.value)
  if (name === 'day_windows' && Object.values<Json>(field.value.overrides).some(({ start, end }) => !start || !end))
    field.state = 'unset'
}
function clear(name: string) {
  fields[name] = emptyField(name)
  if (!isRequiredField(name)) fields[name].state = 'unlimited'
  expanded.delete(name)
}
function toggleUnlimited(name: string, checked: boolean) {
  const field = fields[name]
  field.state = draftState(name, field.value, checked)
}
function setStrength(name: string, strength: string) {
  fields[name].strength = strength as 'hard' | 'soft'
}
function answerValue(name: string) {
  const { value } = fields[name]
  if (!staleFields.value.includes(name)) return value
  if (!days.value.length) return value
  if (name === 'day_windows')
    return { ...value, overrides: Object.fromEntries(Object.entries(value.overrides).filter(([day]) => days.value.includes(day))) }
  if (name === 'meal_authorizations')
    return { ...value, meals: value.meals.filter((meal: Json) => days.value.includes(meal.date)),
      snack_substitutions: value.snack_substitutions.filter((meal: Json) => days.value.includes(meal.date)) }
  return value
}
const answers = computed(() => props.question.fields.flatMap((name) => {
  const field = fields[name]
  if (field.state === 'unset' || (isReplan.value && field.state !== 'value')) return []
  const value = field.state === 'value' ? answerValue(name) : null
  const { provenance: _provenance, ...answer } = fieldChange(name, { ...field, value })
  return [answer]
}))
async function submit() {
  if (answers.value.length) await travel.answerQuestion(props.question.question_id, answers.value)
}
</script>
<template>
  <form
    class="v2-chat-card v2-question-card"
    data-testid="assistant-question"
    :data-question-id="question.question_id"
    @submit.prevent="travel.run(submit)"
  >
    <h3>{{ question.card.title || '请补充出行条件' }}</h3>
    <p v-if="optionLabels.length" class="v2-muted">
      {{ optionLabels.join(' / ') }}
    </p>
    <p v-if="staleFields.length" class="v2-muted">请按当前旅行日期核对。保存时只保留日期范围内的设置。</p>
    <fieldset :disabled="travel.state.busy">
      <FieldCard
        v-for="name in question.fields"
        :key="name"
        :name="name"
        :field="fields[name]"
        :required="isRequiredField(name)"
        :expanded="expanded.has(name)"
        :valid="fields[name].state !== 'value' || validFieldValue(name, answerValue(name))"
        :strength="VARIABLE_STRENGTH.has(name)"
        :unlimited-label="UNLIMITED_LABELS[name]"
        question
        @edit="edit(name)"
        @expand="expanded.add(name)"
        @clear="clear(name)"
        @unlimited="toggleUnlimited(name, $event)"
        @strength="setStrength(name, $event)"
      >
        <QuestionField
          :name="name"
          :field="fields[name]"
          :days="days"
          :allow-location="name === 'start_point' && question.card.purpose === 'replan_location'"
          :start-point="fields.start_point ? (fields.start_point.state === 'value' ? fields.start_point.value : null) : undefined"
          @edit="edit(name)"
        />
      </FieldCard>
      <button class="button primary" type="submit" :disabled="!answers.length">保存答案</button>
    </fieldset>
  </form>
</template>
