<script setup lang="ts">
import type { FieldValue } from '../types'
import { fieldLabel } from '../utils'
defineProps<{
  name: string
  field: FieldValue
  required?: boolean
  strength?: boolean
  errors?: string[]
  unlimitedLabel?: string
}>()
const emit = defineEmits<{ edit: []; state: [value: string]; strength: [value: string] }>()
</script>
<template>
  <section :id="name" class="v2-field-card v2-field-row" tabindex="-1" @change="emit('edit')">
    <div class="v2-field-heading">
      <h2>{{ fieldLabel(name) }}<small v-if="required"> · 必填</small></h2>
      <select
        :value="field.state"
        :aria-label="`${fieldLabel(name)}设置`"
        @change.stop="emit('state', ($event.target as HTMLSelectElement).value)"
      >
        <option value="unset">未设置</option>
        <option v-if="!required" value="unlimited">{{ unlimitedLabel || '不限 / 无偏好' }}</option>
        <option value="value">明确填写</option>
      </select>
    </div>
    <div v-if="field.state !== 'unlimited'" v-show="field.state === 'value'" class="v2-field-inputs">
      <slot /><label v-if="strength"
        >约束强度<select
          :value="field.strength || 'soft'"
          :aria-label="`${fieldLabel(name)}强度`"
          @change.stop="emit('strength', ($event.target as HTMLSelectElement).value)"
        >
          <option value="soft">参考 / 软偏好</option>
          <option value="hard">硬条件 / 硬上限</option>
        </select></label
      >
    </div>
    <p v-for="error in errors || []" :key="error" class="v2-error" role="alert">{{ error }}</p>
  </section>
</template>
