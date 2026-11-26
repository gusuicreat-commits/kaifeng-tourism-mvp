<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown } from 'lucide-vue-next'
import { RouterLink } from 'vue-router'
import { CATEGORY_LABELS, formatMoney, priceReason, unitLabel } from '../tripDetails'
import type { Activity, Costs, PlanDay } from '../types'
import { travel } from '../store'
interface CountedCosts extends Costs {
  items: (Costs['items'][number] & { ticket_first_date?: string | null })[]
  known_count?: number
  full_price_estimate_count?: number
  by_category: Record<string, Costs['by_category'][string] & { known_count?: number }>
}
const props = defineProps<{ costs?: CountedCosts; activities: Activity[]; days?: PlanDay[] }>()
const items = computed(() => props.costs?.items || [])
const knownItems = computed(() => items.value.filter((item) => item.known && Number.isSafeInteger(item.amount_minor)))
const hasKnownPrices = computed(() => (props.costs?.known_count ?? knownItems.value.length) > 0)
const categoryTotals = computed(() => Object.entries(props.costs?.by_category || {}).map(([category, total]) => ({
  category, ...total,
  hasKnownPrice: total.known_count === undefined
    ? knownItems.value.some((item) => item.category === category)
    : total.known_count > 0,
})))
const MEALS: Record<string, string> = { breakfast: '早饭', lunch: '午饭', dinner: '晚饭' }
function activityOf(item: Costs['items'][number]) {
  return props.activities.find((row) => (item.activity_id && row.activity_id === item.activity_id) ||
    (item.item_id && row.item_id === item.item_id))
}
// "午饭" for a planned meal, so two meals at the same restaurant on one day read as two different meals.
function mealOf(row?: Activity) {
  if (!row || row.kind !== 'meal') return ''
  const need = (row.satisfies_meals as string[] | undefined)?.[0] || ''
  const label = MEALS[need.split(':')[2]] || MEALS[row.activity_id.split(':')[3]] || ''
  return label && label !== row.title ? label : ''
}
function title(item: Costs['items'][number]) {
  if (item.night) return props.days?.find((day) => day.date === item.night)?.end?.label ||
    travel.state.trip?.overnights?.find((row) => row.night_date === item.night)?.place.label || '住宿'
  if (item.transfer) return '两站之间的交通'
  const row = activityOf(item)
  const meal = mealOf(row)
  return (meal ? `${meal} · ` : '') + (row?.title ||
    travel.state.snapshot?.entries.find((entry) => entry.item_id === item.item_id)?.title || '对应项目待确认')
}
function dish(item: Costs['items'][number]) {
  const row = activityOf(item)
  return row?.kind === 'meal' ? row.meal_pick?.dish || '' : ''
}
// a dish from the basket: say which shop it is eaten at
function shop(item: Costs['items'][number]) {
  const row = activityOf(item)
  const name = (row?.selected_vendor as { title?: string } | null)?.title || ''
  return row && row.kind !== 'meal' && name && name !== row.title ? name : ''
}
</script>
<template>
  <section class="v2-panel" data-testid="costs-card">
    <h2>全程费用</h2>
    <p v-if="!hasKnownPrices">暂无已知价格</p>
    <p v-else>已知部分合计 {{ formatMoney(costs?.known_total_minor) }}</p>
    <p v-if="costs?.unknown_count" class="v2-notice">另有 {{ costs.unknown_count }} 项价格未知，不视为免费</p>
    <dl class="v2-cost-summary">
      <div v-for="total in categoryTotals" :key="total.category">
        <dt>{{ CATEGORY_LABELS[total.category] || '其他' }}（已知小计）</dt>
        <dd v-if="total.hasKnownPrice">{{ formatMoney(total.known_total_minor) }}<small v-if="total.unknown_count"> · {{ total.unknown_count }} 项未知</small></dd>
        <dd v-else>未知 · {{ total.unknown_count }} 项</dd>
      </div>
    </dl>
    <details v-if="items.length" class="v2-cost-breakdown">
      <summary>费用明细 <span>{{ items.length }} 项</span><ChevronDown :size="16" aria-hidden="true" /></summary>
      <ul class="v2-cost-items">
        <li v-for="(item, index) in items" :key="index" :data-cost-category="item.category">
          <div class="v2-heading"><strong>{{ CATEGORY_LABELS[item.category] || '其他' }} · {{ title(item) }}</strong>
            <span>{{ item.known ? formatMoney(item.amount_minor) : `未知 · ${priceReason(item.reason, item.ticket_first_date?.slice(5))}` }}</span></div>
          <small>{{ item.date }}<template v-if="dish(item)"> · 推荐{{ dish(item) }}</template><template v-else-if="shop(item)"> · {{ shop(item) }}</template> · {{ unitLabel(item.unit) }}<template v-if="item.quantity != null"> · 数量 {{ item.quantity }}</template></small>
          <p v-if="item.covered_by_expense_id" class="v2-notice">你已支付，预计待付费用里已扣除</p>
          <p v-else-if="item.known && item.reason" class="v2-muted">{{ priceReason(item.reason, item.ticket_first_date?.slice(5)) }}</p>
        </li>
      </ul>
    </details>
    <p v-if="costs?.expense_offset_note" class="v2-muted">{{ costs.expense_offset_note }}</p>
    <p v-if="hasKnownPrices" class="v2-muted">每项都已按数量算出总价，最终以实际消费为准。</p>
    <RouterLink
      v-if="(costs?.full_price_estimate_count ?? 0) > 0 || items.some((item) => item.reason === 'party_breakdown_needed')"
      to="/trip/requirements#party"
      class="text-link"
    >填写人群构成，按优惠票价估算 →</RouterLink>
  </section>
</template>
