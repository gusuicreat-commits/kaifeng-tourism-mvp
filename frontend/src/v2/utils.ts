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
  dates: '日期',
  day_windows: '每日时间窗',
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
  meal_authorizations: '补餐授权',
  budget: '预算',
  crowd_preferences: '人群偏好',
  visit_durations: '停留时长',
  entry_authorizations: '必要进入授权',
  session_preferences: '场次偏好',
  free_days: '自由活动日',
  opening_rules: '开放时间',
  sessions: '场次',
  show_sessions: '场次',
  session_end: '场次结束时间',
  transfer: '交通资料',
  location: '地点资料',
  diet_unverified: '饮食属性待核验',
  group_coverage: '兴趣组覆盖',
  price: '价格',
  overnights: '住宿',
  party_breakdown_needed: '请填写人群构成（成人 / 儿童 / 老人…）',
  budget_incomplete: '费用不完整，无法判断是否在预算内',
  budget_exceeded: '已知费用超出预算',
}
export function fieldLabel(field: string) {
  return FIELD_LABELS[field] ?? field
}
export function requirementLink(field: string) {
  return `/trip/requirements#${field}`
}
export const OUTCOME_LABELS: Record<string, string> = {
  scheduled: '已安排',
  backup_not_used: '候补未采用',
  diet_unverified: '饮食条件待核验',
  user_info_missing: '需要补充个人条件',
  facts_missing: '资料待补',
  proven_conflict: '本次条件下存在硬冲突',
  not_selected_soft: '本轮因软偏好取舍未选',
  review_rejected: '复核未通过',
  not_found_yet: '计算尚未完成',
}
export const PROGRESS_LABELS: Record<string, string> = {
  pending: '待进行',
  arrived: '已到达',
  in_progress: '进行中',
  completed: '已完成',
  skipped: '已跳过',
}
