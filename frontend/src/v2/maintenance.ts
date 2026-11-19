export const MAINTENANCE_SESSION_KEY = 'bl-v2-maintainer'
export const CHANGE_SET_PAGE_SIZE = 10
export const MAINTENANCE_DISABLED = '维护功能未开启：需要在服务器环境变量中设置 BL_MAINTAINER_TOKEN 后重启后端'
export const INVALID_MAINTAINER = '维护口令不正确'

export const OBJECT_TYPES: Record<string, string> = {
  place: '地点', program: '节目', show_session: '节目场次', opening_rule: '逐日营业规则',
  regular_opening_rule: '常规营业规则', food: '菜品', vendor: '商家', food_supply: '菜品供应关系',
  price_rule: '价格规则', ticket_product: '票务产品', ticket_coverage: '票务覆盖', place_entrance: '出入口',
  catalog_item: '目录条目', source: '来源', fact_evidence: '事实证据',
}

export const STATUS_LABELS = { draft: '草稿', validated: '已校验', published: '已发布', rejected: '已拒绝' }
export const OPERATION_LABELS = { create: '新增', update: '更新', withdraw: '停用' }

export interface ChangeSetSummary {
  change_set_id: string
  title: string
  status: keyof typeof STATUS_LABELS
  source_note: string
  created_at: string
  published_at: string | null
}

export interface Change {
  change_id: string
  object_type: string
  object_id: string
  operation: keyof typeof OPERATION_LABELS
  diff: Record<string, { before: unknown; after: unknown }>
}

export interface Issue {
  change_id: string
  code: string
  field?: string
  fields?: string[]
  errors?: { loc: (string | number)[]; msg: string }[]
  session_ids?: string[]
}

export interface ChangeSet extends ChangeSetSummary {
  changes: Change[]
  errors: Issue[]
  warnings: Issue[]
  gap_recheck?: { checked: number; resolved: number }
}

export interface DuplicateGroup {
  item_type: string
  normalized_title: string
  place_id: string | null
  items: { item_id: string; source_ids: string[] }[]
}

export interface FactGap {
  object_type: string
  object_id: string | null
  object_name: string | null
  target_date: string | null
  field: string
  reason: string
  requirement: 'blocking' | 'advisory'
  affected_trips: number
  first_seen_at: string
}

export function changeSetActions(status: ChangeSetSummary['status'], errorCount: number) {
  return {
    canValidate: status === 'draft' || status === 'validated',
    canPublish: status === 'validated' && errorCount === 0,
  }
}

export function formatFactValue(value: unknown): string {
  if (value === null) return '空'
  if (value === 'unknown') return '未知'
  if (typeof value === 'string') return value || '""'
  if (typeof value === 'object') {
    return JSON.stringify(value, (_, nested) => nested === null || nested === 'unknown' ? formatFactValue(nested) : nested, 2)
  }
  return String(value)
}

const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
})

export function formatMaintenanceTime(value: string) {
  return dateTime.format(new Date(value))
}

export function objectTypeLabel(type: string) {
  if (type === 'session') return OBJECT_TYPES.show_session
  if (type === 'trip') return '旅行条件'
  if (type === 'location_pair') return '转场'
  return OBJECT_TYPES[type] ?? type
}

export function issueDescription(issue: Issue) {
  return [issue.field, issue.code, ...(issue.fields ?? []), ...(issue.session_ids ?? []),
    ...(issue.errors ?? []).map(({ loc, msg }) => loc.length ? `${loc.join('.')} · ${msg}` : msg),
  ].filter(Boolean).join(' · ')
}

const ERROR_MESSAGES: Record<string, string> = {
  object_type_required: '请指定对象类型，或用对象类型命名文件。',
  invalid_import_file: '文件内容有误，请检查 JSON 或 CSV 格式。',
  invalid_csv: 'CSV 的列数有误，请检查表头与各行。',
  import_records_required: '文件里没有可导入的记录。',
  change_set_not_found: '找不到该变更集，请刷新列表。',
  revision_conflict: '资料版本已变化，请核对最新版本后重新导入。',
  catalog_item_not_found: '找不到可合并的条目，请刷新疑似重复列表。',
  merge_target_is_keep: '保留项与停用项指向同一份资料，请重新选择。',
}

export function maintenanceErrorMessage(status: number, code = '') {
  if (status === 401) return INVALID_MAINTAINER
  if (status === 503 && code === 'maintenance_disabled') return MAINTENANCE_DISABLED
  if (Object.hasOwn(ERROR_MESSAGES, code)) return ERROR_MESSAGES[code]
  if (status === 422) return '提交内容有误，请核对字段和格式。'
  if (status === 409) return '变更集状态已变化，请刷新后再操作。'
  return '维护请求失败，请刷新页面后重试。'
}

export class MaintenanceError extends Error {
  constructor(readonly status: number, code = '') {
    super(maintenanceErrorMessage(status, code))
  }
}

export function createMaintenanceRequest(token: string) {
  return async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const headers = new Headers(init?.headers)
    headers.set('X-BL-Maintainer', token)
    const response = await fetch(`/api/v2/admin/catalog${path}`, { ...init, headers, cache: 'no-store' })
    if (!response.ok) {
      const body = await response.json().catch(() => null)
      throw new MaintenanceError(response.status, typeof body?.detail === 'string' ? body.detail : '')
    }
    return response.json()
  }
}

export function safeMaintenanceMessage(error: unknown) {
  return error instanceof MaintenanceError ? error.message : maintenanceErrorMessage(0)
}

export type MaintenanceRequest = ReturnType<typeof createMaintenanceRequest>
export const changeSetListPath = (offset = 0) => `/change-sets?limit=${CHANGE_SET_PAGE_SIZE}&offset=${offset}`
export const changeSetPath = (id: string) => `/change-sets/${encodeURIComponent(id)}`
