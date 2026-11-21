<script setup lang="ts">
import { computed } from 'vue'
import { defaultFields, isPrefilledDates } from '../requirements'
import { BUDGET_CATEGORIES, CATEGORY_LABELS } from '../tripDetails'
import type { FieldValue } from '../types'
import { localDate } from '../utils'

const props = defineProps<{ name: string; field: FieldValue; question?: boolean }>()
const emit = defineEmits<{ edit: [] }>()
const value = computed(() => props.field.value)
const today = localDate()
const budgetAmount = computed({
  get: () => value.value.amount_minor === '' ? '' : value.value.amount_minor / 100,
  set: (amount: string | number) => {
    value.value.amount_minor = amount === '' ? '' : Math.round(Number(amount) * 100)
  },
})
const budgetCategories = computed({
  get: () => {
    const categories: string[] = value.value.categories
    const visible = categories.filter(category => BUDGET_CATEGORIES.some(option => option === category))
    return visible.length || !categories.includes('intercity_transport') ? visible : defaultFields().budget.value.categories
  },
  set: (categories: string[]) => { value.value.categories = categories },
})
const transportLabels = { walk: '步行', transit: '公交', taxi: '出租车', drive: '自驾', bike: '骑行' }
function changeStart() {
  if (value.value.start_date && value.value.start_date < today) value.value.start_date = today
  changeEnd()
}
function changeEnd() {
  const minimum = value.value.start_date || today
  if (value.value.end_date && value.value.end_date < minimum) value.value.end_date = minimum
}
function removeRest(index: string | number) {
  value.value.windows.splice(Number(index), 1)
  emit('edit')
}
function addRest() {
  value.value.windows.push({ start: '14:00', end: '16:00', duration_min: 20 })
  emit('edit')
}
</script>

<template>
  <template v-if="name === 'dates'">
    <div class="v2-form-grid">
      <label>开始日期<input v-model="value.start_date" type="date" aria-label="开始日期" :min="today" @change="changeStart" /></label>
      <label>结束日期<input v-model="value.end_date" type="date" aria-label="结束日期" :min="value.start_date || today" @change="changeEnd" /></label>
    </div>
    <small v-if="isPrefilledDates(field)" class="v2-muted">已按今天填好，去几天就改结束日期</small>
  </template>
  <template v-else-if="name === 'day_windows'">
    <div class="v2-form-grid">
      <label>每日开始<input v-model="value.default.start" type="time" aria-label="每日开始" /></label>
      <label>每日结束<input v-model="value.default.end" :type="question && value.default.end === '24:00' ? 'text' : 'time'" aria-label="每日结束" /></label>
    </div>
    <div v-for="(window, day) in question ? value.overrides : {}" :key="day" class="v2-form-grid">
      <label>{{ day }} 开始<input v-model="window.start" type="time" :aria-label="`${day} 开始`" /></label>
      <label>{{ day }} 结束<input v-model="window.end" :type="window.end === '24:00' ? 'text' : 'time'" :aria-label="`${day} 结束`" /></label>
    </div>
  </template>
  <label v-else-if="name === 'party'">
    人数<input v-model.number="value.size" type="number" min="1" max="20" aria-label="人数" />
  </label>
  <div v-else-if="name === 'transport_modes'" class="v2-inline">
    <label v-for="(label, mode) in transportLabels" :key="mode" class="v2-check">
      <input v-model="field.value" type="checkbox" :value="mode" />{{ label }}
    </label>
  </div>
  <label v-else-if="name === 'pace'">
    节奏<select v-model="field.value" aria-label="节奏">
      <option value="" disabled>请选择节奏</option>
      <option value="more">多逛一些</option>
      <option value="balanced">均衡安排</option>
      <option value="relaxed">轻松为主</option>
    </select>
  </label>
  <label v-else-if="name === 'walking_limit'">
    最多步行（公里）<input v-model.number="value.max_km" type="number" min="0.1" step="0.1"
      :aria-label="question ? '最多步行（公里）' : '最多步行公里'" />
  </label>
  <template v-else-if="name === 'budget'">
    <label>
      {{ question ? '预算金额（元）' : '金额（元）' }}<input v-model="budgetAmount" type="number"
        min="0.01" step="0.01" :aria-label="question ? '预算金额（元）' : '预算金额'" />
    </label>
    <div class="v2-form-grid v2-budget-scope">
      <label>
        人数口径<select v-model="value.per" :aria-label="question ? '人数口径' : '预算人数口径'" :required="question && field.state === 'value'">
          <option value="" disabled>请选择</option>
          <option value="group">全体</option>
          <option value="person">人均</option>
        </select>
      </label>
      <label>
        日期口径<select v-model="value.period" :aria-label="question ? '日期口径' : '预算日期口径'" :required="question && field.state === 'value'">
          <option value="" disabled>请选择</option>
          <option value="trip">全程</option>
          <option value="day">每日</option>
        </select>
      </label>
      <label>
        {{ question ? '金额口径' : '额度口径' }}<select v-model="value.mode"
          :aria-label="question ? '金额口径' : '预算额度口径'" :required="question && field.state === 'value'">
          <option value="" disabled>请选择</option>
          <option value="total">{{ question ? '总预算' : '总额' }}</option>
          <option value="remaining">{{ question ? '剩余额度' : '剩余额' }}</option>
        </select>
      </label>
    </div>
    <div class="v2-inline">
      <label v-for="category in BUDGET_CATEGORIES" :key="category" class="v2-check">
        <input v-model="budgetCategories" type="checkbox" :value="category" />{{ CATEGORY_LABELS[category] }}
      </label>
    </div>
  </template>
  <template v-else-if="name === 'rest'">
    <label class="v2-check">
      <input v-model="value.needed" type="checkbox" @change="!value.needed && (value.windows = [])" />需要固定休息
    </label>
    <template v-if="value.needed">
      <div v-for="(window, index) in value.windows" :key="index" class="v2-form-grid">
        <label>{{ question ? '休息窗口开始' : '开始' }}<input v-model="window.start" type="time" :required="question" /></label>
        <label>{{ question ? '休息窗口结束' : '结束' }}<input v-model="window.end" type="time" :required="question" /></label>
        <label>{{ question ? '休息分钟' : '分钟' }}<input v-model.number="window.duration_min" type="number" min="1" :required="question" /></label>
        <button type="button" @click="removeRest(index)">{{ question ? '移除此休息' : '删除时段' }}</button>
      </div>
      <button type="button" class="button" @click="addRest">添加休息时段</button>
    </template>
  </template>
</template>
