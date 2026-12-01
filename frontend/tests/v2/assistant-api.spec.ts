import { test, expect } from '@playwright/test'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { fieldChange } from '../../src/v2/requirements'
import { messageBody, previewId } from '../../src/v2/assistant'
import { encodeWav } from '../../src/v2/wav'
import type { CatalogItem, Json } from '../../src/v2/types'

async function setup() {
  const persistence = safeStorage(() => {
    throw new Error('isolated test')
  })
  persistence.set('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  const travel = createTravelStore(
    (async (url, init) =>
      fetch(new URL(String(url), 'http://127.0.0.1:8127'), init)) as typeof fetch,
    persistence,
  )
  await travel.ensureTrip()
  const park = (
    await travel.request<{ items: CatalogItem[] }>('/catalog?type=place&q=清明')
  ).items.find((item) => item.title === '清明上河园')!
  expect(park).toBeTruthy()
  const page_context = { route: `/item/${park.item_id}`, item_id: park.item_id, date: '2026-10-27' }
  const send = (text: string) => travel.sendAssistant({ text, channel: 'text', page_context })
  return { travel, park, send }
}

test('scripted Workflow answers dated detail queries and persists two independent conditions', async () => {
  const { travel, park, send } = await setup()
  const detail = await travel.request(`/catalog/${park.item_id}?date=2026-10-27`)
  expect(detail.opening.items.length).toBeGreaterThan(0)
  const response = await send('2026-10-27 开放时间')
  expect(response?.stop_reason).toBe('final')
  expect(response?.display_text).toContain('清明上河园 2026-10-27 开放时间：\n')
  expect(response?.visible_answer).toBe(response?.display_text)
  const conversation = travel.state.conversationId
  const saved = await send('两个人，坐公交')
  expect(saved?.outcome_lines.filter((line) => line.kind === 'saved')).toHaveLength(2)
  expect(saved?.visible_answer).toBeNull()
  expect(messageBody(travel.state.messages.at(-1)!)).toBe('')
  expect(travel.state.conversationId).toBe(conversation)
  expect(travel.state.requirements?.fields.party.value).toMatchObject({ size: 2 })
  expect(travel.state.requirements?.fields.transport_modes.value).toEqual(['transit'])
  const history = await travel.request(`/assistant/conversations/${conversation}`)
  expect(history.messages.filter((message: Json) => message.role === 'user')).toHaveLength(2)
  const messages = [...travel.state.messages]
  travel.state.messages = []
  await travel.loadConversation()
  expect(travel.state.messages.map(messageBody)).toEqual(messages.map(messageBody))
  expect(travel.state.messages.at(-1)?.outcome_lines).toEqual(saved?.outcome_lines)
})

test('spoken backup adoption immediately refreshes basket and interest snapshot', async () => {
  const { travel, park, send } = await setup()
  const other = (await travel.request<{ items: CatalogItem[] }>('/catalog?type=place&q=开封府'))
    .items[0]
  await travel.basketWrite(park.item_id, { priority: 'must' })
  await travel.basketWrite(other.item_id, { priority: 'backup' })
  await travel.confirmInterests()
  const snapshot = travel.state.snapshot!.snapshot_id,
    revision = travel.state.trip!.basket_revision
  const response = await send('把候补改为想去')
  expect(response?.proposals).toHaveLength(0)
  expect(travel.state.trip?.basket_revision).toBe(revision + 1)
  expect(travel.state.snapshot?.snapshot_id).not.toBe(snapshot)
  expect(travel.state.trip?.basket.play.want.some((item) => item.item_id === other.item_id)).toBe(
    true,
  )
  expect(
    travel.state.snapshot?.entries.find((item) => item.item_id === other.item_id)?.priority,
  ).toBe('want')
})

