import { uuid } from './uuid'
import { reactive } from 'vue'
import { ApiError, createClient } from './client'
import { LOCATION_MAX_AGE, locationUsable, type MapLocation } from './mapLocation'
import type {
  BasketItem,
  BudgetSummary,
  AssistantInput,
  AssistantResponse,
  ChatMessage,
  Candidate,
  Itinerary,
  HotelOptions,
  Job,
  Json,
  OutcomeLine,
  PageContext,
  Question,
  QuestionAnswer,
  Requirements,
  Snapshot,
  Trip,
} from './types'

export type StopAdjustOp = 'remove' | 'move_day' | 'duration' | 'period' | 'free_time'

type AssistantSubmission = AssistantInput & { event_id?: string }
export interface Account {
  account_id: string
  email: string
}
export interface TripSummary {
  trip_id: string
  lifecycle: 'draft' | 'confirmed' | 'in_progress' | 'finished' | string
  updated_at: string
  title: string
  start_date: string | null
  end_date: string | null
}
export interface TripDeletionPreview {
  trip_id: string
  lifecycle: string
  expected_version: string
  route_count: number
  candidate_count: number
  expense_count: number
  progress_count: number
  message_count: number
  personal_point_count: number
  private_query_count: number
  job_count: number
  traveler_note_count?: number
}
export interface TravelerNote {
  note_id: string
  text: string
  source: 'chat' | 'manual'
  created_at: string
}
export interface AccountDeletionPreview {
  trip_count: number
  confirmation_token: string
  expires_at: string
}
/** 注册时同意的《用户协议》《隐私政策》版本，协议正文更新时一起改。 */
export const AGREEMENT_VERSION = 'v1-20261127'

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
  const testOwner = persistence.get('bl-v2-test-owner')
  const state = reactive({
    /** 当前身份：'guest' 或 'acct:<id>'。真正的身份在服务端 HttpOnly Cookie 里，这里只用来发现身份切换。 */
    owner: testOwner || 'guest',
    account: null as Account | null,
    accountChecked: false,
    /** 服务端是否开放注册；关闭时隐藏注册入口。 */
    registrationOpen: false,
    trip: null as Trip | null,
    requirements: null as Requirements | null,
    snapshot: null as Snapshot | null,
    job: null as Job | null,
    candidate: null as Candidate | null,
    itinerary: null as Itinerary | null,
    mapLocation: null as MapLocation | null,
    busy: false,
    error: '',
    notice: '',
    conversationId: persistence.get('bl-v2-conversation'),
    messages: [] as ChatMessage[],
    assistantResponse: null as AssistantResponse | null,
    questions: [] as Question[],
    answerRejections: [] as Json[],
    dismissedProposals: [] as string[],
    // 已删除的同行情况：聊天回执里对应的“删除”按钮据此变成“已删除”。
    removedTravelerNotes: [] as string[],
    // 素材篮里点过“不用”的备注时段（行程:素材 → 认出的时间原话），只记在这次打开的页面里。
    dismissedNoteTimings: {} as Record<string, string[]>,
    assistantSending: false,
    assistantError: '',
    assistantRetry: null as AssistantSubmission | null,
    assistantDraft: '',
    pageContext: { route: '/assistant' } as PageContext,
  })
  persistence.remove('bl-v2-owner')
  let tripId = persistence.get('bl-v2-trip')
  let loading: Promise<void> | null = null
  let conversationLoading: Promise<void> | null = null
  let refreshSequence = 0
  let appliedRefresh = 0
  const readBudget = createClient({ owner: () => state.owner, testOwner: () => testOwner, fetcher })
  const pendingBudgetSummaries = new Map<string, Promise<BudgetSummary>>()
  const request = createClient({
    owner: () => state.owner,
    testOwner: () => testOwner,
    fetcher,
    onConflict: async (error) => {
      await refresh()
      const notices: Record<string, string> = {
        proposal_stale: '内容已变化，请重新让小汴梁核对',
        lodging_revision_conflict: '住宿已在别处更新，已刷新，请重新确认',
        note_timing_changed: '',
        expense_revision_conflict: '费用已在别处更新，已刷新，请重新确认',
        premise_not_satisfied: '',
        arrange_card_stale: '',
        // 条件页自己说明：换成了哪项最新内容、哪项要点保存。
        field_changed_elsewhere: '',
        needs_manual_save: '',
      }
      state.notice = notices[error.code] ?? '内容已在别处更新，已刷新'
      if (error.data.kind === 'version_conflict') state.error = '版本已变化，请重新预览'
    },
  })
  async function refresh({ includeCandidate = true } = {}) {
    const id = tripId
    if (!id) return
    const owner = state.owner
    const sequence = ++refreshSequence
    const isCurrent = () => tripId === id && state.owner === owner && sequence > appliedRefresh
    const [trip, requirements] = await Promise.all([
      request<Trip>(`/trips/${id}`),
      request<Requirements>(`/trips/${id}/requirements`),
    ])
    if (!isCurrent()) return
    const candidate = state.candidate
    const [snapshot, job, itinerary, updatedCandidate] = await Promise.all([
      trip.current_interest_snapshot
        ? request<Snapshot>(`/trips/${id}/interests/snapshots/${trip.current_interest_snapshot.snapshot_id}`)
        : null,
      trip.latest_job ? request<Job>(`/planning-jobs/${trip.latest_job.job_id}`) : null,
      trip.current_itinerary_version_id ? request<Itinerary>(`/trips/${id}/itinerary`) : null,
      // 旧候选读不到时不连累行程、条件和费用的更新：候选留着原样，读完其余的再报错。
      includeCandidate && candidate?.trip_id === id
        ? request<Candidate>(`/candidates/${encodeURIComponent(candidate.candidate_id)}`)
          .catch((failure: unknown) => ({ failure })) : null,
    ])
    if (!isCurrent()) return
    appliedRefresh = sequence
    // 预算等组件观察条件版本时，也要同时读到候选的最新有效性。
    const failed = updatedCandidate && 'failure' in updatedCandidate ? updatedCandidate.failure : null
    Object.assign(state, {
      trip, requirements, snapshot, job, itinerary,
      questions: (requirements.open_questions || []).filter((question) => question.status === 'open'),
      candidate: state.candidate?.candidate_id === candidate?.candidate_id && !failed ? updatedCandidate : state.candidate,
    })
    if (failed) throw failed
  }
  async function ensureTrip() {
    // 先等开站识别（账号、换设备接上原行程）完成，再决定要不要新建，避免两处同时读写。
    if (!booted || booting) await boot().catch(() => undefined)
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
          clearConversation()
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
  // 素材篮的写入一个接一个发，每次带上一次写完后的素材篮版本：连着改几项自动保存时不会自己撞自己的版本。
  let basketQueue: Promise<unknown> = Promise.resolve()
  // 自己存过的项（按行程分开）：存之前这一项的版本 → 存之后的版本，用来认出“这一项的变化是自己刚存的”，不是别处改的。
  const ownBasketWrites = new Map<string, Map<number, number>>()
  // 自动保存没存上的项（按行程分开）：留着没存上的改动和开始改时的版本，回到素材篮时恢复、可重试；存上之前不按旧素材篮确认兴趣点。
  const unsavedBasket = new Map<string, { values: Partial<BasketItem>; base: number }>()
  function queueBasket<T>(task: () => Promise<T>): Promise<T> {
    const next = basketQueue.then(task, task)
    basketQueue = next.catch(() => undefined)
    return next
  }
  function basketEntry(item: string) {
    const basket = state.trip?.basket
    if (!basket) return undefined
    for (const group of [basket.play, basket.eat])
      for (const items of [group.must, group.want, group.backup]) {
        const found = items.find((entry) => entry.item_id === item)
        if (found) return found
      }
  }
  // from_note：点了备注时段的“按这个排”，后端按此刻的备注和出行日期重认，不一致就退回。
  type BasketWrite = Partial<BasketItem> & { from_note?: boolean }
  // 写完时已换到别的行程（换账号等），旧行程的返回结果不再写进当前页面。
  async function writeBasket(item: string, values: BasketWrite | null, withItem?: string) {
    await ensureTrip()
    const id = tripId
    const path = `/trips/${id}/basket/items/${encodeURIComponent(item)}`
    const before = basketEntry(item)?.updated_revision
    const trip =
      values === null
        ? await request<Trip>(`${path}?expected_revision=${state.trip!.basket_revision}`, 'DELETE')
        : await request<Trip>(withItem ? `${path}?with_item_id=${encodeURIComponent(withItem)}` : path, 'PUT', {
            ...values,
            expected_revision: state.trip!.basket_revision,
          })
    if (tripId !== id) return false
    state.trip = trip
    // 正在进行的刷新读到的是写入前的素材篮，不再拿它覆盖。
    appliedRefresh = ++refreshSequence
    const after = basketEntry(item)?.updated_revision
    if (before !== undefined && after !== undefined && after > before) {
      const key = `${id}:${item}`
      if (!ownBasketWrites.has(key)) ownBasketWrites.set(key, new Map())
      ownBasketWrites.get(key)!.set(before, after)
    }
    return true
  }
  function basketWrite(item: string, values: Partial<BasketItem> | null, withItem?: string) {
    return queueBasket(async () => {
      if (await writeBasket(item, values, withItem)) state.notice = '素材篮已更新'
    })
  }
  // 素材篮里改优先级、顺序、备注后自动保存。base 是游客开始改时看到的这一项版本：
  // 这一项之后只被自己存过就照存；被别处改过（或删了）就不覆盖，交回页面换成最新内容。
  // 别处只改了别的项时，按刷新后的素材篮版本重发。
  function basketAutosave(item: string, values: BasketWrite, base: number) {
    const id = tripId
    return queueBasket(async (): Promise<'saved' | 'overtaken' | 'removed'> => {
      const key = `${id}:${item}`
      for (let attempt = 1; ; attempt++) {
        const current = tripId === id ? basketEntry(item) : undefined
        if (!current) return 'removed'
        let expected = base
        while (ownBasketWrites.get(key)?.has(expected)) expected = ownBasketWrites.get(key)!.get(expected)!
        if (current.updated_revision !== expected) return 'overtaken'
        try {
          return (await writeBasket(item, values)) ? 'saved' : 'removed'
        } catch (error) {
          if (!(error instanceof ApiError && error.code === 'revision_conflict') || attempt >= 3) throw error
          // 撞版本时已按最新素材篮刷新（onConflict），回到上面重新核对这一项。
          state.notice = ''
        }
      }
    })
  }
  function markBasketUnsaved(item: string, draft: { values: Partial<BasketItem>; base: number } | null) {
    const key = `${tripId}:${item}`
    if (draft) unsavedBasket.set(key, draft)
    else unsavedBasket.delete(key)
  }
  function basketDraft(item: string) {
    return unsavedBasket.get(`${tripId}:${item}`)
  }
  function checkBasketSaved() {
    if ([...unsavedBasket.keys()].some((key) => key.startsWith(`${tripId}:`)))
      throw new Error('素材篮还有改动没存上，请先点那一项的“重试”')
  }
  // 等还在自动保存的改动存完；有没存上的就先不往下做。
  async function basketSettled() {
    await basketQueue
    checkBasketSaved()
  }
  async function adjustStop(body: { op: StopAdjustOp; item_id: string; with_item_ids?: string[]; date?: string; minutes?: number; period?: 'morning' | 'afternoon' | 'evening'; start?: string; end?: string }) {
    await ensureTrip()
    if (!state.requirements) await refresh({ includeCandidate: false })
    await basketSettled()
    const expected = body.op === 'move_day' || body.op === 'duration' ? state.requirements!.revision : state.trip!.basket_revision
    const result = await request<{ applied: string; job_id: string | null }>(`/trips/${tripId}/adjustments`, 'POST', {
      ...body,
      expected_revision: expected,
    })
    await refresh()
    state.notice = result.applied
    return result
  }
  async function confirmInterests() {
    await ensureTrip()
    // 排在素材篮写入队列里：之前的自动保存都存完、且都存上了，才按最新的素材篮确认；之后的改动排在确认之后。
    const result = await queueBasket(() => {
      checkBasketSaved()
      return request<{ trip: Trip; snapshot: Snapshot }>(
        `/trips/${tripId}/interests/confirm`,
        'POST',
        { expected_revision: state.trip!.basket_revision },
      )
    })
    if (result.trip.trip_id !== tripId) return
    appliedRefresh = ++refreshSequence
    const candidate = state.candidate
    if (candidate?.trip_id === tripId && candidate.interest_snapshot_id !== result.snapshot.snapshot_id) {
      state.candidate = { ...candidate, is_current_input: false, confirmable: false, budget_summary: undefined }
    }
    Object.assign(state, { trip: result.trip, snapshot: result.snapshot })
    state.notice = '此行兴趣点已确认'
  }
  async function saveRequirements(
    changes: Json[],
    removePendingFreePeriods: string[] = [],
    options: { quiet?: boolean; autosave?: boolean; tripId?: string } = {},
  ) {
    await ensureTrip()
    // 离页补存只写回原来那趟行程；已切到别的行程就不写。
    if (options.tripId && options.tripId !== tripId) throw new Error('trip_changed')
    const result = await request<Requirements & { applied: Json[]; rejected: Json[] }>(
      `/trips/${tripId}/requirements`,
      'PATCH',
      {
        expected_revision: state.requirements!.revision,
        changes,
        ...(removePendingFreePeriods.length ? { remove_pending_free_periods: removePendingFreePeriods } : {}),
        ...(options.autosave ? { autosave: true } : {}),
      },
    )
    await refresh()
    const saved = result.rejected.length ? '部分条件已保存，请检查标注的项目。'
      : removePendingFreePeriods.length ? '已删除待生效的时间' : '出行条件已保存'
    const extras = [result.rejected.length ? saved : '', result.adjustment?.text, ...(result.free_period_notices || [])]
      .filter(Boolean).join(' ')
    if (extras || !options.quiet) state.notice = extras || saved
    return result
  }
  async function startJob(retryId?: string, key = uuid()) {
    await ensureTrip()
    if (!retryId && state.trip?.latest_adjustment) return loadJob(state.trip.latest_adjustment.job_id)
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
  async function refreshJobTrip(expectedTripId: string) {
    if (tripId !== expectedTripId) return
    const trip = await request<Trip>(`/trips/${expectedTripId}`)
    if (tripId !== expectedTripId || trip.trip_id !== expectedTripId) return
    state.trip = trip
    return trip
  }
  function factsResumeAction(job: Job | null) {
    const trip = state.trip
    if (!job || job.status !== 'succeeded' || job.business_result !== 'need_facts' || !job.is_current_input
      || !trip || trip.trip_id !== job.trip_id || trip.facts_resume?.state !== 'ready'
      || trip.facts_resume.job_id !== job.job_id || !trip.latest_job) return null
    if (trip.latest_job.job_id !== job.job_id) return { kind: 'existing', jobId: trip.latest_job.job_id } as const
    return trip.latest_job.is_current_input ? { kind: 'ready' } as const : null
  }
  async function resumeAfterFacts(source: Job) {
    const trip = await refreshJobTrip(source.trip_id)
    const action = trip && factsResumeAction(source)
    if (action?.kind === 'existing') return action.jobId
    if (action?.kind !== 'ready') throw new Error('资料或出行条件已变化，请查看当前任务')
    const { job } = await request<{ job: Job }>(`/trips/${source.trip_id}/planning-jobs`, 'POST', {
      kind: 'resume_after_facts', resume_of_job_id: source.job_id,
      idempotency_key: `resume-after-facts:${source.job_id}`,
    })
    state.job = job
    if (state.trip?.trip_id === source.trip_id)
      state.trip.latest_job = { job_id: job.job_id, status: job.status, is_current_input: job.is_current_input }
    return job.job_id
  }
  async function hotelOptions(night: string, adults: number, maxPrice?: string | number) {
    await ensureTrip()
    const query = new URLSearchParams({ night, adults: String(adults) })
    if (maxPrice !== undefined && String(maxPrice).trim()) query.set('max_price', String(maxPrice))
    return request<HotelOptions>(`/trips/${tripId}/hotel-options?${query}`)
  }
  // 住宿版本由调用方按游客点击时看到的传入，不在发出时再读：途中的刷新可能已载入别处的改动。
  async function saveOvernight(night: string, values: Json | null, revision: number) {
    await ensureTrip()
    const path = `/trips/${tripId}/overnights/${night}`
    const result = values === null
      ? await request<{ adjustment?: Requirements['adjustment'] }>(`${path}?expected_lodging_revision=${revision}`, 'DELETE')
      : await request<{ adjustment?: Requirements['adjustment'] }>(path, 'PUT', { ...values, expected_lodging_revision: revision })
    await refresh()
    state.notice = result.adjustment?.text || (values === null ? '住宿已删除；已有方案可能需要重新生成' : '住宿已保存；已有方案可能需要重新生成')
  }
  async function recordExpense(values: Json) {
    await ensureTrip()
    await request(`/trips/${tripId}/expenses`, 'POST', {
      ...values, expected_expense_revision: state.trip!.expense_revision,
    })
    await refresh()
    state.notice = state.trip?.current_itinerary_version_id
      ? '已记录，费用已更新'
      : '已记录；已有方案可能需要重新生成'
  }
  async function budgetSummary(candidateId?: string) {
    await ensureTrip()
    const trip = state.trip!
    const key = JSON.stringify([state.owner, trip.trip_id, candidateId, state.requirements?.revision,
      trip.expense_revision, trip.lodging_revision, trip.current_interest_snapshot?.snapshot_id,
      trip.current_itinerary_version_id, trip.progress_version])
    const pending = pendingBudgetSummaries.get(key)
    if (pending) return pending

    const query = candidateId ? `?candidate_id=${encodeURIComponent(candidateId)}` : ''
    const summary = readBudget<BudgetSummary>(`/trips/${trip.trip_id}/budget-summary${query}`)
      .finally(() => pendingBudgetSummaries.delete(key))
    pendingBudgetSummaries.set(key, summary)
    return summary
  }
  async function loadJob(id: string) {
    state.job = await request<Job>(`/planning-jobs/${id}`)
    return state.job
  }
  async function cancelJob(id: string) {
    const result = await request<{ job: Job }>(`/planning-jobs/${id}/cancel`, 'POST')
    state.job = result.job
  }
  async function loadCandidate(id: string, isCurrent = () => true) {
    const candidate = await request<Candidate>(`/candidates/${encodeURIComponent(id)}`)
    if (!isCurrent()) return
    state.candidate = candidate
    return candidate
  }
  function latestSuccessfulCandidateId() {
    const job = state.job
    if (job?.status === 'succeeded' && job.job_id === state.trip?.latest_job?.job_id)
      return job.result_ref?.candidate_id
  }
  async function loadItineraryView() {
    if (state.trip) await refresh()
    else await ensureTrip()
    if (state.itinerary) return
    const candidateId = latestSuccessfulCandidateId()
    if (candidateId && state.candidate?.candidate_id !== candidateId) await loadCandidate(candidateId)
  }
  function noItineraryState() {
    const candidateId = latestSuccessfulCandidateId()
    const candidate = state.candidate
    if (candidateId && candidate?.candidate_id === candidateId && candidate.confirmable)
      return { kind: 'pending_candidate', candidateId } as const
    const jobId = state.trip?.latest_job?.job_id
    if (jobId) return { kind: 'job_in_progress_or_other', jobId } as const
    return { kind: 'nothing' } as const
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
      idempotency_key: uuid(),
    })
    await refresh()
  }
  let locationExpiry: ReturnType<typeof setTimeout> | undefined
  function setMapLocation(location: MapLocation | null) {
    clearTimeout(locationExpiry)
    state.mapLocation = locationUsable(location) ? location : null
    if (state.mapLocation)
      locationExpiry = setTimeout(() => { state.mapLocation = null }, Date.parse(state.mapLocation.obtained_at) + LOCATION_MAX_AGE - Date.now())
  }
  async function recordProgress(activityId: string, kind: string, extra: Json = {}) {
    const { mapLocation } = state
    const now = new Date()
    const location = ['arrived', 'started', 'completed'].includes(kind) && locationUsable(mapLocation, now.getTime())
      ? { lat: mapLocation.lat, lon: mapLocation.lon, coordinate_system: 'gcj02', label: '我的位置',
          accuracy_m: mapLocation.accuracy_m, obtained_at: mapLocation.obtained_at }
      : undefined
    await request(`/trips/${tripId}/progress-events`, 'POST', {
      activity_id: activityId,
      kind,
      occurred_at: now.toISOString(),
      expected_progress_version: state.itinerary!.progress_version,
      idempotency_key: uuid(),
      provenance: { channel: 'card' },
      ...(location ? { location } : {}),
      ...extra,
    })
    await refresh()
  }
  function clearConversation() {
    state.conversationId = null
    persistence.remove('bl-v2-conversation')
    state.messages = []
    state.assistantResponse = null
    state.questions = []
    state.answerRejections = []
    state.dismissedProposals = []
    state.assistantError = ''
    state.assistantRetry = null
    state.assistantDraft = ''
  }
  async function loadConversation() {
    if (!state.conversationId || state.messages.length) return
    if (conversationLoading) return conversationLoading
    conversationLoading = (async () => {
      try {
        const result = await request<{
          messages: {
            message_id: string
            role: 'user' | 'assistant'
            content: string
            visible_answer?: string | null
            outcome_lines?: OutcomeLine[]
          }[]
        }>(`/assistant/conversations/${state.conversationId}`)
        state.messages = result.messages.map((message) => ({
          id: message.message_id,
          role: message.role,
          text: message.content,
          visible_answer: message.visible_answer,
          outcome_lines: message.outcome_lines,
        }))
      } catch (error) {
        if (error instanceof ApiError && error.code === 'conversation_not_found')
          clearConversation()
        else throw error
      }
    })()
    try {
      await conversationLoading
    } finally {
      conversationLoading = null
    }
  }
  async function sendAssistant(input: AssistantSubmission) {
    if (state.busy || state.assistantSending || !input.text.trim()) return
    const { event_id: eventId = uuid(), ...message } = input
    state.assistantSending = state.busy = true
    state.assistantError = ''
    state.assistantRetry = null
    state.answerRejections = []
    state.notice = ''
    state.error = ''
    try {
      await ensureTrip()
      await loadConversation()
      if (!state.messages.some((row) => row.id === eventId))
        state.messages.push({ id: eventId, role: 'user', text: message.text })
      state.assistantDraft = ''
      const response = await request<AssistantResponse>('/assistant/messages', 'POST', {
        ...message,
        event_id: eventId,
        trip_id: state.trip!.trip_id,
        ...(state.conversationId ? { conversation_id: state.conversationId } : {}),
      })
      state.conversationId = response.conversation_id
      persistence.set('bl-v2-conversation', response.conversation_id)
      state.assistantResponse = response
      state.messages.push({
        id: response.message_id,
        role: 'assistant',
        text: response.display_text,
        visible_answer: response.visible_answer,
        outcome_lines: response.outcome_lines,
        ...(response.stop_reason !== 'final' ? { retry: message } : {}),
        unavailable: response.stop_reason === 'model_error',
      })
      try {
        await refresh()
      } catch {
        state.error = '回答已收到，旅行内容刷新失败，请重新打开对话'
      }
      return response
    } catch (error) {
      state.assistantError =
        error instanceof ApiError && (error.status === 503 || error.code === 'model_error')
          ? '小汴梁暂时不可用，可以先用页面操作'
          : error instanceof Error
            ? error.message
            : '消息未能发送，请重试'
      state.assistantRetry = { ...message, event_id: eventId }
    } finally {
      state.assistantSending = state.busy = false
    }
  }
  async function acceptProposal(id: string) {
    await ensureTrip()
    const result = await request<{ accepted_proposal_ids: string[]; adjustment?: Requirements['adjustment']; free_period_notices?: string[] }>(
      `/trips/${tripId}/proposals/${id}/confirm`,
      'POST',
      {
        idempotency_key: uuid(),
        expected_basket_revision: state.trip!.basket_revision,
        expected_interest_snapshot_id: state.trip!.current_interest_snapshot?.snapshot_id || null,
        expected_requirement_revision: state.requirements!.revision,
      },
    )
    if (state.assistantResponse) {
      for (const proposal of state.assistantResponse.proposals) {
        if (result.accepted_proposal_ids.includes(proposal.proposal_id))
          proposal.status = 'accepted'
      }
    }
    await refresh()
    state.notice = [result.adjustment?.text, ...(result.free_period_notices || [])].filter(Boolean).join(' ') || '提议已接受，旅行内容已更新'
  }
  async function answerQuestion(id: string, answers: Json[]) {
    state.answerRejections = []
    let result: QuestionAnswer
    try {
      result = await request<typeof result>(`/questions/${id}/answers`, 'POST', {
        expected_revision: state.requirements!.revision,
        answers,
      })
    } catch (error) {
      if (error instanceof ApiError) state.answerRejections = error.data.rejected || []
      throw error
    }
    state.answerRejections = result.rejected
    const { next_question, next_step, follow_up_message_id } = result
    if (next_question || next_step) {
      state.questions = state.questions.filter((question) => question.question_id !== id)
      if (next_question && !state.questions.some((question) => question.question_id === next_question.question_id))
        state.questions.push(next_question)
      if (next_step && follow_up_message_id)
        state.messages.push({ id: follow_up_message_id, role: 'assistant', text: next_step.text,
          visible_answer: null, outcome_lines: [next_step] })
    }
    await refresh()
    state.notice = [result.rejected.length ? '部分条件已保存，请检查未采用原因。' : '', result.adjustment?.text,
      ...(result.free_period_notices || [])].filter(Boolean).join(' ') || '出行条件已保存'
    return result
  }
  async function transcribe(audio: Blob) {
    const body = new FormData()
    body.append('file', audio, 'recording.wav')
    return request<{ text: string }>('/speech/transcriptions', 'POST', body)
  }
  function forgetTrip() {
    setMapLocation(null)
    tripId = null
    persistence.remove('bl-v2-trip')
    state.trip = null
    state.requirements = null
    state.snapshot = null
    state.job = null
    state.candidate = null
    state.itinerary = null
    clearConversation()
    state.pageContext = { route: '/assistant' }
    state.error = ''
  }
  function setAccount(account: Account | null) {
    state.account = account
    const owner = account ? `acct:${account.account_id}` : testOwner || 'guest'
    // 点过“不用”的时间按行程记在这次打开的页面里，换人用时才清掉。
    if (owner !== state.owner) state.dismissedNoteTimings = {}
    state.owner = owner
    state.accountChecked = true
  }
  async function loadAccount() {
    const account = await request<Account | null>('/auth/me')
    setAccount(account?.account_id ? account : null)
    return state.account
  }
  /** 打开网站时：认出账号；本机记着的行程还在就接着用，登录用户换了设备就接上最近一趟没结束的行程。
   *  不在打开时新建行程：第一次加素材、填条件、问小汴梁或看行程时才建（ensureTrip），
   *  免得换设备登录时一个空草稿被并进账号、顶替掉原来那趟。 */
  let booting: Promise<void> | null = null
  let booted = false
  function boot() {
    booting ??= bootOnce().finally(() => {
      booting = null
      booted = true
    })
    return booting
  }
  async function bootOnce() {
    try {
      await loadAccount()
    } catch {
      state.accountChecked = true
    }
    if (!tripId && state.account) {
      const current = await request<TripSummary | null>('/me/trips/current')
      if (current?.trip_id) {
        tripId = current.trip_id
        persistence.set('bl-v2-trip', tripId)
      }
    }
    if (!tripId || state.trip) return
    try {
      await refresh()
    } catch (error) {
      if (!(error instanceof ApiError && error.code === 'trip_not_found')) throw error
      forgetTrip()
      if (state.account) await bootOnce()
    }
  }
  async function loadAuthOptions() {
    const options = await request<{ registration_open: boolean }>('/auth/options').catch(() => null)
    state.registrationOpen = Boolean(options?.registration_open)
  }
  async function register(email: string, password: string) {
    await request('/auth/register', 'POST', {
      email, password, agreed: true, agreement_version: AGREEMENT_VERSION,
    })
  }
  async function resendVerification(email: string) {
    await request('/auth/resend-verification', 'POST', { email })
  }
  async function verifyEmail(token: string) {
    await request('/auth/verify-email', 'POST', { token })
  }
  /** 登录后服务端把这台设备上试排的行程转到账号名下（行程编号不变），所以本机当前行程照常可用。 */
  async function login(email: string, password: string) {
    const account = await request<Account>('/auth/login', 'POST', { email, password })
    setAccount(account)
    if (tripId) {
      try {
        await refresh()
      } catch (error) {
        if (!(error instanceof ApiError && error.code === 'trip_not_found')) throw error
        forgetTrip()
      }
    }
    if (!tripId) await boot()
    return account
  }
  async function logout() {
    await request('/auth/logout', 'POST')
    forgetTrip()
    setAccount(null)
    state.notice = '已退出登录'
  }
  async function forgotPassword(email: string) {
    await request('/auth/forgot-password', 'POST', { email })
  }
  async function resetPassword(token: string, newPassword: string) {
    await request('/auth/reset-password', 'POST', { token, new_password: newPassword })
  }
  async function changePassword(currentPassword: string, newPassword: string) {
    await request('/auth/change-password', 'POST', {
      current_password: currentPassword, new_password: newPassword,
    })
  }
  async function listTrips() {
    return request<TripSummary[]>('/me/trips')
  }
  /** 切换到“我的”里的另一趟行程。对话跟着行程走，所以一起换。 */
  async function openTrip(id: string) {
    if (id === tripId && state.trip) return
    forgetTrip()
    tripId = id
    persistence.set('bl-v2-trip', id)
    await refresh()
  }
  async function tripDeletionPreview(id: string) {
    return request<TripDeletionPreview>(`/trips/${id}/deletion-preview`)
  }
  async function deleteTrip(id: string, expectedVersion: string) {
    await request(`/trips/${id}?${new URLSearchParams({ expected_version: expectedVersion })}`, 'DELETE')
    for (const key of Object.keys(state.dismissedNoteTimings)) {
      if (key.startsWith(`${id}:`)) delete state.dismissedNoteTimings[key]
    }
    if (id === tripId) forgetTrip()
  }
  async function listTravelerNotes(): Promise<TravelerNote[]> {
    if (!tripId) return []
    const response = await request<{ notes: TravelerNote[] } | TravelerNote[]>(`/trips/${tripId}/traveler-notes`)
    return Array.isArray(response) ? response : response.notes
  }
  async function addTravelerNote(text: string): Promise<TravelerNote> {
    await ensureTrip()
    return request<TravelerNote>(`/trips/${tripId}/traveler-notes`, 'POST', { text })
  }
  async function deleteTravelerNote(noteId: string) {
    if (!tripId) return
    await request(`/trips/${tripId}/traveler-notes/${noteId}`, 'DELETE')
    state.removedTravelerNotes.push(noteId)
  }
  async function accountDeletionPreview(currentPassword: string) {
    return request<AccountDeletionPreview>('/auth/me/deletion-preview', 'POST', { current_password: currentPassword })
  }
  async function deleteAccount(confirmationToken: string) {
    await request('/auth/me', 'DELETE', { confirmation_token: confirmationToken })
    forgetTrip()
    setAccount(null)
  }
  async function newTrip() {
    forgetTrip()
    await ensureTrip()
  }
  return {
    state,
    request,
    refresh,
    ensureTrip,
    run,
    basketWrite,
    basketAutosave,
    markBasketUnsaved,
    basketDraft,
    adjustStop,
    confirmInterests,
    saveRequirements,
    hotelOptions,
    saveOvernight,
    recordExpense,
    budgetSummary,
    startJob,
    refreshJobTrip,
    factsResumeAction,
    resumeAfterFacts,
    loadJob,
    cancelJob,
    loadCandidate,
    loadItineraryView,
    noItineraryState,
    confirmCandidate,
    loadItinerary,
    lifecycle,
    recordProgress,
    setMapLocation,
    forgetTrip,
    boot,
    loadAccount,
    register,
    loadAuthOptions,
    resendVerification,
    verifyEmail,
    login,
    logout,
    forgotPassword,
    resetPassword,
    changePassword,
    listTrips,
    openTrip,
    newTrip,
    tripDeletionPreview,
    deleteTrip,
    listTravelerNotes,
    addTravelerNote,
    deleteTravelerNote,
    accountDeletionPreview,
    deleteAccount,
    loadConversation,
    sendAssistant,
    acceptProposal,
    answerQuestion,
    transcribe,
  }
}
export const travel = createTravelStore()
