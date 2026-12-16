<script setup lang="ts">
import { computed } from 'vue'
import { ArrowUpRight, ChevronDown, MapPin } from 'lucide-vue-next'
import { travel } from '../store'
import { groupDining, isDiningItem } from '../requirements'
import VisitDuration from './VisitDuration.vue'
import StopAdjust from './StopAdjust.vue'
import NavigationLink from './NavigationLink.vue'
import { hasMapCoordinates } from '../endpoint'
import { minuteToClock, PROGRESS_LABELS } from '../utils'
import type { Activity, AffectedActivity, Endpoint, Transfer } from '../types'
const props = defineProps<{
  activities: Activity[]
  transfers?: Transfer[] | null
  start?: Endpoint | null
  end?: Endpoint | null
  affected?: AffectedActivity[]
  adjustDurations?: boolean
  adjustStops?: 'candidate' | 'itinerary'
  dates?: string[]
  compact?: boolean
  nextStopId?: string
}>()
const groupMeal = computed(() => props.adjustDurations && groupDining(travel.state.requirements?.fields.party?.value))
function showMealAdvice(row: Activity) {
  return groupMeal.value && (row.kind === 'meal' || isDiningItem(row.item_id))
}
function collapsedDuration(row: Activity) {
  return props.compact && row.kind !== 'session' && !showMealAdvice(row)
}
const rows = computed(() =>
  props.activities.filter((row) => !row.parent_activity_id).sort((a, b) => a.start - b.start),
)
// 从首个景点开始游玩（这天的起点为 null）：第一站前给一条“自行前往”的导航，从当前定位出发。
const firstStation = computed(() =>
  props.start === null ? rows.value.find((row) => !['rest', 'unknown'].includes(row.kind) && hasMapCoordinates(row.place)) : undefined,
)
const children = (id: string) =>
  props.activities.filter((row) => row.parent_activity_id === id).sort((a, b) => a.start - b.start)
