import { test, expect, type Locator, type Page, type TestInfo } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
async function ready(page: Page) {
  await page.goto('/')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
}
async function api(page: Page, endpoint: string, method = 'GET', data?: unknown) {
  const owner = (await page.evaluate(() => localStorage.getItem('bl-v2-owner')))!
  const response = await page.request.fetch(`/api/v2${endpoint}`, {
    method,
    headers: { 'X-BL-Owner': owner },
    data,
  })
  expect(response.ok(), await response.text()).toBe(true)
  return response.json()
}
async function tripId(page: Page) {
  return (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
}
async function park(page: Page) {
  return (await api(page, '/catalog?type=place&q=清明')).items.find(
    (item: any) => item.title === '清明上河园',
  )
}
async function open(page: Page) {
  await page
    .locator(
      page.viewportSize()!.width <= 768 ? '.v2-mobile-chat-entry' : '.xiaobianliang-launcher',
    )
    .click()
  await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  await expect(page.getByLabel('给小汴梁的消息')).toBeEnabled()
  return page.locator('.v2-chat')
}
async function send(page: Page, text: string) {
  await page.getByLabel('给小汴梁的消息').fill(text)
  const pending = page.waitForResponse(
    (response) =>
      response.url().endsWith('/assistant/messages') && response.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '发送', exact: true }).click()
  const response = await pending
  expect(response.ok(), await response.text()).toBe(true)
  await expect(page.getByLabel('给小汴梁的消息')).toBeEnabled()
  return response.json()
}
async function expectSingleOutcomes(chat: Locator, lines: { text: string }[]) {
  const message = chat.locator('.v2-chat-assistant').last()
  for (const line of lines)
    expect((await message.textContent())!.split(line.text)).toHaveLength(2)
}
async function close(page: Page) {
  await page
    .getByRole('button', { name: page.viewportSize()!.width <= 768 ? '返回页面' : '关闭对话' })
    .click()
}
async function screenshot(page: Page, info: TestInfo) {
  const directory = path.resolve('test-results/v2-screens')
  await mkdir(directory, { recursive: true })
  await page.screenshot({
    path: path.join(directory, `${info.project.name}-assistant-chat.png`),
    fullPage: false,
  })
}
async function backup(page: Page) {
  const garden = await park(page),
    other = (await api(page, '/catalog?type=place&q=开封府')).items[0]
  const id = await tripId(page)
  let trip = await api(page, `/trips/${id}`)
  for (const [item, priority] of [
    [garden, 'must'],
    [other, 'backup'],
  ] as const)
    trip = await api(page, `/trips/${id}/basket/items/${item.item_id}`, 'PUT', {
      priority,
      expected_revision: trip.basket_revision,
    })
  const confirmed = await api(page, `/trips/${id}/interests/confirm`, 'POST', {
    expected_revision: trip.basket_revision,
  })
  await page.reload()
  return { id, garden, other, snapshot: confirmed.snapshot.snapshot_id }
}

test('detail context asks dated opening hours and preserves visible_answer verbatim', async ({
  page,
}, info) => {
  await ready(page)
  const garden = await park(page)
  await page.goto(`/item/${garden.item_id}`)
  await page.getByLabel('查看日期').fill('2026-10-27')
  await expect(page.getByRole('heading', { name: '2026-10-27 开放时间' })).toBeVisible()
  const chat = await open(page)
  const request = page.waitForRequest((request) => request.url().endsWith('/assistant/messages'))
  const result = await send(page, '2026-10-27 开放时间')
  const body = (await request).postDataJSON()
  expect(body).toMatchObject({
    trip_id: await tripId(page),
    page_context: { route: `/item/${garden.item_id}`, item_id: garden.item_id, date: '2026-10-27' },
  })
  expect(body).not.toHaveProperty('conversation_id')
  expect(await chat.locator('.v2-chat-assistant .v2-chat-text').last().textContent()).toBe(
    result.visible_answer,
  )
  await expectSingleOutcomes(chat, result.outcome_lines)
  await expect(chat).toContainText('清明上河园 2026-10-27 开放时间：')
  await screenshot(page, info)
})

