import { test, expect } from '@playwright/test'
import { formatMoney, moneyToMinor, costQuantity, weatherText, validateLodging, lodgingValues,
  hotelValues, needsPartyBreakdown, planDays, priceReason, providerReason, budgetBalanceLine } from '../../src/v2/tripDetails'
import type { LodgingDraft } from '../../src/v2/tripDetails'
import { createTravelStore, safeStorage } from '../../src/v2/store'

test('money preserves explicit zero and unknown, and parses decimal yuan without rounding extra decimals', () => {
  expect(formatMoney(0)).toBe('¥0.00')
  expect(formatMoney(12345)).toBe('¥123.45')
  expect(formatMoney(-50)).toBe('¥-0.50')
  for (const missing of [undefined, null, NaN, Infinity, 0.5]) expect(formatMoney(missing)).toBe('未知')
  for (const [value, minor] of [['0', 0], ['0.29', 29], ['200.5', 20050], [' 2.00 ', 200]] as const)
    expect(moneyToMinor(value)).toBe(minor)
  for (const value of ['', '1.001', '-1', 'NaN', '1e2', '100000000000000000000'])
    expect(moneyToMinor(value)).toBeNull()
})

test('cost units and unknown-price reasons use Chinese without conflating per-person and per-vehicle charges', () => {
  expect(costQuantity({ unit: 'person', quantity: 2, known: false })).toBe('2 人')
  expect(costQuantity({ unit: 'ticket', quantity: 3, known: true })).toBe('3 人合计')
  expect(costQuantity({ unit: 'vehicle', quantity: 1, known: true })).toBe('1 辆车')
  expect(costQuantity({ unit: 'room_night', quantity: 1, known: true })).toBe('1 间夜')
  expect(costQuantity({ unit: 'unknown', quantity: 1, known: false })).toBe('')
  expect(priceReason('lodging_quote_missing')).toBe('还缺每间房每晚的价格')
  expect(priceReason('party_breakdown_needed')).toContain('成人 / 儿童 / 老人')
  expect(priceReason('full_price_no_breakdown')).toBe('按全价估算（未填人群构成），有学生、老人、儿童可能更便宜')
})

test('weather displays missing temperatures and every unavailable state without inventing clear weather', () => {
  expect(weatherText({ date: '2026-10-27', status: 'ok', data: {
    temp_min: 0, temp_max: '19', text_day: '多云', text_night: '晴',
  } })).toBe('0–19°C · 多云 / 晴')
  expect(weatherText({ date: '', status: 'ok', data: { temp_min: null, temp_max: '' } })).toContain('最低 未知 / 最高 未知')
  for (const reason of ['date_out_of_range', 'out_of_range'])
    expect(weatherText({ date: '', status: 'out_of_range', reason })).toBe('该日期超出天气预报范围')
  for (const [status, message] of [['not_configured', '暂时无法查询'], ['timeout', '超时'],
    ['rate_limited', '繁忙'], ['invalid_response', '不完整'], ['upstream_error', '暂时查不到'], ['empty', '暂无']] as const)
    expect(weatherText({ date: '', status })).toContain(message)
  expect(weatherText({ date: '', status: 'empty', reason: 'coordinate_unavailable' })).toBe('还缺地点的位置，暂时查不到')
  expect(weatherText()).toBe('暂无对应资料')
  expect(weatherText({ date: '', status: 'unavailable', data: { text_day: '晴' } })).not.toContain('晴')
})

test('F14 expired hotel searches and planning nights show the lodging date message', () => {
  for (const reason of ['check_in_in_past', 'hotel_night_in_past'])
    expect(providerReason(reason)).toBe('该晚已过，无法查询在售酒店，可选择“我已订好”')
})

