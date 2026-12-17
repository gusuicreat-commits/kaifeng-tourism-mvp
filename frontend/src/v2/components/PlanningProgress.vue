<script setup lang="ts">
// 等待页的进度清单：每一步都对应后台真实所处的阶段，进度条只按已完成的步骤和查路段数估算，不编造。
import { Check, LoaderCircle } from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { Job, JobProgress } from '../types'

const props = defineProps<{ job: Job }>()

type StepKey = 'start' | 'lodging' | 'routes' | 'plan' | 'review'
const LABELS: Record<StepKey, string> = {
  start: '核对你选的地方和出行条件',
  lodging: '挑选顺路的住宿',
  routes: '查询各站之间的路程',
  plan: '排出顺路、不赶的行程',
  review: '核对开放时间、演出场次和预算',
}
// 各步在进度条里占的份量，按平常耗时粗分。
const WEIGHTS: Record<StepKey, number> = { start: 10, lodging: 10, routes: 45, plan: 30, review: 5 }

const now = ref(Date.now())
const timer = setInterval(() => { now.value = Date.now() }, 1000)
onBeforeUnmount(() => clearInterval(timer))

const progress = computed<JobProgress | null>(() => props.job.progress ?? null)
const current = computed<StepKey>(() => {
  const p = progress.value
  if (props.job.status === 'queued') return 'start'
  if (p?.stage === 'routes') return p.for_lodging ? 'lodging' : 'routes'
  if (p?.stage === 'solve') return p.started_at ? 'plan' : 'lodging'
  if (props.job.status === 'solving') return 'plan'
  if (props.job.status === 'reviewing') return 'review'
  return 'start'
})

const sawLodging = ref(false)
const sawLodgingRoutes = ref(false)
watch(current, (key) => { if (key === 'lodging') sawLodging.value = true }, { immediate: true })
watch(progress, (p) => { if (p?.stage === 'routes' && p.for_lodging) sawLodgingRoutes.value = true }, { immediate: true })
const steps = computed<StepKey[]>(() => (sawLodging.value
  ? ['start', 'lodging', 'routes', 'plan', 'review']
  : ['start', 'routes', 'plan', 'review']))

// 服务器与手机时钟可能不一致：第一次看到这一步时，开始时刻比本机还晚或早得离谱，就改从本页看到时算起；
// 定下后这一步不再换，免得秒数跳回。
const clockBase = new Map<string, number>()
function elapsedMs(startedAt: string) {
  let base = clockBase.get(startedAt)
  if (base === undefined) {
    const server = Date.parse(startedAt), local = Date.now()
    base = Number.isFinite(server) && server <= local && local - server < 30 * 60_000 ? server : local
    clockBase.set(startedAt, base)
  }
  return Math.max(0, now.value - base)
}

function routeFraction(p: Extract<JobProgress, { stage: 'routes' }>) {
  const day = p.total > 0 ? Math.min(p.done / p.total, 1) : 0
  return Math.min(((p.day_index - 1) + day) / Math.max(p.day_count, 1), 1)
}
function routeDetail(p: Extract<JobProgress, { stage: 'routes' }>) {
  const day = p.day_count > 1 ? `第 ${p.day_index}/${p.day_count} 天：` : ''
  const text = `${day}已查 ${p.done}/${p.total} 段`
  if (p.done < 20 || p.done >= p.total) return text
  const remaining = (p.total - p.done) * elapsedMs(p.started_at) / p.done / 60_000
  if (!Number.isFinite(remaining)) return text
  return `${text}，${p.day_count > 1 ? '这一天' : ''}约还需${remaining < 1 ? '不到 1 分钟' : ` ${Math.ceil(remaining)} 分钟`}`
}

const detail = computed(() => {
  const p = progress.value
  if (current.value === 'start') return props.job.status === 'queued' ? '排队中，马上开始' : ''
  if (p?.stage === 'routes') return routeDetail(p)
  if (p?.stage === 'solve' && p.started_at && p.max_seconds) {
    const seconds = Math.floor(elapsedMs(p.started_at) / 1000)
    const limit = Math.round(p.max_seconds)
    return seconds < limit ? `已用 ${seconds} 秒，最多约 ${limit} 秒` : `已用 ${seconds} 秒，快好了`
  }
  return ''
})

