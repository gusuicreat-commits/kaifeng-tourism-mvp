<script setup lang="ts">
import WaitingCards from '../components/WaitingCards.vue'
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { travel } from '../store'
import CoverageException from '../components/CoverageException.vue'
import VisitDuration from '../components/VisitDuration.vue'
import { errorMessage } from '../client'
import { fieldLabel, requirementLink } from '../utils'
import { providerReason } from '../tripDetails'
import type { Gap, Job, Json } from '../types'
type JobWithProgress = Job & {
  progress?: { stage: 'routes'; day_index: number; day_count: number; done: number; total: number; started_at: string }
    | { stage: 'solve' } | null
}
const route = useRoute(),
  router = useRouter(),
  id = String(route.params.job_id)
const report = ref<Json | null>(null),
  pollingError = ref('')
let disposed = false,
  timer: ReturnType<typeof setTimeout> | undefined
const job = ref<JobWithProgress | null>(travel.state.job?.job_id === id ? travel.state.job : null)
const preparationTitle = computed(() => {
  if (job.value?.status !== 'preparing') return ''
  if (job.value.progress?.stage === 'routes') return '正在查询交通'
  if (job.value.progress?.stage === 'solve') return '正在为住宿试排行程'
  return ''
})
const routeProgress = computed(() => {
  const progress = job.value?.progress
  if (job.value?.status !== 'preparing' || progress?.stage !== 'routes') return ''
  const { day_index, day_count, done, total, started_at } = progress
  const text = `正在查第 ${day_index}/${day_count} 天的路程：已查 ${done}/${total} 段`
  if (done < 20 || done >= total) return text
  const elapsed = Math.max(0, Date.now() - Date.parse(started_at))
  const remainingMinutes = (total - done) * elapsed / done / 60_000
  if (!Number.isFinite(remainingMinutes)) return text
  const estimate = remainingMinutes < 1 ? '不到 1 分钟' : ` ${Math.ceil(remainingMinutes)} 分钟`
  return `${text}，这一天约还需${estimate}`
})
const decisions = computed(() => (job.value?.result_ref?.needs || []).filter(
  (need) => need.field !== 'visit_durations' && need.requirement !== 'advisory',
))
const missingFacts = computed(() => {
  const groups = new Map<string, { gap: Gap; dates: string[] }>()
  for (const gap of job.value?.result_ref?.gaps || []) {
    const key = JSON.stringify([gap.object_type, gap.object_id, gap.item_id, gap.for_item_id,
      gap.field, gap.reason, gap.kind, gap.requirement])
    const group = groups.get(key) ?? { gap, dates: [] }
    if (gap.date && !group.dates.includes(gap.date)) group.dates.push(gap.date)
    groups.set(key, group)
  }
  const rows = [...groups].map(([key, row]) => ({ ...row, key, dates: row.dates.sort() }))
  return {
    blocking: rows.filter(({ gap }) => gap.requirement === 'blocking'),
    advisory: rows.filter(({ gap }) => gap.requirement !== 'blocking'),
  }
})
const active = computed(
  () => job.value && ['queued', 'preparing', 'solving', 'reviewing'].includes(job.value.status),
)
const invalid = computed(
  () => job.value && (job.value.status === 'invalidated' || !job.value.is_current_input),
)
const stages: Record<string, string> = {
  queued: '排队',
  preparing: '准备资料',
  solving: '安排行程',
  reviewing: '检查方案',
  succeeded: '已完成安排',
  failed: '未能完成安排',
  cancelled: '已取消',
  invalidated: '方案已失效',
}
function interestEntry(gap: Json) {
  return travel.state.snapshot?.entries.find(
    (entry) => [gap.item_id, gap.object_id, gap.for_item_id].includes(entry.item_id),
  )
}
function objectName(gap: Json) {
  return interestEntry(gap)?.title || (gap.item_id || gap.for_item_id ? '所选项目' : '这次旅行')
}
function gapTitle(gap: Gap) {
  if (gap.reason === 'party_breakdown_needed') return '人群构成'
  if (gap.field !== 'opening_rules') return fieldLabel(gap.field)
  return gap.object_type === 'vendor' ? '关联门店营业时间' : '开放时间'
}
function gapExplanation(gap: Gap) {
  if (gap.reason === 'place_closed') return '现有资料显示当天不开放。'
  if (gap.reason === 'dated_rule_missing') {
    const mustVisit = gap.requirement === 'blocking' && interestEntry(gap)?.priority === 'must'
    return mustVisit
      ? '你把这项设为必去，系统缺少这些日期可用于排程的开放时间。'
      : '系统没有这些日期可用于排程的开放时间。'
  }
  if (gap.reason === 'vendor_dated_rule_missing') return '该候选门店在这些日期的营业时间待核实。'
  if (gap.reason === 'party_breakdown_needed') return '成人、儿童等人数构成可用于核算优惠票价。'
  return ''
}
async function poll() {
  if (disposed) return
  try {
    const data = await travel.loadJob(id)
    pollingError.value = ''
    job.value = data
    if (!disposed && data.result_ref?.conflict_report_id && !report.value)
      report.value = await travel.request(`/conflict-reports/${data.result_ref.conflict_report_id}`)
    if (disposed) return
    if (['queued', 'preparing', 'solving', 'reviewing'].includes(data.status))
      timer = setTimeout(poll, 2000)
  } catch (error) {
    if (!disposed) {
      pollingError.value = (error as Error).message
      timer = setTimeout(poll, 2000)
    }
  }
}
async function retry() {
  const next = await travel.startJob(id)
  await router.push(`/trip/jobs/${next.job_id}`)
}
function cancel() {
  void travel.run(async () => {
    await travel.cancelJob(id)
    job.value = travel.state.job
  })
}
onBeforeUnmount(() => {
  disposed = true
  if (timer) clearTimeout(timer)
})
void poll()
</script>
<template>
  <div class="page v2-page v2-narrow">
    <div class="v2-heading"><div><h1>方案任务</h1></div></div>
    <p v-if="pollingError" class="v2-error" role="alert">{{ pollingError }}，正在重新连接</p>
    <template v-if="job">
      <section v-if="active" class="v2-panel">
        <div class="v2-heading">
          <h2>{{ preparationTitle || stages[job.status] }}</h2>
          <span v-if="active" class="v2-live-dot" />
        </div>
        <ol class="v2-stages">
          <li
            v-for="stage in ['queued', 'preparing', 'solving', 'reviewing']"
            :key="stage"
            :class="{ active: job.status === stage }"
          >
            {{ stages[stage] }}
          </li>
        </ol>
        <p v-if="routeProgress" role="status">{{ routeProgress }}</p>
        <button
          v-if="active"
          class="button"
          :disabled="travel.state.busy || job.cancel_requested"
          @click="cancel()"
        >
          {{ job.cancel_requested ? '正在取消' : '取消' }}
        </button>
      </section>
      <WaitingCards v-if="active" />
      <section v-if="invalid && job.can_preview_adjustment" class="v2-panel">
        <h2>已付费用已更新</h2>
        <p>你可以查看扣除已付款后的费用。请重新安排行程后再确认调整。</p>
        <RouterLink class="button primary" :to="`/trip/candidates/${job.result_ref?.candidate_id}`">预览方案 →</RouterLink>
      </section>
      <section v-else-if="invalid" class="v2-panel">
        <h2>条件已变化，此结果作废</h2>
        <RouterLink class="button primary" to="/trip/requirements">查看当前条件</RouterLink>
      </section>
      <section v-else-if="job.status === 'failed'" class="v2-panel">
        <h2>任务暂未完成</h2>
        <p>{{ errorMessage(job.error?.code || 'handler_failed') }}</p>
        <button class="button primary" :disabled="travel.state.busy" @click="travel.run(retry)">
          重试</button
        ><RouterLink class="text-link" to="/trip/requirements">调整条件</RouterLink>
      </section>
      <section v-else-if="job.status === 'cancelled'" class="v2-panel">
        <h2>任务已取消</h2>
        <button class="button primary" :disabled="travel.state.busy" @click="travel.run(retry)">
          重新生成
        </button>
      </section>
      <template v-else-if="job.status === 'succeeded'">
        <CoverageException :offers="job.result_ref?.coverage_exception_offers || []" :trip-id="job.trip_id"
          :job-id="job.job_id" :current="job.is_current_input" />
        <section
          v-if="job.business_result === 'need_user_info' && decisions.length"
          class="v2-panel"
          data-testid="need-user-info"
        >
          <h2>还需要你补充</h2>
          <div
            v-for="(need, index) in decisions"
            :key="index"
            class="v2-list-row"
          >
            <div>
              <strong>{{ fieldLabel(need.field) }}</strong
              ><small class="v2-block">{{ need.field === 'overnights'
                ? (need.message || (need.lodging_reason ? providerReason(need.lodging_reason) : '需要补住宿'))
                : objectName(need) }} · {{ need.nights?.join('、') || need.date }}</small>
              <small v-if="need.field === 'entry_authorizations' && need.reason" class="v2-block">
                {{ fieldLabel(need.reason) }}
              </small>
            </div>
            <RouterLink class="button" :to="requirementLink(need.field)"
              >去补{{ fieldLabel(need.field) }} →</RouterLink
            >
          </div>
        </section>
        <section
          v-else-if="job.business_result === 'need_facts'"
          class="v2-panel missing-facts"
          data-testid="need-facts"
        >
          <h2>还缺资料，暂时排不了</h2>
          <ul v-if="missingFacts.blocking.length" class="fact-list">
            <li v-for="{ gap, dates, key } in missingFacts.blocking" :key="key">
              <strong>{{ objectName(gap) }} · {{ gapTitle(gap) }}</strong>
              <small v-if="dates.length" class="fact-dates">{{ dates.join('、') }}</small>
              <p v-if="gapExplanation(gap)">{{ gapExplanation(gap) }}</p>
            </li>
          </ul>
          <details v-if="missingFacts.advisory.length" class="fact-advisories">
            <summary>其他待补信息（不阻塞生成）</summary>
            <ul class="fact-list">
              <li v-for="{ gap, dates, key } in missingFacts.advisory" :key="key">
                <strong>{{ gap.kind === 'user_info' ? gapTitle(gap) : objectName(gap) + ' · ' + gapTitle(gap) }}</strong>
                <small v-if="dates.length && gap.kind !== 'user_info'" class="fact-dates">{{ dates.join('、') }}</small>
                <p v-if="gapExplanation(gap)">{{ gapExplanation(gap) }}</p>
              </li>
            </ul>
          </details>
          <div class="fact-actions">
            <RouterLink class="button" to="/basket">查看素材篮</RouterLink>
            <RouterLink class="text-link" to="/trip/requirements">查看出行条件 →</RouterLink>
          </div>
        </section>
        <section
          v-else-if="job.business_result === 'proven_conflict'"
          class="v2-panel"
          data-testid="proven-conflict"
        >
          <h2>按现在的条件排不下</h2>
          <template v-if="report">
            <p v-if="report.involved?.items?.length">
              涉及的项目：{{ [...new Set<string>(report.involved.items.map((item: string) => objectName({ item_id: item })))].join('、') }}
            </p>
            <p v-if="report.constraints?.length">
              涉及你设置的条件：{{ [...new Set<string>(report.constraints.map((code: string) => fieldLabel(code.split(':')[0])))].join('、') }}
            </p>
            <p v-if="Number.isFinite(report.explanation_facts?.available_window_min)">
              你选的出行时段共 {{ report.explanation_facts.available_window_min }} 分钟。
            </p>
            <p v-if="report.explanation_facts?.must_min_duration_sum > 0">
              其中一些必去或必吃的项目合计至少需要 {{ report.explanation_facts.must_min_duration_sum }} 分钟。
            </p>
            <details v-if="route.query.debug === '1'" open>
              <summary>冲突核算依据（保留原始数值）</summary>
              <pre class="v2-facts">{{ JSON.stringify(report.explanation_facts, null, 2) }}</pre>
            </details></template
          ><RouterLink class="button" to="/trip/requirements">调整本次条件</RouterLink>
        </section>
        <section
          v-else-if="job.business_result === 'not_found_yet'"
          class="v2-panel"
          data-testid="not-found-yet"
        >
          <h2>这次还没找到合适的方案</h2>
          <p>你可以再试一次，也可以调整条件。</p>
          <button class="button primary" :disabled="travel.state.busy" @click="travel.run(retry)">
            再试一次
          </button>
        </section>
        <section
          v-else-if="job.business_result === 'feasible'"
          class="v2-panel"
          data-testid="feasible"
        >
          <h2>已找到可预览的方案</h2>
          <p>请查看时间安排与资料说明，确认后才会写入正式行程。</p>
          <RouterLink
            class="button primary"
            :to="`/trip/candidates/${job.result_ref?.candidate_id}`"
            >预览方案 →</RouterLink
          >
        </section>
        <details v-if="job.result_ref?.visit_duration_estimates?.length" class="v2-panel" data-testid="duration-estimates">
          <summary>可调整的估计</summary>
          <div v-for="estimate in job.result_ref.visit_duration_estimates" :key="estimate.item_id" class="v2-list-row">
            <div><strong>{{ estimate.title }}</strong>
              <VisitDuration :estimate="estimate" :item-id="estimate.item_id" :kind="estimate.kind"
                :date="estimate.date" :suggest-projects="estimate.suggest_park_projects" adjust />
            </div>
          </div>
        </details>
      </template>
    </template>
    <RouterLink v-if="job?.business_result !== 'need_facts' || invalid" class="text-link" to="/trip/requirements">返回出行条件</RouterLink>
  </div>
</template>

<style scoped>
.missing-facts h2 {
  margin: 0 0 12px;
  font-family: inherit;
  font-size: 19px;
  line-height: 1.4;
}
.fact-list { margin: 0; padding: 0; list-style: none; }
.fact-list li {
  display: grid;
  gap: 5px;
  padding: 11px 0;
  border-top: 1px solid var(--line-soft);
}
.fact-list strong { font-size: 14px; overflow-wrap: anywhere; }
.fact-list p { margin: 0; color: var(--ink-soft); font-size: 13px; line-height: 1.55; }
.fact-dates { color: var(--ink-soft); font-variant-numeric: tabular-nums; }
.fact-advisories { margin: 3px 0 10px; border-top: 1px solid var(--line-soft); }
.fact-advisories summary { padding: 10px 0; color: var(--ink-soft); font-size: 13px; cursor: pointer; }
.fact-actions { display: flex; align-items: center; gap: 10px 16px; flex-wrap: wrap; margin-top: 10px; }
</style>
