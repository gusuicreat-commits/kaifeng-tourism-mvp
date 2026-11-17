import { reactive } from 'vue'
import { ApiError, createClient } from './client'
import type {
  BasketItem,
  Candidate,
  Itinerary,
  Job,
  Json,
  Requirements,
  Snapshot,
  Trip,
} from './types'

export function safeStorage(storage: () => Storage = () => localStorage) {
  const memory = new Map<string, string | null>()
  return {
    get(key: string) {
      if (memory.has(key)) return memory.get(key) ?? null
      try {
        return storage().getItem(key)
      } catch {
        return null
      }
    },
    set(key: string, value: string) {
      memory.set(key, value)
      try {
        storage().setItem(key, value)
      } catch {
        /* Memory keeps this session usable. */
      }
    },
    remove(key: string) {
      memory.set(key, null)
      try {
        storage().removeItem(key)
      } catch {
        /* Storage may be disabled. */
      }
    },
  }
}

export function createTravelStore(fetcher?: typeof fetch, persistence = safeStorage()) {
  const state = reactive({
    owner: persistence.get('bl-v2-owner') || `dev-${crypto.randomUUID()}`,
    trip: null as Trip | null,
    requirements: null as Requirements | null,
    snapshot: null as Snapshot | null,
    job: null as Job | null,
    candidate: null as Candidate | null,
    itinerary: null as Itinerary | null,
    busy: false,
    error: '',
    notice: '',
  })
  persistence.set('bl-v2-owner', state.owner)
  let tripId = persistence.get('bl-v2-trip')
  let loading: Promise<void> | null = null
  const request = createClient({
    owner: () => state.owner,
    fetcher,
    onConflict: async (error) => {
      await refresh()
      state.notice = '内容已在别处更新，已刷新'
      if (error.data.kind === 'version_conflict') state.error = '版本已变化，请重新预览'
    },
  })
  async function refresh() {
    if (!tripId) return
    const [trip, requirements] = await Promise.all([
      request<Trip>(`/trips/${tripId}`),
      request<Requirements>(`/trips/${tripId}/requirements`),
    ])
    state.trip = trip
    state.requirements = requirements
    state.snapshot = trip.current_interest_snapshot
      ? await request<Snapshot>(
          `/trips/${tripId}/interests/snapshots/${trip.current_interest_snapshot.snapshot_id}`,
        )
      : null
    state.job = trip.latest_job
      ? await request<Job>(`/planning-jobs/${trip.latest_job.job_id}`)
      : null
    state.itinerary = trip.current_itinerary_version_id
      ? await request<Itinerary>(`/trips/${tripId}/itinerary`)
      : null
    if (state.candidate)
      state.candidate = await request<Candidate>(`/candidates/${state.candidate.candidate_id}`)
  }
  async function ensureTrip() {
    if (state.trip) return
    if (loading) return loading
    loading = (async () => {
      if (tripId) {
        try {
          await refresh()
          return
        } catch (error) {
          if (!(error instanceof ApiError && error.code === 'trip_not_found')) throw error
          tripId = null
          persistence.remove('bl-v2-trip')
        }
      }
      const trip = await request<Trip>('/trips', 'POST', {})
      tripId = trip.trip_id
      persistence.set('bl-v2-trip', tripId)
      state.trip = trip
      await refresh()
    })()
    try {
      await loading
    } finally {
      loading = null
    }
  }
  async function run<T>(action: () => Promise<T>): Promise<T | undefined> {
    if (state.busy) return
    state.busy = true
    state.error = ''
    state.notice = ''
    try {
      return await action()
    } catch (error) {
      state.error =
        error instanceof ApiError && error.data.kind === 'version_conflict'
          ? '版本已变化，请重新预览'
          : error instanceof Error
            ? error.message
            : '操作未完成'
    } finally {
      state.busy = false
    }
  }
  async function basketWrite(item: string, values: Partial<BasketItem> | null) {
    await ensureTrip()
    const path = `/trips/${tripId}/basket/items/${encodeURIComponent(item)}`
    state.trip =
      values === null
        ? await request<Trip>(`${path}?expected_revision=${state.trip!.basket_revision}`, 'DELETE')
        : await request<Trip>(path, 'PUT', {
            ...values,
            expected_revision: state.trip!.basket_revision,
          })
    state.notice = '素材篮已更新'
  }
  async function confirmInterests() {
    await ensureTrip()
    const result = await request<{ trip: Trip; snapshot: Snapshot }>(
      `/trips/${tripId}/interests/confirm`,
      'POST',
      { expected_revision: state.trip!.basket_revision },
    )
    state.trip = result.trip
    state.snapshot = result.snapshot
    state.notice = '此行兴趣点已确认'
  }
  async function saveRequirements(changes: Json[]) {
    await ensureTrip()
    const result = await request<Requirements & { applied: Json[]; rejected: Json[] }>(
      `/trips/${tripId}/requirements`,
      'PATCH',
      {
        expected_revision: state.requirements!.revision,
        changes,
      },
    )
    state.requirements = result
    await refresh()
    state.notice = result.rejected.length ? '部分条件已保存，请检查标注的项目' : '出行条件已保存'
    return result
  }
  async function startJob(retryId?: string, key = crypto.randomUUID()) {
    await ensureTrip()
    const result = retryId
      ? await request<{ job: Job }>(`/planning-jobs/${retryId}/retry`, 'POST', {
          idempotency_key: key,
        })
      : await request<{ job: Job }>(`/trips/${tripId}/planning-jobs`, 'POST', {
          kind: 'initial',
          idempotency_key: key,
        })
    state.job = result.job
    state.trip = await request<Trip>(`/trips/${tripId}`)
    return result.job
  }
  async function loadJob(id: string) {
    state.job = await request<Job>(`/planning-jobs/${id}`)
    return state.job
  }
  async function cancelJob(id: string) {
    const result = await request<{ job: Job }>(`/planning-jobs/${id}/cancel`, 'POST')
    state.job = result.job
  }
  async function loadCandidate(id: string) {
    state.candidate = await request<Candidate>(`/candidates/${id}`)
  }
  async function confirmCandidate(
    candidate: Candidate,
    key: string,
    base: string | null,
    progress: number,
  ) {
    await request(`/trips/${candidate.trip_id}/itinerary/confirm`, 'POST', {
      candidate_id: candidate.candidate_id,
      idempotency_key: key,
      expected_base_itinerary_version_id: base,
      expected_progress_version: progress,
    })
    await refresh()
  }
  async function loadItinerary(version?: number) {
    await ensureTrip()
    state.itinerary = await request<Itinerary>(
      `/trips/${tripId}/itinerary${version ? `/versions/${version}` : ''}`,
    )
  }
  async function lifecycle(action: 'start' | 'finish') {
    await request(`/trips/${tripId}/lifecycle`, 'POST', {
      action,
      idempotency_key: crypto.randomUUID(),
    })
    await refresh()
  }
  async function recordProgress(activityId: string, kind: string, extra: Json = {}) {
    await request(`/trips/${tripId}/progress-events`, 'POST', {
      activity_id: activityId,
      kind,
      occurred_at: new Date().toISOString(),
      expected_progress_version: state.itinerary!.progress_version,
      idempotency_key: crypto.randomUUID(),
      provenance: { channel: 'card' },
      ...extra,
    })
    await refresh()
  }
  function resetIdentity() {
    if (state.busy || loading) return
    state.owner = `dev-${crypto.randomUUID()}`
    persistence.set('bl-v2-owner', state.owner)
    tripId = null
    persistence.remove('bl-v2-trip')
    state.trip = null
    state.requirements = null
    state.snapshot = null
    state.job = null
    state.candidate = null
    state.itinerary = null
    state.error = ''
    state.notice = '已切换临时身份'
  }
  return {
    state,
    request,
    refresh,
    ensureTrip,
    run,
    basketWrite,
    confirmInterests,
    saveRequirements,
    startJob,
    loadJob,
    cancelJob,
    loadCandidate,
    confirmCandidate,
    loadItinerary,
    lifecycle,
    recordProgress,
    resetIdentity,
  }
}
export const travel = createTravelStore()
