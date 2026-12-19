import type { Json } from './types'

function defaultTravelerNote(assumptions: Json[]) {
  const detail = assumptions.find((row) => row.code === 'default_day_window')?.detail
  const times = typeof detail === 'string' ? detail.match(/\b(\d{2}:\d{2})\s*[-–—]\s*(\d{2}:\d{2})\b/) : null
  const transport = assumptions.some((row) => row.code === 'default_transport_modes')
  if (times && transport)
    return `你没有填写每日时间和交通方式，先按 ${times[1]}–${times[2]}、步行和打车安排。`
  if (times) return `你没有填写每日时间，先按 ${times[1]}–${times[2]} 安排。`
  if (transport) return '你没有填写交通方式，先按步行和打车安排。'
}

const TRAVELER_NOTES: { codes: string[]; text: (rows: Json[]) => string | undefined; edit?: boolean }[] = [
  { codes: ['default_day_window', 'default_transport_modes'], text: defaultTravelerNote, edit: true },
  {
    codes: ['regular_opening_hours'],
    text: () => '部分景点按常规营业时间安排，出发前请再核实当天是否开放。',
  },
  {
    codes: ['in_park_transition_estimate'],
    text: (rows) => {
      const estimate = rows.find((row) => Number.isFinite(row.minutes) && row.minutes > 0)
      if (estimate) return `园内项目之间按每次约 ${estimate.minutes} 分钟走动预留，实际可能更长。`
    },
  },
]

export function travelerNotes(assumptions: Json[]) {
  return TRAVELER_NOTES.flatMap(({ codes, text, edit }) => {
    const rows = assumptions.filter((row) => codes.includes(row.code))
    const note = rows.length ? text(rows) : undefined
    return note ? [{ key: codes[0], text: note, edit }] : []
  })
}

export function minuteToClock(minute: number): string {
  if (!Number.isInteger(minute) || minute < 0 || minute > 1440) return '—'
  return `${Math.floor(minute / 60)
    .toString()
    .padStart(2, '0')}:${(minute % 60).toString().padStart(2, '0')}`
}
export function clockToMinute(clock: string): number | null {
  if (clock === '24:00') return 1440
  if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(clock)) return null
  const [hour, minute] = clock.split(':').map(Number)
  return hour * 60 + minute
}
export function addDays(date: string, days: number): string {
  const [year, month, day] = date.split('-').map(Number)
  return new Date(Date.UTC(year, month - 1, day + days)).toISOString().slice(0, 10)
}
// 一趟行程最多连续 3 天（后端 Dates 校验同一规则）。
export const MAX_TRIP_DAYS = 3
export function localDate(): string {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
}
export function dateTime(value: string | null | undefined): string {
  return value
    ? new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai',
        dateStyle: 'medium',
        timeStyle: 'short',
      }).format(new Date(value))
    : '待补'
}
// S26：常规营业可分几段（如午市、晚市）。某段停业而当天还有别的段时，只说这一段停业，不说整天停业。
export function closedLabel(
  rule: { closed?: boolean; basis?: string },
  items: { closed?: boolean }[] | null | undefined,
  whole: string,
): string {
  const others = (items || []).filter((item) => item !== rule && !item.closed)
  return rule.basis === 'regular' && others.length ? '这一时段停业，当天其他时段照常' : whole
}

