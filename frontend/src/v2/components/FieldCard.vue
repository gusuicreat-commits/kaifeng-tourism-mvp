<script setup lang="ts">
import { computed } from 'vue'
import type { FieldValue } from '../types'
import { formFieldStatus } from '../requirements'
import { fieldLabel } from '../utils'
const props = defineProps<{
  name: string
  field: FieldValue
  expanded?: boolean
  alwaysOpen?: boolean
  required?: boolean
  valid: boolean
  strength?: boolean
  errors?: string[]
  unlimitedLabel?: string
  customLabel?: string
  defaultLabel?: string
  question?: boolean
  summary?: string
}>()
const emit = defineEmits<{
  edit: []; clear: []; expand: []; collapse: []; unlimited: [checked: boolean]; strength: [value: string]
}>()
const open = computed(() => props.expanded || props.alwaysOpen)
const status = computed(() => {
  if (props.defaultLabel && props.field.state === 'unset') return props.defaultLabel
  if (props.defaultLabel && props.field.state === 'unlimited') return '不安排'
  if (props.customLabel && props.field.state === 'unlimited') return '已填写'
  return formFieldStatus(props.field.state, !!props.required, !!props.expanded, props.valid, props.alwaysOpen)
})
const quietStatus = computed(() => !props.question && status.value !== '待填写')
function editOnInput(event: Event) {
  const target = event.target
  if (target instanceof HTMLSelectElement ||
    (target instanceof HTMLInputElement && ['checkbox', 'radio'].includes(target.type))) return
  emit('edit')
}
</script>
<template>
  <section :id="question ? undefined : name" class="v2-field-card v2-field-row" tabindex="-1">
    <div class="v2-field-heading">
      <component :is="question ? 'h4' : 'h2'">{{ fieldLabel(name) }}<small v-if="required && !question"> · 必填</small></component>
      <span
        class="v2-field-status"
        :class="{ 'is-pending': status === '待填写', 'is-complete': status === '已填写' || status === '不限', 'v2-sr-only': quietStatus }"
        :aria-label="`${fieldLabel(name)}状态：${status}`"
        role="group"
      >{{ status }}</span>
    </div>
    <div v-if="!required && !open && summary" class="v2-field-options v2-field-summary">
      <p>{{ summary }}</p>
      <button type="button" class="text-link" @click="emit('expand')">调整</button>
    </div>
    <div v-else-if="!required && !open" class="v2-field-options">
      <small v-if="!defaultLabel" class="v2-muted">不填就不做限制</small>
      <button type="button" class="text-link" @click="emit('expand')">
        {{ field.state === 'unlimited' ? '改为填写' : '添加要求' }}
      </button>
    </div>
    <div v-if="unlimitedLabel && customLabel" class="v2-segment" role="radiogroup" :aria-label="fieldLabel(name)">
      <label><input type="radio" :name="`${name}-choice`" :checked="field.state === 'unlimited'"
        @change="emit('unlimited', true)" />{{ unlimitedLabel }}</label>
      <label><input type="radio" :name="`${name}-choice`" :checked="field.state !== 'unlimited'"
        @change="emit('unlimited', false)" />{{ customLabel }}</label>
    </div>
    <label v-else-if="unlimitedLabel" class="v2-check v2-field-unlimited">
      <input type="checkbox" :checked="field.state === 'unlimited'"
        @change="emit('unlimited', ($event.target as HTMLInputElement).checked)" />{{ unlimitedLabel }}
    </label>
    <fieldset v-if="(required || open) && !((question || customLabel) && unlimitedLabel && field.state === 'unlimited')" class="v2-field-inputs"
      :disabled="!!unlimitedLabel && field.state === 'unlimited'"
      @input="editOnInput" @change="emit('edit')">
      <slot />
      <label v-if="strength"
        >是否必须满足<select
          :value="field.strength || 'soft'"
          :aria-label="`${fieldLabel(name)}是否必须满足`"
          @change.stop="emit('strength', ($event.target as HTMLSelectElement).value)"
        >
          <option value="soft">尽量满足</option>
          <option value="hard">必须满足</option>
        </select></label
      >
    </fieldset>
    <div v-if="(!required && open && (!defaultLabel || field.state === 'value')) || (required && !unlimitedLabel && field.state === 'value')"
      class="v2-field-options">
      <button type="button" class="text-link" @click="emit('clear')">
        {{ defaultLabel ? '恢复默认' : required ? '清空' : '不设要求' }}
      </button>
    </div>
    <div v-else-if="summary && expanded && field.state === 'unset'" class="v2-field-options">
      <button type="button" class="text-link" @click="emit('collapse')">收起</button>
    </div>
    <slot name="supplement" />
    <p v-for="error in errors || []" :key="error" class="v2-error" role="alert">{{ error }}</p>
  </section>
</template>
