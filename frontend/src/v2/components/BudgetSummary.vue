<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError } from '../client'
import { travel } from '../store'
import { budgetBalanceLine, CATEGORY_LABELS, formatMoney, pendingPriceText } from '../tripDetails'
import type { BudgetSummary, Costs } from '../types'
const props = defineProps<{ candidateId?: string; stale?: boolean; planSummary?: BudgetSummary; costs?: Costs }>()
const fetched = ref<BudgetSummary | null>(null), error = ref(''), loading = ref(false)
const candidateExpired = ref(false)
const stale = computed(() => props.stale || candidateExpired.value)
const summary = computed(() => props.planSummary ?? fetched.value)
const hasBudget = computed(() => (props.planSummary?.budget ?? travel.state.requirements?.fields.budget)?.state === 'value')
const balance = computed(() => summary.value && budgetBalanceLine(summary.value))
const isRemainingBudget = computed(() => summary.value?.budget?.value?.mode === 'remaining')
const budgetAmount = computed(() => isRemainingBudget.value ? summary.value?.budget?.value?.amount_minor : summary.value?.cap_minor)
const limitedCategories = computed(() => {
  const included = summary.value?.included_categories
  if (!included || !props.costs) return ''
  const categories = [...Object.keys(props.costs.by_category || {}), ...(props.costs.items || []).map((item) => item.category)]
  return categories.some((category) => !included.includes(category)) ? included.map((category) => CATEGORY_LABELS[category] || '其他').join('、') : ''
})
// The full-trip estimate sits directly above this card. Repeat it only if the budget covers a different amount or scope.
const showPending = computed(() => {
  const pending = summary.value?.estimated_pending
  return !!pending && (pending.reason === 'no_candidate' || !props.costs || !!limitedCategories.value ||
    pending.known_total_minor !== props.costs.known_total_minor || pending.unknown_count !== props.costs.unknown_count)
})
let generation = 0
watch([
  () => props.candidateId,
  () => props.stale,
  () => props.planSummary,
  hasBudget,
  () => travel.state.trip?.trip_id,
  () => travel.state.requirements?.revision,
  () => travel.state.trip?.expense_revision,
  () => travel.state.trip?.lodging_revision,
], async () => {
  const current = ++generation
  fetched.value = null
  error.value = ''
  loading.value = false
  candidateExpired.value = false
  if (props.planSummary || !hasBudget.value || !travel.state.trip || props.stale) return
  loading.value = true
  try {
    const result = await travel.budgetSummary(props.candidateId)
    if (current === generation) fetched.value = result
  } catch (failure) {
    if (current === generation) {
      if (failure instanceof ApiError && failure.status === 409 && failure.code === 'candidate_not_current')
        candidateExpired.value = true
      else error.value = (failure as Error).message
    }
  } finally {
    if (current === generation) loading.value = false
  }
}, { immediate: true })
</script>
<template>
  <section v-if="hasBudget" class="v2-panel" data-testid="budget-summary">
    <header class="v2-finance-heading"><h2>预算</h2>
      <p v-if="!stale && budgetAmount != null" class="v2-finance-caption">{{ isRemainingBudget ? '设定余额' : '总预算' }} {{ formatMoney(budgetAmount) }}</p>
    </header>
    <p v-if="stale" class="v2-notice">安排所用的信息有变化，请重新安排行程再看预算。</p>
    <p v-else-if="error" class="v2-notice">{{ error }}。你可以重新安排行程再看预算。</p>
    <p v-else-if="loading">正在估算费用…</p>
    <template v-else-if="summary && balance">
      <dl class="v2-cost-summary v2-budget-lines">
        <div v-if="summary.paid_included_minor"><dt>已记付款</dt><dd>{{ formatMoney(summary.paid_included_minor) }}</dd></div>
        <div v-if="summary.known_outstanding_minor"><dt>已记欠款</dt><dd>{{ formatMoney(summary.known_outstanding_minor) }}</dd></div>
        <div v-if="summary.unknown_outstanding.length"><dt>金额待确认的欠款</dt><dd>{{ summary.unknown_outstanding.length }} 笔</dd></div>
        <div v-if="showPending"><dt>{{ summary.estimated_pending.unknown_count ? '预算内已知待付' : '预算内预计待付' }}</dt>
          <dd>{{ pendingPriceText(summary.estimated_pending) }}</dd>
          <dd v-if="limitedCategories" class="v2-finance-scope">计入{{ limitedCategories }}</dd></div>
        <div class="v2-budget-balance" :class="{ 'is-over': balance.over }"><dt>{{ balance.label }}</dt><dd>{{ balance.text }}</dd></div>
      </dl>
    </template>
  </section>
</template>
