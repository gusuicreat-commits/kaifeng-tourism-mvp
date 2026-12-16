import type { Json } from './types'

export const ERROR_MESSAGES: Record<string, string> = {
  owner_required: '身份已失效，请刷新页面',
  csrf_failed: '页面已过期，请刷新后再试',
  login_required: '请先登录',
  invalid_credentials: '邮箱或密码不对，或者邮箱还没验证',
  registration_closed: '暂不开放注册',
  invalid_or_expired_token: '链接无效、已用过或已过期，请重新申请',
  invalid_account_request: '请检查邮箱、密码，并勾选同意协议',
  auth_rate_limited: '操作太频繁，请稍后再试',
  assistant_daily_limit: '今天和小汴梁的对话次数已用完，明天再来吧',
  http_429: '操作太频繁，请稍后再试',
  deletion_preview_changed: '内容刚有变化，请重新核对要删除的内容',
  deletion_confirmation_required: '确认已过期，请重新输入密码',
  trip_not_found: '没有找到这次旅行，请重新开始',
  traveler_note_duplicate: '这条同行情况已经记过了',
  traveler_note_limit: '一趟行程最多记 20 条同行情况，删掉不需要的再添加',
  traveler_note_not_found: '这条同行情况已经删除了',
  arrange_card_stale: '这趟行程刚有变化，卡片已刷新，请再核对一下',
  catalog_item_not_found: '这条资料暂不可用',
  revision_conflict: '内容已在别处更新，已刷新',
  note_timing_changed: '备注或出行日期刚改过，已按最新内容重新认了一遍，请再确认一次',
  itinerary_already_confirmed: '行程已在别处确认，条件修改需要点保存才会生效',
  field_changed_elsewhere: '这项条件刚在别处改过，已换成最新内容',
  needs_manual_save: '这项修改会影响其他安排，核对后点保存',
  lodging_revision_conflict: '住宿已在别处更新，已刷新，请重新确认',
  expense_revision_conflict: '费用已在别处更新，已刷新，请重新确认',
  night_in_past: '该晚已过，无法查询在售酒店，可选择“我已订好”',
  last_day_is_not_overnight: '最后一天无需入住，请检查夜晚日期',
  invalid_hotel_snapshot: '酒店查询已变化，请重新查询后选择',
  planning_prerequisites_failed: '请先补齐下面的出行信息',
  trip_in_progress_use_replan: '行程已经开始，请用‘调整后面的行程’来修改',
  trip_finished: '这次旅行已经结束，无法再修改行程',
  interests_not_confirmed: '请先确认此行兴趣点',
  missing_key_requirements: '请补齐关键出行条件',
  no_valid_changes: '这些条件未能保存，请查看各卡片下的原因',
  empty_interests: '至少选择一项必去、想去、必吃或想吃',
  no_participating_interests: '至少选择一项必去、想去、必吃或想吃',
  candidate_not_found: '没有找到这份方案',
  candidate_not_confirmable: '这个方案还有问题没解决，暂时不能确认',
  candidate_not_current: '方案已失效或已确认，请重新查看',
  candidate_dates_passed: '方案日期已过，请更新旅行日期后重新生成',
  replan_departed: '这份方案是出发前排的，你已经出发了，请按现在的位置重新安排',
  basket_unconfirmed: '素材篮里还有没确认的改动，请先去素材篮确认兴趣，再调整',
  facts_changed: '资料已变化，请重新生成方案',
  inputs_changed: '条件已变化，请重新预览',
  base_version_conflict: '版本已变化，请重新预览',
  progress_changed: '进度已变化，请重新预览',
  progress_version_conflict: '内容已在别处更新，已刷新',
  review_failed: '这个方案有问题，暂时不能确认',
  itinerary_not_found: '还没有确认行程',
  job_not_found: '没有找到这个任务',
  job_not_retryable: '这个任务当前不能重试',
  handler_failed: '这次没能排好行程，请重试',
  handler_not_registered: '暂时无法安排行程，请稍后再试',
  capability_not_supported: '暂时无法按这些条件安排行程',
  planner_invalid_input: '还缺安排行程所需的信息，请检查你填的出行条件',
  retryable_handler_error: '安排行程时中断了，你可以再试一次',
  lease_exhausted: '安排行程时多次中断，请重试',
  trip_not_in_progress: '请先出发，再记录进度',
  lifecycle_transition_invalid: '旅行状态已变化，请刷新查看',
  progress_transition_invalid: '这条进度与已有记录冲突，请检查后更正',
  unknown_activity: '没有找到对应活动',
  idempotency_key_reused: '这次操作无法完成，请刷新后再试',
  kind_not_supported_yet: '暂时无法提供这种安排',
  invalid_value: '填写内容不符合要求',
  invalid_date_range: '请选择连续 1–3 天',
  window_crosses_midnight: '结束时间须晚于开始时间，本版不支持跨午夜',
  coordinates_need_pair: '请同时填写经纬度',
  party_breakdown_mismatch: '成人、儿童、老人加起来要等于总人数',
  party_students_exceed: '学生人数不能超过成人和儿童的人数',
  outside_dates: '日期超出旅行范围，请重新确认',
  unlimited_not_allowed: '此项必填，不能选不限',
  invalid_strength: '请检查你设置的条件',
  invalid_change: '请检查填写内容',
  unknown_field: '此项条件暂不支持',
  invalid_state: '请重新选择条件状态',
  unknown_place: '请选择目录中的地点',
  unknown_item: '请选择目录中的目标',
  catalog_item_unavailable: '这条资料暂时不能加入素材篮',
  basket_item_not_found: '素材已移除，请刷新查看',
  snapshot_not_found: '没有找到你确认的兴趣',
  lease_expired_max_attempts: '安排行程时多次中断，请重试',
  needs_dates: '请先确认旅行日期',
  overrides_need_dates: '请先确认日期，再填写每天的时间',
  value_required: '请填写此项',
  value_must_be_null: '选了不限或清空后，请删除原来填的内容',
  invalid_snack_item: '请选择有效的美食或门店作为代餐',
  rest_windows_not_allowed: '无需休息时不能保留休息时段',
  substitution_needs_meal: '请先把要替换的那一餐交给我们安排',
  unsupported_currency: '目前仅支持人民币',
  identity_changed: '身份已更换，请查看当前旅行',
  transport_error: '无法连接服务，请稍后重试',
  invalid_response: '服务返回异常，请稍后重试',
  proposal_stale: '内容已变化，请重新让小汴梁核对',
  premise_not_satisfied: '提议的前提尚未成立或资料不足，请让小汴梁重新核对',
  proposal_not_open: '这项提议已处理，请让小汴梁重新核对',
  question_not_open: '这道问题已更新，请按当前卡片继续',
  model_error: '小汴梁暂时不可用，可以先用页面操作',
  http_503: '小汴梁暂时不可用，可以先用页面操作',
  speech_not_configured: '暂时无法使用语音，请输入文字',
  speech_failed: '语音识别暂时不可用，请输入文字',
  conversation_not_found: '没有找到这段对话，请重新发送',
  conversation_trip_mismatch: '这段对话不属于当前旅行，请重新打开对话',
}
export function errorMessage(code: string): string {
  return Object.hasOwn(ERROR_MESSAGES, code) ? ERROR_MESSAGES[code] : '操作未完成，请稍后再试'
}
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly data: Json = {},
  ) {
    super(
      code === 'assistant_daily_limit' && typeof data.message === 'string'
        ? data.message
        : code === 'auth_rate_limited' && Number(data.retry_after) > 0
          ? `操作太频繁，请 ${Math.ceil(Number(data.retry_after) / 60)} 分钟后再试`
          : errorMessage(code),
    )
  }
}
export interface ClientOptions {
  /** 当前身份的标识（游客或账号），只用于发现请求途中身份变化；身份本身由服务端 Cookie 决定。 */
  owner: () => string
  /** 只给自动化测试用：后端开了测试身份入口时按这个值认人；正式环境后端忽略它。 */
  testOwner?: () => string | null
  fetcher?: typeof fetch
  onConflict?: (error: ApiError) => Promise<void>
}
export function createClient(options: ClientOptions) {
  return async function request<T = Json>(
    path: string,
    method = 'GET',
    body?: unknown,
  ): Promise<T> {
    let response: Response
    const owner = options.owner()
    const testOwner = options.testOwner?.()
    const multipart = typeof FormData !== 'undefined' && body instanceof FormData
    try {
      response = await (options.fetcher ?? fetch)(`/api/v2${path}`, {
        method,
        credentials: 'same-origin',
        headers: {
          'X-BL-CSRF': '1',
          ...(testOwner ? { 'X-BL-Owner': testOwner } : {}),
          ...(body === undefined || multipart ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined
          ? {}
          : { body: multipart ? (body as FormData) : JSON.stringify(body) }),
      })
    } catch {
      throw new ApiError(0, 'transport_error')
    }
    if (response.status === 204) {
      if (owner !== options.owner()) throw new ApiError(409, 'identity_changed')
      return undefined as T
    }
    let data: Json
    try {
      data = await response.json()
    } catch {
      throw new ApiError(response.status, 'invalid_response')
    }
    if (owner !== options.owner()) throw new ApiError(409, 'identity_changed')
    if (!response.ok) {
      const code =
        typeof data.detail === 'string'
          ? data.detail
          : response.status === 422
            ? 'invalid_value'
            : `http_${response.status}`
      const retryAfter = response.headers?.get?.('Retry-After')
      const error = new ApiError(response.status, code, retryAfter ? { ...data, retry_after: retryAfter } : data)
      if (response.status === 409) await options.onConflict?.(error)
      throw error
    }
    return data as T
  }
}
