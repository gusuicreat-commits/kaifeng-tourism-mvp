import type { AssistantResponse, ChatMessage, OutcomeKind, Proposal } from './types'

export function messageBody(message: ChatMessage): string {
  if (message.role !== 'assistant') return message.text
  const text = message.outcome_lines !== undefined ? message.visible_answer || '' : message.text
  return text
    .replace(/^#{1,6}[ \t]+/gm, '')
    .replace(/\*\*([^\n]+?)\*\*/g, '$1')
    .replace(/__([^\n]+?)__/g, '$1')
    .replace(/`([^`\n]+)`/g, '$1')
}

export const OUTCOME_STYLES: Record<OutcomeKind, { label: string; className: string }> = {
  saved: { label: '已保存', className: 'v2-outcome-saved' },
  replanning: { label: '已开始重新安排', className: 'v2-outcome-saved' },
  proposal: { label: '待你确认', className: 'v2-outcome-proposal' },
  question: { label: '请补充', className: 'v2-outcome-question' },
  next_step: { label: '下一步', className: 'v2-outcome-question' },
  not_applied: { label: '未采用', className: 'v2-outcome-not-applied' },
  confirmation_required: { label: '提示', className: 'v2-outcome-hint' },
  traveler_note_added: { label: '同行情况', className: 'v2-outcome-saved' },
  traveler_note_removed: { label: '同行情况', className: 'v2-outcome-hint' },
  traveler_note_not_applied: { label: '未记下', className: 'v2-outcome-not-applied' },
  arrange_card: { label: '帮我安排', className: 'v2-outcome-question' },
}
export const JOB_LABELS: Record<string, string> = {
  queued: '排队中',
  preparing: '正在准备资料',
  solving: '正在安排行程',
  reviewing: '正在检查方案',
  succeeded: '已结束',
  failed: '失败',
  cancelled: '已取消',
  invalidated: '已作废',
}

export function proposalDescription(proposal: Proposal, response: AssistantResponse): string {
  const index = response.proposals.findIndex((row) => row.proposal_id === proposal.proposal_id)
  return (
    response.outcome_lines.filter((line) => line.kind === 'proposal')[index]?.text ||
    proposal.payload.title ||
    '请核对这项提议'
  )
}

export function previewId(response: AssistantResponse | null): string | null {
  return (
    response?.confirmation_buttons.find((button) => button.kind === 'candidate')?.candidate_id ||
    response?.candidate?.candidate_id ||
    null
  )
}
