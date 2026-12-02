<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown } from 'lucide-vue-next'
import { RouterLink } from 'vue-router'
import { CATEGORY_LABELS, costQuantity, formatMoney, priceReason } from '../tripDetails'
import type { Activity, CostItem, Costs, PlanDay } from '../types'
import { travel } from '../store'
const props = defineProps<{ costs?: Costs; activities: Activity[]; days?: PlanDay[] }>()
const items = computed(() => props.costs?.items || [])
const MEALS: Record<string, string> = { breakfast: '早饭', lunch: '午饭', dinner: '晚饭' }
function activityOf(item: CostItem): Activity | undefined {
  return (item.activity_id && props.activities.find((row) => row.activity_id === item.activity_id)) ||
    (item.item_id && props.activities.find((row) => row.item_id === item.item_id)) || undefined
}
// "午饭" for a planned meal, so two meals at the same restaurant on one day read as two different meals.
function mealOf(row?: Activity) {
  if (!row || row.kind !== 'meal') return ''
  const need = (row.satisfies_meals as string[] | undefined)?.[0] || ''
  const label = MEALS[need.split(':')[2]] || MEALS[row.activity_id.split(':')[3]] || ''
  return label && label !== row.title ? label : ''
}
function title(item: CostItem): string {
  if (item.night) return props.days?.find((day) => day.date === item.night)?.end?.label ||
    travel.state.trip?.overnights?.find((row) => row.night_date === item.night)?.place.label || ''
  if (item.transfer) {
    const day = props.days?.find((row) => row.date === item.date)
    const leg = day?.transfers?.find((_, index) => item.transfer === `${day.date}:${index}`)
    if (!day || !leg) return ''
    const from = leg.from_activity_id == null ? day.start?.label : day.activities.find((row) => row.activity_id === leg.from_activity_id)?.title
    const to = leg.to_activity_id == null ? day.end?.label : day.activities.find((row) => row.activity_id === leg.to_activity_id)?.title
    return from && to ? `${from}到${to}` : ''
  }
  const row = activityOf(item)
  const meal = mealOf(row)
  return (meal ? `${meal} · ` : '') + (row?.title ||
    travel.state.snapshot?.entries.find((entry) => entry.item_id === item.item_id)?.title || '')
}
function dish(item: CostItem) {
  const row = activityOf(item)
  return row?.kind === 'meal' ? row.meal_pick?.dish || '' : ''
}
// a dish from the basket: say which shop it is eaten at
function shop(item: CostItem) {
  const row = activityOf(item)
  const name = (row?.selected_vendor as { title?: string } | null)?.title || ''
  return row && row.kind !== 'meal' && name && name !== row.title ? name : ''
}
function missingCaption(category: string, missing: CostItem[], count: number) {
  if (!count) return ''
  const namedItems = missing.map(title).filter(Boolean)
  const names = [...new Set(namedItems)]
  const shown = names.slice(0, 2).join('、')
  const abbreviated = names.length > 2 || namedItems.length < count
  const subject = shown ? shown + (abbreviated ? `等 ${count} 项` : '') : `${count} 项`
  const price = category === 'tickets' ? '票价' : '费用'
  return `${subject}${shown ? '的' : ''}${price}待确认，未计入`
}
const categoryTotals = computed(() => {
  const totals = props.costs?.by_category || {}
  const categories = new Set([...Object.keys(totals), ...items.value.map((item) => item.category)])
  return Array.from(categories, (category) => {
    const total = totals[category]
    const rows = items.value.filter((item) => item.category === category)
    const priced = rows.filter((item) => item.known && Number.isSafeInteger(item.amount_minor))
    const missing = rows.filter((item) => !item.known)
    const amount = total?.known_total_minor ?? priced.reduce((sum, item) => sum + item.amount_minor!, 0)
    const unknownCount = total?.unknown_count ?? missing.length
    return { category, amount, unknownCount, hasPrice: (total?.known_count ?? priced.length) > 0 || amount > 0,
      missing: missingCaption(category, missing, unknownCount),
      reference: rows.some((item) => item.price_basis === 'display_reference' && !item.covered_by_expense_id) }
  })
})
const hasKnownPrices = computed(() => (props.costs?.known_count ?? 0) > 0 || (props.costs?.known_total_minor ?? 0) > 0 ||
  categoryTotals.value.some((row) => row.hasPrice))
