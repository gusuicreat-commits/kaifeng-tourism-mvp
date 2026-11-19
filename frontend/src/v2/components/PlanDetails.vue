<script setup lang="ts">
import { computed } from 'vue'
import CostsCard from './CostsCard.vue'
import BudgetSummary from './BudgetSummary.vue'
import { travel } from '../store'
import { fieldLabel, OUTCOME_LABELS } from '../utils'
import type { Activity, Json } from '../types'
const props = defineProps<{ plan: Json; activities: Activity[]; historical?: boolean }>()
const assumptions = computed(() => (props.plan.assumptions || []).filter((row: Json) => row.code !== 'weather_unavailable'))
const title = (id: string) =>
  props.activities.find((row) => row.activity_id === id || row.item_id === id)?.title ||
  travel.state.snapshot?.entries.find((row) => row.item_id === id)?.title ||
  id
function outcomeDates(outcome: Json) {
  if ((props.plan.days?.length || 0) <= 1) return ''
  const days = props.plan.days.filter((day: Json) => day.activities.some((row: Json) =>
    row.item_id === outcome.item_id || row.satisfies_items?.includes(outcome.item_id)))
  if (days.length) return `安排日期：${days.map((day: Json) => day.date).join('、')}`
  return outcome.date ? `相关日期：${outcome.date}` :
    `旅行日期：${props.plan.days.map((day: Json) => day.date).join('、')}；尚未安排日期`
}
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
    :plan-summary="plan.budget_summary" :stale="!plan.budget_summary && plan.is_current_input === false" />
  <section class="v2-panel">
    <h2>兴趣去向</h2>
    <div
      v-for="[group, label] in [
        ['play', '玩'],
        ['eat', '吃'],
      ]"
      :key="group"
    >
      <h3>{{ label }}</h3>
      <p v-if="!plan.interest_outcomes?.some((row: Json) => row.group === group)" class="v2-muted">
        本次无此组目标
      </p>
      <div
        v-for="outcome in plan.interest_outcomes?.filter((row: Json) => row.group === group) || []"
        :key="outcome.item_id"
        class="v2-list-row"
      >
        <strong>{{ title(outcome.item_id) }}</strong
        ><span>{{ OUTCOME_LABELS[outcome.status] || outcome.status }}</span
        ><small v-if="outcomeDates(outcome)">{{ outcomeDates(outcome) }}</small><small
          v-if="outcome.reason_text"
          >{{ outcome.reason_text }}</small
        ><small v-else-if="
            outcome.reason &&
            !['selected', 'backup_not_used', 'not_selected_in_this_solution'].includes(
              outcome.reason,
            )
          "
          >{{ fieldLabel(outcome.reason) }}</small
        >
        <small v-for="notice in outcome.unmet_preferences || []" :key="notice">{{ notice }}</small>
      </div>
    </div>
  </section>
  <section class="v2-panel">
    <h2>假设与说明</h2>
    <p v-if="!assumptions.length" class="v2-muted">本次没有附加假设</p>
    <p v-for="(assumption, index) in assumptions" :key="index">
      {{ assumptionText(assumption) }}
    </p>
  </section>
  <section v-if="plan.review" class="v2-panel">
    <h2>复核问题</h2>
    <p v-if="!plan.review.issues?.length">本次方案复核通过</p>
    <ul v-else>
      <li v-for="(issue, index) in plan.review.issues" :key="index">
        {{ fieldLabel(issue.code) }}
        <span v-if="issue.activity_id">· {{ title(issue.activity_id) }}</span>
        <pre class="v2-facts">{{ JSON.stringify(issue, null, 2) }}</pre>
      </li>
    </ul>
  </section>
</template>
