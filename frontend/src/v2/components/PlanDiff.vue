<script setup lang="ts">
import { computed } from 'vue'
import type { PlanDiff } from '../types'
import { minuteToClock } from '../utils'

const props = defineProps<{ diff: Partial<PlanDiff> }>()
const groups = computed(() => {
  const diff = props.diff
  const title = (id: string) => diff.activities?.[id]?.title || '行程活动'
  const date = (value?: string) => value?.slice(5)
  const cost = diff.cost_change
  const fees: string[] = []
  if (cost && cost.before_known !== cost.after_known)
    fees.push(`已知费用 ${(cost.before_known / 100).toFixed(2)} → ${(cost.after_known / 100).toFixed(2)} 元`)
  if (cost?.unknown_delta)
    fees.push(`价格待确认的项目${cost.unknown_delta > 0 ? '增加' : '减少'} ${Math.abs(cost.unknown_delta)} 项`)
  else if (cost?.unknown_changed) fees.push('价格待确认的项目有变化')
  return [
    { label: '新增', lines: (diff.added ?? []).map((id) => {
      const slot = diff.activities?.[id]?.after
      return slot ? `${date(slot.date)} 新增 ${minuteToClock(slot.start)} ${title(id)}` : title(id)
    }) },
    { label: '移除', lines: (diff.removed ?? []).map((id) =>
      `${date(diff.activities?.[id]?.before?.date) || ''} 移除 ${title(id)}`.trim()) },
    { label: '跨日移动', lines: (diff.moved_day ?? []).map((row) => `${title(row.activity_id)} ${date(row.from)} → ${date(row.to)}`) },
    { label: '时间变化', lines: (diff.time_changed ?? []).map((row) => {
      const fields = ([['start', '开始'], ['end', '结束']] as const)
        .filter(([edge]) => Math.abs(row.from[edge] - row.to[edge]) >= 5)
        .map(([edge, label]) => `${label}时间 ${minuteToClock(row.from[edge])} → ${minuteToClock(row.to[edge])}`)
      return `${date(diff.activities?.[row.activity_id]?.after?.date) || ''} ${title(row.activity_id)} · ${fields.join('，')}`.trim()
    }) },
    { label: '费用变化', lines: fees },
    { label: '未按你想要的方式安排', lines: (diff.soft_tradeoffs ?? []).map((row) => row.text || `${title(row.item_id)}未排入本次方案`) },
    { label: '未改动', lines: (diff.unchanged_dates ?? []).map((day) => `${date(day)} 未改动`) },
  ].filter((group) => group.lines.length)
})
</script>

<template>
  <section class="v2-panel plan-diff" aria-label="与当前行程相比">
    <h2>与当前行程相比</h2>
    <p v-if="diff.full_trip">全程重排 · 已受保护的安排会保留</p>
    <p v-else-if="diff.dates?.length">调整日期 {{ diff.dates.map((day) => day.slice(5)).join('、') }}</p>
    <p v-if="!groups.length" class="v2-muted">没有需要列出的变化。</p>
    <div v-for="group in groups" :key="group.label">
      <h3>{{ group.label }}</h3>
      <ul><li v-for="(line, index) in group.lines" :key="index">{{ line }}</li></ul>
    </div>
  </section>
</template>

<style scoped>
.plan-diff { min-width: 0; overflow-wrap: anywhere; }
.plan-diff ul { padding-inline-start: 1.25rem; }
</style>