const unknownCount = computed(() => props.costs?.unknown_count ?? items.value.filter((item) => !item.known).length)
const unlistedCount = computed(() => unknownCount.value - categoryTotals.value.reduce((sum, row) => sum + row.unknownCount, 0))
</script>
<template>
  <section class="v2-panel" data-testid="costs-card">
    <header class="v2-finance-heading">
      <h2>全程费用</h2>
      <p v-if="hasKnownPrices" class="v2-figure"><span>{{ unknownCount ? '已知待付' : '预计待付' }}</span><strong>{{ formatMoney(costs?.known_total_minor) }}</strong></p>
      <p v-else class="v2-finance-caption">暂无已知价格</p>
    </header>
    <dl v-if="categoryTotals.length" class="v2-cost-summary">
      <div v-for="total in categoryTotals" :key="total.category">
        <dt>{{ CATEGORY_LABELS[total.category] || '其他' }}<small v-if="total.reference">含飞猪参考价</small></dt>
        <dd :class="{ 'v2-finance-caption': !total.hasPrice }">{{ total.hasPrice ? formatMoney(total.amount) : '待确认' }}</dd>
        <dd v-if="total.missing" class="v2-cost-missing">{{ total.missing }}</dd>
      </div>
    </dl>
    <p v-if="unlistedCount > 0" class="v2-cost-missing">另有 {{ unlistedCount }} 项费用待确认，未计入</p>
    <details v-if="items.length" class="v2-cost-breakdown">
      <summary>费用明细 <span>{{ items.length }} 项</span><ChevronDown :size="16" aria-hidden="true" /></summary>
      <ul class="v2-cost-items">
        <li v-for="(item, index) in items" :key="index" :data-cost-category="item.category">
          <div class="v2-heading"><strong>{{ CATEGORY_LABELS[item.category] || '其他' }} · {{ title(item) || (item.transfer ? '两站之间的交通' : item.night ? '当晚住宿' : '项目名称待确认') }}</strong>
            <span>{{ item.known ? formatMoney(item.amount_minor) : priceReason(item.reason) }}</span></div>
          <small>
            {{ item.date }}<template v-if="dish(item)"> · 推荐{{ dish(item) }}</template><template v-else-if="shop(item)"> · {{ shop(item) }}</template><template v-if="costQuantity(item)"> · {{ costQuantity(item) }}</template>
            <template v-if="!item.known && item.category === 'tickets' && item.item_id?.startsWith('place:')">
              · <RouterLink :to="{ path: `/item/${item.item_id}`, query: { date: item.date }, hash: '#v2-ticket-reference' }">查看门票参考</RouterLink>
            </template>
          </small>
          <p v-if="item.covered_by_expense_id" class="v2-notice">你已支付，预计待付费用里已扣除</p>
          <p v-else-if="item.price_basis === 'display_reference'" class="v2-muted">飞猪展示价，以预订页为准</p>
          <p v-else-if="item.price_basis === 'vendor_average'" class="v2-muted">按店家人均估算，不是这道菜的价格，以实际消费为准</p>
          <p v-else-if="item.known && item.reason" class="v2-muted">{{ priceReason(item.reason, item.ticket_first_date?.slice(5)) }}</p>
        </li>
      </ul>
    </details>
    <p v-if="costs?.expense_offset_note" class="v2-muted">{{ costs.expense_offset_note }}</p>
    <RouterLink
      v-if="(costs?.full_price_estimate_count ?? 0) > 0 || items.some((item) => item.reason === 'party_breakdown_needed')"
      to="/trip/requirements#party"
      class="text-link"
    >填写人群构成，按优惠票价估算 →</RouterLink>
  </section>
</template>