test('one sentence saves party and transport once; conditions survive refresh', async ({
  page,
}) => {
  await ready(page)
  const chat = await open(page)
  let writes = 0
  page.on('request', (request) => {
    if (request.url().endsWith('/assistant/messages') && request.method() === 'POST') writes++
  })
  await page.getByLabel('给小汴梁的消息').fill('两个人，坐公交')
  const pending = page.waitForResponse((response) => response.url().endsWith('/assistant/messages'))
  await page
    .getByRole('button', { name: '发送', exact: true })
    .evaluate((button: HTMLButtonElement) => {
      button.click()
      button.click()
    })
  await expect(chat.locator('[data-kind="saved"]')).toHaveCount(2)
  await expect(chat.locator('[data-kind="saved"] small')).toHaveText(['已保存', '已保存'])
  const result = await (await pending).json()
  expect(result.visible_answer).toBeNull()
  await expect(chat.locator('.v2-chat-assistant .v2-chat-text')).toHaveCount(0)
  await expectSingleOutcomes(chat, result.outcome_lines)
  expect(writes).toBe(1)
  await close(page)
  await page.reload()
  const restoredChat = await open(page)
  await expect(restoredChat.locator('[data-kind="saved"]')).toHaveCount(2)
  await expect(restoredChat.locator('.v2-chat-assistant .v2-chat-text')).toHaveCount(0)
  await expectSingleOutcomes(restoredChat, result.outcome_lines)
  await close(page)
  await page.goto('/trip/requirements')
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('2')
  await expect(page.getByLabel('公交', { exact: true })).toBeChecked()
  await page.reload()
  await expect(page.getByLabel('公交', { exact: true })).toBeChecked()
})

test('backup proposal acceptance refreshes basket and interest snapshot', async ({ page }) => {
  await ready(page)
  const { id, other, snapshot } = await backup(page)
  const chat = await open(page)
  const result = await send(page, '把候补改为想去')
  expect(result.visible_answer).toBeNull()
  await expect(chat.locator('.v2-chat-assistant .v2-chat-text')).toHaveCount(0)
  await expectSingleOutcomes(chat, result.outcome_lines)
  const card = chat.getByTestId('assistant-proposal')
  await expect(card).toContainText(other.title)
  expect((await api(page, `/trips/${id}`)).current_interest_snapshot.snapshot_id).toBe(snapshot)
  await card.getByRole('button', { name: '接受', exact: true }).click()
  await expect(card).toHaveCount(0)
  await expect
    .poll(async () => (await api(page, `/trips/${id}`)).current_interest_snapshot.snapshot_id)
    .not.toBe(snapshot)
  await close(page)
  await page.goto('/basket')
  await expect(page.getByLabel(`${other.title}档位`)).toHaveValue('want')
})

test('ambiguous budget asks for scope and saves the typed question answer', async ({ page }) => {
  await ready(page)
  const chat = await open(page)
  await send(page, '预算三百元')
  const question = chat.getByTestId('assistant-question')
  await expect(question).toContainText('预算口径待确认')
  await expect(question.getByLabel('预算金额（元）')).toHaveValue('300')
  await question.getByLabel('人数口径').selectOption('group')
  await question.getByLabel('日期口径').selectOption('trip')
  await question.getByLabel('金额口径').selectOption('total')
  const answer = page.waitForRequest((request) =>
    /\/questions\/[^/]+\/answers$/.test(request.url()),
  )
  await question.getByRole('button', { name: '保存答案' }).click()
  expect((await answer).postDataJSON()).toMatchObject({
    expected_revision: 0,
    answers: [
      {
        field: 'budget',
        state: 'value',
        value: { amount_minor: 30000, per: 'group', period: 'trip', mode: 'total' },
      },
    ],
  })
  await expect(question).toHaveCount(0)
  await close(page)
  await page.goto('/trip/requirements')
  await expect(page.getByLabel('预算金额', { exact: true })).toHaveValue('300')
  const saved = await api(page, `/trips/${await tripId(page)}/requirements`)
  expect(saved.fields.budget.value).toMatchObject({ per: 'group', period: 'trip', mode: 'total' })
})

