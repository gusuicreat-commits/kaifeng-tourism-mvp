<script setup lang="ts">
import { computed, reactive, ref, useId, watch } from 'vue'
import { travel } from '../store'
import { CATEGORY_LABELS, formatMoney, moneyToMinor } from '../tripDetails'
import { dateRange } from '../requirements'
const open = ref(false), errors = ref<string[]>([])
const trigger = ref<HTMLButtonElement>(), form = ref<HTMLFormElement>()
const outstandingHint = useId()
const intercityPaid = ref<number>(), expenseSummaryError = ref(false)
const draft = reactive({ amount: '', category: 'lodging', coverage: 'dates', dates: [] as string[],
  itemId: '', scope: 'full', outstanding: '' })
watch(open, (expanded) => (expanded ? form.value : trigger.value)?.focus({ preventScroll: true }), { flush: 'post' })
// 住宿付款记在游客勾选时看到的那家名下：记下打开表单时的住宿版本；填的过程中住宿在别处改了，
// 清掉已勾的入住日期，请游客看清日期旁现在是哪家再勾。
const seenLodging = ref<number>(), stayNotice = ref('')
watch(open, (expanded) => {
  if (!expanded) return
  seenLodging.value = travel.state.trip?.lodging_revision
  stayNotice.value = ''
})
watch(() => travel.state.trip?.lodging_revision, (revision) => {
  if (!open.value || revision === seenLodging.value) return
  seenLodging.value = revision
  if (draft.category !== 'lodging' || !draft.dates.length) return
  draft.dates = []
  stayNotice.value = '住宿刚改过，请看一下日期旁现在是哪家，再勾选入住那晚'
})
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
// 住宿付款记在这晚现在定的那家名下，日期旁写明是哪家。
function stayLabel(night: string) {
  return travel.state.trip?.overnights?.find((row) => row.night_date === night)?.place.label || ''
}
async function save() {
  errors.value = []
  const amount = moneyToMinor(draft.amount)
  const hasOutstanding = String(draft.outstanding).trim() !== ''
  const outstanding = hasOutstanding ? moneyToMinor(draft.outstanding) : null
  if (amount === null || amount <= 0) errors.value.push('已付金额须大于零，最多两位小数')
  if (draft.coverage === 'dates' && (!draft.dates.length || draft.dates.some((day) => !dates.value.includes(day))))
    errors.value.push('请选择这笔费用对应的旅行日期')
  if (draft.coverage === 'object' && !draft.itemId) errors.value.push('请选择这笔费用对应的项目')
  if (draft.scope === 'partial' && hasOutstanding && outstanding === null)
    errors.value.push('尚欠金额须为非负金额，最多两位小数')
  if (errors.value.length) return
  await travel.recordExpense({
    kind: 'payment', amount_minor: amount, currency: 'CNY', category: draft.category,
    covered_dates: draft.coverage === 'dates' ? draft.dates : [],
    covered_item_id: draft.coverage === 'object' ? draft.itemId : null,
    payment_scope: draft.scope, outstanding_minor: draft.scope === 'partial' ? outstanding : null,
    expected_lodging_revision: seenLodging.value,
    provenance: { channel: 'card' },
  })
  open.value = false
  draft.amount = draft.outstanding = stayNotice.value = ''
}
</script>
<template>
  <section id="expenses" class="v2-panel v2-field-card" tabindex="-1" data-testid="expense-entry">
    <div class="v2-heading">
      <h2>{{ open ? '记一笔已付费用' : '费用' }}</h2>
      <button v-if="!open" ref="trigger" class="button" type="button" @click="open = true">记一笔已付费用</button>
    </div>
    <p v-if="intercityPaid !== undefined" class="v2-muted">另有{{ CATEGORY_LABELS.intercity_transport }} {{ formatMoney(intercityPaid) }}，不计入预算</p>
    <p v-else-if="expenseSummaryError" class="v2-notice">暂时无法读取已记费用。</p>
    <form v-if="open" ref="form" class="v2-expense-form" aria-label="记一笔已付费用" tabindex="-1" novalidate @submit.prevent="travel.run(save)">
      <div class="v2-expense-group">
        <div class="v2-form-grid">
          <label class="v2-polished-field">已付金额（元）<input v-model="draft.amount" type="number" min="0.01" step="0.01" inputmode="decimal" aria-label="已付金额" /></label>
          <label class="v2-polished-field">类别<select v-model="draft.category" aria-label="已付费用类别">
            <option v-for="(label, category) in CATEGORY_LABELS" :key="category" :value="category">{{ label }}</option>
          </select></label>
        </div>
        <p v-if="draft.category === 'intercity_transport'" class="v2-form-hint">{{ CATEGORY_LABELS.intercity_transport }}不计入预算。预算只算在开封的花费。</p>
      </div>
      <div class="v2-expense-group">
        <label class="v2-polished-field">费用对应<select v-model="draft.coverage" aria-label="费用按日期还是按项目">
          <option value="dates">按日期</option><option value="object">按项目</option>
        </select></label>
        <fieldset v-if="draft.coverage === 'dates'" class="v2-expense-dates">
          <legend>日期<small v-if="draft.category === 'lodging'">入住那晚</small></legend>
          <p v-if="stayNotice && dates.length" class="v2-notice" role="status">{{ stayNotice }}</p>
          <p v-if="!dates.length" class="v2-form-hint">先保存旅行日期，或改为按项目。</p>
          <div v-else class="v2-expense-date-options">
            <label v-for="day in dates" :key="day" class="v2-check"><input v-model="draft.dates" type="checkbox" :value="day" :aria-label="`费用对应 ${day}`" />{{ day }}<small v-if="draft.category === 'lodging' && stayLabel(day)" class="v2-expense-stay">{{ stayLabel(day) }}</small></label>
          </div>
        </fieldset>
        <label v-else class="v2-polished-field">对应项目<select v-model="draft.itemId" aria-label="费用对应项目">
          <option value="">请选择</option><option v-for="entry in travel.state.snapshot?.entries || []" :key="entry.item_id" :value="entry.item_id">{{ entry.title }}</option>
        </select></label>
      </div>
      <div class="v2-expense-group">
        <label class="v2-polished-field">支付范围<select v-model="draft.scope" aria-label="支付范围"><option value="full">全额</option><option value="partial">部分</option></select></label>
        <div v-if="draft.scope === 'partial'" class="v2-expense-group">
          <label class="v2-polished-field">尚欠金额（元）<input v-model="draft.outstanding" type="number" min="0" step="0.01" inputmode="decimal" aria-label="尚欠金额" :aria-describedby="outstandingHint" /></label>
          <small :id="outstandingHint" class="v2-form-hint">留空表示未知。</small>
        </div>
      </div>
      <p v-for="error in errors" :key="error" class="v2-error" role="alert">{{ error }}</p>
      <div class="v2-expense-actions">
        <button class="button secondary v2-form-action" type="button" :disabled="travel.state.busy" @click="open = false">取消</button>
        <button class="button primary v2-form-action" type="submit" :disabled="travel.state.busy">记录已付费用</button>
      </div>
    </form>
  </section>
</template>
