// 省力模式「帮我安排」（SM2）：卡片数据与接口。字段按 SM1 约定，后端定稿后在这里对齐，页面不直接拼接口。
import type { Endpoint, Media } from './types'

export type ArrangeDuration = '2h' | 'half_day' | 'custom'
export type ArrangeFocus = 'none' | 'show' | 'food'

export interface ArrangeInputs {
  when: 'now' | 'date'
  date?: string | null
  duration: ArrangeDuration
  start_time?: string | null
  end_time?: string | null
  start_choice: 'first_stop' | 'point'
  start_point?: Endpoint | null
  end_choice: 'same_as_start' | 'point'
  end_point?: Endpoint | null
  arrive_by?: string | null
  party_size?: number | null
  budget_choice: 'keep' | 'no_hard_budget' | 'custom'
  budget_amount?: number | null
  focus: ArrangeFocus
  replaced: { item_id: string; with_item_id: string }[]
}

export interface ArrangeItem {
  item_id: string
  title: string
  group: 'play' | 'eat'
  item_type?: string
  cover?: Media | null
  reason?: string | null
  source: 'user' | 'assistant_recommended'
  priority?: 'must' | 'want' | 'backup' | null
}

export interface ArrangeEcho { field: string; label: string; text: string }

export interface ArrangeCard {
  card_id: string
  state: 'ready' | 'needs_input'
  inputs: ArrangeInputs
  window_label?: string | null
  window_note?: string | null
  echo: ArrangeEcho[]
  missing: string[]
  manual_items: ArrangeItem[]
  pending_changes: string[]
  recommendation: { set_id: string; title: string; reason?: string | null; items: ArrangeItem[] } | null
  recommendation_note?: string | null
  adoption_preview: { added: ArrangeItem[]; confirmed: string[] }
}

export interface ArrangeSubmitResult {
  job: { job_id: string; status?: string }
  added_items?: ArrangeItem[]
  requirement_revision?: number
}

type Request = <T>(path: string, method?: string, body?: unknown) => Promise<T>

export function arrangeApi(request: Request, tripId: string) {
  const base = `/trips/${tripId}/arrange`
  return {
    card: () => request<ArrangeCard>(`${base}/card`),
    preview: (cardId: string, inputs: ArrangeInputs) =>
      request<ArrangeCard>(`${base}/card/preview`, 'POST', { card_id: cardId, inputs }),
    alternatives: (cardId: string, inputs: ArrangeInputs, itemId: string) =>
      request<{ items: ArrangeItem[] }>(`${base}/alternatives`, 'POST', { card_id: cardId, inputs, item_id: itemId }),
    submit: (cardId: string, submissionId: string, inputs: ArrangeInputs) =>
      request<ArrangeSubmitResult>(`${base}/submit`, 'POST', { card_id: cardId, submission_id: submissionId, inputs }),
  }
}

export const PARTY_CHOICES = [1, 2, 3] as const
export const DURATION_LABELS: Record<ArrangeDuration, string> = { '2h': '2 小时', half_day: '半天', custom: '自选' }
export const FOCUS_LABELS: Record<ArrangeFocus, string> = { none: '小汴梁推荐', show: '看演出', food: '吃点特色' }

// 底栏一句话：会加入几个推荐、按几人、什么时段。
export function adoptionSummary(card: ArrangeCard): string {
  if (card.state === 'ready') return '条件都齐了，可以直接生成'
  const parts: string[] = []
  const added = card.adoption_preview.added.length
  if (added) parts.push(`加入 ${added} 个推荐`)
  if (card.inputs.party_size) parts.push(`${card.inputs.party_size} 人`)
  if (card.window_label) parts.push(card.window_label)
  return parts.join(' · ') || '先选时间和人数'
}

// 提交前还缺什么（只看页面上能补的几项），给按钮旁的提示。
export function missingHint(inputs: ArrangeInputs): string {
  if (inputs.when === 'date' && !inputs.date) return '选一个日期'
  if (inputs.duration === 'custom' && (!inputs.start_time || !inputs.end_time)) return '填上开始和结束时间'
  if (inputs.duration === 'custom' && inputs.start_time && inputs.end_time && inputs.start_time >= inputs.end_time)
    return '结束时间要晚于开始时间'
  if (!inputs.party_size || inputs.party_size < 1 || inputs.party_size > 20) return '选一下几个人去'
  if (inputs.start_choice === 'point' && !inputs.start_point?.label) return '选一个起点'
  if (inputs.end_choice === 'point' && !inputs.end_point?.label) return '选一个终点'
  if (inputs.budget_choice === 'custom' && !(Number(inputs.budget_amount) > 0)) return '填一个预算金额'
  return ''
}

// 同一张卡重试提交要用同一个 submission_id（响应丢了再点，后端返回同一个任务）。
const submissions = new Map<string, string>()
export function submissionIdFor(cardId: string): string {
  let id = submissions.get(cardId)
  if (!id) submissions.set(cardId, (id = crypto.randomUUID()))
  return id
}
