// 省力模式「帮我安排」（SM2）：卡片数据与接口，字段对齐 SM1 后端（server/bianliang/arrange）。
import type { Endpoint } from './types'
import { reactive } from 'vue'
import { uuid } from './uuid'
export { addDays, MAX_TRIP_DAYS as MAX_DAYS } from './utils'

export type ArrangeFocus = 'none' | 'show' | 'food'
export type ArrangeDuration = 'half_day' | 'day' | 'custom'

// 某一天的推荐：钉住的组合（含换掉的地点），或“换一组”时已看过的组合。
export interface ArrangePick { set_id?: string; replacements?: Record<string, string>; skip_sets?: string[] }

// 后端 Inputs：预览时传「上一张卡的 inputs」作 base，再传本次改动；提交时原样带回卡上的 inputs。
// date 是出发那天、return_date 是返程那天；duration / start / end 是每天的时长和钟点，arrive_by 只管返程那天。
export interface ArrangeInputs {
  date?: string
  return_date?: string
  departure?: 'now' | 'specified'
  // 对话里说“两小时”时仍是 2h，页面上显示为自选
  duration?: '2h' | ArrangeDuration
  start?: string
  end?: string
  // “现在出发”的卡回显：出发那天从几点开始
  depart_at?: string
  // 改“每天 / 第 2 天起”的时间时带上不跟着改的那几天（单独定了开始的第一天、对话里单说的那天）现在的开始、结束
  day_starts?: Record<string, string>
  day_ends?: Record<string, string>
  arrive_by?: string
  // 对话里说“第二天下午”这类已填多天行程里的某一天：start / end / duration 只管这一天
  time_date?: string
  // 对话里只记下名字的起终点：选定地点，或明说 first_stop（从首个景点开始游玩）/ same（回到出发地点，起点不固定时在最后一个景点结束）/ last_stop（在最后一个景点结束）后卡片才能提交
  start_point?: Endpoint | 'first_stop'
  end_point?: Endpoint | 'same' | 'last_stop'
  party_size?: number
  budget?: 'unlimited' | ArrangeBudget
  focus?: ArrangeFocus
  picks?: Record<string, ArrangePick>
}
export interface ArrangeBudget {
  amount_minor: number; currency: 'CNY'; per: 'person' | 'group'; period: 'day' | 'trip'; mode: 'total' | 'remaining'
}

export interface ArrangeItem {
  item_id: string
  title: string
  group: 'play' | 'eat'
  source?: 'user' | 'assistant_recommended'
  reason?: string | null
  priority?: 'must' | 'want' | 'backup'
  rank?: number | null
}
export interface ArrangeAlternative extends ArrangeItem {
  set_id: string
  replacements: Record<string, string>
  finish_by?: string
}
export interface KnownField { state: string; value: any; strength?: string | null; source_label?: string }
export interface PendingChange { action: 'add' | 'update' | 'remove'; before: ArrangeItem | null; after: ArrangeItem | null }

export interface ArrangeRecommendation { set_id: string; title: string; reason?: string | null; items: ArrangeItem[]; finish_by?: string }
export interface ArrangeDay {
  date: string
  window: { start: string; end: string }
  recommendation: ArrangeRecommendation | null
  // 这天没有推荐时的原因
  note: string | null
}
export interface ArrangeCard {
  card_id: string
  state: 'ready' | 'needs_input'
  inputs: ArrangeInputs
  known: Record<string, KnownField>
  // 卡片依据的每项条件版本
  revisions: Record<string, number>
  dates: { start_date: string; end_date: string }
  days: ArrangeDay[]
  start_point: Endpoint | null
  start_label: string | null
  end_point: Endpoint | null
  end_label: string | null
  basket: ArrangeItem[]
  pending_changes: PendingChange[]
  adoption_preview: { add_items: ArrangeItem[]; confirm_changes: PendingChange[]; conditions: Record<string, KnownField> }
  notes: string[]
  can_submit: boolean
}
export interface ArrangeSubmitResult {
  free_period_notices?: string[]
  job: { job_id: string; status?: string }
  added_items: ArrangeItem[]
  requirement_revision: number
}

type Request = <T>(path: string, method?: string, body?: unknown) => Promise<T>