const booked = (): LodgingDraft => ({ kind: 'user_booked', place: { label: '我的酒店', coordinate_system: 'unknown' }, price: '' })
test('lodging validates names, paired coordinates, coordinate systems and optional room-night amounts', () => {
  expect(validateLodging(booked())).toEqual([])
  expect(lodgingValues(booked()).quote).toEqual({ amount_minor: null, known: false, unit: 'room_night' })
  expect(validateLodging({ ...booked(), place: { ...booked().place, label: ' ' } })).toContain('请先选择住宿地点')
  expect(validateLodging({ ...booked(), place: { ...booked().place, source: 'catalog' } })).toContain('请选择目录地点')
  const coordinates: LodgingDraft = { kind: 'custom_location', price: '0',
    place: { label: '亲友家', lon: 114.35, lat: 34.8, coordinate_system: 'gcj02', source: 'map_pick' } }
  expect(validateLodging(coordinates)).toEqual([])
  expect(lodgingValues(coordinates)).toMatchObject({
    place: { lon: 114.35, lat: 34.8, coordinate_system: 'gcj02' },
    quote: { known: true, amount_minor: 0, unit: 'room_night' },
  })
  expect(lodgingValues({ ...coordinates, place: { ...coordinates.place, source: undefined, coordinate_system: 'wgs84' } }).place)
    .toMatchObject({ lon: 114.35, lat: 34.8, coordinate_system: 'wgs84' })
  expect(validateLodging({ ...coordinates, place: { ...coordinates.place, lat: null } })).toContain('请选择有位置的住宿地点')
  expect(validateLodging({ ...coordinates, place: { ...coordinates.place, lon: 181 } })).toContain('住宿位置超出有效范围')
  expect(validateLodging({ ...coordinates, place: { ...coordinates.place, lat: -91 } })).toContain('住宿位置超出有效范围')
  expect(validateLodging({ ...coordinates, place: { ...coordinates.place, coordinate_system: 'unknown' } })).toContain('这个住宿地点暂时无法用来规划路线，请重新选位置')
  expect(validateLodging({ ...booked(), price: '200.001' })).toContain('每晚价格须为非负金额，最多两位小数')
  const catalog = lodgingValues({ ...booked(), price: 200,
    place: { ...booked().place, place_id: 'hotel', source: 'catalog', lon: 1, lat: 2 } })
  expect(catalog.place).toEqual({ label: '我的酒店', place_id: 'hotel', coordinate_system: 'unknown', source: 'catalog' })
  expect(catalog.quote.amount_minor).toBe(20000)
})

test('hotel display prices remain references and missing prices remain unknown', () => {
  const choice = hotelValues({ hotel_id: 'hotel', name: '候选酒店', address: null,
    price_minor: 20000, price_display: '¥200起', location: null }, 'snapshot')
  expect(choice).toMatchObject({ kind: 'hotel_candidate', provider_snapshot_id: 'snapshot',
    place: { label: '候选酒店', coordinate_system: 'unknown' },
    quote: { known: true, amount_minor: 20000, unit: 'room_night', price_basis: 'display_reference' } })
  expect(hotelValues({ hotel_id: 'missing', name: '待询价客栈', address: null,
    price_minor: null, price_display: null, location: null }, 'snapshot').quote).toEqual({
    known: false, amount_minor: null, unit: 'room_night',
  })
  expect(choice).not.toHaveProperty('booked')
})

test('party breakdown prompts and day adapters use S9 data and preserve single-day compatibility', () => {
  expect(needsPartyBreakdown({ costs: { items: [{ reason: 'party_breakdown_needed' }] } })).toBe(true)
  expect(needsPartyBreakdown({ result_ref: { needs: [{ reason: 'party_breakdown_needed' }] } })).toBe(true)
  expect(needsPartyBreakdown({ costs: { items: [{ known: true, reason: 'full_price_no_breakdown' }] } })).toBe(true)
  expect(needsPartyBreakdown({ review: { issues: [{ code: 'full_price_no_breakdown' }] } })).toBe(true)
  expect(needsPartyBreakdown(undefined, { costs: { items: [] } })).toBe(false)
  const days = [{ date: '2026-10-27', activities: [] }, { date: '2026-10-28', activities: [] }]
  expect(planDays({ days, day: days[0] } as any)).toEqual(days)
  expect(planDays({ day: days[0] } as any)).toEqual([days[0]])
  expect(planDays({ date: '2026-10-27', day: [], transfers: [] } as any)).toEqual([{ ...days[0], transfers: [] }])
})

