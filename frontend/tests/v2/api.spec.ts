import { test, expect } from '@playwright/test'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { ApiError } from '../../src/v2/client'
import { fieldChange } from '../../src/v2/requirements'
import type { Candidate, CatalogItem, Json } from '../../src/v2/types'

function store() {
  const persistence = safeStorage(() => {
    throw new Error('in-memory integration session')
  })
  persistence.set('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  return createTravelStore(
    (async (url, init) =>
      fetch(new URL(String(url), 'http://127.0.0.1:8127'), init)) as typeof fetch,
    persistence,
  )
}
async function setup(duration: boolean) {
  const travel = store()
  await travel.ensureTrip()
  const items = (await travel.request<{ items: CatalogItem[] }>('/catalog?type=place&q=清明')).items
  const park = items.find((item) => item.title === '清明上河园')!
  expect(park).toBeTruthy()
  const detail = await travel.request(`/catalog/${park.item_id}?date=2026-10-27`)
  let program: Json | null = null
  for (const brief of detail.programs) {
    if (duration && brief.program_id !== 'prg_hist_qms_program_055') continue
    const candidate = await travel.request(`/catalog/program:${brief.program_id}?date=2026-10-27`)
    if (
      candidate.sessions.items.some(
        (row: Json) =>
          (duration ? !row.ends_at : !!row.ends_at) &&
          row.starts_at.slice(11, 16) >= '09:00' &&
          (duration ? row.starts_at.slice(11, 16) <= '18:00' : row.ends_at.slice(11, 16) <= '21:00'),
      )
    ) {
      program = candidate
      break
    }
  }
  expect(program).toBeTruthy()
  await travel.basketWrite(park.item_id, { priority: 'must' })
  await travel.basketWrite(program!.item_id, { priority: 'must' })
  await travel.confirmInterests()
  const endpoint = {
    place_id: detail.place_id,
    label: detail.name,
    coordinate_system: detail.coordinate_system,
  }
  const values: Json = {
    dates: { start_date: '2026-10-27', end_date: '2026-10-27' },
    day_windows: { default: { start: '09:00', end: '21:00' } },
    start_point: endpoint,
    end_point: endpoint,
    party: { size: 2 },
    transport_modes: ['walk'],
    ...(duration ? { visit_durations: { [park.item_id]: { minutes: 240 } } } : {}),
  }
  const result = await travel.saveRequirements([
    ...Object.entries(values).map(([name, value]) =>
      fieldChange(name, { state: 'value', value, strength: null }),
    ),
    ...['meal_authorizations', 'budget'].map((name) =>
      fieldChange(name, { state: 'unlimited', value: null, strength: null }),
    ),
  ])
  expect(result.rejected).toEqual([])
  return { travel, park, program: program! }
}
async function finished(travel: ReturnType<typeof store>, id: string) {
  await expect
    .poll(async () => (await travel.loadJob(id)).status, {
      timeout: 30000,
      intervals: [200, 500, 1000],
    })
    .toBe('succeeded')
  return travel.state.job!
}

test('dish and shop details return the same supply notes, status and source links', async () => {
  const travel = store()
  const dish = await travel.request('/catalog/food:f8_served?date=2026-11-18')
  const shop = await travel.request('/catalog/vendor:f9_second?date=2026-11-18')
  const dishSupply = dish.supplies.find((record: Json) => record.supply_id === 'f9-menu-supply')
  const shopSupply = shop.foods.find((record: Json) => record.supply.supply_id === 'f9-menu-supply')?.supply
  const evidence = {
    planning_note: '分店平台菜式有图文条目，实际供应以店内为准。',
    evidence_note: '热门餐点图文条目：灌汤包。',
    status: expect.objectContaining({ validation_status: 'unverified' }),
    sources: expect.arrayContaining([expect.objectContaining({
      source_type: 'platform_listing', url: 'https://example.invalid/f9/menu',
    })]),
  }
  expect(dishSupply).toMatchObject(evidence)
  expect(shopSupply).toMatchObject(evidence)
})

test('discovery hides programs before pagination and park detail returns exact-date sessions', async () => {
  const travel = store()
  const list = await travel.request('/catalog?include_programs=false&include_vendors=false&limit=1000')
  expect(list.total).toBe(list.items.length)
  expect(new Set(list.items.map((item: CatalogItem) => item.item_type))).toEqual(new Set(['place', 'food']))
  const park = list.items.find((item: CatalogItem) => item.title === '清明上河园')
  expect(park.program_count).toBeGreaterThan(10)
  const parkUrl = `/catalog/${park.item_id}?include_program_sessions=true`
  const dated = await travel.request(`${parkUrl}&date=2026-10-27`)
  expect(dated.programs).toHaveLength(park.program_count)
  const giant = dated.programs.find((row: Json) => row.name.includes('中华巨马') && row.sessions.length > 1)
  expect(giant).toBeTruthy()
  const results = await travel.request('/catalog?q=中华巨马')
  expect(results.items).toContainEqual(expect.objectContaining({ item_type: 'program', item_id: giant.item_id }))
  const program = await travel.request(`/catalog/${giant.item_id}?date=2026-10-27&include_program_sessions=true`)
  expect(program.park).toEqual({ item_id: park.item_id, title: park.title })
  const sessions = dated.programs.flatMap((row: Json) => row.sessions)
  expect(sessions.length).toBeGreaterThan(10)
  expect([...new Set(sessions.map((row: Json) => row.business_date))]).toEqual(['2026-10-27'])
  expect(sessions.some((row: Json) => row.ends_at && row.stage_name)).toBe(true)
  expect(sessions.some((row: Json) => row.ends_at === null && row.estimated_minutes > 0)).toBe(true)
  const empty = await travel.request(`${parkUrl}&date=2026-11-20`)
  expect(empty.programs).toHaveLength(park.program_count)
  expect(empty.programs.every((row: Json) => row.sessions.length === 0)).toBe(true)
})

