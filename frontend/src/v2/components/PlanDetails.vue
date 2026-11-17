<script setup lang="ts">
import { computed } from 'vue'
import { travel } from '../store'
import { fieldLabel, OUTCOME_LABELS } from '../utils'
import type { Activity, Json } from '../types'
const props = defineProps<{ plan: Json; activities: Activity[] }>()
const knownPriceCount = computed(
  () =>
    props.activities.filter(
      (row) => row.kind !== 'rest' && row.cost?.known === true && Number.isInteger(row.cost.amount_minor),
    ).length,
)
const title = (id: string) =>
  props.activities.find((row) => row.activity_id === id || row.item_id === id)?.title ||
  travel.state.snapshot?.entries.find((row) => row.item_id === id)?.title ||
  id
function assumptionText(assumption: Json) {
  if (assumption.code === 'in_park_transition_estimate')
    return `园内场次间隔为估计缓冲：${assumption.minutes} 分钟。${assumption.detail || ''}`
  if (assumption.code === 'entry_overhead_estimate')
    return `必要进出园预留估计时间：${assumption.minutes} 分钟。${assumption.detail || ''}`
  return assumption.detail || assumption.code
}
</script>
<template>
  <section class="v2-panel">
    <h2>费用</h2>
    <p v-if="knownPriceCount === 0">暂无已知价格</p>
    <p v-else>
      已知部分合计 ¥{{ ((plan.costs?.known_minor ?? 0) / 100).toFixed(2)
      }}<template v-if="plan.costs?.unknown_items?.length"
        >（另有 {{ plan.costs.unknown_items.length }} 项价格未知）</template
      >
    </p>
    <template v-if="plan.costs?.unknown_items?.length"
      ><p>以下费用未知，不视为免费：</p>
      <ul>
        <li v-for="id in plan.costs.unknown_items" :key="id">
          {{ id.startsWith('transfer:') ? '城市转场费用' : title(id) }}
        </li>
      </ul></template
    >
    <p v-if="knownPriceCount > 0">按当前估价核算，以实际消费为准。</p>
  </section>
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
        ><small
          v-if="
            outcome.reason &&
            !['selected', 'backup_not_used', 'not_selected_in_this_solution'].includes(
              outcome.reason,
            )
          "
          >{{ fieldLabel(outcome.reason) }}</small
        >
      </div>
    </div>
  </section>
  <section class="v2-panel">
    <h2>假设与说明</h2>
    <p v-if="!plan.assumptions?.length" class="v2-muted">本次没有附加假设</p>
    <p v-for="(assumption, index) in plan.assumptions || []" :key="index">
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
