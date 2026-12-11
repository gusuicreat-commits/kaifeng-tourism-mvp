export const MAINTENANCE_SESSION_KEY = 'bl-v2-maintainer'
export const CHANGE_SET_PAGE_SIZE = 10
export const MAINTENANCE_DISABLED = '维护功能未开启：需要在服务器环境变量中设置 BL_MAINTAINER_TOKEN 后重启后端'
export const INVALID_MAINTAINER = '维护口令不正确'

export const OBJECT_TYPES: Record<string, string> = {
  place: '地点', program: '节目', show_session: '节目场次', opening_rule: '逐日营业规则',
  regular_opening_rule: '常规营业规则', regular_show_session: '常规节目场次', food: '菜品', vendor: '商家', food_supply: '菜品供应关系',
  price_rule: '价格规则', ticket_product: '票务产品', ticket_coverage: '票务覆盖',
  program_ticket_inclusion: '节目门票归属', place_entrance: '出入口',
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
  errors?: { loc: (string | number)[]; msg: string; type: string }[]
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

const ISSUE_MESSAGES: Record<string, string> = {
  invalid_weekdays: '星期几须填写 1 到 7 的整数，至少填一项且不能重复。',
  end_precedes_start: '结束日期不能早于开始日期。',
  season_bounds_required: '季节的起止月日须同时填写。',
  invalid_month_day: '月日格式有误，请填写有效的 MM-DD。',
  local_minute_required: '请填写当地时间，精确到分钟。',
  closed_rule_has_hours: '关闭日不能填写营业或入场时间。',
  opening_times_required: '营业日须同时填写开门和关门时间。',
  end_must_follow_start: '结束时间须晚于开始时间。',
  invalid_last_entry: '最晚入场时间须在营业时段内，并核对是否跨日。',
  object_id_required: '请填写对象编号。',
  object_already_exists: '该编号的资料已存在。',
  base_revision_not_allowed: '新增资料无需填写原版本号。',
  object_not_found: '找不到要变更的资料。',
  base_revision_required: '更新或停用资料须填写原版本号。',
  withdraw_fields_not_allowed: '停用操作不能修改这些字段。',
  invalid_structure: '字段格式有误。',
  reference_target_not_published: '关联资料尚未发布。',
  object_id_mismatch: '资料中的编号与变更对象编号不一致。',
  reference_not_found: '找不到该字段关联的资料。',
  catalog_target_mismatch: '目录条目关联的资料须与条目类型一致，且只能关联一条。',
  catalog_target_not_published: '目录条目关联的资料尚未发布。',
  cyclic_reference: '关联形成了循环，请检查关联对象。',
  business_date_required: '请填写该条资料适用的营业日期。',
  local_date_mismatch: '时间对应的当地日期与营业日期不一致。',
  admission_after_activity: '最晚入场时间不能晚于演出开始或关门时间。',
  source_required: '请为这条资料提供来源。',
  source_not_found: '找不到可用来源，请核对编号和发布状态。',
  empty_required_field: '必填字段不能为空。',
  verification_metadata_required: '标记为已核实须填写核实方式、时间和核实人。',
  unknown_is_not_zero: '价格未知时不能填 0。',
  unknown_value_overwritten: '未知值不能按 0 或否填写。',
  unknown_is_not_false: '门票要求未知时不能填写不需要门票。',
  negative_price: '价格不能为负数。',
  invalid_duration: '建议停留时长须大于 0。',
  coordinate_out_of_range: '坐标超出经纬度的有效范围。',
  possible_duplicate_session: '可能存在同一节目在同一时间开演的重复场次。',
  multiple_changes_for_object: '同一变更集里每条资料只能变更一次。',
  duplicate_evidence: '已有同一对象、同一来源和同一字段的证据。',
  session_slot_reissued: '时间和舞台没变的场次要沿用原编号：把原记录改成新的有效期，旧时间表另建一条记录。',
  program_place_required: '标记为随门票含的节目须先关联所属景区。',
  conflicting_ticket_inclusion: '同一节目在同一票种下存在生效期重叠的冲突收费归属。',
  ticket_coverage_inclusion_conflict: '该票种在票务覆盖里已覆盖此节目，不能同时标为另行购票。',
  generic_inclusion_with_multiple_park_tickets: '该景区存在多种入园票，未指定票种的“随门票含”会对所有有效入园票生效；如分日间票/夜游票，请指定具体票种。',
  no_field_changes: '与现有资料完全相同，发布后只增加版本号',
}

const STRUCTURE_TYPES: Record<string, string> = {
  string_type: '文本', int_type: '整数', int_parsing: '整数',
  float_type: '小数', float_parsing: '小数', bool_type: '是或否', bool_parsing: '是或否',
  list_type: '列表', dict_type: '对象',
}

function structureError({ loc, msg, type }: NonNullable<Issue['errors']>[number]) {
  const field = loc.join('.') || '该记录'
  if (type === 'missing') return `缺少必填字段 ${field}`
  if (type === 'literal_error') {
    const values = Array.from(msg.matchAll(/'([^']+)'|"([^"]+)"/g), ([, single, double]) => single ?? double)
    return values.length ? `${field} 只能是 ${values.join('、')}` : `${field} 的取值不在允许范围内`
  }
  if (Object.hasOwn(STRUCTURE_TYPES, type)) return `${field} 应为 ${STRUCTURE_TYPES[type]}`
  if (type === 'extra_forbidden') return `不认识的字段 ${field}`
  if (type?.startsWith('date_')) return `${field} 日期格式不对`
  if (type?.startsWith('datetime_')) return `${field} 日期时间格式不对`
  if (type?.startsWith('time_') || type === 'timezone_aware' || type === 'timezone_naive') return `${field} 时间格式不对`
  return `${field} 格式不对（原文：${msg}）`
}

export function issueDescription(issue: Issue) {
  if (issue.code === 'invalid_structure' && issue.errors?.length) return issue.errors.map(structureError).join(' · ')
  const description = Object.hasOwn(ISSUE_MESSAGES, issue.code) ? ISSUE_MESSAGES[issue.code] : `校验未通过（${issue.code}）`
  return [issue.field, description, ...(issue.fields ?? []), ...(issue.session_ids ?? []),
  ].filter(Boolean).join(' · ')
}

export function gapRecheckSummary({ checked, resolved }: NonNullable<ChangeSet['gap_recheck']>) {
  if (checked === 0) return '没有需要重检的缺口'
  return `重检缺口 ${checked} 个：补齐 ${resolved}、仍待补 ${checked - resolved}`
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
