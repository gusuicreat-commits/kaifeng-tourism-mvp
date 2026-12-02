import { test, expect } from '@playwright/test'
import { OUTCOME_STYLES, messageBody, previewId, proposalDescription } from '../../src/v2/assistant'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { encodeWav, resampleMono } from '../../src/v2/wav'
import type { AssistantInput, AssistantResponse } from '../../src/v2/types'

const input: AssistantInput = {
  text: '两个人，坐公交',
  channel: 'text',
  page_context: { route: '/item/place:park', item_id: 'place:park', date: '2026-10-27' },
}
function persistence() {
  return safeStorage(() => {
    throw new Error('blocked')
  })
}
function reply(extra = {}) {
  return {
    conversation_id: 'conversation',
    message_id: crypto.randomUUID(),
    display_text: '原样\n显示',
    visible_answer: '原样\n显示',
    outcome_lines: [],
    proposals: [],
    questions: [],
    confirmation_buttons: [],
    job: null,
    candidate: null,
    resume: { pending_question_ids: [], latest_job_status: null },
    stop_reason: 'final',
    ...extra,
  }
}
function harness(
  handler: (url: string, body: any, init: RequestInit) => Response | Promise<Response>,
) {
  const saved = persistence()
  saved.set('bl-v2-trip', 'trip')
  const store = createTravelStore(
    (async (url, init) => {
      if (String(url) === '/api/v2/auth/me') return Response.json(null)
      if (String(url) === '/api/v2/trips/trip')
        return Response.json({
          trip_id: 'trip',
          basket_revision: 7,
          current_interest_snapshot: null,
          latest_job: null,
          current_itinerary_version_id: null,
        })
      if (String(url).endsWith('/requirements'))
        return Response.json({
          revision: 4,
          fields: {},
          open_questions: [],
          missing_key_requirements: [],
        })
      return handler(
        String(url),
        typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body,
        init!,
      )
    }) as typeof fetch,
    saved,
  )
  return { store, saved }
}

test('WAV header describes mono 16 kHz PCM16 with exact RIFF and data lengths', () => {
  const wav = encodeWav([new Float32Array(48000)], 48000),
    view = new DataView(wav)
  const text = (offset: number, length: number) =>
    new TextDecoder().decode(new Uint8Array(wav, offset, length))
  expect(text(0, 4)).toBe('RIFF')
  expect(text(8, 4)).toBe('WAVE')
  expect(text(12, 4)).toBe('fmt ')
  expect(text(36, 4)).toBe('data')
  expect(view.getUint32(4, true)).toBe(wav.byteLength - 8)
  expect(view.getUint32(16, true)).toBe(16)
  expect(view.getUint16(20, true)).toBe(1)
  expect(view.getUint16(22, true)).toBe(1)
  expect(view.getUint32(24, true)).toBe(16000)
  expect(view.getUint32(28, true)).toBe(32000)
  expect(view.getUint16(32, true)).toBe(2)
  expect(view.getUint16(34, true)).toBe(16)
  expect(view.getUint32(40, true)).toBe(32000)
  expect(wav.byteLength).toBe(32044)
})

test('WAV mixes channels, resamples, clips PCM and limits duration to 60 seconds', () => {
  expect([...resampleMono([Float32Array.of(1, 0), Float32Array.of(-1, 0)], 8000)]).toEqual([
    0, 0, 0, 0,
  ])
  const view = new DataView(encodeWav([Float32Array.of(-2, -1, 0, 1, 2, NaN)], 16000))
  expect(Array.from({ length: 6 }, (_, i) => view.getInt16(44 + i * 2, true))).toEqual([
    -32768, -32768, 0, 32767, 32767, 0,
  ])
  expect(encodeWav([new Float32Array(16000 * 61)], 16000).byteLength).toBe(44 + 16000 * 60 * 2)
  expect(() => encodeWav([], 0)).toThrow('invalid_audio')
  expect(() => encodeWav([new Float32Array(1), new Float32Array(2)], 16000)).toThrow(
    'invalid_audio',
  )
  expect(encodeWav([new Float32Array(44100)], 44100).byteLength).toBe(32044)
})

