<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import QuestionField from './QuestionField.vue'
import {
  defaultFields,
  MEAL_SUGGESTIONS,
  REQUIRED_FIELDS,
  VARIABLE_STRENGTH,
} from '../requirements'
import { travel } from '../store'
import { fieldLabel } from '../utils'
import type { FieldValue, Json, Question } from '../types'
const props = defineProps<{ question: Question }>()
const fields = reactive<Record<string, FieldValue>>({})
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
async function submit() {
  await travel.answerQuestion(
    props.question.question_id,
    props.question.fields.map((name) => ({
      field: name,
      state: fields[name].state,
      value: fields[name].state === 'value' ? fields[name].value : null,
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
    @submit.prevent="travel.run(submit)"
  >
    <h3>{{ question.card.title || '请补充出行条件' }}</h3>
    <p v-if="optionLabels.length" class="v2-muted">
      {{ optionLabels.join(' / ') }}
    </p>
    <fieldset :disabled="travel.state.busy">
      <section v-for="name in question.fields" :key="name" class="v2-question-field">
        <label
          >{{ fieldLabel(name) }}设置<select v-model="fields[name].state">
            <option value="value">明确填写</option>
            <option v-if="!REQUIRED_FIELDS.has(name)" value="unlimited">不限 / 无偏好</option>
          </select></label
        >
        <QuestionField
          v-if="fields[name].state === 'value'"
          :name="name"
          :field="fields[name]"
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