// 对话里小汴梁预填的「帮我安排」输入：点卡片时放进来，简单模式页打开时用一次就清掉。
// dateAsk：游客说了日期但没对上具体哪天（总纲 v1.7 第 7.2 节），值是游客的原话（空串 = 没摘到原话）；页面上日期留空，选好才能生成。
// tripId：预填属于哪趟行程，换了行程就作废，不会带到别的行程。
// 已在本页时从对话打开卡片，页面据此当场换成预填的卡。
export const arrangePrefill = reactive<{ inputs: ArrangeInputs | null; dateAsk: string | null; tripId: string | null }>(
  { inputs: null, dateAsk: null, tripId: null })

export function arrangeApi(request: Request, tripId: string) {
  const base = `/trips/${tripId}/arrange`
  return {
    card: () => request<ArrangeCard>(`${base}/card`),
    preview: (baseInputs: ArrangeInputs, inputs: ArrangeInputs) =>
      request<ArrangeCard>(`${base}/card/preview`, 'POST', { base_inputs: baseInputs, inputs }),
    alternatives: (baseInputs: ArrangeInputs, itemId: string, date: string) =>
      request<{ item_id: string; alternatives: ArrangeAlternative[] }>(`${base}/alternatives`, 'POST',
        { base_inputs: baseInputs, inputs: {}, item_id: itemId, date }),
    submit: (card: ArrangeCard, submissionId: string) =>
      request<ArrangeSubmitResult>(`${base}/submit`, 'POST', { card_id: card.card_id, submission_id: submissionId, inputs: card.inputs }),
  }
}

export const PARTY_CHOICES = [1, 2, 3] as const
export const DURATION_LABELS: Record<ArrangeDuration, string> = { half_day: '半天', day: '全天', custom: '自选' }
export const FOCUS_LABELS: Record<ArrangeFocus, string> = { none: '小汴梁推荐', show: '看演出', food: '吃点特色' }

export function itemKind(item: ArrangeItem): string {
  const prefix = item.item_id.split(':')[0]
  return prefix === 'vendor' || item.group === 'eat' ? 'food' : prefix === 'program' ? 'show' : 'place'
}

function shanghaiToday(now = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(now)
}
export function dayLabel(date: string, now = new Date()): string {
  const today = shanghaiToday(now)
  const tomorrow = shanghaiToday(new Date(now.getTime() + 86400000))
  if (date === today) return '今天'
  if (date === tomorrow) return '明天'
  const [, month, day] = date.split('-').map(Number)
  return `${month} 月 ${day} 日`
}
export function dayWindowLabel(day: ArrangeDay, now = new Date()): string {
  return `${dayLabel(day.date, now)} ${day.window.start}–${day.window.end}`
}
export function windowLabel(card: ArrangeCard, now = new Date()): string {
  if (card.days.length === 1) return dayWindowLabel(card.days[0], now)
  return `${dayLabel(card.dates.start_date, now)}–${dayLabel(card.dates.end_date, now)}，共 ${card.days.length} 天`
}

// 页面上能看出的“每天玩多久”：卡片回显里有就用它，否则看一天普通的时段（不看按现在出发的头一天、赶时间回去的最后一天）。
export function durationOf(card: ArrangeCard): ArrangeDuration {
  const chosen = card.inputs.duration
  if (chosen === 'half_day' || chosen === 'day' || chosen === 'custom') return chosen
  if (chosen === '2h') return 'custom'
  const last = card.days.length - 1
  const day = card.days.find((_, index) => !(index === 0 && card.inputs.depart_at) && !(index === last && card.inputs.arrive_by)) ?? card.days[0]
  const minutes = (clock: string) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3, 5))
  if (minutes(day.window.end) - minutes(day.window.start) === 240) return 'half_day'
  return day.window.end === '21:30' ? 'day' : 'custom'
}

export function partyKnown(card: ArrangeCard): boolean {
  return card.known.party?.state === 'value' || card.inputs.party_size != null
}
export function partySize(card: ArrangeCard): number | null {
  return card.inputs.party_size ?? (card.known.party?.state === 'value' ? card.known.party.value?.size ?? null : null)
}