test('replanning shares saved styling and confirmation hints are weak; links only preview', () => {
  expect(Object.values(OUTCOME_STYLES).map((style) => style.label)).toEqual([
    '已保存',
    '已开始重新安排',
    '待你确认',
    '请补充',
    '下一步',
    '未采用',
    '提示',
    '同行情况',
    '同行情况',
    '未记下',
    '帮我安排',
  ])
  expect(OUTCOME_STYLES.arrange_card.className).toBe(OUTCOME_STYLES.question.className)
  expect(new Set(Object.values(OUTCOME_STYLES).map((style) => style.className)).size).toBe(5)
  expect(OUTCOME_STYLES.traveler_note_added.className).toBe(OUTCOME_STYLES.saved.className)
  expect(OUTCOME_STYLES.traveler_note_not_applied.className).toBe(OUTCOME_STYLES.not_applied.className)
  expect(OUTCOME_STYLES.replanning.className).toBe(OUTCOME_STYLES.saved.className)
  expect(OUTCOME_STYLES.next_step.className).toBe(OUTCOME_STYLES.question.className)
  expect(OUTCOME_STYLES.confirmation_required.className).toBe('v2-outcome-hint')
  const response = reply({
    confirmation_buttons: [
      { kind: 'proposal', proposal_id: 'p' },
      { kind: 'candidate', candidate_id: 'preview' },
    ],
  }) as AssistantResponse
  expect(previewId(response)).toBe('preview')
  expect(previewId(null)).toBeNull()
  const first = { proposal_id: 'one', status: 'accepted', payload: {} },
    second = { proposal_id: 'two', status: 'open', payload: {} }
  response.proposals = [first, second] as any
  response.outcome_lines = [
    { kind: 'proposal', text: '第一项' },
    { kind: 'proposal', text: '第二项' },
  ]
  expect(proposalDescription(second as any, response)).toBe('第二项')
})

for (const [name, visible_answer, outcome_lines, expected] of [
  ['answer and receipts', '回答\n原文', [{ kind: 'saved', text: '人数：2 人' }], '回答\n原文'],
  ['hidden answer', null, [{ kind: 'saved', text: '人数：2 人' }], ''],
  ['empty answer', '', [], ''],
  ['no outcomes', '回答\n原文', [], '回答\n原文'],
  ['missing answer with outcomes', undefined, [], ''],
  ['legacy response', null, undefined, '兼容文本\n人数：2 人'],
] as const) {
  test(`assistant body and receipts survive send and history: ${name}`, async () => {
    const response = reply({
      display_text: '兼容文本\n人数：2 人',
      visible_answer,
      outcome_lines,
    })
    const { store } = harness((url) =>
      Response.json(url.endsWith('/messages') ? response : {
        messages: [
          { message_id: 'user', role: 'user', content: input.text },
          { message_id: response.message_id, role: 'assistant', content: response.display_text,
            visible_answer, outcome_lines },
        ],
      }),
    )
    await store.sendAssistant(input)
    const sent = { ...store.state.messages[1] }
    expect(messageBody(sent)).toBe(expected)
    expect(sent.outcome_lines).toEqual(outcome_lines)
    store.state.messages = []
    await store.loadConversation()
    expect(messageBody(store.state.messages[0])).toBe(input.text)
    expect(store.state.messages[1]).toEqual({
      id: sent.id,
      role: sent.role,
      text: sent.text,
      visible_answer: sent.visible_answer,
      outcome_lines: sent.outcome_lines,
    })
    expect(messageBody(store.state.messages[1])).toBe(expected)
  })
}

