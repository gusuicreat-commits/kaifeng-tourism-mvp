<script setup lang="ts">
import { computed, inject } from 'vue'
import { routeLocationKey } from 'vue-router'
import CostsCard from './CostsCard.vue'
import BudgetSummary from './BudgetSummary.vue'
import { travel } from '../store'
import { fieldLabel, FIELD_LABELS, OUTCOME_LABELS, travelerNotes } from '../utils'
import type { Activity, Json } from '../types'
const props = defineProps<{ plan: Json; activities: Activity[]; historical?: boolean }>()
const route = inject(routeLocationKey, null)
const debug = computed(() => route?.query.debug === '1')
const assumptions = computed<Json[]>(() => props.plan.assumptions || [])
const notes = computed(() => travelerNotes(assumptions.value))
const debugAssumptions = computed(() => {
  const seen = new Set<string>()
  return assumptions.value.filter((row) => {
    const key = JSON.stringify([row.code, row.detail])
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
})
const title = (id: string) =>
  props.activities.find((row) => row.activity_id === id || row.item_id === id)?.title ||
  travel.state.snapshot?.entries.find((row) => row.item_id === id)?.title ||
  (debug.value ? id : '所选项目')
const itineraryDays = computed<Json[]>(() => {
  if (props.plan.days?.length) return props.plan.days
  if (Array.isArray(props.plan.day)) return [{ date: props.plan.date, activities: props.plan.day }]
  return props.plan.day ? [props.plan.day] : []
})
const tripDates = computed<string[]>(() => itineraryDays.value.map((day) => day.date).filter(Boolean))
const shortStatuses: Record<string, string> = {
  scheduled: '已安排',
  backup_not_used: '候补未用',
  alternative_not_used: '备选未用',
  facts_missing: '缺少资料',
  user_info_missing: '待补信息',
  review_rejected: '暂不能确认',
  not_found_yet: '尚未排定',
}
function dateCaption(date: string, showYear: boolean) {
  const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date)
  return parts ? `${showYear ? `${parts[1]}年` : ''}${Number(parts[2])}月${Number(parts[3])}日` : date
}
function outcomeTiming(outcome: Json) {
  const arranged = itineraryDays.value.filter((day) => day.date && day.activities?.some((row: Json) =>
    row.item_id === outcome.item_id || row.satisfies_items?.includes(outcome.item_id)))
  const related = !arranged.length && typeof outcome.date === 'string' && !!outcome.date
  const dates: string[] = arranged.length ? arranged.map((day) => day.date) : related ? [outcome.date] : []
  const trip = tripDates.value
  if (!dates.length || (trip.length === 1 && dates[0] === trip[0])) return null
  const showYear = !trip.length || new Set([...trip, ...dates].map((date) => date.slice(0, 4))).size > 1
  return { related, dates: dates.map((date) => ({ date, text: dateCaption(date, showYear) })) }
}
const outcomes = computed<Json[]>(() => props.plan.interest_outcomes || [])
const interestGroups = computed(() => [
  { group: 'play', label: '玩' }, { group: 'eat', label: '吃' },
].map(({ group, label }) => ({
  group, label,
  rows: outcomes.value.filter((outcome) => outcome.group === group).map((outcome) => {
    const description = Object.hasOwn(OUTCOME_LABELS, outcome.status) ? OUTCOME_LABELS[outcome.status] : ''
    const status = Object.hasOwn(shortStatuses, outcome.status) ? shortStatuses[outcome.status] :
      description ? '未安排' : '安排待确认'
    const fieldReason = outcome.reason && !['selected', 'backup_not_used', 'alternative_not_used', 'not_selected_in_this_solution', 'calculation_incomplete'].includes(outcome.reason) &&
      Object.hasOwn(FIELD_LABELS, outcome.reason) ? fieldLabel(outcome.reason) : ''
    const reason = outcome.reason_text || fieldReason || (status === '未安排' ? description : '')
    return {
      id: outcome.item_id, title: title(outcome.item_id), status, scheduled: outcome.status === 'scheduled',
      timing: outcomeTiming(outcome), reason,
      preferences: [...new Set<string>(outcome.unmet_preferences || [])].filter((text) => text && text !== reason),
    }
  }),
})).filter((group) => group.rows.length))
function assumptionText(assumption: Json) {
  if (assumption.code === 'in_park_transition_estimate')
    return `园内项目移动预留 ${assumption.minutes} 分钟（估计值，无路网依据）。`
  if (assumption.code === 'entry_overhead_estimate')
    return `必要进出园预留估计时间：${assumption.minutes} 分钟。${assumption.detail || ''}`
  return assumption.detail || assumption.code
}
</script>
<template>
  <CostsCard :costs="plan.costs" :activities="activities" :days="plan.days" />
  <BudgetSummary v-if="!historical" :candidate-id="plan.candidate_id || plan.source_candidate_id"
    :plan-summary="plan.budget_summary" :costs="plan.costs" :stale="!plan.budget_summary && plan.is_current_input === false" />
  <section v-if="interestGroups.length" class="v2-panel v2-interest-panel" aria-labelledby="v2-interest-outcomes">
    <h2 id="v2-interest-outcomes">兴趣去向</h2>
    <div v-for="{ group, label, rows } in interestGroups" :key="group" class="interest-group">
      <h3>{{ label }}</h3>
      <ul class="interest-list" role="list">
        <li v-for="row in rows" :key="row.id" class="interest-row">
          <strong class="interest-name">{{ row.title }}</strong>
          <span class="interest-status" :class="{ 'interest-scheduled': row.scheduled }">{{ row.status }}</span>
          <p v-if="row.timing" class="interest-date">
            <span v-if="row.timing.related">相关日期 </span>
            <template v-for="(day, index) in row.timing.dates" :key="day.date">
              <template v-if="index">、</template><time :datetime="day.date">{{ day.text }}</time>
            </template>
          </p>
          <p v-if="row.reason" class="interest-detail">{{ row.reason }}</p>
          <p v-for="notice in row.preferences" :key="notice" class="interest-detail interest-preference">{{ notice }}</p>
        </li>
      </ul>
    </div>
  </section>
  <section v-if="notes.length" class="v2-panel" aria-labelledby="v2-traveler-notes">
    <h2 id="v2-traveler-notes">出发前提醒</h2>
    <ul>
      <li v-for="note in notes" :key="note.key">
        {{ note.text }}
        <RouterLink v-if="note.edit" to="/trip/requirements" class="text-link">去修改</RouterLink>
      </li>
    </ul>
  </section>
  <slot />
  <template v-if="debug">
    <section class="v2-panel" aria-labelledby="v2-debug-assumptions">
      <h2 id="v2-debug-assumptions">假设与说明（调试）</h2>
      <p v-if="!debugAssumptions.length" class="v2-muted">本次没有附加假设</p>
      <p v-for="(assumption, index) in debugAssumptions" :key="index">
        <code>{{ assumption.code }}</code> · {{ assumptionText(assumption) }}
      </p>
    </section>
    <section class="v2-panel" aria-labelledby="v2-debug-review">
      <h2 id="v2-debug-review">复核问题（调试）</h2>
      <p v-if="!plan.review && !plan.itinerary_version_id">本次没有复核记录</p>
      <p v-else-if="!plan.review?.issues?.length">本次方案复核通过</p>
      <ul v-else>
        <li v-for="(issue, index) in plan.review.issues" :key="index">
          {{ FIELD_LABELS[issue.code] || issue.code }}
          <span v-if="issue.activity_id">· {{ title(issue.activity_id) }}</span>
          <pre class="v2-facts">{{ JSON.stringify(issue, null, 2) }}</pre>
        </li>
      </ul>
    </section>
  </template>
</template>

<style scoped>
.v2-interest-panel > h2 { margin: 0 0 14px; }
.interest-group + .interest-group { margin-top: 16px; }
.interest-group > h3 { margin: 0 0 5px; font-size: 17px; font-weight: 600; line-height: 1.45; }
.interest-list { list-style: none; margin: 0; padding: 0; }
.interest-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max-content;
  align-items: start;
  gap: 4px 10px;
  border-top: 1px solid var(--line-soft);
  padding: 9px 0;
  overflow-wrap: anywhere;
}
.interest-name { font-size: 14px; font-weight: 600; line-height: 1.55; }
.interest-status {
  padding: 2px 7px;
  border-radius: 4px;
  background: var(--paper-deep);
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.45;
  white-space: nowrap;
}
.interest-scheduled { background: var(--pale); color: var(--green); }
.interest-date, .interest-detail {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.55;
}
.interest-date, .interest-detail { grid-column: 1 / -1; }
.interest-date { font-size: 12px; }
.interest-date time { white-space: nowrap; }
.interest-preference { border-inline-start: 2px solid var(--line); padding-inline-start: 7px; }
</style>