test('spoken add and remove persist their basket links and refresh the store', async () => {
  const { travel, park, send } = await setup()
  const added = await send('把清明上河园加入想去')
  expect(added?.proposals).toEqual([])
  expect(added?.outcome_lines).toContainEqual({
    kind: 'saved', text: '已把「清明上河园」加入想去', action: 'view_basket',
  })
  expect(travel.state.trip?.basket.play.want.map((item) => item.item_id)).toEqual([park.item_id])
  expect(travel.state.snapshot?.entries.map((item) => item.item_id)).toEqual([park.item_id])

  const removed = await send('把清明上河园从素材篮移除')
  expect(removed?.proposals).toEqual([])
  expect(removed?.outcome_lines).toContainEqual({
    kind: 'saved', text: '已从素材篮移除「清明上河园」', action: 'view_basket',
  })
  expect(travel.state.trip?.basket.play.want).toEqual([])
  expect(travel.state.snapshot?.entries).toEqual([])
  travel.state.messages = []
  await travel.loadConversation()
  expect(travel.state.messages.filter((message) =>
    message.outcome_lines?.some((line) => line.action === 'view_basket'),
  )).toHaveLength(2)
})

test('ambiguous budget becomes a current question; typed card saves the requested scope', async () => {
  const { travel, send } = await setup()
  const response = await send('预算三百元')
  expect(response?.questions).toHaveLength(1)
  const question = travel.state.questions[0]
  expect(question.card.prefill.amount_minor).toBe(30000)
  expect(question.card.missing_parts).toEqual(['per', 'period'])
  expect(question.card.prefill.mode).toBe('total')
  const result = await travel.answerQuestion(question.question_id, [
    {
      field: 'budget',
      state: 'value',
      strength: 'soft',
      value: { ...question.card.prefill, per: 'group', period: 'trip', mode: 'total' },
    },
  ])
  expect(result.rejected).toEqual([])
  expect(result.next_question).toMatchObject({ fields: ['dates', 'party'], card: { title: '先定时间和人数' } })
  expect(travel.state.questions).toEqual([result.next_question])
  expect(travel.state.questions[0].question_id).not.toBe(question.question_id)
  expect(travel.state.requirements?.fields.budget.value).toMatchObject({
    amount_minor: 30000,
    per: 'group',
    period: 'trip',
    mode: 'total',
  })
})

test('agreement returns a preview reference without creating a formal itinerary', async () => {
  const { travel, park, send } = await setup()
  await travel.basketWrite(park.item_id, { priority: 'want' })
  await travel.confirmInterests()
  const detail = await travel.request(`/catalog/${park.item_id}?date=2026-10-27`)
  const endpoint = { place_id: detail.place_id, label: park.title, coordinate_system: 'unknown' }
  const values = {
    dates: { start_date: '2026-10-27', end_date: '2026-10-27' },
    day_windows: { default: { start: '09:00', end: '21:00' } },
    start_point: endpoint,
    end_point: endpoint,
    party: { size: 2 },
    transport_modes: ['walk'],
    visit_durations: { [park.item_id]: { minutes: 240 } },
  }
  await travel.saveRequirements([
    ...Object.entries(values).map(([name, value]) =>
      fieldChange(name, { state: 'value', value, strength: null }),
    ),
    ...['budget', 'meal_authorizations'].map((name) =>
      fieldChange(name, { state: 'unlimited', value: null, strength: null }),
    ),
  ])
  const job = await travel.startJob()
  await expect
    .poll(async () => (await travel.loadJob(job.job_id)).status, { timeout: 30000 })
    .toBe('succeeded')
  expect(travel.state.job?.business_result).toBe('feasible')
  const response = await send('可以')
  expect(previewId(response!)).toBe(travel.state.job?.result_ref?.candidate_id)
  expect(travel.state.trip?.current_itinerary_version_id).toBeNull()
  expect(response?.outcome_lines.some((line) => line.kind === 'confirmation_required')).toBe(true)
})

test('offline speech reports unconfigured and does not create a conversation', async () => {
  const { travel } = await setup()
  await expect(
    travel.transcribe(
      new Blob([encodeWav([new Float32Array(16000)], 16000)], { type: 'audio/wav' }),
    ),
  ).rejects.toMatchObject({ code: 'speech_not_configured', status: 503 })
  expect(travel.state.conversationId).toBeNull()
})
