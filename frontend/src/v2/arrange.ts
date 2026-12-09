// 省力模式「帮我安排」（SM2）：卡片数据与接口，字段对齐 SM1 后端（server/bianliang/arrange）。
import type { Endpoint } from './types'
import { uuid } from './uuid'

export type ArrangeFocus = 'none' | 'show' | 'food'
export type ArrangeDuration = '2h' | 'half_day' | 'custom'

// 后端 Inputs：预览时传「上一张卡的 inputs」作 base，再传本次改动；提交时原样带回卡上的 inputs。
export interface ArrangeInputs {
  date?: string
  dates?: { start_date: string; end_date: string }
  departure?: 'now' | 'specified'
  duration?: '2h' | 'half_day' | 'day' | 'custom'
  start?: string
  end?: string
  arrive_by?: string
  // 对话里只记下名字的起终点：选定地点，或明说 first_stop（从第一站开始）/ same（回到起点）后卡片才能提交
  start_point?: Endpoint | 'first_stop'
  end_point?: Endpoint | 'same'
  party_size?: number
  budget?: 'unlimited' | ArrangeBudget
  focus?: ArrangeFocus
  set_id?: string
  replacements?: Record<string, string>
  skip_sets?: string[]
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

export interface ArrangeCard {
  card_id: string
  state: 'ready' | 'needs_input'
  inputs: ArrangeInputs
  known: Record<string, KnownField>
  date: string
  window: { start: string; end: string }
  start_point: Endpoint | null
  start_label: string | null
  end_point: Endpoint | null
  end_label: string | null
  basket: ArrangeItem[]
  pending_changes: PendingChange[]
  recommendation: { set_id: string; title: string; reason?: string | null; items: ArrangeItem[]; finish_by?: string } | null
  adoption_preview: { add_items: ArrangeItem[]; confirm_changes: PendingChange[]; conditions: Record<string, KnownField> }
  notes: string[]
  suggested_edits: ArrangeInputs[]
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
export const arrangePrefill: { inputs: ArrangeInputs | null; dateAsk: string | null } = { inputs: null, dateAsk: null }

export function arrangeApi(request: Request, tripId: string) {
  const base = `/trips/${tripId}/arrange`
  return {
    card: () => request<ArrangeCard>(`${base}/card`),
    preview: (baseInputs: ArrangeInputs, inputs: ArrangeInputs) =>
      request<ArrangeCard>(`${base}/card/preview`, 'POST', { base_inputs: baseInputs, inputs }),
    alternatives: (baseInputs: ArrangeInputs, itemId: string) =>
      request<{ item_id: string; alternatives: ArrangeAlternative[] }>(`${base}/alternatives`, 'POST',
        { base_inputs: baseInputs, inputs: {}, item_id: itemId }),
    submit: (card: ArrangeCard, submissionId: string) =>
      request<ArrangeSubmitResult>(`${base}/submit`, 'POST', { card_id: card.card_id, submission_id: submissionId, inputs: card.inputs }),
  }
}

export const PARTY_CHOICES = [1, 2, 3] as const
export const DURATION_LABELS: Record<ArrangeDuration, string> = { '2h': '2 小时', half_day: '半天', custom: '自选' }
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
export function windowLabel(card: ArrangeCard, now = new Date()): string {
  return `${dayLabel(card.date, now)} ${card.window.start}–${card.window.end}`
}

// 页面上能看出的“选了哪个时长”：卡片回显里有 duration 就用它，否则按起止差推断。
export function durationOf(card: ArrangeCard): ArrangeDuration {
  const chosen = card.inputs.duration
  if (chosen === '2h' || chosen === 'half_day' || chosen === 'custom') return chosen
  const minutes = (clock: string) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3, 5))
  const span = minutes(card.window.end) - minutes(card.window.start)
  return span === 120 ? '2h' : span === 240 ? 'half_day' : 'custom'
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
  const items = card.recommendation?.items
  if (!items || !focus || focus === 'none') return ''
  const want = focus === 'food' ? 'food' : 'show'
  if (items.some((item) => itemKind(item) === want)) return ''
  return `这个时段排不下${focus === 'food' ? '吃饭' : '看演出'}的组合，先推荐了下面这组；换个时间或延长一点再试。`
}

// 提交前页面自己能看出的缺口；其余以后端 can_submit 为准。
export function missingHint(card: ArrangeCard): string {
  if (card.state === 'ready') return ''
  if (!partyKnown(card)) return '选一下几个人去'
  if (!card.recommendation && !card.basket.some((item) => item.priority !== 'backup')) return '这个时段还没有排得下的地方'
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