test('agreement with a confirmable candidate only links to the F1 preview', async ({ page }) => {
  await ready(page)
  const garden = await park(page),
    id = await tripId(page)
  const trip = await api(page, `/trips/${id}`)
  const basket = await api(page, `/trips/${id}/basket/items/${garden.item_id}`, 'PUT', {
    priority: 'want',
    expected_revision: trip.basket_revision,
  })
  await api(page, `/trips/${id}/interests/confirm`, 'POST', {
    expected_revision: basket.basket_revision,
  })
  const detail = await api(page, `/catalog/${garden.item_id}?date=2026-10-27`)
  const endpoint = { place_id: detail.place_id, label: garden.title, coordinate_system: 'unknown' }
  const values = {
    dates: { start_date: '2026-10-27', end_date: '2026-10-27' },
    day_windows: { default: { start: '09:00', end: '21:00' } },
    start_point: endpoint,
    end_point: endpoint,
    party: { size: 2 },
    transport_modes: ['walk'],
    visit_durations: { [garden.item_id]: { minutes: 240 } },
  }
  await api(page, `/trips/${id}/requirements`, 'PATCH', {
    expected_revision: 0,
    changes: [
      ...Object.entries(values).map(([field, value]) => ({
        field,
        state: 'value',
        value,
        provenance: { channel: 'text' },
      })),
      ...['budget', 'meal_authorizations'].map((field) => ({
        field,
        state: 'unlimited',
        provenance: { channel: 'text' },
      })),
    ],
  })
  const { job } = await api(page, `/trips/${id}/planning-jobs`, 'POST', {
    kind: 'initial',
    idempotency_key: crypto.randomUUID(),
  })
  await expect
    .poll(async () => (await api(page, `/planning-jobs/${job.job_id}`)).business_result, {
      timeout: 30000,
    })
    .toBe('feasible')
  await page.reload()
  const chat = await open(page)
  let confirmations = 0
  page.on('request', (request) => {
    if (request.url().endsWith('/itinerary/confirm')) confirmations++
  })
  await send(page, '可以')
  await expect(chat.getByRole('button', { name: '确认这个方案' })).toHaveCount(0)
  const link = chat.getByRole('link', { name: '去预览方案 →' })
  await expect(link).toBeVisible()
  await expect(chat.getByTestId('assistant-job')).toBeVisible()
  expect((await api(page, `/trips/${id}`)).current_itinerary_version_id).toBeNull()
  expect(confirmations).toBe(0)
  await link.click()
  await expect(page).toHaveURL(/\/trip\/candidates\//)
  await expect(page.getByRole('button', { name: '确认这个方案' })).toBeVisible()
})

test('mobile full screen chat keeps composer visible with no horizontal scroll up to 768px', async ({
  page,
}) => {
  for (const width of [390, 761, 768]) {
    await page.setViewportSize({ width, height: 844 })
    await ready(page)
    await open(page)
    await expect(page).toHaveURL(/\/assistant$/)
    await expect(page.locator('.xiaobianliang-launcher')).toBeHidden()
    await expect(page.locator('.site-header')).toBeHidden()
    await expect(page.getByLabel('给小汴梁的消息')).toBeInViewport()
    const metrics = await page.locator('.v2-chat').evaluate((chat) => {
      const bounds = chat.getBoundingClientRect()
      return {
        x: bounds.x,
        top: bounds.y,
        right: bounds.right,
        bottom: bounds.bottom,
        overflow: document.documentElement.scrollWidth > innerWidth,
      }
    })
    expect(metrics).toMatchObject({ x: 0, top: 0, overflow: false })
    expect(metrics.right).toBe(width)
    expect(metrics.bottom).toBeLessThanOrEqual(844)
    await close(page)
  }
})

test('dismiss is local, stale acceptance refreshes and premise failures explain why', async ({
  page,
}) => {
  await ready(page)
  const { id, garden } = await backup(page)
  const chat = await open(page)
  await send(page, '把候补改为想去')
  let writes = 0
  page.on('request', (request) => {
    if (request.url().includes('/proposals/') && request.method() === 'POST') writes++
  })
  await chat.getByRole('button', { name: '不用了' }).click()
  await expect(chat.getByTestId('assistant-proposal')).toHaveCount(0)
  expect(writes).toBe(0)
  await close(page)
  await page.reload()
  await open(page)
  await send(page, '把候补改为想去')
  const trip = await api(page, `/trips/${id}`)
  await api(page, `/trips/${id}/basket/items/${garden.item_id}`, 'PUT', {
    priority: 'must',
    note: '在其他页面更新',
    expected_revision: trip.basket_revision,
  })
  await chat.getByRole('button', { name: '接受', exact: true }).first().click()
  await expect(
    chat.getByText('内容已变化，请重新让小汴梁核对', { exact: true }).first(),
  ).toBeVisible()
  await page.route('**/proposals/*/confirm', (route) =>
    route.fulfill({ status: 409, json: { detail: 'premise_not_satisfied' } }),
  )
  await chat.getByRole('button', { name: '接受', exact: true }).first().click()
  await expect(chat.getByRole('alert')).toContainText('提议的前提尚未成立或资料不足')
})

test('model failure retries with a new event; identity switch clears conversation', async ({
  page,
}) => {
  await ready(page)
  const chat = await open(page)
  const events: string[] = []
  page.on('request', (request) => {
    if (request.url().endsWith('/assistant/messages')) events.push(request.postDataJSON().event_id)
  })
  await send(page, '测试模型不可用')
  await expect(chat.getByText('小汴梁暂时不可用，可以先用页面操作', { exact: true })).toBeVisible()
  await chat.getByRole('button', { name: '重试', exact: true }).last().click()
  await expect.poll(() => events.length).toBe(2)
  expect(events[0]).not.toBe(events[1])
  await expect(page.getByLabel('给小汴梁的消息')).toBeEnabled()
  await close(page)
  await page.goto('/me')
  await page.getByRole('button', { name: '换一个身份' }).click()
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-conversation'))).toBeNull()
})

test('microphone permission denial disables the recorder with an explanation', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: async () => {
          throw new DOMException('denied', 'NotAllowedError')
        },
      },
    })
  })
  await ready(page)
  const chat = await open(page)
  await chat.getByRole('button', { name: '开始录音' }).click()
  await expect(chat.getByRole('button', { name: '开始录音' })).toBeDisabled()
  await expect(chat).toContainText('麦克风权限未开启，请输入文字')
})