// 回显“沿用你之前填的”：只列游客真正填过、卡片上没再单独问的几项。
const ECHO_LABELS: Record<string, string> = {
  pace: '节奏', walking_limit: '步行', dietary_exclusions: '忌口', spiciness: '辣度', transport_modes: '交通方式',
  budget: '预算', meal_authorizations: '用餐',
}
export function echoRows(card: ArrangeCard): { field: string; label: string; text: string }[] {
  return Object.entries(card.known)
    .filter(([field, row]) => ECHO_LABELS[field] && row.state !== 'unset')
    .map(([field, row]) => ({ field, label: ECHO_LABELS[field], text: describe(field, row) }))
}
function describe(field: string, row: KnownField): string {
  if (row.state === 'unlimited') return '不限'
  const value = row.value
  if (field === 'budget' && value?.amount_minor)
    return `${value.per === 'person' ? '每人' : '全体'}${value.period === 'day' ? '每天' : '全程'} ${value.amount_minor / 100} 元${row.strength === 'soft' ? '（尽量）' : ''}`
  if (field === 'transport_modes' && Array.isArray(value)) {
    const names: Record<string, string> = { walk: '步行', transit: '公交地铁', taxi: '打车', drive: '自驾', bike: '骑行' }
    return value.map((mode: string) => names[mode] ?? mode).join('、')
  }
  if (field === 'pace' && typeof value === 'string') return ({ relaxed: '轻松', balanced: '适中', more: '多安排' } as Record<string, string>)[value] ?? value
  if (field === 'walking_limit' && value?.max_km) return `每天不超过 ${value.max_km} 公里`
  if (field === 'spiciness' && value?.max) return ({ none: '不吃辣', mild: '微辣', hot: '能吃辣' } as Record<string, string>)[value.max] ?? '已填写'
  if (field === 'meal_authorizations') return value?.meals?.length ? `安排 ${value.meals.length} 顿` : '不安排正餐'
  if (Array.isArray(value)) return value.map((entry) => (typeof entry === 'string' ? entry : entry?.text ?? entry?.label ?? '')).filter(Boolean).join('、') || '已填写'
  return '已填写'
}

export function changeText(change: PendingChange): string {
  const title = change.after?.title ?? change.before?.title ?? '一个项目'
  if (change.action === 'add') return `新加入：${title}`
  if (change.action === 'remove') return `已移出：${title}`
  return `调整了：${title}`
}

// 底栏一句话。
export function adoptionSummary(card: ArrangeCard, now = new Date()): string {
  if (card.state === 'ready') return '条件都齐了，可以直接生成'
  const parts: string[] = []
  const added = card.adoption_preview.add_items.length
  if (added) parts.push(`加入 ${added} 个推荐`)
  const size = partySize(card)
  if (size && partyKnown(card)) parts.push(`${size} 人`)
  parts.push(windowLabel(card, now))
  return parts.join(' · ')
}

// 选了“看演出 / 吃点特色”，但这个时段排得下的组合里没有演出或吃饭时，后端会退回普通推荐；页面要说一声。
export function focusMissedHint(card: ArrangeCard): string {
  const focus = card.inputs.focus
  const items = card.days.flatMap((day) => day.recommendation?.items ?? [])
  if (!items.length || !focus || focus === 'none') return ''
  const want = focus === 'food' ? 'food' : 'show'
  if (items.some((item) => itemKind(item) === want)) return ''
  return `这个时段排不下${focus === 'food' ? '吃饭' : '看演出'}的组合，先推荐了下面${card.days.length > 1 ? '这几组' : '这组'}；换个时间或延长一点再试。`
}

// 提交前页面自己能看出的缺口；其余以后端 can_submit 为准。
export function missingHint(card: ArrangeCard): string {
  if (card.state === 'ready') return ''
  if (!partyKnown(card)) return '选一下几个人去'
  if (!card.days.some((day) => day.recommendation) && !card.basket.some((item) => item.priority !== 'backup')) return '这个时段还没有排得下的地方'
  if (!card.can_submit) return '还有条件没填好'
  return ''
}

// 同一张卡重试提交要用同一个 submission_id（响应丢了再点，后端返回同一个任务）。
const submissions = new Map<string, string>()
export function submissionIdFor(cardId: string): string {
  let id = submissions.get(cardId)
  if (!id) submissions.set(cardId, (id = uuid()))
  return id
}