test('frontend store integration: real catalog to immutable itinerary, idempotency, lifecycle, progress and correction', async () => {
  const { travel } = await setup(true)
  const created = await travel.startJob()
  expect(travel.state.trip?.latest_job?.job_id).toBe(created.job_id)
  const job = await finished(travel, created.job_id)
  expect(job.business_result).toBe('feasible')
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  const candidate = travel.state.candidate as Candidate
  const park = candidate.day.activities.find((row) => row.kind === 'park_visit')!
  expect(park.end - park.start).toBe(240)
  expect(
    candidate.day.activities.some(
      (row) => row.kind === 'session' && row.parent_activity_id === park.activity_id,
    ),
  ).toBe(true)
  expect(candidate.assumptions).toContainEqual(
    expect.objectContaining({ code: 'in_park_transition_estimate', minutes: 15 }),
  )
  const key = crypto.randomUUID()
  await travel.confirmCandidate(candidate, key, null, 0)
  await travel.confirmCandidate(candidate, key, null, 0)
  expect(travel.state.itinerary?.versions).toHaveLength(1)
  expect(travel.state.itinerary?.version_no).toBe(1)
  await travel.lifecycle('start')
  await travel.recordProgress(park.activity_id, 'arrived')
  await travel.recordProgress(park.activity_id, 'completed')
  let activity = travel.state.itinerary!.day.find((row) => row.activity_id === park.activity_id)!
  expect(activity.progress?.state).toBe('completed')
  await travel.recordProgress(park.activity_id, 'correction', {
    corrects_event_id: activity.progress?.last_event_id,
    corrected_kind: 'void',
  })
  activity = travel.state.itinerary!.day.find((row) => row.activity_id === park.activity_id)!
  expect(activity.progress?.state).toBe('arrived')
  await travel.loadItinerary(1)
  expect(travel.state.itinerary?.version_no).toBe(1)
  await travel.lifecycle('finish')
  expect(travel.state.itinerary?.lifecycle).toBe('finished')
})

test('frontend store integration: estimates allow planning while a new date still requires facts', async () => {
  const { travel, park, program } = await setup(false)
  let job = await finished(travel, (await travel.startJob()).job_id)
  expect(job.business_result).toBe('feasible')
  expect(job.result_ref?.needs).toEqual([])
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  const activities = (travel.state.candidate as Candidate).day.activities
  const show = activities.find((row) => row.kind === 'session')!
  expect(show).toBeTruthy()
  expect(job.result_ref?.visit_duration_estimates).toContainEqual(
    expect.objectContaining({ item_id: park.item_id, minutes: 45 + show.end - show.start, basis: 'park_projects' }),
  )
  await travel.saveRequirements([
    fieldChange('dates', {
      state: 'value',
      value: { start_date: '2026-11-20', end_date: '2026-11-20' },
      strength: null,
    }),
  ])
  job = await finished(travel, (await travel.startJob()).job_id)
  expect(job.business_result).toBe('need_facts')
  expect(job.result_ref?.gaps).toContainEqual(
    expect.objectContaining({ field: 'opening_rules', date: '2026-11-20' }),
  )
  const detail = await travel.request(`/catalog/${program.item_id}?date=2026-11-20`)
  expect(detail.sessions.items).toEqual([])
  expect(detail.sessions.nearest_known_dates).toEqual(['2026-10-27'])
})

test('frontend store integration: partial requirements adoption and concurrency refresh without replay', async () => {
  const travel = store()
  await travel.ensureTrip()
  const result = await travel.saveRequirements([
    fieldChange('party', {
      state: 'value',
      value: { size: 2, breakdown: { adult: 1 } },
      strength: null,
    }),
    fieldChange('dates', {
      state: 'value',
      value: { start_date: '2026-10-27', end_date: '2026-10-27' },
      strength: null,
    }),
  ])
  expect(result.applied.map((row) => row.field)).toEqual(['dates'])
  expect(result.rejected).toContainEqual(
    expect.objectContaining({ field: 'party', reason: 'party_breakdown_mismatch' }),
  )
  const original = travel.state.requirements!.revision
  await travel.request(`/trips/${travel.state.trip!.trip_id}/requirements`, 'PATCH', {
    expected_revision: original,
    changes: [fieldChange('party', { state: 'value', value: { size: 3 }, strength: null })],
  })
  await expect(
    travel.saveRequirements([
      fieldChange('party', { state: 'value', value: { size: 4 }, strength: null }),
    ]),
  ).rejects.toBeInstanceOf(ApiError)
  expect(travel.state.requirements!.fields.party.value.size).toBe(3)
  expect(travel.state.notice).toBe('内容已在别处更新，已刷新')
})
