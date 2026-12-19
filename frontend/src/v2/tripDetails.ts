import type { BudgetSummary, Candidate, CostItem, Endpoint, HotelOption, Itinerary, Json, LodgingKind, LodgingQuote, PlanDay, Weather, WeatherAssumption } from './types'

export const CATEGORY_LABELS: Record<string, string> = {
  tickets: '门票', food: '餐饮', local_transport: '市内交通', lodging: '住宿',
  intercity_transport: '往返大交通', shopping: '购物', other: '其他',
}
export const BUDGET_CATEGORIES = ['tickets', 'food', 'local_transport', 'lodging', 'shopping', 'other'] as const
const COST_UNITS: Record<string, string> = {
  person: '人', ticket: '人', vehicle: '车', room_night: '间夜', group: '组', item: '项', serving: '份',
}
export function costQuantity({ unit, quantity, known }: Pick<CostItem, 'unit' | 'quantity' | 'known'>) {
  const name = COST_UNITS[unit]
  if (!name) return ''
  if (!Number.isSafeInteger(quantity) || quantity < 1) return `每${name}`
  return `${quantity} ${unit === 'vehicle' ? '辆车' : name}${known && quantity > 1 ? '合计' : ''}`
}
export function formatMoney(minor: number | null | undefined) {
  return Number.isSafeInteger(minor) ? `¥${(minor! / 100).toFixed(2)}` : '未知'
}
export function moneyToMinor(value: string | number): number | null {
  const text = String(value).trim()
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const minor = Number(whole) * 100 + Number(fraction.padEnd(2, '0'))
  return Number.isSafeInteger(minor) ? minor : null
}
const PRICE_REASONS: Record<string, string> = {
  price_rules_missing: '缺少适用日期的价格资料', price_unit_unknown: '计价单位待补',
  ticket_price_conflict: '这个入园时段有多种票价，需核实',
  ticket_inclusion_conflict: '观演收费规则存在冲突，需核实',
  party_breakdown_needed: '请填写人群构成（成人 / 儿童 / 老人…）',
  full_price_no_breakdown: '按全价估算（未填人群构成），有学生、老人、儿童可能更便宜',
  audience_price_missing: '还缺部分同行人的票价', transfer_price_missing: '还缺交通费用',
  in_park_dining_price_missing: '园内餐饮价格未收录',
  lodging_quote_missing: '还缺每间房每晚的价格', held_ticket: '你已持票',
  included_in_park_ticket: '已含在景区门票中', included_in_ticket: '已含在通票中',
  included_in_multiday_ticket: '已含在多日票中',
  covered_by_expense: '你已支付，预计待付费用里已扣除',
  included_in_vendor_meal: '和上一项在同一家店连着吃，已算在店家人均里',
}
export function priceReason(reason?: string | null, ticketFirstDate?: string | null) {
  if (reason === 'included_in_multiday_ticket' && ticketFirstDate)
    return `${PRICE_REASONS[reason]}（${ticketFirstDate} 起有效）`
  return PRICE_REASONS[reason || ''] || '目前还没有价格资料'
}
const PROVIDER_REASONS: Record<string, string> = {
  date_out_of_range: '该日期超出天气预报范围', out_of_range: '该日期超出天气预报范围',
  coordinate_unavailable: '还缺地点的位置，暂时查不到', provider_unavailable: '暂时查不到，请稍后再试',
  not_configured: '暂时无法查询', unavailable: '暂时查不到，请稍后再试',
  timeout: '查询超时，请稍后重试', rate_limited: '查询繁忙，请稍后重试',
  invalid_response: '查到的信息不完整', upstream_error: '暂时查不到，请稍后再试',
  empty: '暂无对应资料', missing: '暂无对应资料',
  hotel_not_configured: '暂时无法查询飞猪酒店', hotel_query_failed: '暂时查不到飞猪酒店，请稍后再试',
  check_in_in_past: '该晚已过，无法查询在售酒店，可选择“我已订好”',
  hotel_night_in_past: '该晚已过，无法查询在售酒店，可选择“我已订好”',
  hotel_no_quote: '飞猪暂时没有可用的参考价', hotel_over_budget: '按当前价格估算，查询到的酒店超出住宿可用预算',
  hotel_no_usable_location: '查到价格的酒店还缺位置资料，暂时排不进行程',
  hotel_night_paid: '这晚已记过住宿付款，请选择或填写已订的那家',
}
export function providerReason(reason?: string | null) {
  return PROVIDER_REASONS[reason || ''] || '资料暂不可用'
}
export function weatherText(weather?: Weather | null) {
  if (!weather || weather.status !== 'ok' || !weather.data)
    return providerReason(weather?.reason || weather?.error?.code || weather?.status || 'missing')
  const data = weather.data
  const temperature = (value: string | number | null | undefined) =>
    value !== null && value !== undefined && String(value).trim() !== '' && Number.isFinite(Number(value))
      ? String(value) : null
  const text = [...new Set([data.text_day, data.text_night].filter(Boolean))].join(' / ')
  const low = temperature(data.temp_min), high = temperature(data.temp_max)
  const range = low !== null && high !== null ? `${low}–${high}°C` :
    `最低 ${low === null ? '未知' : low + '°C'} / 最高 ${high === null ? '未知' : high + '°C'}`
  return `${range} · ${text || '暂无天气描述'}`
}
export function weatherAssumptions(assumptions: Json[] = []): WeatherAssumption[] {
  return assumptions.filter((row): row is WeatherAssumption =>
    ['weather_rain', 'weather_hot', 'weather_severe', 'weather_unavailable'].includes(row.code) &&
    typeof row.date === 'string' && typeof row.detail === 'string')
}
export function planDays(plan: Candidate | Itinerary): PlanDay[] {
  if (plan.days?.length) return plan.days
  return Array.isArray(plan.day)
    ? [{ date: plan.date, activities: plan.day, transfers: plan.transfers }]
    : [plan.day]
}
export function needsPartyBreakdown(...sources: (Json | null | undefined)[]) {
  const reasons = ['party_breakdown_needed', 'full_price_no_breakdown']
  return sources.some((source) => [
    ...(source?.costs?.items || []), ...(source?.result_ref?.needs || []),
    ...(source?.result_ref?.gaps || []), ...(source?.review?.issues || []),
  ].some((row: Json) => reasons.includes(row.reason) || reasons.includes(row.code)))
}
function hasPendingPrice(pending: BudgetSummary['estimated_pending']) {
  if (!Number.isSafeInteger(pending.known_total_minor)) return false
  return pending.state === 'known' || (pending.known_count ?? 0) > 0 || (pending.known_total_minor ?? 0) > 0 ||
    !!pending.items?.some((item) => item.known && Number.isSafeInteger(item.amount_minor))
}
export function pendingPriceText(pending: BudgetSummary['estimated_pending']) {
  if (pending.reason === 'no_candidate') return '待行程估价'
  return hasPendingPrice(pending) ? formatMoney(pending.known_total_minor) : '暂无已知价格'
}
export function budgetBalanceLine(summary: BudgetSummary) {
  const pending = summary.estimated_pending
  const remaining = summary.remaining_minor
  if (remaining == null) {
    const reason = summary.cap_unknown_reason
    const text = reason === 'party_size_missing' ? '待填写同行人数' : reason === 'dates_missing' ? '待填写出游日期' : '待确认'
    return { label: '预计剩余', text }
  }
  const balance = remaining - (pending.known_total_minor ?? 0)
  if (balance < 0) return { label: summary.complete ? '预计超出预算' : '已知费用已超预算', text: formatMoney(-balance), over: true }
  if (pending.reason === 'no_candidate') return { label: '账面余额', text: formatMoney(remaining) }
  if (!hasPendingPrice(pending)) return { label: '预计剩余', text: '待价格确认' }
  return { label: summary.complete ? '预计剩余' : '按已知费用预计剩余', text: formatMoney(balance) }
}