test('double send creates one event; later sends and retries get new UUIDs and reuse conversation', async () => {
  const calls: any[] = []
  let release: () => void = () => {}
  const pending = new Promise<void>((resolve) => {
    release = resolve
  })
  const { store, saved } = harness(async (_url, body) => {
    calls.push(body)
    if (calls.length === 1) await pending
    return Response.json(reply({ stop_reason: calls.length === 1 ? 'model_error' : 'final' }))
  })
  const first = store.sendAssistant(input)
  const duplicate = store.sendAssistant(input)
  expect(store.state.assistantSending).toBe(true)
  await expect.poll(() => calls.length).toBe(1)
  release()
  await Promise.all([first, duplicate])
  expect(calls[0]).not.toHaveProperty('conversation_id')
  expect(calls[0]).toMatchObject({ trip_id: 'trip', page_context: input.page_context })
  expect(store.state.messages[1].text).toBe('原样\n显示')
  expect(store.state.messages[1].retry).toEqual(input)
  expect(store.state.messages[1].unavailable).toBe(true)
  await store.sendAssistant(store.state.messages[1].retry!)
  expect(calls).toHaveLength(2)
  expect(calls[1].conversation_id).toBe('conversation')
  for (const call of calls)
    expect(call.event_id).toMatch(/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/)
  expect(calls[0].event_id).not.toBe(calls[1].event_id)
  expect(saved.get('bl-v2-conversation')).toBe('conversation')
  store.forgetTrip()
  expect(saved.get('bl-v2-conversation')).toBeNull()
  expect(store.state.messages).toEqual([])
  expect(store.state.conversationId).toBeNull()
})

test('model 503 preserves a retry and displays the fallback message', async () => {
  const calls: any[] = []
  const { store } = harness((_url, body) => {
    calls.push(body)
    return calls.length === 1
      ? Response.json({ detail: 'model_error' }, { status: 503 })
      : Response.json(reply())
  })
  await store.sendAssistant(input)
  expect(store.state.assistantError).toBe('小汴梁暂时不可用，可以先用页面操作')
  expect(store.state.assistantRetry).toEqual({ ...input, event_id: calls[0].event_id })
  expect(store.state.busy).toBe(false)
  await store.sendAssistant(store.state.assistantRetry!)
  expect(calls).toHaveLength(2)
  expect(calls[1]).toEqual(calls[0])
  expect(store.state.messages.filter((message) => message.role === 'user')).toHaveLength(1)
})

test('proposal uses current store versions; stale proposals refresh once and never replay writes', async () => {
  const calls: any[] = []
  const { store } = harness((_url, body) => {
    calls.push(body)
    return Response.json({ detail: 'proposal_stale' }, { status: 409 })
  })
  await store.ensureTrip()
  await store.run(() => store.acceptProposal('proposal'))
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatchObject({
    expected_basket_revision: 7,
    expected_interest_snapshot_id: null,
    expected_requirement_revision: 4,
  })
  expect(calls[0].idempotency_key).toBeTruthy()
  expect(store.state.error).toBe('内容已变化，请重新让小汴梁核对')
  expect(store.state.notice).toBe('内容已变化，请重新让小汴梁核对')
})

test('question submits typed answers with the latest revision and retains rejection details', async () => {
  const { store } = harness((url, body) => {
    expect(url).toBe('/api/v2/questions/question/answers')
    expect(body.expected_revision).toBe(4)
    expect(body.answers).toEqual([{ field: 'party', state: 'value', value: { size: 2 } }])
    return Response.json({
      applied: [{ field: 'party' }],
      rejected: [{ field: 'transport_modes', reason: 'invalid_value' }],
    })
  })
  await store.ensureTrip()
  const result = await store.answerQuestion('question', [
    { field: 'party', state: 'value', value: { size: 2 } },
  ])
  expect(result.rejected[0].reason).toBe('invalid_value')
  expect(store.state.notice).toContain('部分条件已保存')
})

test('speech uploads multipart WAV with owner, never sets JSON content type or sends a chat message', async () => {
  const { store } = harness(async (url, body: FormData, init) => {
    expect(url).toBe('/api/v2/speech/transcriptions')
    expect(init.headers).not.toHaveProperty('Content-Type')
    expect(init.headers).toHaveProperty('X-BL-CSRF', '1')
    expect(init.headers).not.toHaveProperty('X-BL-Owner')
    const file = body.get('file') as File
    expect(file.name).toBe('recording.wav')
    expect(file.type).toBe('audio/wav')
    expect(file.size).toBe(32044)
    return Response.json({ text: '两个人坐公交' })
  })
  const result = await store.transcribe(
    new Blob([encodeWav([new Float32Array(16000)], 16000)], { type: 'audio/wav' }),
  )
  expect(result.text).toBe('两个人坐公交')
  expect(store.state.messages).toEqual([])
})