test('recording uploads WAV then fills editable text without sending it', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }) },
    })
    class Recorder {
      state = 'inactive'
      mimeType = 'audio/webm'
      onstop: any
      ondataavailable: any
      start() {
        this.state = 'recording'
      }
      stop() {
        this.state = 'inactive'
        this.ondataavailable({ data: new Blob(['recorded']) })
        void this.onstop()
      }
    }
    class Decoder {
      async decodeAudioData() {
        return {
          sampleRate: 48000,
          numberOfChannels: 2,
          getChannelData: () => new Float32Array(48000),
        }
      }
      async close() {}
    }
    Object.defineProperty(window, 'MediaRecorder', { value: Recorder })
    Object.defineProperty(window, 'AudioContext', { value: Decoder })
  })
  let uploads = 0,
    messages = 0
  await page.route('**/api/v2/speech/transcriptions', async (route) => {
    uploads++
    expect(route.request().headers()['content-type']).toContain('multipart/form-data')
    const data = route.request().postDataBuffer()!
    const start = data.indexOf(Buffer.from('RIFF'))
    expect(start).toBeGreaterThan(0)
    expect(data.readUInt32LE(start + 24)).toBe(16000)
    expect(data.readUInt16LE(start + 22)).toBe(1)
    expect(data.readUInt16LE(start + 34)).toBe(16)
    await route.fulfill({ json: { text: '两个人，坐公交' } })
  })
  page.on('request', (request) => {
    if (request.url().endsWith('/assistant/messages')) messages++
  })
  await ready(page)
  const chat = await open(page)
  await chat.getByRole('button', { name: '开始录音' }).click()
  await expect(chat).toContainText('录音中')
  await chat.getByRole('button', { name: '停止录音' }).click()
  await expect(page.getByLabel('给小汴梁的消息')).toHaveValue('两个人，坐公交')
  expect(uploads).toBe(1)
  expect(messages).toBe(0)
  await page.getByLabel('给小汴梁的消息').fill('我想再改一下')
  await page.route('**/api/v2/speech/transcriptions', (route) =>
    route.fulfill({ status: 503, json: { detail: 'speech_not_configured' } }),
  )
  await chat.getByRole('button', { name: '开始录音' }).click()
  await chat.getByRole('button', { name: '停止录音' }).click()
  await expect(chat.getByRole('alert')).toContainText('语音识别未配置')
  expect(messages).toBe(0)
})
