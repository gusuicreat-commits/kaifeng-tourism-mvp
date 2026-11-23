<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { travel } from '../store'
import { CATEGORY_LABELS, formatMoney, moneyToMinor } from '../tripDetails'
import { dateRange } from '../requirements'
const open = ref(false), errors = ref<string[]>([])
const intercityPaid = ref<number>(), expenseSummaryError = ref(false)
const draft = reactive({ amount: '', category: 'lodging', coverage: 'dates', dates: [] as string[],
  itemId: '', scope: 'full', outstanding: '' })
watch([() => travel.state.trip?.trip_id, () => travel.state.trip?.expense_revision],
  async ([tripId, revision], _, onCleanup) => {
    intercityPaid.value = undefined
    expenseSummaryError.value = false
    if (!tripId || !revision) return
    let active = true
    onCleanup(() => { active = false })
    try {
      const summary = await travel.request<{ paid_excluded_by_category: Record<string, number> }>(`/trips/${tripId}/budget-summary`)
      if (active) intercityPaid.value = summary.paid_excluded_by_category.intercity_transport
    } catch {
      if (active) expenseSummaryError.value = true
    }
  }, { immediate: true })
const dates = computed(() => {
  const saved = travel.state.requirements?.fields.dates
  if (saved?.state !== 'value') return []
  const days = dateRange(saved.value.start_date, saved.value.end_date)
  return draft.category === 'lodging' && days.length > 1 ? days.slice(0, -1) : days
})
async function save() {
  errors.value = []
  const amount = moneyToMinor(draft.amount)
  const outstanding = draft.outstanding.trim() === '' ? null : moneyToMinor(draft.outstanding)
  if (amount === null || amount <= 0) errors.value.push('已付金额须大于零，最多两位小数')
  if (draft.coverage === 'dates' && (!draft.dates.length || draft.dates.some((day) => !dates.value.includes(day))))
    errors.value.push('请选择这笔费用对应的旅行日期')
  if (draft.coverage === 'object' && !draft.itemId) errors.value.push('请选择这笔费用对应的项目')
  if (draft.scope === 'partial' && draft.outstanding.trim() !== '' && outstanding === null)
    errors.value.push('尚欠金额须为非负金额，最多两位小数')
  if (errors.value.length) return
  await travel.recordExpense({
    kind: 'payment', amount_minor: amount, currency: 'CNY', category: draft.category,
    covered_dates: draft.coverage === 'dates' ? draft.dates : [],
    covered_item_id: draft.coverage === 'object' ? draft.itemId : null,
    payment_scope: draft.scope, outstanding_minor: draft.scope === 'partial' ? outstanding : null,
    provenance: { channel: 'card' },
  })
  open.value = false
  draft.amount = draft.outstanding = ''
}
</script>
<template>
  <section id="expenses" class="v2-panel v2-field-card" tabindex="-1" data-testid="expense-entry">
    <div class="v2-heading"><h2>费用</h2><button class="button" :aria-expanded="open" @click="open = !open">记一笔已付费用</button></div>
    <p v-if="intercityPaid !== undefined" class="v2-muted">另有{{ CATEGORY_LABELS.intercity_transport }} {{ formatMoney(intercityPaid) }}，不计入预算</p>
    <p v-else-if="expenseSummaryError" class="v2-notice">暂时无法读取已记费用。</p>
    <form v-if="open" novalidate @submit.prevent="travel.run(save)">
      <div class="v2-form-grid">
        <label>已付金额（元）<input v-model="draft.amount" type="number" min="0.01" step="0.01" aria-label="已付金额" /></label>
        <label>类别<select v-model="draft.category" aria-label="已付费用类别">
          <option v-for="(label, category) in CATEGORY_LABELS" :key="category" :value="category">{{ label }}</option>
        </select></label>
      </div>
      <p v-if="draft.category === 'intercity_transport'" class="v2-muted">{{ CATEGORY_LABELS.intercity_transport }}不计入预算。预算只算在开封的花费。</p>
      <label>这笔费用付给什么<select v-model="draft.coverage" aria-label="费用按日期还是按项目">
        <option value="dates">某些日期</option><option value="object">某个项目</option>
      </select></label>
      <fieldset v-if="draft.coverage === 'dates'">
        <legend>对应日期{{ draft.category === 'lodging' ? '（入住那晚）' : '' }}</legend>
        <p v-if="!dates.length">请先保存旅行日期，也可以改为选择对应项目。</p>
        <label v-for="day in dates" :key="day" class="v2-check"><input v-model="draft.dates" type="checkbox" :value="day" :aria-label="`费用对应 ${day}`" />{{ day }}</label>
      </fieldset>
      <label v-else>对应项目<select v-model="draft.itemId" aria-label="费用对应项目">
        <option value="">请选择</option><option v-for="entry in travel.state.snapshot?.entries || []" :key="entry.item_id" :value="entry.item_id">{{ entry.title }}</option>
      </select></label>
      <label>支付范围<select v-model="draft.scope" aria-label="支付范围"><option value="full">全额</option><option value="partial">部分</option></select></label>
      <label v-if="draft.scope === 'partial'">尚欠金额（元，不填表示未知）<input v-model="draft.outstanding" type="number" min="0" step="0.01" aria-label="尚欠金额" /></label>
      <p v-for="error in errors" :key="error" class="v2-error" role="alert">{{ error }}</p>
      <button class="button primary" :disabled="travel.state.busy">记录已付费用</button>
    </form>
  </section>
</template>
