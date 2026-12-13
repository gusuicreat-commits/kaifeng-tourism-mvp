<script setup lang="ts">
import { uuid } from '../uuid'
import { flyKite, kiteOrigin, pressSeal, type KiteOrigin } from '../effects'
import { computed, onServerPrefetch, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { SlidersHorizontal } from 'lucide-vue-next'
import PlanDays from '../components/PlanDays.vue'
import PlanDetails from '../components/PlanDetails.vue'
import PlanDiff from '../components/PlanDiff.vue'
import CoverageException from '../components/CoverageException.vue'
import BudgetOverNotice from '../components/BudgetOverNotice.vue'
import { travel } from '../store'
import { planDays, weatherAssumptions } from '../tripDetails'
import { fieldLabel } from '../utils'
import type { Costs, Job } from '../types'
const route = useRoute(),
  router = useRouter(),
  id = String(route.params.id),
  path = route.path
// VisitorApp keys the view by route path, so a different candidate has its own receipt key and inputs.
const key = uuid(),
  loaded = ref(false),
  confirmation = ref<{ base: string | null; progress: number; lodgingRevision?: number; trial: boolean }>(),
  submitting = ref(false)
let mounted = true
onUnmounted(() => { mounted = false })
const isCurrentView = () => mounted && route.path === path
const ready = computed(() => !!confirmation.value)
const lodgingRevision = computed(() => confirmation.value?.lodgingRevision)
const candidate = computed(() =>
  loaded.value && travel.state.candidate?.candidate_id === id ? travel.state.candidate : null,
)
const reviewIssues = computed(() => candidate.value?.review?.issues || [])
const reviewBlocked = computed(() => candidate.value?.status === 'draft' || reviewIssues.value.length > 0)
const confirmable = computed(
  () =>
    ready.value &&
    !confirmation.value?.trial &&
    candidate.value?.status === 'confirmable' &&
    candidate.value.is_current_input &&
    candidate.value.confirmable &&
    !reviewBlocked.value,
)
const tradeoffOptions = computed(() => confirmable.value ? candidate.value?.tradeoff_options ?? [] : [])
const days = computed(() => candidate.value ? planDays(candidate.value) : [])
const costItems = computed(() => (candidate.value?.costs as Costs | undefined)?.items)
const weatherNotes = computed(() => weatherAssumptions(candidate.value?.assumptions))
const severeWeather = computed(() => weatherNotes.value.filter((row) => row.code === 'weather_severe' && row.warning))
const activities = computed(() => days.value.flatMap((day) => day.activities))
const reviewSummary = computed(() => {
  const issues = reviewIssues.value
  if (!issues.length) return '这个方案有问题，暂时不能确认。'
  const reasons = issues.slice(0, 3).map((issue) => {
    const activity = activities.value.find((row) => row.activity_id === issue.activity_id)
    const label = fieldLabel(issue.code)
    return activity ? `${label} · ${activity.title}` : label
  })
  const total = issues.length > 3 ? `等 ${issues.length} 项` : ''
  return `这个方案有问题，暂时不能确认。${reasons.join('、')}${total}`
})
async function load() {
  await travel.ensureTrip()
  if (!isCurrentView()) return
  await travel.refresh({ includeCandidate: false })
  if (!isCurrentView()) return
  const selected = await travel.loadCandidate(id, isCurrentView)
  if (!selected) return
  loaded.value = true
  const job = await travel.request<Job>(`/planning-jobs/${selected.job_id}`)
  if (!isCurrentView()) return
  confirmation.value = {
    base: job.input.base_itinerary_version_id,
    progress: job.input.progress_version,
    lodgingRevision: job.input.lodging_revision,
    trial: job.kind === 'trial',
  }
}
// "11月26日 — 11月27日 · 共 9 处": the dates and number of places on the sheet the 已定 seal is pressed on.
function sealCaption() {
  const dates = days.value.map((day) => day.date).filter(Boolean).sort()
  const short = (date: string) => { const [, month, day] = date.split('-').map(Number); return `${month}月${day}日` }
  const stops = activities.value.filter((row) => row.item_id && !row.parent_activity_id).length
  if (!dates.length) return ''
  const span = dates.length > 1 ? `${short(dates[0])} — ${short(dates[dates.length - 1])}` : short(dates[0])
  return stops ? `${span} · 共 ${stops} 处` : span
}
function onConfirm(event: MouseEvent) {
  const origin = kiteOrigin(event.currentTarget as Element | null)
  void travel.run(() => confirm(origin))
}
async function confirm(origin?: KiteOrigin | null) {
  const selected = candidate.value, input = confirmation.value
  if (submitting.value || !confirmable.value || !selected || !input || !isCurrentView()) return
  submitting.value = true
  try {
    await travel.confirmCandidate(selected, key, input.base, input.progress)
    if (!isCurrentView()) return
    // The confirm button folds into a paper kite that flies into the basket, then a 已定 seal is pressed.
    await flyKite(origin)
    if (!isCurrentView()) return
    const lift = await pressSeal('已定', sealCaption())
    if (!isCurrentView()) { lift(); return }
    await router.push('/trip/itinerary')
    setTimeout(lift, 260)
  } finally {
    submitting.value = false
  }
}
const previewLoad = load().catch((error) => {
  if (isCurrentView()) travel.state.error = error.message
})
onServerPrefetch(() => previewLoad)
</script>
<template>
  <div class="page v2-page v2-narrow">
    <div class="v2-heading v2-candidate-heading">
      <div>
        <small>确认之前，先看这一程</small>
        <h1>方案预览</h1>
      </div>
      <RouterLink class="v2-round-action" to="/trip/requirements" aria-label="查看条件" title="查看条件">
        <SlidersHorizontal :size="19" aria-hidden="true" />
      </RouterLink>
    </div>
    <template v-if="candidate">
      <section v-if="severeWeather.length" aria-label="恶劣天气提醒" class="v2-error" data-testid="severe-weather">
        <p v-for="row in severeWeather" :key="row.date"><strong>{{ row.warning }}</strong></p>
        <RouterLink class="button" to="/trip/requirements#dates">修改出游日期</RouterLink>
      </section>
      <p v-if="candidate.status === 'confirmed'" class="v2-notice">此方案已确认</p>
      <p v-else-if="submitting && !candidate.is_current_input" class="v2-notice">正在确认</p>
      <p v-else-if="!candidate.is_current_input && candidate.budget_summary" class="v2-notice">费用已更新，请重新安排行程后再确认调整。</p>
      <p v-else-if="!candidate.is_current_input" class="v2-error">条件已变化，此结果作废</p>
      <p v-else-if="candidate.status === 'superseded'" class="v2-notice">此方案已被替代</p>
      <BudgetOverNotice v-if="candidate.is_current_input && candidate.status !== 'superseded'"
        :candidate-id="candidate.candidate_id" :items="costItems" />
      <PlanDiff v-if="candidate.diff && Object.keys(candidate.diff).length" :diff="candidate.diff" />
      <CoverageException :offers="candidate.coverage_exception_offers || []" :trip-id="candidate.trip_id"
        :job-id="candidate.job_id" :current="candidate.is_current_input" />
      <PlanDays :days="days" :weather="candidate.weather" :weather-notes="weatherNotes" :meals="candidate.meals" :adjust-durations="candidate.is_current_input && candidate.trip_id === travel.state.trip?.trip_id"
        :add-suggestions="ready && candidate.trip_id === travel.state.trip?.trip_id && candidate.is_current_input && candidate.status !== 'superseded'"
        :adjust-stops="ready && candidate.trip_id === travel.state.trip?.trip_id && candidate.is_current_input && ['confirmable', 'draft'].includes(candidate.status) && !travel.state.trip?.current_itinerary_version_id ? 'candidate' : undefined"
        :lodging-revision="ready && candidate.is_current_input && ['confirmable', 'draft'].includes(candidate.status) ? lodgingRevision : undefined" />
      <PlanDetails :plan="candidate" :activities="activities">
        <section v-if="ready || reviewBlocked || candidate.status === 'confirmed'" class="v2-candidate-confirm" aria-label="确认方案">
          <div v-if="confirmable && severeWeather.length" class="v2-error" data-testid="severe-weather-confirm">
            <p v-for="row in severeWeather" :key="row.date">{{ row.warning }}</p>
          </div>
          <p v-if="confirmable && travel.state.trip?.needs_interest_confirmation" class="v2-notice">
            素材有变化。确认这个方案不会包含新加的项。想加入这些项，请先确认兴趣并重新生成。
          </p>
          <p v-for="option in tradeoffOptions" :key="option.candidate_id" class="v2-notice">
            {{ option.summary }}
            <RouterLink v-if="!submitting" class="text-link"
              :to="`/trip/candidates/${encodeURIComponent(option.candidate_id)}`">
              {{ option.action_label }}
            </RouterLink>
          </p>
          <button
            v-if="confirmable"
            type="button"
            class="button primary"
            :disabled="travel.state.busy || submitting"
            @click="onConfirm"
          >
            {{ submitting ? '正在确认' : '确认这个方案' }}
          </button>
          <RouterLink v-if="candidate.status === 'confirmed'" class="button primary" to="/trip/itinerary">
            查看正式行程
          </RouterLink>
          <template v-if="reviewBlocked">
            <p class="v2-notice">{{ reviewSummary }}</p>
            <p>
              可以返回修改出行条件后重新生成。
              <RouterLink to="/trip/requirements" class="text-link">修改出行条件</RouterLink>
            </p>
          </template>
          <p v-else-if="ready && !confirmable && candidate.status !== 'confirmed'">
            这个方案暂时不能确认，你可以重新安排。
          </p>
        </section>
      </PlanDetails>
    </template>
  </div>
</template>

<style scoped>
.v2-candidate-confirm {
  display: grid;
  gap: 10px;
  border-top: 1px solid var(--line);
  padding-top: 14px;
}
.v2-candidate-confirm p { margin: 0; }
.v2-candidate-confirm .v2-error p + p { margin-top: 6px; }
.v2-candidate-confirm > .button {
  min-height: 44px;
  min-inline-size: min(100%, 12rem);
  justify-self: end;
}
@media (max-width: 768px) {
  .v2-candidate-heading { margin-bottom: 16px; }
  .v2-candidate-confirm > .button { justify-self: stretch; }

  /* Leave the final action clear of the floating assistant at the bottom of the page. */
  .v2-candidate-confirm:last-child:has(> .button) {
    margin-bottom: calc(16px + env(safe-area-inset-bottom, 0px));
  }
}
</style>
