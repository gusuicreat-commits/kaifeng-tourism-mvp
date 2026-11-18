<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import QuestionField from './QuestionField.vue'
import {
  dateRange,
  defaultFields,
  MEAL_SUGGESTIONS,
  REQUIRED_FIELDS,
  UNLIMITED_LABELS,
  VARIABLE_STRENGTH,
} from '../requirements'
import { travel } from '../store'
import { fieldLabel } from '../utils'
import type { FieldValue, Json, Question } from '../types'
const props = defineProps<{ question: Question }>()
const fields = reactive<Record<string, FieldValue>>({})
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
watch(
  () => props.question,
  () => {
    const defaults: Record<string, FieldValue> = {
      ...defaultFields(),
      session_preferences: { state: 'unset', value: {}, strength: null },
    }
    for (const name of props.question.fields) {
      const saved = travel.state.requirements?.fields[name]
      fields[name] = JSON.parse(
        JSON.stringify(
          saved?.state === 'value'
            ? saved
            : defaults[name] || { state: 'unset', value: null, strength: null },
        ),
      )
      fields[name].state = 'value'
      if (name === 'meal_authorizations')
        fields[name].value.meals = fields[name].value.meals.map((meal: Json) => {
          const suggestion = MEAL_SUGGESTIONS[meal.meal as keyof typeof MEAL_SUGGESTIONS]
          return {
            ...meal,
            window: meal.window || { ...suggestion.window },
            stay_min: meal.stay_min || suggestion.stay_min,
          }
        })
      if (name === 'budget') {
        Object.assign(fields[name].value, props.question.card.prefill || {})
        for (const part of props.question.card.missing_parts || []) fields[name].value[part] = ''
        fields[name].strength = props.question.card.strength || fields[name].strength || 'soft'
      }
    }
  },
  { immediate: true },
)
function answerValue(name: string) {
  const { state, value } = fields[name]
  if (state !== 'value') return null
  if (!staleFields.value.includes(name)) return value
  const dates = fields.dates?.value || travel.state.requirements?.fields.dates?.value
  if (!dates) return value
  const days = dateRange(dates.start_date, dates.end_date)
  if (name === 'day_windows')
    return { ...value, overrides: Object.fromEntries(Object.entries(value.overrides).filter(([day]) => days.includes(day))) }
  if (name === 'meal_authorizations')
    return { ...value, meals: value.meals.filter((meal: Json) => days.includes(meal.date)),
      snack_substitutions: value.snack_substitutions.filter((meal: Json) => days.includes(meal.date)) }
  return value
}
async function submit() {
  await travel.answerQuestion(
    props.question.question_id,
    props.question.fields.map((name) => ({
      field: name,
      state: fields[name].state,
      value: answerValue(name),
      strength:
        fields[name].state === 'value' && VARIABLE_STRENGTH.has(name)
          ? fields[name].strength || 'soft'
          : null,
    })),
  )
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
      <section v-for="name in question.fields" :key="name" class="v2-question-field">
        <label
          >{{ fieldLabel(name) }}设置<select v-model="fields[name].state">
            <option value="value">填写要求</option>
            <option v-if="!REQUIRED_FIELDS.has(name)" value="unlimited">
              {{ UNLIMITED_LABELS[name] || '不限 / 无偏好' }}
            </option>
          </select></label
        >
        <QuestionField
          v-if="fields[name].state === 'value'"
          :name="name"
          :field="fields[name]"
          :start-point="fields.start_point?.value"
          @change="fields[name].state = 'value'"
        />
        <label v-if="fields[name].state === 'value' && VARIABLE_STRENGTH.has(name)"
          >约束强度<select v-model="fields[name].strength">
            <option value="soft">参考 / 软偏好</option>
            <option value="hard">硬条件 / 硬上限</option>
          </select></label
        >
      </section>
      <button class="button primary" type="submit">保存答案</button>
    </fieldset>
  </form>
</template>