function within(key: StepKey) {
  const p = progress.value
  if (key === 'start') return props.job.status === 'queued' ? 0 : 0.5
  // 挑住宿依次是查住宿、为住宿查路程、试排；查过路程之后的 solve 就是试排。
  if (key === 'lodging') {
    if (p?.stage === 'routes') return 0.2 + 0.6 * routeFraction(p)
    return sawLodgingRoutes.value ? 0.85 : 0.1
  }
  if (key === 'routes') return p?.stage === 'routes' ? routeFraction(p) : 0
  if (key === 'plan') {
    if (p?.stage !== 'solve' || !p.started_at) return 0
    return Math.min(elapsedMs(p.started_at) / 1000 / Math.max(p.max_seconds ?? 25, 1), 0.95)
  }
  return 0.5
}
const reached = ref(0)
const percent = computed(() => {
  const list = steps.value
  const total = list.reduce((sum, key) => sum + WEIGHTS[key], 0)
  const index = list.indexOf(current.value)
  const done = list.slice(0, index).reduce((sum, key) => sum + WEIGHTS[key], 0)
  return Math.round(100 * (done + WEIGHTS[current.value] * within(current.value)) / total)
})
// 进度条只往前走：途中重新查路时，清单如实回到那一步，进度条停在原处。
watch(percent, (value) => { reached.value = Math.max(reached.value, value) }, { immediate: true })

function state(key: StepKey) {
  const index = steps.value.indexOf(key), at = steps.value.indexOf(current.value)
  return index < at ? 'done' : index === at ? 'current' : 'pending'
}
</script>
<template>
  <div class="planning-progress" data-testid="planning-progress">
    <div
      class="planning-bar"
      role="progressbar"
      aria-label="安排进度"
      aria-valuemin="0"
      aria-valuemax="100"
      :aria-valuenow="reached"
    >
      <span :style="{ width: `${reached}%` }" />
    </div>
    <ol>
      <li v-for="key in steps" :key="key" :data-step="key" :data-state="state(key)" :class="state(key)">
        <span class="planning-mark" aria-hidden="true">
          <Check v-if="state(key) === 'done'" :size="13" :stroke-width="3" />
          <LoaderCircle v-else-if="state(key) === 'current'" :size="18" class="planning-spin" />
        </span>
        <div>
          <span>{{ LABELS[key] }}</span>
          <small v-if="state(key) === 'current' && detail" role="status">{{ detail }}</small>
        </div>
      </li>
    </ol>
  </div>
</template>
<style scoped>
.planning-progress { margin: 18px 0 22px; }
.planning-bar {
  height: 6px;
  border-radius: 3px;
  background: #ece3d4;
  overflow: hidden;
}
.planning-bar span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--green);
  transition: width .8s ease;
}
ol { list-style: none; padding: 0; margin: 20px 0 0; display: grid; gap: 14px; }
li { display: flex; align-items: flex-start; gap: 12px; font-size: 14px; line-height: 1.5; color: #a39886; }
li > div { display: grid; gap: 2px; min-width: 0; }
li small { color: var(--ink-soft); font-size: 12px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
li.done { color: var(--ink-soft); }
li.current { color: var(--dark); font-weight: 600; }
li.current small { font-weight: 400; }
.planning-mark {
  flex: none;
  width: 20px;
  height: 20px;
  margin-top: 1px;
  display: grid;
  place-items: center;
  border-radius: 50%;
}
li.pending .planning-mark::before {
  content: '';
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #d8cebd;
}
li.done .planning-mark { background: var(--green); color: #fff; }
li.current .planning-mark { color: var(--green); }
.planning-spin { animation: planning-spin 1s linear infinite; }
@keyframes planning-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) {
  .planning-spin { animation: none; }
  .planning-bar span { transition: none; }
}
</style>
