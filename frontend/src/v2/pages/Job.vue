<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { travel } from '../store'
import CoverageException from '../components/CoverageException.vue'
import VisitDuration from '../components/VisitDuration.vue'
import { errorMessage } from '../client'
import { fieldLabel, requirementLink } from '../utils'
import { providerReason } from '../tripDetails'
import type { Job, Json } from '../types'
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
const routeProgress = computed(() => {
  const progress = job.value?.progress
  if (job.value?.status !== 'preparing' || progress?.stage !== 'routes') return ''
  const { day_index, day_count, done, total, started_at } = progress
  const text = `正在查第 ${day_index}/${day_count} 天的路程：已查 ${done}/${total} 段`
  if (done < 20) return text
  const elapsed = Math.max(0, Date.now() - Date.parse(started_at))
  const remainingMinutes = (total - done) * elapsed / done / 60_000
  if (!Number.isFinite(remainingMinutes)) return text
  const estimate = remainingMinutes < 1 ? '不到 1 分钟' : ` ${Math.ceil(remainingMinutes)} 分钟`
  return `${text}，这一天约还需${estimate}`
})
const decisions = computed(() => (job.value?.result_ref?.needs || []).filter(
  (need) => need.field !== 'visit_durations' && need.requirement !== 'advisory',
))
const active = computed(
  () => job.value && ['queued', 'preparing', 'solving', 'reviewing'].includes(job.value.status),
)
const invalid = computed(
  () => job.value && (job.value.status === 'invalidated' || !job.value.is_current_input),
)
const stages: Record<string, string> = {
  queued: '排队',
  preparing: '准备资料',
  solving: '计算',
  reviewing: '复核',
  succeeded: '计算已结束',
  failed: '任务失败',
  cancelled: '已取消',
  invalidated: '结果已作废',
}
function objectName(gap: Json) {
  return (
    travel.state.snapshot?.entries.find(
      (entry) => entry.item_id === gap.item_id || entry.item_id === gap.object_id,
    )?.title ||
    gap.object_id ||
    '本次旅行'
  )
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
    <small>你的旅行，正在成形</small>
    <div class="v2-heading"><div><small>此行安排</small><h1>方案任务</h1></div></div>
    <p v-if="pollingError" class="v2-error" role="alert">{{ pollingError }}，正在重新连接</p>
    <template v-if="job">
      <section class="v2-panel">
        <div class="v2-heading">
          <h2>{{ stages[job.status] }}</h2>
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
      <section v-if="invalid && job.can_preview_adjustment" class="v2-panel">
        <h2>已付费用已更新</h2>
        <p>可查看冲抵后的费用。确认调整前需要重新核算方案。</p>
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
              ><small class="v2-block">{{ need.field === 'overnights' ? (need.message || '需要补住宿') : objectName(need) }} · {{ need.nights?.join('、') || need.date }}</small>
              <small v-if="need.lodging_reason && !need.message?.includes(providerReason(need.lodging_reason))"
                class="v2-block">{{ providerReason(need.lodging_reason) }}</small>
            </div>
            <RouterLink class="button" :to="requirementLink(need.field)"
              >去补{{ fieldLabel(need.field) }} →</RouterLink
            >
          </div>
        </section>
        <section
          v-else-if="job.business_result === 'need_facts'"
          class="v2-panel"
          data-testid="need-facts"
        >
          <h2>资料待补，补齐后可继续生成</h2>
          <div v-for="(gap, index) in job.result_ref?.gaps || []" :key="index" class="v2-list-row">
            <strong>{{ fieldLabel(gap.field) }}</strong
            ><span>{{ objectName(gap) }} · {{ gap.date }}</span
            ><small>{{ gap.requirement === 'blocking' ? '本次必需资料' : '参考缺口' }}</small>
          </div>
          <RouterLink class="text-link" to="/trip/requirements">查看出行条件 →</RouterLink>
        </section>
        <section
          v-else-if="job.business_result === 'proven_conflict'"
          class="v2-panel"
          data-testid="proven-conflict"
        >
          <h2>本次条件下存在冲突</h2>
          <p>这是对本次条件的结论。</p>
          <template v-if="report"
            ><p>判断范围：{{ report.scope }}</p>
            <p>
              涉及目标：{{
                (report.involved?.items || [])
                  .map((item: string) => objectName({ item_id: item }))
                  .join('、') || '当前目标组合'
              }}
            </p>
            <p>相关约束：{{ report.constraints?.join('、') }}</p>
            <details open>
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
          <h2>本次计算时限内还没找到方案</h2>
          <p>可以再次计算，或按你的意愿调整条件。</p>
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
    <RouterLink class="text-link" to="/trip/requirements">返回出行条件</RouterLink>
  </div>
</template>
