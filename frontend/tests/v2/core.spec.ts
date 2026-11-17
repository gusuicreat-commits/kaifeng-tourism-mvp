import { test, expect } from '@playwright/test'
import { ApiError, createClient, errorMessage } from '../../src/v2/client'
import { clockToMinute, minuteToClock, OUTCOME_LABELS } from '../../src/v2/utils'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { dateRange, fieldChange } from '../../src/v2/requirements'

test('client maps codes, sends owner and refreshes once on 409 without retrying writes', async () => {
  expect(errorMessage('revision_conflict')).toContain('已刷新')
  expect(errorMessage('new_code')).toBe('操作未完成（代码 new_code）')
  const calls: string[] = [],
    conflicts: string[] = []
  const request = createClient({
    owner: () => 'dev-test',
    fetcher: (async (url, init) => {
      calls.push(`${init?.method} ${url}`)
      expect(init?.headers).toMatchObject({ 'X-BL-Owner': 'dev-test' })
      return new Response(JSON.stringify({ detail: 'revision_conflict' }), { status: 409 })
    }) as typeof fetch,
    onConflict: async (error) => {
      conflicts.push(error.code)
    },
  })
  await expect(
    request('/trips/t/requirements', 'PATCH', { expected_revision: 1 }),
  ).rejects.toBeInstanceOf(ApiError)
  expect(calls).toEqual(['PATCH /api/v2/trips/t/requirements'])
  expect(conflicts).toEqual(['revision_conflict'])
})

test('time conversion preserves endpoints and rejects invalid input', () => {
  for (const minute of [0, 1, 59, 540, 1439, 1440])
    expect(clockToMinute(minuteToClock(minute))).toBe(minute)
  for (const clock of ['9:00', '24:01', '-1:00', 'hello', '12:60'])
    expect(clockToMinute(clock)).toBeNull()
  expect(minuteToClock(-1)).toBe('—')
  expect(Object.keys(OUTCOME_LABELS)).toEqual(
    expect.arrayContaining([
      'scheduled',
      'backup_not_used',
      'diet_unverified',
      'user_info_missing',
      'facts_missing',
      'proven_conflict',
      'not_selected_soft',
    ]),
  )
})

test('responses from a previous identity cannot repopulate current state', async () => {
  let owner = 'dev-before',
    release: (response: Response) => void = () => {}
  const response = new Promise<Response>((resolve) => {
    release = resolve
  })
  const request = createClient({ owner: () => owner, fetcher: (() => response) as typeof fetch })
  const pending = request('/planning-jobs/old')
  owner = 'dev-after'
  release(new Response(JSON.stringify({ job_id: 'old' })))
  await expect(pending).rejects.toMatchObject({ code: 'identity_changed' })
})

test('in-memory writes and removals take precedence when persistent storage is partly blocked', () => {
  const storage = safeStorage(
    () =>
      ({
        getItem: () => 'stale',
        setItem: () => {
          throw new Error('blocked')
        },
        removeItem: () => {
          throw new Error('blocked')
        },
      }) as unknown as Storage,
  )
  expect(storage.get('key')).toBe('stale')
  storage.set('key', 'current')
  expect(storage.get('key')).toBe('current')
  storage.remove('key')
  expect(storage.get('key')).toBeNull()
})

test('blocked storage has a memory fallback, identity switch clears all travel state', () => {
  const persistence = safeStorage(() => {
    throw new Error('blocked')
  })
  persistence.set('test', 'value')
  expect(persistence.get('test')).toBe('value')
  persistence.remove('test')
  expect(persistence.get('test')).toBeNull()
  const store = createTravelStore(undefined, persistence),
    owner = store.state.owner
  store.state.trip = { trip_id: 'old' } as any
  store.state.candidate = { candidate_id: 'old' } as any
  store.state.job = { job_id: 'old' } as any
  store.state.itinerary = { version_no: 1 } as any
  store.resetIdentity()
  expect(store.state.owner).not.toBe(owner)
  for (const field of [
    'trip',
    'candidate',
    'job',
    'itinerary',
    'snapshot',
    'requirements',
  ] as const)
    expect(store.state[field]).toBeNull()
  expect(persistence.get('bl-v2-owner')).toBe(store.state.owner)
})

test('requirements preserve unset/unlimited/value and keep dates within three days', () => {
  expect(dateRange('2026-10-27', '2026-10-29')).toHaveLength(3)
  expect(dateRange('2026-10-27', '2026-10-30')).toEqual([])
  expect(
    fieldChange('budget', { state: 'unlimited', value: { amount_minor: 100 }, strength: 'hard' }),
  ).toMatchObject({ value: null, strength: null })
  expect(
    fieldChange('budget', { state: 'value', value: { amount_minor: 100 }, strength: 'hard' }),
  ).toMatchObject({
    value: { amount_minor: 100 },
    strength: 'hard',
    provenance: { channel: 'text' },
  })
})

test('store restores latest job and conflict refresh adopts latest revision without replay', async () => {
  const persistence = safeStorage(() => {
    throw new Error('blocked')
  })
  persistence.set('bl-v2-trip', 't')
  let revision = 1,
    writes = 0
  const trip = () => ({
    trip_id: 't',
    basket_revision: revision,
    current_interest_snapshot: null,
    current_itinerary_version_id: null,
    latest_job: { job_id: 'j' },
  })
  const fetcher = (async (url: string, init: RequestInit) => {
    if (init.method === 'PUT') {
      writes++
      revision = 2
      return new Response(JSON.stringify({ detail: 'revision_conflict' }), { status: 409 })
    }
    const value = url.endsWith('/requirements')
      ? { revision, fields: {} }
      : url.includes('/planning-jobs/')
        ? { job_id: 'j', status: 'queued' }
        : trip()
    return new Response(JSON.stringify(value), { status: 200 })
  }) as typeof fetch
  const store = createTravelStore(fetcher, persistence)
  await store.ensureTrip()
  expect(store.state.job?.job_id).toBe('j')
  await store.run(() => store.basketWrite('place:p', { priority: 'must' }))
  expect(writes).toBe(1)
  expect(store.state.trip?.basket_revision).toBe(2)
  expect(store.state.notice).toBe('内容已在别处更新，已刷新')
})
