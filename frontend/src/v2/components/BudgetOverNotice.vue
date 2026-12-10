<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { travel } from '../store'
import { budgetBalanceLine, formatMoney } from '../tripDetails'
import type { BudgetSummary, CostItem } from '../types'

// 对话理解总纲 v1.4（用户 2026-12-01 同意）：方案超出预算时，在最上面直接说清超了多少、
// 是不是游客自己选的必去 / 必吃本身就超了、可以怎么办。只改显示，不改怎么排。
const props = defineProps<{ candidateId?: string | null; items?: CostItem[] }>()
const summary = ref<BudgetSummary | null>(null)
const budget = computed(() => travel.state.requirements?.fields.budget)
let generation = 0
watch([
  () => props.candidateId,
  () => budget.value?.state,
  () => travel.state.trip?.trip_id,
  () => travel.state.requirements?.revision,
  () => travel.state.trip?.expense_revision,
  () => travel.state.trip?.lodging_revision,
], async () => {
  const current = ++generation
  summary.value = null
  if (!props.candidateId || budget.value?.state !== 'value' || !travel.state.trip) return
  try {
    const result = await travel.budgetSummary(props.candidateId)
    if (current === generation) summary.value = result
  } catch {
    // 下方预算卡片会显示读取失败；这里不重复报错。
  }
}, { immediate: true })

const balance = computed(() => summary.value && budgetBalanceLine(summary.value))
const over = computed(() => !!balance.value?.over)
const mustTitles = computed(() => {
  const basket = travel.state.trip?.basket
  const titles = new Map<string, string>()
  for (const group of Object.values(basket || {})) for (const item of group?.must || []) titles.set(item.item_id, item.title)
  return titles
})
const mustCosts = computed(() => {
  const included = summary.value?.included_categories
  const totals = new Map<string, number>()
  for (const item of props.items || []) {
    const id = typeof item.item_id === 'string' ? item.item_id : null
    if (!id || !mustTitles.value.has(id) || !item.known || item.amount_minor == null) continue
    if (included && !included.includes(item.category)) continue
    totals.set(id, (totals.get(id) || 0) + item.amount_minor)
  }
  return [...totals].filter(([, minor]) => minor > 0).map(([id, minor]) => ({ id, title: mustTitles.value.get(id)!, minor }))
    .sort((a, b) => b.minor - a.minor)
})
const mustTotal = computed(() => mustCosts.value.reduce((sum, row) => sum + row.minor, 0))
const cap = computed(() => summary.value?.budget?.value?.mode === 'remaining' ? null : summary.value?.cap_minor ?? null)
const mustAlone = computed(() => cap.value != null && mustCosts.value.length > 0 && mustTotal.value > cap.value)
const soft = computed(() => budget.value?.strength !== 'hard')
</script>

<template>
  <section v-if="over" class="v2-error v2-budget-over" aria-label="预算提醒" data-testid="budget-over">
    <p><strong>这份方案{{ balance!.label }} {{ balance!.text }}</strong><template v-if="cap != null">（你设的预算共 {{ formatMoney(cap) }}）</template>。</p>
    <p v-if="mustAlone">
      光你选的必去、必吃就要约 {{ formatMoney(mustTotal) }}：<template v-for="(row, index) in mustCosts" :key="row.id"
        >{{ index ? '、' : '' }}{{ row.title }} {{ formatMoney(row.minor) }}</template>，已经超过预算。
    </p>
    <p v-if="soft">预算是“尽量不超”，所以照样给出了方案。</p>
    <p>
      想省钱：在下面行程里点那一站的“调整这一站”删掉它，就能省下它的费用；或者
      <RouterLink class="text-link" to="/trip/requirements#budget">调高预算</RouterLink>。
    </p>
  </section>
</template>

<style scoped>
.v2-budget-over { display: grid; gap: 6px; }
.v2-budget-over p { margin: 0; }
</style>
