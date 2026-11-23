<script setup lang="ts">
import { computed } from 'vue'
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
function title(item: Costs['items'][number]) {
  if (item.night) return props.days?.find((day) => day.date === item.night)?.end?.label ||
    travel.state.trip?.overnights?.find((row) => row.night_date === item.night)?.place.label || '住宿'
  if (item.transfer) return '两站之间的交通'
  return props.activities.find((row) => (item.activity_id && row.activity_id === item.activity_id) ||
    (item.item_id && row.item_id === item.item_id))?.title ||
    travel.state.snapshot?.entries.find((row) => row.item_id === item.item_id)?.title || '对应项目待确认'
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
    <ul class="v2-cost-items">
      <li v-for="(item, index) in items" :key="index" :data-cost-category="item.category">
        <div class="v2-heading"><strong>{{ CATEGORY_LABELS[item.category] || '其他' }} · {{ title(item) }}</strong>
          <span>{{ item.known ? formatMoney(item.amount_minor) : `未知 · ${priceReason(item.reason, item.ticket_first_date?.slice(5))}` }}</span></div>
        <small>{{ item.date }} · {{ unitLabel(item.unit) }}<template v-if="item.quantity != null"> · 数量 {{ item.quantity }}</template></small>
        <p v-if="item.covered_by_expense_id" class="v2-notice">你已支付，预计待付费用里已扣除</p>
        <p v-else-if="item.known && item.reason" class="v2-muted">{{ priceReason(item.reason, item.ticket_first_date?.slice(5)) }}</p>
      </li>
    </ul>
    <p v-if="costs?.expense_offset_note" class="v2-muted">{{ costs.expense_offset_note }}</p>
    <p v-if="hasKnownPrices" class="v2-muted">每项都已按数量算出总价，最终以实际消费为准。</p>
    <RouterLink
      v-if="(costs?.full_price_estimate_count ?? 0) > 0 || items.some((item) => item.reason === 'party_breakdown_needed')"
      to="/trip/requirements#party"
      class="text-link"
    >填写人群构成，按优惠票价估算 →</RouterLink>
  </section>
</template>