const modeLabels: Record<string, string> = {
  walk: '步行',
  transit: '公交',
  taxi: '打车',
  drive: '自驾',
  bike: '骑行',
}
type TransferRow = {
  to?: string | null
  label: string
  distance?: string
  mode?: string | null
  source?: NonNullable<Transfer['estimate']>['source_ref']
}
const transferRows = computed(() =>
  (props.transfers ?? []).flatMap<TransferRow>((transfer) => {
    const estimate = transfer?.estimate
    const fromBoundary = transfer?.from_activity_id === null && !!props.start
    const toBoundary = transfer?.to_activity_id === null && !!props.end
    const from = fromBoundary ? -1 : rows.value.findIndex((row) => row.activity_id === transfer?.from_activity_id)
    const to = toBoundary ? rows.value.length : rows.value.findIndex((row) => row.activity_id === transfer?.to_activity_id)
    if ((!fromBoundary && from < 0) || to <= from || (estimate?.from_loc && estimate.from_loc === estimate.to_loc)) return []
    const destination = toBoundary ? props.end : rows.value[to]?.place
    if (!estimate?.mode || typeof estimate.minutes !== 'number' || !Number.isFinite(estimate.minutes) || estimate.minutes < 0) {
      return hasMapCoordinates(destination) ? [{ to: toBoundary ? '__end__' : transfer.to_activity_id,
        label: '交通详情待补', mode: estimate?.mode }] : []
    }
    const source = estimate.source_ref
    const wait = source && 'taxi_wait_min' in source ? source.taxi_wait_min : undefined
    const peak = estimate.peak_added_min
    const notes = [
      estimate.mode === 'taxi' && typeof wait === 'number' ? `含等车 ${wait} 分钟` : '',
      typeof peak === 'number' && Number.isFinite(peak) && peak > 0 ? `晚高峰多留 ${peak} 分钟` : '',
    ].filter(Boolean)
    const waitLabel = notes.length ? `（${notes.join('，')}）` : ''
    const distance = source?.modes?.[estimate.mode]?.distance_m
    const distanceLabel =
      typeof distance === 'number' && Number.isFinite(distance) && distance >= 0
        ? `${(distance / 1000).toFixed(1)} 公里`
        : undefined
    return [
      {
        to: toBoundary ? '__end__' : transfer.to_activity_id,
        label: `${modeLabels[estimate.mode] || '交通方式未知'} · 约 ${estimate.minutes} 分钟${waitLabel}`,
        distance: distanceLabel,
        source,
        mode: estimate.mode,
      },
    ]
  }),
)
const transferNote = computed(() =>
  [
    transferRows.value.find((row) => row.source?.note)?.source?.note,
    transferRows.value.some((row) => row.source?.departure_basis === 'day_window_start')
      ? '按当天开始时间查询的路况'
      : '',
  ]
    .filter(Boolean)
    .join(' '),
)
const affectedLabels: Record<string, string> = {
  skipped: '已跳过，原安排受影响',
  session_time_passed: '场次时间已过',
  session_withdrawn: '这场演出已取消或调整，请重新安排',
  regular_show_schedule_changed: '常规场次时间有变动，仍按确认时的时间显示，出发前请核实',
  item_withdrawn: '这个地点的资料已下架，请重新安排',
  previous_ran_late: '受前项延误影响',
  time_passed: '计划时间已过',
}
function affectedLabel(mark: AffectedActivity) {
  if (mark.reason === 'projected_late' && mark.minutes !== undefined)
    return `预计晚到约 ${mark.minutes} 分钟`
  return affectedLabels[mark.reason] || '这项安排受到影响'
}
</script>
<template>
  <ol class="v2-timeline" aria-label="当日行程">
    <li v-if="start" class="v2-timeline-endpoint" data-testid="day-start"><small>起点</small><strong>{{ start.label }}</strong></li>
    <template v-for="row in rows" :key="row.activity_id">
      <li v-if="row.activity_id === firstStation?.activity_id" class="v2-timeline-item v2-timeline-transfer" data-testid="first-stop-route">
        <span class="v2-leg-description">自行前往第一站</span>
        <NavigationLink :place="row.place" :name="row.place?.label || row.title">
          <ArrowUpRight :size="12" aria-hidden="true" />
        </NavigationLink>
      </li>
      <li
        v-for="(transfer, index) in transferRows.filter((transfer) => transfer.to === row.activity_id)"
        :key="index"
        class="v2-timeline-item v2-timeline-transfer"
        data-testid="transfer-row"
      >
        <span class="v2-leg-description">{{ transfer.label }}<span v-if="transfer.distance" class="v2-leg-distance"> · {{ transfer.distance }}</span></span>
        <NavigationLink :place="row.place" :name="row.place?.label || row.title" :mode="transfer.mode">
          <ArrowUpRight :size="12" aria-hidden="true" />
        </NavigationLink>
      </li>
      <li :id="`activity-${row.activity_id}`" tabindex="-1" class="v2-timeline-item v2-station" :class="{ 'is-next': row.activity_id === nextStopId }" :data-activity-kind="row.kind">
        <div class="v2-timeline-time">
          <strong>{{ minuteToClock(row.start) }}</strong>
          <small>{{ minuteToClock(row.end) }}</small>
          <span v-if="row.activity_id === nextStopId" class="v2-next-stop">下一站</span>
        </div>
        <article class="v2-panel v2-activity">
          <div class="v2-stop-heading">
            <h3>{{ row.title }}</h3>
            <span v-if="!row.meal_pick" class="v2-stop-source">{{ row.origin === 'basket' ? '我选的' : '系统补充' }}</span>
          </div>
          <p v-if="row.selected_vendor && (row.selected_vendor.name || row.selected_vendor.title) !== row.title" class="v2-stop-venue">
            <MapPin :size="13" aria-hidden="true" /><span><span class="v2-sr-only">选中门店：</span>{{ row.selected_vendor.name || row.selected_vendor.title || '门店名称待确认' }}</span>
          </p>
          <p v-if="row.meal_pick" class="v2-stop-note">
            系统安排 · {{ row.meal_pick.list }}第 {{ row.meal_pick.rank }} 名 · {{ row.meal_pick.dish }}<template v-if="row.meal_note"> · {{ row.meal_note }}</template>
          </p>
          <p v-else-if="row.meal_note" class="v2-stop-note">{{ row.meal_note }}</p>
          <p v-if="row.schedule_note" class="v2-stop-note" data-testid="regular-show-note">{{ row.schedule_note }}</p>
          <component :is="collapsedDuration(row) ? 'details' : 'div'"
            v-if="row.visit_duration || showMealAdvice(row)" class="v2-stop-duration">
            <summary v-if="collapsedDuration(row)">
              {{ row.kind === 'park_visit' ? '景区游览' : '计划停留' }} {{ row.end - row.start }} 分钟
              <ChevronDown :size="13" aria-hidden="true" />
            </summary>
            <VisitDuration :estimate="row.visit_duration" :meal-advice="showMealAdvice(row)" :item-id="row.item_id"
              :scheduled="row.end - row.start" :adjust="adjustDurations" :kind="row.kind" :date="row.date"
              :suggest-projects="row.suggest_park_projects" />
          </component>
          <small v-else-if="row.kind === 'park_visit'" class="v2-stop-note">景区游览段</small>
          <small v-if="row.entry_only">这段入园时间只用于看节目</small>
          <StopAdjust v-if="adjustStops && row.origin === 'basket' && row.item_id" :activity="row"
            :dates="dates || []" :stage="adjustStops" />
          <span v-if="row.progress" class="v2-progress" data-testid="progress-state">{{
            PROGRESS_LABELS[row.progress.state] || '进度待更新'
          }}</span>
          <span
            v-for="mark in affected?.filter((mark) => mark.activity_id === row.activity_id) || []"
            :key="mark.reason"
            class="v2-stop-alert"
          >{{ affectedLabel(mark) }}</span>
          <slot :activity="row" />
          <ol v-if="children(row.activity_id).length" class="v2-nested-sessions">
            <li
              v-for="child in children(row.activity_id)"
              :key="child.activity_id"
              :id="`activity-${child.activity_id}`"
              tabindex="-1"
              :data-activity-kind="child.kind"
            >
              <div class="v2-inline">
                <span v-if="child.activity_id === nextStopId" class="v2-next-stop">下一站</span>
                <strong>{{ minuteToClock(child.start) }} — {{ minuteToClock(child.end) }}</strong
                ><span class="pill">{{ child.origin === 'basket' ? '素材' : '系统补充' }}</span>
              </div>
              <h4>{{ child.title }}</h4>
              <template v-if="child.kind === 'meal'">
                <p v-if="child.meal_note" class="v2-muted">{{ child.meal_note }}</p>
                <small v-if="child.cost?.reason === 'in_park_dining_price_missing'">园内餐饮价格未收录</small>
              </template>
              <small v-else>{{ child.kind === 'session' ? '园内场次' : '园内景点' }} · 包含在景区游览段中<template v-if="child.schedule_note"> · {{ child.schedule_note }}</template></small>
              <VisitDuration v-if="child.visit_duration || showMealAdvice(child)" :meal-advice="showMealAdvice(child)" :estimate="child.visit_duration" :item-id="child.item_id"
                :kind="child.kind" :adjust="adjustDurations" />
              <StopAdjust v-if="adjustStops && child.origin === 'basket' && child.item_id && child.kind !== 'meal'"
                :activity="child" :dates="dates || []" :stage="adjustStops" />
              <span v-if="child.progress" class="v2-progress" data-testid="progress-state">{{
                PROGRESS_LABELS[child.progress.state]
              }}</span>
              <p
                v-for="mark in affected?.filter((mark) => mark.activity_id === child.activity_id) ||
                []"
                :key="mark.reason"
                class="v2-stop-alert"
              >
                {{ affectedLabel(mark) }}
              </p>
              <slot :activity="child" />
            </li>
          </ol>
        </article>
      </li>
    </template>
    <li v-for="(transfer, index) in transferRows.filter((row) => row.to === '__end__')" :key="`end-${index}`"
      class="v2-timeline-item v2-timeline-transfer" data-testid="transfer-row">
      <span class="v2-leg-description">{{ transfer.label }}<span v-if="transfer.distance" class="v2-leg-distance"> · {{ transfer.distance }}</span></span>
      <NavigationLink v-if="end" :place="end" :name="end.label" :mode="transfer.mode">
        <ArrowUpRight :size="12" aria-hidden="true" />
      </NavigationLink>
    </li>
    <li v-if="end" class="v2-timeline-endpoint" data-testid="day-end"><small>终点</small><strong>{{ end.label }}</strong></li>
  </ol>
  <p v-if="transferNote" class="v2-transfer-note">{{ transferNote }}</p>
</template>