test('budget includes paid and outstanding once and never claims completeness from known amounts alone', () => {
  const summary = { paid_included_minor: 20000, known_outstanding_minor: 5000, unknown_outstanding: [],
    estimated_pending: { state: 'known', known_total_minor: 30000, unknown_count: 0 },
    remaining_minor: 75000, complete: true, can_claim_within_hard_budget: true }
  expect(budgetBalanceLine(summary)).toEqual({ label: '预计剩余', text: '¥450.00' })
  expect(budgetBalanceLine({ ...summary, complete: false })).toEqual({ label: '按已知费用预计剩余', text: '¥450.00' })
  const exceeded = { ...summary, remaining_minor: 20000, can_claim_within_hard_budget: false }
  expect(budgetBalanceLine(exceeded)).toEqual({ label: '预计超出预算', text: '¥100.00', over: true })
  expect(budgetBalanceLine({ ...exceeded, complete: false })).toEqual({ label: '已知费用已超预算', text: '¥100.00', over: true })
  expect(budgetBalanceLine({ ...summary, remaining_minor: null, cap_unknown_reason: 'party_size_missing' }).text).toBe('待填写同行人数')
  expect(budgetBalanceLine({ ...summary, remaining_minor: null, cap_unknown_reason: 'dates_missing' }).text).toBe('待填写出游日期')
  expect(budgetBalanceLine({ ...summary, complete: false, estimated_pending: { state: 'unknown', reason: 'no_candidate' } }))
    .toEqual({ label: '账面余额', text: '¥750.00' })
})

test('lodging and expense writes freeze their own revisions; 409 refreshes without replaying a payment', async () => {
  const persistence = safeStorage(() => { throw new Error('memory only') })
  persistence.set('bl-v2-trip', 'trip')
  const calls: { url: string; method: string; body: any }[] = []
  let lodgingRevision = 3, expenseRevision = 4
  let rejectExpense = false, staleBudget = false
  const fetcher = (async (url, init) => {
    const path = String(url), method = init?.method || 'GET'
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null
    calls.push({ url: path, method, body })
    if (path.includes('/budget-summary') && staleBudget)
      return new Response(JSON.stringify({ detail: 'candidate_not_current' }), { status: 409 })
    if (method === 'PUT') lodgingRevision++
    if (method === 'DELETE') lodgingRevision++
    if (method === 'POST') {
      expenseRevision++
      if (rejectExpense) return new Response(JSON.stringify({ detail: 'expense_revision_conflict' }), { status: 409 })
    }
    return new Response(JSON.stringify(path.endsWith('/requirements') ? { revision: 1, fields: {} } : {
      trip_id: 'trip', current_interest_snapshot: null, current_itinerary_version_id: null, latest_job: null,
      lodging_revision: lodgingRevision, expense_revision: expenseRevision, overnights: [],
    }))
  }) as typeof fetch
  const store = createTravelStore(fetcher, persistence)
  await store.ensureTrip()
  await store.saveOvernight('2026-10-27', lodgingValues(booked()), 3)
  expect(calls.find((row) => row.method === 'PUT')?.body.expected_lodging_revision).toBe(3)
  await store.saveOvernight('2026-10-27', null, 4)
  expect(calls.find((row) => row.method === 'DELETE')?.url).toContain('expected_lodging_revision=4')
  await store.recordExpense({ kind: 'payment', amount_minor: 20000 })
  expect(calls.find((row) => row.method === 'POST')?.body.expected_expense_revision).toBe(4)
  expect(store.state.notice).toBe('已记录；已有方案可能需要重新生成')
  staleBudget = true
  await expect(store.budgetSummary('old')).rejects.toMatchObject({ status: 409 })
  expect(store.state.notice).toBe('已记录；已有方案可能需要重新生成')
  expect(calls.filter((row) => row.url.endsWith('/trips/trip'))).toHaveLength(4)
  rejectExpense = true
  await expect(store.recordExpense({ kind: 'payment', amount_minor: 20000 })).rejects.toMatchObject({ status: 409 })
  expect(calls.filter((row) => row.method === 'POST')).toHaveLength(2)
  expect(store.state.trip?.expense_revision).toBe(6)
  expect(store.state.notice).toContain('费用已在别处更新，已刷新')
})
