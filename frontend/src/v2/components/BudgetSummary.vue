<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { travel } from '../store'
import { budgetBalance, budgetStatus, formatMoney, pendingPriceText } from '../tripDetails'
import type { BudgetSummary } from '../types'
const props = defineProps<{ candidateId?: string; stale?: boolean; planSummary?: BudgetSummary }>()
const fetched = ref<BudgetSummary | null>(null), error = ref(''), loading = ref(false)
const summary = computed(() => props.planSummary ?? fetched.value)
const hasBudget = computed(() => (props.planSummary?.budget ?? travel.state.requirements?.fields.budget)?.state === 'value')
const remaining = computed(() => summary.value ? budgetBalance(summary.value) : null)
let generation = 0
watch(() => [props.candidateId, props.stale, props.planSummary, hasBudget.value, travel.state.trip?.trip_id,
  travel.state.requirements?.revision, travel.state.trip?.expense_revision, travel.state.trip?.lodging_revision], async () => {
  const current = ++generation
  fetched.value = null
  error.value = ''
  loading.value = false
  if (props.planSummary || !hasBudget.value || !travel.state.trip || props.stale) return
  loading.value = true
  try {
    const result = await travel.budgetSummary(props.candidateId)
    if (current === generation) fetched.value = result
  } catch (failure) {
    if (current === generation) error.value = (failure as Error).message
  } finally {
    if (current === generation) loading.value = false
  }
}, { immediate: true })
</script>
<template>
  <section v-if="hasBudget" class="v2-panel" data-testid="budget-summary">
    <h2>预算</h2>
    <p v-if="stale" class="v2-notice">安排所用的信息有变化，请重新安排行程再看预算。</p>
    <p v-else-if="error" class="v2-notice">{{ error }}。你可以重新安排行程再看预算。</p>
    <p v-else-if="loading">正在估算费用…</p>
    <template v-else-if="summary">
      <dl class="v2-cost-summary">
        <div><dt>已付（计入）</dt><dd>{{ formatMoney(summary.paid_included_minor) }}</dd></div>
        <div><dt>预计待付（已知部分）</dt><dd>{{ pendingPriceText(summary.estimated_pending) }}</dd></div>
        <div><dt>已记录尚欠（已知部分）</dt><dd>{{ formatMoney(summary.known_outstanding_minor) }}</dd></div>
        <div><dt>价格未知</dt><dd v-if="summary.estimated_pending.reason === 'no_candidate'">还没排好行程，待付费用未知<template v-if="summary.unknown_outstanding.length">。另有 {{ summary.unknown_outstanding.length }} 项欠款金额未知</template></dd>
          <dd v-else>{{ (summary.estimated_pending.unknown_count ?? 0) + summary.unknown_outstanding.length }} 项</dd></div>
        <div><dt>{{ remaining !== null && remaining < 0 ? '超出（按已知部分）' : '剩余（扣除已知待付后）' }}</dt><dd>{{ remaining === null ? '未知' : formatMoney(Math.abs(remaining)) }}</dd></div>
      </dl>
      <p :class="!summary.complete ? 'v2-notice' : remaining !== null && remaining < 0 ? 'v2-error' : ''">{{ budgetStatus(summary) }}</p>
      <p v-for="note in summary.notes" :key="note" class="v2-muted">{{ note }}</p>
    </template>
  </section>
</template>