export function timeOf(value: string | null | undefined): string {
  return value
    ? new Intl.DateTimeFormat('en-GB', {
        timeZone: 'Asia/Shanghai',
        hour: '2-digit',
        minute: '2-digit',
      }).format(new Date(value))
    : '待补'
}
export const TYPE_LABELS: Record<string, string> = {
  place: '景区',
  program: '节目',
  food: '美食',
  vendor: '门店',
}
export const FIELD_LABELS: Record<string, string> = {
  arrange_card: '帮我安排',
  dates: '日期',
  day_windows: '每天的时间',
  start_point: '起点',
  end_point: '终点',
  party: '人数',
  transport_modes: '交通方式',
  pace: '节奏',
  walking_limit: '步行上限',
  rest: '休息',
  play_eat_focus: '游玩 / 美食侧重',
  spiciness: '辣度',
  taste_preferences: '口味',
  dietary_exclusions: '忌口',
  meal_authorizations: '交给我们安排的餐次',
  budget: '预算',
  crowd_preferences: '人群偏好',
  visit_durations: '停留时长',
  entry_authorizations: '为看节目入园或为吃菜到店',
  session_preferences: '场次偏好',
  day_assignments: '指定游玩日',
  free_days: '自由活动日',
  catalog: '景点、美食或节目资料',
  opening_rules: '开放时间',
  sessions: '场次',
  show_sessions: '场次',
  session_end: '场次结束时间',
  session_time: '节目时间不完整或不合适',
  supply: '菜品供应资料',
  meal_vendor: '合适的用餐地点',
  transfer: '交通资料',
  location: '地点资料',
  diet_unverified: '这家店是否符合你的忌口还不确定',
  excluded_by_diet: '有安排的菜不符合你的忌口',
  diet_no_verified_dish: '因忌口没有确认合适的店，请自选',
  outside_opening_hours: '开放时间不合适，本次未安排',
  group_coverage: '玩和吃都至少安排一项',
  price: '价格',
  overnights: '住宿',
  commitments: '已定好的安排',
  party_breakdown_needed: '请填写人群构成（成人 / 儿童 / 老人…）',
  budget_incomplete: '费用不完整，无法判断是否在预算内',
  budget_exceeded: '已知费用超出预算',
  fixed_activity_changed: '改动了已经定好的活动',
  protected_day_lodging_mismatch: '没重排的那天接不上换过的住处，请告诉小汴梁你现在在哪，或把那天一起重排',
  activity_date: '活动日期不在旅行期间',
  day_window: '活动超出了你选的当天时间',
  activity_window: '活动时间超出了可安排的时段',
  last_entry: '赶不上最晚入场时间',
  activity_duration: '留给活动的时间不合适',
  opening_date: '地点在这一天没有开放安排',
  opening_window: '活动排在开放时间之外',
  user_duration: '停留时间与你设置的不同',
  session_date: '节目排在当天场次之外',
  session_parent_missing: '看节目前没有安排入园',
  unexpected_session_parent: '节目安排在了不合适的游览段',
  session_admission_deadline: '赶不上节目最晚入场时间',
  park_visit_outside_park: '游览排在入园时间之外',
  session_outside_park: '节目排在入园时间之外',
  visit_outside_park: '园内游览排在入园时间之外',
  food_outside_park: '园内美食排在入园时间之外',
  meal_outside_park: '园内用餐排在入园时间之外',
  visit_parent_missing: '园内项目没有对应的入园安排',
  park_session_span: '留给入园和看节目的时间不够',
  park_empty_duration: '景区的停留时间不合适',
  in_park_transition: '园内项目之间的走动时间不够',
  entry_not_authorized: '还需要你同意为看节目入园',
  entry_scope: '入园时间超出了看节目所需的时间',
  must_not_scheduled: '有必去或必吃的项目没排进去',
  backup_used: '有候补项目未经你同意就排进去了',
  item_repeated: '同一个想玩或想吃的项目排了多次',
  no_participating_interests: '请至少选一项必去、想去、必吃或想吃',
  participating_groups_mismatch: '玩和吃的安排与你确认的选择不符',
  coverage_exceptions_mismatch: '只安排玩或吃的做法与你确认的选择不符',
  no_interest_covered: '你想玩或想吃的项目都没排进去',
  group_not_covered: '玩或吃有一类没排进去',
  session_repeated: '同一个节目排了多次',
  commitment_not_scheduled: '有已经定好的安排没排进去',
  required_activity_missing: '有必须安排的活动没排进去',
  commitment_mismatch: '已经定好的安排被改动了',
  default_rest_missing: '少了原先要安排的休息',
  rest_missing: '少了你要求的休息',
  relaxed_stop_cap: '轻松节奏下每天最多安排四站',
  free_day_has_interest: '自由活动日排入了其他项目',
  top_level_overlap: '有活动的时间重叠了',
  rest_window: '休息时间超出了你选的时段',
  transfer_interval: '两站之间留的路程时间不够',
  end_transfer: '当天留给前往终点的时间不够',
  backup_vendor_used: '有候补门店未经你同意就排进去了',
  meal_not_satisfied: '有你要求的一餐没排进去',
  meal_repeated: '同一餐重复安排了',
  meal_not_authorized: '有你没交给我们安排的餐次被排进去了',
  walking_unverified: '部分步行距离未知，无法确认是否超过上限',
  walking_limit_exceeded: '步行距离超出了你设置的上限',
  activity_repeated: '同一项活动排了多次',
  unknown_activity: '有活动缺少安排所需的资料',
  selected: '已经安排',
  backup_not_used: '候补，这次没有排入',
  alternative_not_used: '同一道菜已安排在素材篮里的另一家店吃，这家作为备选不再安排',
  current_combination_infeasible: '按现在的条件排不下',
  engine_omitted_must: '有必去或必吃的项目没排进去',
  not_selected_in_this_solution: '这次没有排入',
  calculation_incomplete: '还在安排中',
  pace_cost_exceeded: '按你选的节奏排不下',
  displaced_by_stated_preference: '优先安排了你选定的日期或时段',
  displaced_by_higher_rank: '优先安排了你更想去或更想吃的项目',
  displaced_by_meal: '优先留出了用餐时间',
  no_feasible_time: '按现在的时间和条件排不下',
  transfer_unavailable: '到这里的路线暂时查不到，这次没有安排',
  timing_preference_unmet: '没排在你希望的日期或时段',
  session_preference_unmet: '没排在你希望的场次',
  must: '必去和必吃的项目',
  coverage: '玩和吃的安排',
  meal: '用餐安排',
  commitment: '已定好的安排',
  free_day: '自由活动日',
  default_rest: '休息安排',
  necessary_entry_not_authorized: '还需要你同意为看节目入园',
  backup_vendor_requires_choice: '还需要你同意去候补门店吃这道菜',
}
export function fieldLabel(field: string) {
  return Object.hasOwn(FIELD_LABELS, field) ? FIELD_LABELS[field] : '其他原因'
}
export function requirementLink(field: string) {
  return `/trip/requirements#${field}`
}
export const OUTCOME_LABELS: Record<string, string> = {
  arrange_card: '帮我安排',
  excluded_by_diet: '因忌口未安排',
  diet_no_verified_dish: '因忌口没有确认合适的店，请自选',
  outside_opening_hours: '开放时间不合适，本次未安排',
  scheduled: '已安排',
  backup_not_used: '候补，这次没有排入',
  alternative_not_used: '备选，已安排素材篮里的另一家店',
  diet_unverified: '这家店是否符合你的忌口还不确定',
  user_info_missing: '还需要你补充一些信息',
  facts_missing: '我们还缺这一项的资料',
  proven_conflict: '按现在的条件排不下',
  not_selected_soft: '这次没排进去',
  review_rejected: '这个方案有问题，暂时不能确认',
  not_found_yet: '还在安排中',
}
export const PROGRESS_LABELS: Record<string, string> = {
  pending: '待进行',
  arrived: '已到达',
  in_progress: '进行中',
  completed: '已完成',
  skipped: '已跳过',
}
