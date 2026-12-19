import { test, expect, type Locator, type Page, type TestInfo } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { mockEndpoints, selectEndpoint, station } from './endpoint-helpers'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-10-27T08:00:00+08:00'))
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})
async function ready(page: Page) {
  await page.goto('/trip/requirements')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
}
async function api(page: Page, endpoint: string, method = 'GET', data?: unknown) {
  const owner = (await page.evaluate(() => localStorage.getItem('bl-v2-test-owner')))!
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
// 素材篮为空时说“帮我安排”会改走「帮我安排」卡（SM4）；要测详细模式的缺项卡，先放一个想去。
async function wantGarden(page: Page) {
  const id = await tripId(page)
  const trip = await api(page, `/trips/${id}`)
  await api(page, `/trips/${id}/basket/items/${(await park(page)).item_id}`, 'PUT', {
    priority: 'want', expected_revision: trip.basket_revision,
  })
}
async function open(page: Page) {
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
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

test('DR6 shows and deletes pending time next to daily windows', async ({ page }) => {
  await ready(page)
  await open(page)
  const receipt = await send(page, '2031年11月20日下午自己逛')
  expect(receipt.display_text).toContain('已记下 11月20日下午自己安排，填好出行日期后生效')
  await close(page)
  const windows = page.locator('#day_windows')
  const pending = windows.getByText('待生效：11月20日下午自己安排', { exact: true })
  await expect(pending).toBeVisible()
  const deletion = page.waitForResponse((response) =>
    response.url().endsWith('/requirements') && response.request().method() === 'PATCH',
  )
  await windows.getByRole('button', { name: '删除11月20日下午的待生效时间' }).click()
  const response = await deletion
  expect(response.ok(), await response.text()).toBe(true)
  expect(response.request().postDataJSON()).toMatchObject({ changes: [], remove_pending_free_periods: ['2031-11-20'] })
  expect((await response.json()).fields.dates.state).toBe('unset')
  await expect(pending).toHaveCount(0)
  await page.reload()
  await expect(windows.getByRole('button', { name: '调整' })).toBeVisible()
  await expect(pending).toHaveCount(0)
})

async function screenshot(page: Page, info: TestInfo) {
  const directory = path.resolve('test-results/v2-screens')
  await mkdir(directory, { recursive: true })
  await page.screenshot({
    path: path.join(directory, `${info.project.name}-assistant-chat.png`),
    fullPage: false,
  })
}
async function expectDirectQuestion(chat: Locator) {
  const cards = chat.getByTestId('assistant-question')
  await expect(cards).toHaveCount(1)
  for (const card of await cards.all()) {
    expect(await card.innerText()).not.toMatch(/填写要求|未设置|明确填写/)
    await expect(card.getByRole('combobox', { name: /设置\s*$/ })).toHaveCount(0)
    expect(await card.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
  }
}
async function captureQuestion(card: Locator, info: TestInfo, group: string) {
  const directory = 'test-results/v2-screens'
  await mkdir(directory, { recursive: true })
  await card.screenshot({ path: `${directory}/f7-${info.project.name}-${group}.png` })
}
test('network retry replays the message even when the first response never reached the browser', async ({ page }) => {
  await ready(page)
  const chat = await open(page)
  const requests: { event_id: string }[] = []
  const replies: { conversation_id: string; message_id: string }[] = []
  await page.route('**/api/v2/assistant/messages', async (route) => {
    requests.push(route.request().postDataJSON())
    const response = await route.fetch()
    expect(response.ok(), await response.text()).toBe(true)
    replies.push(await response.json())
    if (requests.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })

  await page.getByLabel('给小汴梁的消息').fill('你好，小汴梁')
  await chat.getByRole('button', { name: '发送', exact: true }).click()
  const retry = chat.getByRole('button', { name: '重试', exact: true })
  await expect(retry).toBeEnabled()
  const replay = page.waitForResponse((response) => response.url().endsWith('/assistant/messages'))
  await retry.click()
  expect((await replay).ok()).toBe(true)
  expect(requests).toHaveLength(2)
  expect(requests[0].event_id).toBeTruthy()
  expect(requests[1].event_id).toBe(requests[0].event_id)
  expect(replies[1].message_id).toBe(replies[0].message_id)
  await expect(chat.locator('.v2-chat-user')).toHaveCount(1)
  await expect(chat.locator('.v2-chat-assistant')).toHaveCount(1)
  const conversation = await api(page, `/assistant/conversations/${replies[0].conversation_id}`)
  expect(conversation.messages.filter((message: { role: string }) => message.role === 'user')).toHaveLength(1)
})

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

test('spoken add and remove refresh the basket and link directly to it', async ({ page }) => {
  await ready(page)
  const chat = await open(page)
  const result = await send(page, '把清明上河园加入想去')
  expect(result.visible_answer).toBeNull()
  await expectSingleOutcomes(chat, result.outcome_lines)
  await expect(chat.getByText('已把「清明上河园」加入想去', { exact: true })).toBeVisible()
  await expect(chat.getByRole('button', { name: '接受', exact: true })).toHaveCount(0)
  await chat.getByRole('link', { name: '去素材篮看看 →' }).click()
  await expect(page).toHaveURL(/\/basket$/)
  await expect(chat).toHaveCount(0)
  await expect(page.getByRole('link', { name: '旅行素材篮（1 项）' })).toBeVisible()
  await expect(page.getByLabel('清明上河园优先级')).toHaveValue('want')

  await open(page)
  await send(page, '把清明上河园从素材篮移除')
  const reply = chat.locator('.v2-chat-assistant').last()
  await expect(reply.getByText('已从素材篮移除「清明上河园」', { exact: true })).toBeVisible()
  await expect(chat.getByRole('button', { name: '接受', exact: true })).toHaveCount(0)
  await reply.getByRole('link', { name: '去素材篮看看 →' }).click()
  await expect(chat).toHaveCount(0)
  await expect(page.getByRole('link', { name: '旅行素材篮（0 项）' })).toBeVisible()
  await expect(page.getByLabel('清明上河园优先级')).toHaveCount(0)
})

test('ambiguous budget asks for scope and saves the typed question answer', async ({ page }) => {
  await ready(page)
  const chat = await open(page)
  await send(page, '预算三百元')
  const question = chat.getByTestId('assistant-question')
  await expect(question).toContainText('预算还要确认：按每人还是所有人、全程还是每天')
  await expect(question.getByLabel('预算金额（元）')).toHaveValue('300')
  await question.getByLabel('每人还是所有人').selectOption('group')
  await question.getByLabel('全程还是每天').selectOption('trip')
  await question.getByLabel('总预算还是剩余预算').selectOption('total')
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
  await expect(question.getByRole('heading', { name: '先定时间和人数' })).toBeVisible()
  await expect(question.getByLabel('预算金额（元）')).toHaveCount(0)
  await close(page)
  await page.goto('/trip/requirements')
  await expect(page.getByLabel('预算金额', { exact: true })).toHaveValue('300')
  const saved = await api(page, `/trips/${await tripId(page)}/requirements`)
  expect(saved.fields.budget.value).toMatchObject({ per: 'group', period: 'trip', mode: 'total' })
})

test('walking limit without a distance asks with one-tap options', async ({ page }, info) => {
  await ready(page)
  const chat = await open(page)
  await send(page, '我妈腿脚不好，走不了太远')
  const question = chat.getByTestId('assistant-question')
  await expect(question).toContainText('每天大概走多少？')
  const options = question.getByTestId('question-quick-answers').getByRole('button')
  await expect(options).toHaveText(['2 公里', '3 公里', '5 公里', '不限'])
  await captureQuestion(question, info, 'walking-limit')
  expect((await api(page, `/trips/${await tripId(page)}/requirements`)).fields.walking_limit.state).not.toBe('value')
  const answer = page.waitForRequest((request) => /\/questions\/[^/]+\/answers$/.test(request.url()))
  await options.filter({ hasText: '3 公里' }).click()
  expect((await answer).postDataJSON()).toMatchObject({
    answers: [{ field: 'walking_limit', state: 'value', value: { max_km: 3 }, strength: 'soft' }],
  })
  await expect(question.getByText('每天大概走多少？')).toHaveCount(0)
  const saved = await api(page, `/trips/${await tripId(page)}/requirements`)
  expect(saved.fields.walking_limit).toMatchObject({ state: 'value', value: { max_km: 3 }, strength: 'soft' })
})

for (const confirmed of [false, true]) {
  test(`planning cards continue across answers and reload with ${confirmed ? 'confirmed' : 'unconfirmed'} interests`, async ({ page }, info) => {
    await mockEndpoints(page, [station])
    await ready(page)
    const garden = await park(page)
    const id = await tripId(page)
    const trip = await api(page, `/trips/${id}`)
    const basket = await api(page, `/trips/${id}/basket/items/${garden.item_id}`, 'PUT', {
      priority: 'want', expected_revision: trip.basket_revision,
    })
    if (confirmed)
      await api(page, `/trips/${id}/interests/confirm`, 'POST', { expected_revision: basket.basket_revision })
    await page.goto('/assistant')
    const chat = page.getByRole('region', { name: '小汴梁对话' })
    const card = chat.getByTestId('assistant-question')
    const save = () => card.getByRole('button', { name: '保存答案' }).click()
    const planning = await send(page, '帮我安排')
    expect(planning.questions.map((question: any) => question.fields)).toEqual([['dates', 'party']])
    await expect(card.getByRole('heading', { name: '先定时间和人数' })).toBeInViewport()
    await expectDirectQuestion(chat)
    await expect(card.getByLabel('开始日期')).toHaveValue('2026-10-27')
    await expect(card.getByLabel('结束日期')).toHaveValue('2026-10-27')
    await expect(card.getByLabel('人数', { exact: true })).toHaveValue('')
    await expect(card.getByLabel('每日开始')).toHaveCount(0)
    await expect(card.getByLabel('每日结束')).toHaveCount(0)
    if (confirmed) await captureQuestion(card, info, 'dates-and-party')
    await card.getByLabel('人数', { exact: true }).fill('2')
    await save()

    const transportTitle = card.getByRole('heading', { name: '从哪出发、到哪结束' })
    await expect(transportTitle).toBeInViewport()
    const savedTimes = await api(page, `/trips/${id}/requirements`)
    expect(savedTimes.fields.day_windows).toMatchObject({ state: 'unset', value: null })
    await page.reload()
    await expect(transportTitle).toBeInViewport()
    await expect(card).toHaveCount(1)
    await expectDirectQuestion(chat)
    if (confirmed) await captureQuestion(card, info, 'endpoints-and-transport')
    await selectEndpoint(card, '起点', station.name, '高德地点')
    await card.getByRole('button', { name: '与起点相同' }).click()
    await expect(card.getByLabel('步行', { exact: true })).toHaveCount(0)
    await expect(card.getByLabel('公交', { exact: true })).toHaveCount(0)
    if (page.viewportSize()!.width === 390) {
      expect(await chat.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
      expect(await chat.getByLabel('对话记录').evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
    }
    await save()
    expect((await api(page, `/trips/${id}/requirements`)).fields.transport_modes).toMatchObject({ state: 'unset', value: null })

    await expect(card.getByRole('heading', { name: '预算', exact: true, level: 3 })).toBeInViewport()
    await expectDirectQuestion(chat)
    if (confirmed) await captureQuestion(card, info, 'budget')
    await expect(card.getByRole('checkbox', { name: /早餐|午餐|晚餐/ })).toHaveCount(0)
    const unlimitedBudget = card.getByRole('checkbox', { name: '预算不限', exact: true })
    const budgetAmount = card.getByRole('spinbutton', { name: '预算金额（元）', exact: true })
    await expect(budgetAmount).toBeVisible()
    await unlimitedBudget.check()
    await expect(unlimitedBudget).toBeChecked()
    await expect(budgetAmount).toHaveCount(0)
    for (const name of ['每人还是所有人', '全程还是每天', '总预算还是剩余预算'])
      await expect(card.getByRole('combobox', { name, exact: true })).toHaveCount(0)
    const answer = page.waitForRequest((request) => /\/questions\/[^/]+\/answers$/.test(request.url()))
    await save()
    expect((await answer).postDataJSON().answers).toEqual([
      { field: 'budget', state: 'unlimited', value: null, strength: null },
    ])

    const stepText = confirmed ? '条件已经齐了，可以生成方案' : '出行条件已填好，请确认你想玩和想吃的项目'
    await expect(chat.getByText(stepText, { exact: true })).toBeVisible()
    await expect(card).toHaveCount(0)
    const saved = await api(page, `/trips/${id}/requirements`)
    expect(saved.fields).toMatchObject({
      budget: { state: 'unlimited', value: null },
      meal_authorizations: { state: 'unset', value: null },
    })
    await expect(chat.getByText('未采用的规划请求', { exact: false })).toHaveCount(0)
    await expect(chat.getByRole('article', { name: '我的消息' })).toHaveCount(1)
    await page.reload()
    await expect(chat.getByText(stepText, { exact: true })).toBeVisible()
    if (confirmed) {
      await chat.getByRole('button', { name: '生成方案', exact: true }).click()
      await expect(page).toHaveURL(/\/trip\/jobs\/[\w-]+$/)
    } else {
      await chat.getByRole('link', { name: '去确认兴趣' }).click()
      await expect(page).toHaveURL(/\/basket$/)
      await expect(page.getByRole('button', { name: '确定此行兴趣点' })).toBeEnabled()
    }
  })
}

test('SM5 a date the card cannot pin down stays empty instead of defaulting to today', async ({ page }) => {
  await ready(page)
  await page.goto('/assistant')
  const result = await send(page, '周末两天都想出去转转，帮我安排')
  const card = result.applied.find((row: any) => row.kind === 'arrange_card')
  expect(card.date_unconfirmed).toBe('周末')
  expect(card.inputs.date).toBeUndefined()
  const chat = page.getByRole('region', { name: '小汴梁对话' })
  await expect(chat).toContainText('你说的“周末”我没对上具体日期')
  await chat.getByRole('link', { name: '打开「帮我安排」卡 →' }).click()
  await expect(page).toHaveURL(/\/trip\/arrange$/)
  await expect(page.getByTestId('arrange-date-ask')).toHaveText('你说的“周末”我没对上具体日期，请在下面选一下哪天。')
  await expect(page.getByTestId('arrange-window')).toHaveText('日期待选')
  await expect(page.getByRole('radiogroup', { name: '什么时候出发' }).getByLabel('指定日期')).toBeChecked()
  await expect(page.getByLabel('出发日期')).toHaveValue('')
  // 日期待选时卡片是按“现在”算的：开始时间和推荐都先不显示。
  await expect(page.getByLabel('开始时间', { exact: true })).toHaveCount(0)
  await expect(page.getByTestId('arrange-recommended')).toHaveCount(0)
  await expect(page.getByText('选好日期后，小汴梁再按那天的时间推荐。')).toBeVisible()
  await expect(page.getByRole('region', { name: '生成行程' })).toContainText('先选一下哪天')
  await expect(page.getByRole('button', { name: /用这些生成行程/ })).toBeDisabled()
  // 选好日期后提示消失、按所选日期重算（后端用真实“今天”，所以按真实日期取明天）。
  const day = new Date(Date.now() + 86400000)
  const iso = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`
  // 重算期间仍显示“日期待选”，不闪出按“现在”算的旧时间；新卡回来后才撤掉提示。
  let release = () => {}
  const held = new Promise<void>((resolve) => { release = resolve })
  await page.route(/\/arrange\/card\/preview$/, async (route) => { await held; await route.continue() })
  await page.getByLabel('出发日期').fill(iso)
  await expect(page.getByRole('button', { name: /用这些生成行程/ })).toBeDisabled()
  await expect(page.getByTestId('arrange-window')).toHaveText('日期待选')
  await expect(page.getByTestId('arrange-date-ask')).toBeVisible()
  release()
  await expect(page.getByTestId('arrange-date-ask')).toHaveCount(0)
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  await expect(page.getByTestId('arrange-window')).toContainText(`${day.getMonth() + 1} 月 ${day.getDate()} 日`)
  await expect(page.getByRole('region', { name: '生成行程' })).not.toContainText('先选一下哪天')
  await expect(page.getByLabel('开始时间', { exact: true })).toBeVisible()
  await expect(page.getByText('选好日期后，小汴梁再按那天的时间推荐。')).toHaveCount(0)
})

test('SM4 an empty basket turns one sentence into a prefilled 帮我安排 card and keeps the confirmation', async ({ page }) => {
  await ready(page)
  await page.goto('/assistant')
  const result = await send(page, '我们俩明天下午想在开封逛半天')
  const card = result.applied.find((row: any) => row.kind === 'arrange_card')
  expect(card.inputs).toMatchObject({ departure: 'specified', duration: 'half_day', start: '13:00' })
  expect(result.job).toBeNull()
  expect(result.questions.filter((row: any) => row.card?.purpose === 'requirement_gap')).toEqual([])
  const chat = page.getByRole('region', { name: '小汴梁对话' })
  await expect(chat.getByText('我按你说的填好了「帮我安排」卡')).toBeVisible()
  await chat.getByRole('link', { name: '打开「帮我安排」卡 →' }).click()
  await expect(page).toHaveURL(/\/trip\/arrange$/)
  await expect(page.getByText('13:00', { exact: false }).first()).toBeVisible()
  await expect(page.getByRole('button', { name: /用这些生成行程/ })).toBeVisible()
  const trip = await api(page, `/trips/${await tripId(page)}`)
  expect(trip.latest_job ?? null).toBeNull()
})

test('F23 a partial question answer saves prefilled dates and omits the cleared required field', async ({ page }) => {
  await ready(page)
  await wantGarden(page)
  await page.reload()
  const chat = await open(page)
  await send(page, '帮我安排')
  const card = chat.getByTestId('assistant-question')
  const party = card.getByLabel('人数', { exact: true })
  await expect(card.getByRole('button', { name: '保存答案' })).toBeEnabled()
  await expect(card.getByText('已按今天填好，玩多天就改结束日期（最多 3 天）')).toBeVisible()
  await expect(card.getByLabel('开始日期')).toHaveValue('2026-10-27')
  await expect(card.getByLabel('结束日期')).toHaveValue('2026-10-27')
  await expect(card.getByLabel('开始日期')).toHaveAttribute('min', '2026-10-27')
  await expect(card.getByLabel('结束日期')).toHaveAttribute('min', '2026-10-27')
  await party.fill('3')
  await expect(card.getByLabel('人数状态：已填写')).toBeVisible()
  await card.getByRole('button', { name: '清空', exact: true }).last().click()
  await expect(party).toHaveValue('')
  await expect(card.getByLabel('人数状态：待填写')).toBeVisible()
  const answer = page.waitForRequest((request) => /\/questions\/[^/]+\/answers$/.test(request.url()))
  await card.getByRole('button', { name: '保存答案' }).click()
  expect((await answer).postDataJSON().answers).toEqual([
    { field: 'dates', state: 'value', value: { start_date: '2026-10-27', end_date: '2026-10-27' }, strength: null },
  ])
  await expect(card.getByRole('heading', { name: '先定时间和人数' })).toBeVisible()
})

test('optional feedback fields collapse until edited and can explicitly opt out', async ({ page }) => {
  await ready(page)
  const chat = await open(page)
  await send(page, '调整游玩偏好')
  const card = chat.getByTestId('assistant-question')
  const walking = card.locator('section').filter({ has: page.getByRole('heading', { name: '步行上限', exact: true }) })
  const pace = card.locator('section').filter({ has: page.getByRole('heading', { name: '节奏', exact: true }) })
  const rest = card.locator('section').filter({ has: page.getByRole('heading', { name: '休息', exact: true }) })
  await expectDirectQuestion(chat)
  await expect(walking.getByLabel('步行上限状态：可不填')).toBeVisible()
  await expect(pace.getByRole('combobox', { name: '节奏' })).toHaveCount(0)
  await expect(rest.getByLabel('需要固定休息')).toHaveCount(0)
  await walking.getByRole('button', { name: '添加要求' }).click()
  await walking.getByLabel('最多步行（公里）').fill('3')
  await pace.getByRole('button', { name: '添加要求' }).click()
  await pace.getByLabel('节奏', { exact: true }).selectOption('relaxed')
  await expect(pace.getByLabel('节奏状态：已填写')).toBeVisible()
  await rest.getByRole('button', { name: '添加要求' }).click()
  await rest.getByRole('button', { name: '不设要求' }).click()
  await expect(rest.getByLabel('休息状态：无偏好')).toBeVisible()
  const answer = page.waitForRequest((request) => /\/questions\/[^/]+\/answers$/.test(request.url()))
  await card.getByRole('button', { name: '保存答案' }).click()
  expect((await answer).postDataJSON().answers).toEqual([
    { field: 'walking_limit', state: 'value', value: { max_km: 3 }, strength: 'soft' },
    { field: 'pace', state: 'value', value: 'relaxed', strength: null },
    { field: 'rest', state: 'unlimited', value: null, strength: null },
  ])
  await expect(card.getByRole('heading', { name: '调整游玩偏好' })).toHaveCount(0)
  await expect(card.getByRole('heading', { name: '先定时间和人数' })).toBeVisible()
})

test('a start point named in chat cannot be saved from the question card until a point is picked', async ({ page }) => {
  await mockEndpoints(page, [station])
  await ready(page)
  const id = await tripId(page)
  const provenance = { channel: 'text' }
  await api(page, `/trips/${id}/requirements`, 'PATCH', { expected_revision: 0, changes: [
    { field: 'dates', state: 'value', value: { start_date: '2026-10-27', end_date: '2026-10-27' }, provenance },
    { field: 'party', state: 'value', value: { size: 2 }, provenance },
    { field: 'start_point', state: 'value', value: { label: station.name, coordinate_system: 'unknown' }, provenance },
  ] })
  await wantGarden(page)
  await page.goto('/assistant')
  const card = page.getByRole('region', { name: '小汴梁对话' }).getByTestId('assistant-question')
  const planning = await send(page, '帮我安排')
  expect(planning.questions.map((question: any) => question.fields)).toEqual([['start_point', 'end_point']])
  const save = card.getByRole('button', { name: '保存答案' })
  await expect(card.getByRole('combobox', { name: '搜索起点', exact: true })).toHaveValue(station.name)
  // 只有名字、没选定位置的起点不算答案
  await expect(save).toBeDisabled()
  await card.getByRole('button', { name: '搜索高德地点' }).click()
  await card.getByRole('option', { name: `${station.name} 高德地点` }).click()
  await card.getByRole('button', { name: '与起点相同' }).click()
  await expect(save).toBeEnabled()
  await save.click()
  await expect.poll(async () => (await api(page, `/trips/${id}/requirements`)).fields.start_point.value)
    .toMatchObject({ poi_id: station.poi_id, lon: 114.35, lat: 34.8 })
  expect((await api(page, `/trips/${id}/requirements`)).fields.end_point.value).toMatchObject({ poi_id: station.poi_id })
})

test('the conditions page can reconfirm day windows after a date change', async ({ page }) => {
  await ready(page)
  const id = await tripId(page)
  const endpoint = `/trips/${id}/requirements`
  const provenance = { channel: 'text' }
  const dateChange = (day: string) => ({ field: 'dates', state: 'value',
    value: { start_date: day, end_date: day }, provenance })
  const first = await api(page, endpoint, 'PATCH', { expected_revision: 0, changes: [dateChange('2026-10-27'),
    { field: 'day_windows', state: 'value', provenance, value: {
      default: { start: '09:00', end: '21:00' }, overrides: { '2026-10-27': { start: '10:00', end: '20:00' } },
    } },
    { field: 'party', state: 'value', provenance, value: { size: 2 } },
  ] })
  await api(page, endpoint, 'PATCH', { expected_revision: first.revision, changes: [dateChange('2026-10-28')] })
  await wantGarden(page)
  await page.goto('/assistant')
  const result = await send(page, '帮我安排')
  expect(result.questions.map((question: any) => question.fields)).toEqual([['start_point', 'end_point']])
  const card = page.getByTestId('assistant-question')
  await expect(card.getByRole('heading', { name: '从哪出发、到哪结束' })).toBeVisible()
  await page.goto('/trip/requirements')
  await expect(page.getByText('每天的时间需要按旅行日期重新确认')).toBeVisible()
  await page.getByText('分别调整每天的时间', { exact: true }).click()
  await page.getByRole('button', { name: '删除旧日期的时间' }).click()
  await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
  await expect(page.getByText('每天的时间需要按旅行日期重新确认')).toHaveCount(0)
  const saved = await api(page, endpoint)
  expect(saved.fields.day_windows.value).toEqual({ default: { start: '09:00', end: '21:00' }, overrides: {} })
  expect(saved.needs_recheck).toEqual([])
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
  // 方案任务早已跑完、这一句也没发起新任务：不再挂“任务已结束”卡，只给预览入口。
  await expect(chat.getByTestId('assistant-job')).toHaveCount(0)
  expect((await api(page, `/trips/${id}`)).current_itinerary_version_id).toBeNull()
  expect(confirmations).toBe(0)
  await link.click()
  await expect(page).toHaveURL(/\/trip\/candidates\//)
  await expect(page.getByRole('button', { name: '确认这个方案' })).toBeVisible()
})

test('mobile full screen chat keeps composer visible with no horizontal scroll up to 768px', async ({
  page,
}) => {
  for (const width of [320, 390, 761, 768]) {
    await page.setViewportSize({ width, height: 844 })
    await ready(page)
    await open(page)
    await expect(page).toHaveURL(/\/assistant$/)
    await expect(page.locator('.xiaobianliang-launcher')).toBeHidden()
    await expect(page.locator('.site-header')).toBeHidden()
    await expect(page.getByLabel('给小汴梁的消息')).toBeInViewport()
    const topbar = page.locator('.v2-chat-header')
    const back = (await topbar.getByRole('button', { name: '返回页面' }).boundingBox())!
    const basket = (await topbar.getByRole('link', { name: /^旅行素材篮/ }).boundingBox())!
    expect(basket.height).toBe(back.height)
    expect(Math.abs((basket.y + basket.height / 2) - (back.y + back.height / 2))).toBeLessThan(1)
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
  const id = await tripId(page)
  const garden = await park(page)
  await api(page, `/trips/${id}/requirements`, 'PATCH', {
    expected_revision: 0,
    changes: [{ field: 'walking_limit', state: 'value', value: { max_km: 3 }, strength: 'hard',
      provenance: { channel: 'text' } }],
  })
  const chat = await open(page)
  await send(page, '最多步行五公里')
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
  // after a reload the old reply has no card: its proposal line reads as what was suggested then
  const past = chat.locator('.v2-outcome-past')
  await expect(past.first()).toContainText('当时的提议')
  await expect(past.first()).not.toContainText('需要你点击接受')
  await send(page, '最多步行五公里')
  // the card carries the proposal text, the reply bubble doesn't repeat it
  await expect(chat.getByTestId('assistant-proposal').first()).toBeVisible()
  await expect(chat.locator('.v2-chat-outcomes [data-kind="proposal"]:not(.v2-outcome-past)')).toHaveCount(0)
  const trip = await api(page, `/trips/${id}`)
  await api(page, `/trips/${id}/basket/items/${garden.item_id}`, 'PUT', {
    priority: 'must',
    note: '在其他页面更新',
    expected_revision: trip.basket_revision,
  })
  await chat.getByRole('button', { name: '接受', exact: true }).first().click()
  // refused as stale: the card says so in place, with no dead 接受 button and no stray alert
  const stale = chat.getByTestId('assistant-proposal-stale')
  await expect(stale.locator('h3')).toHaveText(/^这( \d+ 条|条)建议已过时$/)
  await expect(stale.locator('li').first()).not.toContainText('提议：')
  await expect(stale).toContainText('不再适用')
  await expect(stale.getByRole('button', { name: '接受' })).toHaveCount(0)
  await expect(chat.getByTestId('assistant-proposal')).toHaveCount(0)
  await expect(chat.getByRole('alert')).toHaveCount(0)
  await stale.getByRole('button', { name: '收起' }).click()
  await expect(stale).toHaveCount(0)
  await send(page, '最多步行五公里')
  await expect(chat.getByTestId('assistant-proposal').first()).toBeVisible()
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
  await page.getByRole('button', { name: '新建一趟' }).click()
  await expect(page.getByText('已新建一趟行程', { exact: false })).toBeVisible()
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
  await expect(chat.getByRole('alert')).toContainText('暂时无法使用语音，请输入文字')
  expect(messages).toBe(0)
})