export interface LodgingDraft {
  kind: LodgingKind
  place: Endpoint
  price: string | number
}
export function validateLodging(draft: LodgingDraft): string[] {
  const errors: string[] = []
  const { label, place_id, lon, lat, coordinate_system, source } = draft.place
  if (!label.trim()) errors.push('请先选择住宿地点')
  if (source === 'catalog' && !place_id) errors.push('请选择目录地点')
  if (!place_id && (lon != null || lat != null || draft.kind === 'custom_location')) {
    if (lon == null || lat == null) {
      if (label.trim()) errors.push('请选择有位置的住宿地点')
    } else if (!Number.isFinite(lon) || !Number.isFinite(lat) || Math.abs(lon) > 180 || Math.abs(lat) > 90) {
      errors.push('住宿位置超出有效范围')
    } else if (coordinate_system === 'unknown') {
      errors.push('这个住宿地点暂时无法用来规划路线，请重新选位置')
    }
  }
  if (String(draft.price).trim() !== '' && moneyToMinor(draft.price) === null)
    errors.push('每晚价格须为非负金额，最多两位小数')
  return errors
}
export function lodgingValues(draft: LodgingDraft) {
  const amount = String(draft.price).trim() === '' ? null : moneyToMinor(draft.price)
  const { label, place_id, lon, lat, coordinate_system, address, poi_id, source } = draft.place
  return {
    kind: draft.kind,
    place: {
      label: label.trim(), coordinate_system,
      ...(place_id ? { place_id } : {}),
      ...(lon != null && lat != null && source !== 'catalog' ? { lon, lat } : {}),
      ...(address != null ? { address } : {}),
      ...(poi_id != null ? { poi_id } : {}),
      ...(source != null ? { source } : {}),
    },
    quote: { amount_minor: amount, known: amount !== null, unit: 'room_night' },
    provenance: { channel: 'card' },
  }
}
export function hotelQuote(hotel: HotelOption, defaultBasis?: string): LodgingQuote {
  const amount = hotel.price_minor
  if (amount == null || !Number.isSafeInteger(amount) || amount < 0)
    return { amount_minor: null, known: false, unit: 'room_night' }
  return { amount_minor: amount, known: true, unit: 'room_night',
    ...((hotel.price_basis ?? defaultBasis) === 'room_night' ? {} : { price_basis: 'display_reference' }) }
}

export function lodgingPriceText(quote: LodgingQuote, unknown = '住宿费用未知') {
  if (!quote.known || quote.amount_minor == null) return unknown
  const price = formatMoney(quote.amount_minor)
  return quote.price_basis === 'display_reference'
    ? `参考价 ${price.replace(/\.00$/, '')} / 晚（飞猪展示价，以预订页为准）`
    : `${price} / 间夜`
}

export function hotelValues(hotel: HotelOption, snapshotId: string, defaultBasis?: string) {
  return {
    kind: 'hotel_candidate',
    place: { label: hotel.name, coordinate_system: 'unknown', ...(hotel.location || {}) },
    provider_snapshot_id: snapshotId,
    quote: hotelQuote(hotel, defaultBasis),
    provenance: { channel: 'card' },
  }
}
