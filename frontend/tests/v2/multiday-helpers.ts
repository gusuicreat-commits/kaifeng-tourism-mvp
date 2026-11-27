import { expect } from '@playwright/test'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { fieldChange } from '../../src/v2/requirements'
import type { Json } from '../../src/v2/types'

export function memoryStore() {
  const persistence = safeStorage(() => { throw new Error('isolated F3 session') })
  persistence.set('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  return createTravelStore(((url, init) => fetch(new URL(String(url), 'http://127.0.0.1:8127'), init)) as typeof fetch,
    persistence)
}
export async function multidaySetup(travel = memoryStore(), startDate = '2026-10-27', endDate = '2026-10-28', estimateDurations = false) {
  await travel.ensureTrip()
  const items = ['place:f3_garden', 'place:f3_fu']
  if (estimateDurations) items.push('vendor:f3_diyilou', 'vendor:f3_huangjia')
  for (const item of items) await travel.basketWrite(item, { priority: 'must' })
  await travel.confirmInterests()
  const point = (id: string, label: string) => ({ place_id: id, label, coordinate_system: 'unknown' })
  const values: Json = {
    dates: { start_date: startDate, end_date: endDate },
    day_windows: { default: { start: '09:00', end: '21:00' }, overrides: { [endDate]: { start: '09:30', end: '20:00' } } },
    start_point: point('f3_garden', '清明上河园'), end_point: point('f3_fu', '开封府'),
    party: { size: 2 }, transport_modes: ['taxi'],
    ...(!estimateDurations ? { visit_durations: { 'place:f3_garden': { minutes: 120 }, 'place:f3_fu': { minutes: 120 } } } : {}),
    budget: { amount_minor: 100000, currency: 'CNY', per: 'group', period: 'trip', mode: 'total',
      categories: ['tickets', 'food', 'local_transport', 'lodging'] },
  }
  const result = await travel.saveRequirements([
    ...Object.entries(values).map(([name, value]) => fieldChange(name, { state: 'value', value, strength: name === 'budget' ? 'soft' : null })),
    fieldChange('meal_authorizations', { state: 'unlimited', value: null, strength: null }),
  ])
  expect(result.rejected).toEqual([])
  return travel
}
export const lodging = {
  kind: 'user_booked', place: { place_id: 'f3_hotel', label: '汴梁测试客栈', coordinate_system: 'unknown' },
  quote: { amount_minor: 20000, known: true, unit: 'room_night' }, provenance: { channel: 'card' },
}
export async function finished(travel: ReturnType<typeof memoryStore>) {
  const created = await travel.startJob()
  await expect.poll(async () => (await travel.loadJob(created.job_id)).status,
    { timeout: 30000, intervals: [200, 500, 1000] }).toBe('succeeded')
  return travel.state.job!
}
