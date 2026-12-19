import { test, expect } from '@playwright/test'
import { fieldChange } from '../../src/v2/requirements'
import { hotelValues } from '../../src/v2/tripDetails'
import { finished, lodging, multidaySetup } from './multiday-helpers'

test('confirmed lodging payment updates the store without creating another planning job', async () => {
  const travel = await multidaySetup()
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  const job = await finished(travel)
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  const candidate = travel.state.candidate!
  await travel.confirmCandidate(candidate, crypto.randomUUID(), null, 0)
  const before = travel.state.itinerary!
  await travel.recordExpense({ kind: 'payment', amount_minor: 20000, currency: 'CNY', category: 'lodging',
    covered_dates: ['2026-10-27'], payment_scope: 'full', expected_lodging_revision: travel.state.trip!.lodging_revision,
    provenance: { channel: 'card' } })
  const after = travel.state.itinerary!
  expect(travel.state.notice).toBe('已记录，费用已更新')
  expect(travel.state.trip?.latest_job?.job_id).toBe(job.job_id)
  expect(after.itinerary_version_id).toBe(before.itinerary_version_id)
  expect(after.days).toEqual(before.days)
  expect(after.costs.items).toContainEqual(expect.objectContaining({ category: 'lodging', amount_minor: 0,
    estimated_before_payment_minor: 20000, covered_by_expense_id: expect.any(String) }))
  expect(after.costs.expense_offset_note).toMatch(/预计待付费用已扣除你在 \d+ 月 \d+ 日记录的付款/)
  expect(after.budget_summary.paid_included_minor).toBe(20000)
  expect(after.budget_summary.estimated_pending.known_total_minor)
    .toBe(before.budget_summary.estimated_pending.known_total_minor - 20000)
})

test('S9 integration: missing night, two dated days, hotel transfers, weather, costs, payment and immutable confirmation', async () => {
  const travel = await multidaySetup()
  let job = await finished(travel)
  expect(job.business_result).toBe('need_user_info')
  expect(job.result_ref?.needs).toContainEqual(expect.objectContaining({ field: 'overnights', nights: ['2026-10-27'] }))
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  expect(travel.state.trip?.lodging_revision).toBe(1)
  job = await finished(travel)
  expect(job.business_result).toBe('feasible')
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  const first = travel.state.candidate!
  expect(first.confirmable).toBe(true)
  expect(first.days?.map((day) => day.date)).toEqual(['2026-10-27', '2026-10-28'])
  expect(first.days![0].activities.some((row) => row.item_id === 'place:f3_garden')).toBe(true)
  expect(first.days![1].activities.some((row) => row.item_id === 'place:f3_fu')).toBe(true)
  expect(first.days![0].end?.label).toBe('汴梁测试客栈')
  expect(first.days![1].start?.label).toBe('汴梁测试客栈')
  expect(first.days![1].activities[0].start).toBeGreaterThanOrEqual(580)
  expect(first.days![0].transfers).toContainEqual(expect.objectContaining({ to_activity_id: null }))
  expect(first.days![1].transfers).toContainEqual(expect.objectContaining({ from_activity_id: null }))
  expect(first.weather![0].data?.text_day).toBe('多云')
  expect(first.weather![1].reason).toBe('date_out_of_range')
  expect(first.costs.items).toContainEqual(expect.objectContaining({ category: 'lodging', unit: 'room_night', amount_minor: 20000 }))
  let summary = await travel.request(`/trips/${first.trip_id}/budget-summary?candidate_id=${first.candidate_id}`)
  expect(summary.complete).toBe(false)
  expect(summary.can_claim_within_hard_budget).toBe(false)
  await travel.recordExpense({ kind: 'payment', amount_minor: 20000, currency: 'CNY', category: 'lodging',
    covered_dates: ['2026-10-27'], payment_scope: 'full', expected_lodging_revision: travel.state.trip!.lodging_revision,
    provenance: { channel: 'card' } })
  expect(travel.state.notice).toBe('已记录；已有方案可能需要重新生成')
  expect(travel.state.candidate?.is_current_input).toBe(false)
  await expect(travel.confirmCandidate(first, crypto.randomUUID(), null, 0)).rejects.toMatchObject({ status: 409 })
  job = await finished(travel)
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  const next = travel.state.candidate!
  expect(next.costs.items).toContainEqual(expect.objectContaining({ category: 'lodging', amount_minor: 0, covered_by_expense_id: expect.any(String) }))
  summary = await travel.request(`/trips/${next.trip_id}/budget-summary?candidate_id=${next.candidate_id}`)
  expect(summary.paid_included_minor).toBe(20000)
  await travel.confirmCandidate(next, crypto.randomUUID(), null, 0)
  expect(travel.state.itinerary?.days).toHaveLength(2)
  expect(travel.state.itinerary?.source_candidate_id).toBe(next.candidate_id)
  summary = await travel.request(`/trips/${next.trip_id}/budget-summary?candidate_id=${next.candidate_id}`)
  expect(summary.paid_included_minor).toBe(20000)
})

test('hotel queries reject past dates and save display prices as references', async () => {
  const travel = await multidaySetup()
  await expect(travel.hotelOptions('2026-10-27', 2)).rejects.toMatchObject({ status: 422, code: 'night_in_past' })
  const future = '2099-12-30'
  await travel.saveRequirements([fieldChange('dates', { state: 'value',
    value: { start_date: future, end_date: '2099-12-31' }, strength: null })])
  const result = await travel.hotelOptions(future, 2, 300)
  expect(result.data?.price_basis).toBe('display_only')
  await travel.saveOvernight(future, hotelValues(result.data!.hotels[0], result.snapshot_id), travel.state.trip!.lodging_revision)
  expect(travel.state.trip?.overnights).toContainEqual(expect.objectContaining({ night_date: future, booked: false,
    kind: 'hotel_candidate', quote: { known: true, amount_minor: 20000, unit: 'room_night', price_basis: 'display_reference' } }))
  await travel.saveOvernight(future, null, travel.state.trip!.lodging_revision)
  expect(travel.state.trip?.overnights?.some((row) => row.night_date === future)).toBe(false)
})

test('S15 synthetic adapter prepares a hotel and confirmation saves it as unbooked', async () => {
  const travel = await multidaySetup(undefined, '2031-11-19', '2031-11-20')
  const job = await finished(travel)
  expect(job.business_result).toBe('feasible')
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  const candidate = travel.state.candidate!
  const stay = candidate.days![0].overnight!
  expect(stay).toMatchObject({ selection: 'system_recommended', booked: false, place: { label: '近景客栈' },
    quote: { known: true, amount_minor: 15000, price_basis: 'display_reference' } })
  expect(stay.alternatives?.map((item) => item.place.label)).toContain('备选客栈')
  expect(travel.state.trip?.overnights).toEqual([])
  await travel.confirmCandidate(candidate, crypto.randomUUID(), null, 0)
  expect(travel.state.trip?.overnights).toMatchObject([{ booked: false, place: { label: '近景客栈' } }])
  expect(travel.state.itinerary!.days![0].overnight).toMatchObject({ selection: 'selected', booking: 'not_booked' })
})
