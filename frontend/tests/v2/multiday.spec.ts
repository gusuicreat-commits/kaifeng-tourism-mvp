import { test, expect, type Page, type TestInfo, type Locator } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { fieldChange } from '../../src/v2/requirements'
import { finished, lodging, multidaySetup } from './multiday-helpers'
import { home, inn, mockEndpoints, selectEndpoint } from './endpoint-helpers'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


async function seedPage(page: Page, startDate?: string, endDate?: string, estimateDurations = false) {
  await page.goto('/trip/requirements')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  const identity = await page.evaluate(() => ({ owner: localStorage.getItem('bl-v2-test-owner')!, trip: localStorage.getItem('bl-v2-trip')! }))
  // 离开当前页，后面的 goto（哪怕同一路径带 #）都会整页重新加载、读到测试里改过的数据。
  await page.goto('about:blank')
  const persistence = safeStorage(() => { throw new Error('F3 page session') })
  persistence.set('bl-v2-test-owner', identity.owner)
  persistence.set('bl-v2-trip', identity.trip)
  const travel = createTravelStore(((url, init) => fetch(new URL(String(url), 'http://127.0.0.1:8127'), init)) as typeof fetch, persistence)
  return multidaySetup(travel, startDate, endDate, estimateDurations)
}
async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
}
async function screenshot(page: Page, info: TestInfo, name: string, target?: Locator) {
  await noOverflow(page)
  const directory = path.resolve('test-results/v2-screens')
  await mkdir(directory, { recursive: true })
  const destination = path.join(directory, `${info.project.name}-f3-${name}.png`)
  if (target) await target.screenshot({ path: destination })
  else { await page.evaluate(() => scrollTo(0, 0)); await page.screenshot({ path: destination }) }
}
async function generate(page: Page) {
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案 →' }).click()
  await expect(page.getByRole('heading', { name: '方案预览' })).toBeVisible()
}

test('BG1 over-budget preview says at the top that the must-go items alone exceed the budget', async ({ page }, info) => {
  const travel = await seedPage(page, '2031-11-19', '2031-11-20')
  await travel.saveOvernight('2031-11-19', lodging, travel.state.trip!.lodging_revision)
  const budget = { amount_minor: 1000, currency: 'CNY', per: 'group', period: 'trip', mode: 'total',
    categories: ['tickets', 'food', 'local_transport', 'lodging'] }
  expect((await travel.saveRequirements([fieldChange('budget', { state: 'value', value: budget, strength: 'soft' })])).rejected).toEqual([])
  await page.goto('/trip/requirements')
  await generate(page)
  const notice = page.getByTestId('budget-over')
  await expect(notice).toContainText(/这份方案(预计超出预算|已知费用已超预算) ¥/)
  await expect(notice).toContainText('你设的预算共 ¥10.00')
  await expect(notice).toContainText('光你选的必去、必吃就要约')
  await expect(notice).toContainText('清明上河园')
  await expect(notice).toContainText('预算是“尽量不超”')
  await expect(notice.getByRole('link', { name: '调高预算' })).toHaveAttribute('href', '/trip/requirements#budget')
  await screenshot(page, info, 'budget-over')
})

test('candidate budget shows its stale state when inputs change before the budget read', async ({ page }) => {
  const travel = await seedPage(page, '2031-11-19', '2031-11-20')
  await travel.saveOvernight('2031-11-19', lodging, travel.state.trip!.lodging_revision)
  await page.goto('/trip/requirements')
  await generate(page)
  const budget = page.getByTestId('budget-summary')
  await expect(budget.locator('dl')).toBeVisible()

  const budgetPath = `/api/v2/trips/${travel.state.trip!.trip_id}/budget-summary`
  const includesBudget = (url: URL) => url.pathname === budgetPath && url.searchParams.has('candidate_id')
  const requests: string[] = []
  page.on('request', (request) => {
    if (includesBudget(new URL(request.url()))) requests.push(request.url())
  })
  await page.evaluate(async () => {
    const storePath = '/src/v2/store.ts'
    const { travel } = await import(storePath)
    await travel.refresh()
  })
  expect(requests).toEqual([])

  // 候选读取成功后，另一客户端先保存预算，预算请求随后由后端判为过期。
  await page.route(includesBudget, async (route) => {
    const updated = { ...travel.state.requirements!.fields.budget.value, amount_minor: 200000 }
    const result = await travel.saveRequirements([fieldChange('budget', { state: 'value', value: updated, strength: 'soft' })])
    expect(result.rejected).toEqual([])
    await route.continue()
  }, { times: 1 })
  const conflict = page.waitForResponse((response) => includesBudget(new URL(response.url())))
  await page.reload()
  expect((await conflict).status()).toBe(409)
  await expect(budget).toContainText('安排所用的信息有变化，请重新安排行程再看预算。')
  await expect(budget).not.toContainText('方案已失效或已确认，请重新查看')

  await page.evaluate(async () => {
    const storePath = '/src/v2/store.ts'
    const { travel } = await import(storePath)
    await travel.refresh()
  })
  await expect(page.getByText('条件已变化，此结果作废')).toBeVisible()
  expect(requests).toHaveLength(1)
})

test('R1 adjusts only the second day through chat and confirms the new version', async ({ page }) => {
  const travel = await seedPage(page, '2031-11-19', '2031-11-20')
  await travel.saveOvernight('2031-11-19', lodging, travel.state.trip!.lodging_revision)
  await page.goto('/trip/requirements')
  await generate(page)
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await page.getByRole('button', { name: '行程管理' }).click()
  await expect(page.getByRole('heading', { name: '版本 1' })).toBeVisible()
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
  await page.getByLabel('给小汴梁的消息').fill('第二天我们想十点再出发')
  await page.getByRole('button', { name: '发送', exact: true }).click()
  await expect(page.getByText('已按新条件重新安排 11-20，结果生成后请查看并确认。')).toBeVisible()
  await page.goto('/trip/itinerary')
  await page.getByRole('link', { name: '查看调整方案' }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案 →' }).click()
  const comparison = page.getByRole('region', { name: '与当前行程相比' })
  await expect(comparison).toContainText('11-19 未改动')
  await expect(comparison).toContainText('开始时间')
  await noOverflow(page)
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await page.getByRole('button', { name: '行程管理' }).click()
  await expect(page.getByRole('heading', { name: '版本 2' })).toBeVisible()
  await noOverflow(page)
})

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await mockEndpoints(page, [inn, home])
})

for (const branch of ['candidate', 'itinerary'] as const) test(`FT1 free-time advice on ${branch} is added into that period and replanned`, async ({ page }) => {
  const travel = await seedPage(page, '2031-11-21', '2031-11-22')
  await travel.saveOvernight('2031-11-21', lodging, travel.state.trip!.lodging_revision)
  await page.goto('/trip/requirements')
  await generate(page)
  const advice = page.getByTestId('free-time-suggestions').filter({ hasText: '书店街夜市' })
  await expect(advice).toContainText('可选')
  await expect(page.locator('.v2-activity').filter({ hasText: '书店街夜市' })).toHaveCount(0)
  await noOverflow(page)
  if (branch === 'itinerary') {
    await page.getByRole('button', { name: '确认这个方案' }).click()
    await expect(page).toHaveURL(/\/trip\/itinerary$/)
    await page.locator('summary').filter({ hasText: '空闲时段推荐' }).click()
    await expect(advice).toContainText('书店街夜市')
    await expect(page.locator('.v2-activity').filter({ hasText: '书店街夜市' })).toHaveCount(0)
  }
  const [, start, end] = (await advice.locator('p').first().textContent())!.match(/(\d\d:\d\d)–(\d\d:\d\d)/)!
  const request = page.waitForRequest((row) => row.method() === 'POST' && row.url().endsWith('/adjustments'))
  await advice.getByRole('listitem').filter({ hasText: '书店街夜市' }).getByRole('button', { name: '加入并重新安排' }).click()
  expect((await request).postDataJSON()).toMatchObject({
    op: 'free_time', item_id: 'place:s18_market', date: '2031-11-21', start, end })
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案 →' }).click()
  await expect(page.locator('.v2-activity').filter({ hasText: '书店街夜市' })).toHaveCount(1)
  await noOverflow(page)
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await expect(page.locator('.v2-activity').filter({ hasText: '书店街夜市' })).toHaveCount(1)
  await page.goto('/basket')
  await expect(page.getByText('书店街夜市 · S18 合成用例', { exact: true })).toBeVisible()
})

test('S15 推荐住宿可改选，确认后保留未预订状态', async ({ page }) => {
  const travel = await seedPage(page, '2031-11-19', '2031-11-20')
  expect(travel.state.trip!.overnights).toEqual([])
  await page.goto('/trip/requirements')
  await generate(page)
  const stay = page.getByTestId('planned-stay')
  await expect(stay).toContainText('近景客栈')
  await expect(stay).toContainText('系统推荐 · 未预订')
  await expect(stay).toContainText('参考价 ¥150 / 晚（飞猪展示价，以预订页为准）')
  await stay.getByRole('button', { name: '更换酒店' }).click()
  await noOverflow(page)
  await stay.getByRole('button', { name: '改选 备选客栈' }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案 →' }).click()
  await expect(page.getByTestId('day-end')).toContainText('备选客栈')
  await expect(stay).toContainText('已选 · 未预订')
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await expect(stay).toContainText('备选客栈')
  await expect(stay).toContainText('已选 · 未预订')
  await expect(stay).toContainText('参考价 ¥180 / 晚（飞猪展示价，以预订页为准）')
  await noOverflow(page)
  const tabs = page.getByRole('tablist', { name: '行程日期' })
  await expect(tabs.getByRole('tab', { selected: true })).toContainText('11/19 周三')
  await tabs.getByRole('tab', { selected: true }).press('ArrowRight')
  await expect(tabs.getByRole('tab', { selected: true })).toContainText('11/20 周四')
  await expect(tabs.getByRole('tab', { selected: true })).toBeFocused()
  await expect(page.getByTestId('day-start')).toContainText('备选客栈')
})

test('two days estimate four interests and regenerate an adjusted stay without horizontal overflow', async ({ page }) => {
  const travel = await seedPage(page, undefined, undefined, true)
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  await page.goto('/trip/requirements')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await expect(page.getByTestId('need-user-info')).toHaveCount(0)
  const estimates = page.getByTestId('duration-estimates')
  await expect(estimates).not.toHaveAttribute('open', '')
  await expect(estimates.getByTestId('visit-duration')).toHaveCount(4)
  await page.getByRole('link', { name: '预览方案 →' }).click()
  const garden = page.locator('.v2-activity').filter({ hasText: '清明上河园 · F3 合成用例' })
  await expect(garden.getByTestId('visit-duration')).toContainText('停留约 175 分钟（依据：小汴梁估计）')
  await expect(page.locator('.v2-activity').filter({ hasText: '第一楼' }).getByTestId('visit-duration')).toContainText('45 分钟')
  await page.getByRole('tab').nth(1).click()
  await expect(page.getByRole('tabpanel')).toContainText('停留约 150 分钟（依据：景区建议 2–3 小时）')
  await expect(page.locator('.v2-activity').filter({ hasText: '黄家老店' }).getByTestId('visit-duration')).toContainText('45 分钟')
  await noOverflow(page)
  await page.getByRole('tab').first().click()
  await garden.getByRole('link', { name: '调整', exact: true }).click()
  const minutes = page.getByLabel('清明上河园 · F3 合成用例停留分钟', { exact: true })
  await expect(minutes).toBeFocused()
  await expect(minutes).toHaveValue('175')
  await minutes.fill('60')
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await generate(page)
  await expect(garden.getByTestId('visit-duration')).toContainText('停留 60 分钟（依据：你填写的时长）')
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await expect(garden.getByTestId('visit-duration')).toContainText('停留 60 分钟')
  await noOverflow(page)
})

test('two-day lodging, weather and costs update on the itinerary after recording payment', async ({ page }, info) => {
  await page.clock.install({ time: new Date('2026-10-26T12:00:00+08:00') })
  const travel = await seedPage(page)
  const missing = await finished(travel)
  await page.goto(`/trip/jobs/${missing.job_id}`)
  await expect(page.getByTestId('need-user-info')).toContainText('需要补住宿')
  await expect(page.getByTestId('need-user-info')).toContainText('2026-10-27')
  await page.getByRole('link', { name: '去补住宿 →' }).click()
  await expect(page).toHaveURL(/\/trip\/requirements#overnights$/)
  const card = page.getByTestId('lodging-card')
  await expect(card).toBeVisible()
  await card.getByLabel('住宿方式').selectOption('user_booked')
  await selectEndpoint(card, '住宿', inn.name, '高德地点')
  await card.getByLabel('住宿每晚价格').fill('200')
  await card.getByRole('button', { name: '保存该晚住宿' }).click()
  await expect(card.getByTestId('lodging-choice')).toContainText('我已订好')
  await screenshot(page, info, 'lodging', card)
  await generate(page)
  const tabs = page.getByRole('tablist', { name: '行程日期' })
  await expect(tabs.getByRole('tab')).toHaveCount(2)
  await expect(page.getByTestId('day-end')).toContainText('汴梁测试客栈')
  await expect(page.getByTestId('transfer-row').first()).toContainText('打车 · 约 10 分钟')
  await expect(page.getByTestId('day-weather')).toContainText('8–19°C · 多云 / 晴')
  await tabs.getByRole('tab', { name: '第2天 · 2026-10-28' }).click()
  await expect(page.getByTestId('day-start')).toContainText('汴梁测试客栈')
  await expect(page.getByRole('tabpanel')).toContainText('开封府')
  await expect(page.getByTestId('transfer-row').first()).toContainText('打车')
  await expect(page.getByTestId('day-weather')).toContainText('出发前 7 天内才有预报，临近出发时可重新生成方案。')
  await noOverflow(page)
  await tabs.getByRole('tab').first().click()
  const costs = page.getByTestId('costs-card')
  await costs.locator('summary').filter({ hasText: '费用明细' }).click()
  await expect(costs.locator('[data-cost-category=lodging]')).toBeVisible()
  await expect(costs.locator('[data-cost-category=lodging]')).toContainText('1 间夜')
  await expect(costs.locator('[data-cost-category=lodging]')).toContainText('¥200.00')
  await expect(costs.locator('dl')).toContainText('待确认，未计入')
  await expect(page.getByTestId('budget-summary')).toContainText('按已知费用预计剩余')
  await expect(page.getByTestId('budget-summary')).not.toContainText('费用不完整，无法判断是否在预算内')
  await screenshot(page, info, 'preview')
  await screenshot(page, info, 'costs', costs)
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await expect(page.getByRole('tab')).toHaveCount(2)
  await page.getByRole('tab').nth(1).click()
  await expect(page.getByTestId('day-start')).toContainText('汴梁测试客栈')
  await noOverflow(page)
  await travel.refresh()
  const latestJobId = travel.state.trip?.latest_job?.job_id
  expect(latestJobId).toBeTruthy()
  const planningRequests: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && /\/planning-jobs(?:\/|$)/.test(new URL(request.url()).pathname))
      planningRequests.push(request.url())
  })
  const entry = page.getByTestId('expense-entry')
  await entry.getByRole('button', { name: '记一笔已付费用' }).click()
  await entry.getByLabel('已付金额', { exact: true }).fill('200')
  await entry.getByLabel('费用对应 2026-10-27', { exact: true }).check()
  await entry.getByRole('button', { name: '记录已付费用' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('已记录，费用已更新')
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await page.getByRole('button', { name: '行程管理' }).click()
  await expect(page.getByRole('heading', { name: '版本 1' })).toBeVisible()
  await expect(page.getByTestId('costs-card').locator('[data-cost-category=lodging]')).toContainText('你已支付，预计待付费用里已扣除')
  await expect(page.getByTestId('costs-card').locator('[data-cost-category=lodging]')).toContainText('¥0.00')
  await expect(costs).toContainText(/预计待付费用已扣除你在 \d+ 月 \d+ 日记录的付款/)
  await expect(page.getByTestId('budget-summary').locator('dl > div').filter({ hasText: '已记付款' })).toContainText('¥200.00')
  await noOverflow(page)
  await travel.refresh()
  expect(travel.state.trip?.latest_job?.job_id).toBe(latestJobId)
  expect(planningRequests).toEqual([])
})

test('F27 weather adjustments appear on the day and severe weather stays confirmable', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-10-26T12:00:00+08:00') })
  const travel = await seedPage(page)
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  const date = '2026-10-27'
  const warning = '预报 10-27 暴雨，建议考虑改日期或减少当天行程。'
  const fixtures = [
    { code: 'weather_rain', text: '小雨', max: 20, detail: '预报 10-27 小雨：尽量少走路；记得带伞。' },
    { code: 'weather_hot', text: '晴', max: 36, detail: '预报 10-27 最高 36℃：尽量安排 12:00–15:00 的午间休息。' },
    { code: 'weather_severe', text: '暴雨', max: 22, detail: '预报 10-27 暴雨：尽量少走路。', warning },
  ]
  let forecast = fixtures[0]
  await page.route(/\/api\/v2\/(?:candidates\/[^/?]+|trips\/[^/]+\/itinerary)$/, async (route) => {
    const response = await route.fetch()
    const json = await response.json()
    json.weather = [{ date, status: 'ok', data: { text_day: forecast.text, temp_max: forecast.max } }]
    json.assumptions = [{ date, code: forecast.code, detail: forecast.detail, warning: forecast.warning }]
    await route.fulfill({ response, json })
  })
  try {
    await page.goto('/trip/requirements')
    await generate(page)
    const preview = page.url()
    const dayWeather = page.getByTestId('day-weather')
    const topWarning = page.getByTestId('severe-weather')
    const confirmWarning = page.getByTestId('severe-weather-confirm')
    for (const entry of fixtures) {
      if (forecast !== entry) {
        forecast = entry
        await page.goto(preview)
      }
      await expect(dayWeather).toContainText(entry.detail)
      if (!entry.warning) await expect(topWarning).toHaveCount(0)
    }
    await expect(topWarning).toContainText(warning)
    await expect(confirmWarning).toContainText(warning)
    await page.getByRole('tab').nth(1).click()
    await expect(dayWeather).not.toContainText(forecast.detail)
    await expect(topWarning).toContainText(warning)
    await topWarning.getByRole('link', { name: '修改出游日期' }).click()
    await expect(page).toHaveURL(/\/trip\/requirements#dates$/)
    await expect(page.locator('#dates input').first()).toBeFocused()
    await page.goto(preview)
    await page.getByRole('button', { name: '确认这个方案' }).click()
    await expect(page).toHaveURL(/\/trip\/itinerary$/)
    await expect(topWarning).toContainText(warning)
    await expect(dayWeather).toContainText(forecast.detail)
    await topWarning.getByRole('link', { name: '修改出游日期' }).click()
    await expect(page.locator('#dates input').first()).toBeFocused()
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
})

test('past hotel nights show the explanation and never send a hotel query', async ({ page }) => {
  await seedPage(page)
  let queries = 0
  page.on('request', (request) => { if (request.url().includes('/hotel-options')) queries++ })
  await page.goto('/trip/requirements#overnights')
  const card = page.getByTestId('lodging-card')
  await expect(card).toContainText('该晚已过，无法查询在售酒店，可选择“我已订好”')
  await expect(card.getByRole('button', { name: '查询酒店' })).toHaveCount(0)
  await card.getByLabel('住宿方式').selectOption('user_booked')
  await card.getByLabel('住宿方式').selectOption('hotel_candidate')
  await expect(card).toContainText('该晚已过')
  expect(queries).toBe(0)
  await noOverflow(page)
})

test('offline hotel search, selection, deletion and stale lodging revision stay explicit', async ({ page }) => {
  const travel = await seedPage(page)
  await travel.saveRequirements([fieldChange('dates', { state: 'value', value: { start_date: '2099-12-30', end_date: '2099-12-31' }, strength: null })])
  await page.goto('/trip/requirements#overnights')
  const card = page.getByTestId('lodging-card')
  await card.getByLabel('入住成人数').fill('2')
  await card.getByLabel('酒店最高展示价').fill('300')
  await card.getByRole('button', { name: '查询酒店' }).click()
  await expect(card).toContainText('汴梁测试客栈')
  await expect(card).toContainText('F3 合成地址')
  await expect(card).toContainText('参考价 ¥200 / 晚（飞猪展示价，以预订页为准）')
  await card.getByRole('button', { name: '选择此酒店' }).click()
  await expect(card.getByTestId('lodging-choice')).toContainText('已选择，未预订')
  await expect(card.getByTestId('lodging-choice')).toContainText('参考价 ¥200 / 晚（飞猪展示价，以预订页为准）')
  await card.getByRole('button', { name: '删除该晚住宿' }).click()
  await expect(card.getByTestId('lodging-choice')).toHaveCount(0)
  await travel.refresh()
  await travel.saveOvernight('2099-12-30', { ...lodging, place: { ...lodging.place, label: '另一窗口保存的酒店' } }, travel.state.trip!.lodging_revision)
  await card.getByLabel('住宿方式').selectOption('custom_location')
  await selectEndpoint(card, '住宿', home.name, '高德地点')
  let writes = 0
  page.on('request', (request) => { if (request.method() === 'PUT' && request.url().includes('/overnights/')) writes++ })
  await card.getByRole('button', { name: '保存该晚住宿' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('住宿已在别处更新，已刷新')
  await expect(card.getByTestId('lodging-choice')).toContainText('另一窗口保存的酒店')
  expect(writes).toBe(1)
  await noOverflow(page)
})

test('three-day overrides, custom lodging and condition-page expenses preserve unsaved conditions', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-10-27T08:00:00+08:00'))
  const travel = await seedPage(page)
  await page.goto('/trip/requirements')
  // D18: wait for the saved conditions before typing; filling the prefilled form early used to be overwritten
  await expect(page.getByLabel('结束日期', { exact: true })).toHaveValue('2026-10-28')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-10-29')
  await expect(page.getByTestId('overnight-row')).toHaveCount(2)
  await page.locator('#day_windows summary').click()
  await page.locator('#day_windows').getByLabel('2026-10-29', { exact: true }).check()
  await page.getByLabel('2026-10-29开始', { exact: true }).fill('10:00')
  await page.getByLabel('2026-10-29结束', { exact: true }).fill('18:00')
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('出行条件已保存')
  await travel.refresh()
  expect(travel.state.requirements?.fields.day_windows.value.overrides['2026-10-29']).toEqual({ start: '10:00', end: '18:00' })
  await page.getByLabel('人数', { exact: true }).fill('3')
  const row = page.getByTestId('overnight-row').first()
  await row.getByLabel('住宿方式').selectOption('custom_location')
  await row.getByRole('combobox', { name: '搜索住宿' }).fill(home.name)
  await row.getByRole('button', { name: '保存该晚住宿' }).click()
  await expect(row).toContainText('请先选择住宿地点')
  await selectEndpoint(row, '住宿', home.name, '高德地点')
  await row.getByRole('button', { name: '保存该晚住宿' }).click()
  await expect(row.getByTestId('lodging-choice')).toContainText('其他落脚点')
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('3')
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('还没保存')
  await travel.refresh()
  expect(travel.state.requirements?.fields.party.value.size).toBe(3)
  const entry = page.getByTestId('expense-entry')
  await entry.getByRole('button', { name: '记一笔已付费用' }).click()
  await entry.getByLabel('已付费用类别').selectOption('tickets')
  await entry.getByLabel('费用按日期还是按项目').selectOption('object')
  await entry.getByLabel('费用对应项目').selectOption('place:f3_garden')
  await entry.getByLabel('支付范围').selectOption('partial')
  await entry.getByLabel('已付金额', { exact: true }).fill('1.001')
  await entry.getByRole('button', { name: '记录已付费用' }).click()
  await expect(entry).toContainText('已付金额须大于零，最多两位小数')
  await entry.getByLabel('已付金额', { exact: true }).fill('12.34')
  await entry.getByRole('button', { name: '记录已付费用' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('已记录；已有方案可能需要重新生成')
  await travel.refresh()
  const saved = await travel.request(`/trips/${travel.state.trip!.trip_id}/expenses`)
  expect(saved.expenses.at(-1)).toMatchObject({ amount_minor: 1234, category: 'tickets',
    covered_item_id: 'place:f3_garden', payment_scope: 'partial', outstanding_minor: null })
  // 住宿付款记在这晚现在定的那家名下：日期旁写明是哪家，记账时带上看到的住宿版本。
  await entry.getByRole('button', { name: '记一笔已付费用' }).click()
  await entry.getByLabel('已付费用类别').selectOption('lodging')
  await entry.getByLabel('费用按日期还是按项目').selectOption('dates')
  await entry.getByLabel('支付范围').selectOption('full')
  const night = entry.locator('.v2-check').filter({ has: page.getByLabel('费用对应 2026-10-27') })
  await expect(night.locator('.v2-expense-stay')).toHaveText(home.name)
  await expect(entry.locator('.v2-check').filter({ has: page.getByLabel('费用对应 2026-10-28') }).locator('.v2-expense-stay')).toHaveCount(0)
  await night.getByRole('checkbox').check()
  await entry.getByLabel('已付金额', { exact: true }).fill('300')
  await entry.getByRole('button', { name: '记录已付费用' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('已记录')
  const lodgingPaid = await travel.request(`/trips/${travel.state.trip!.trip_id}/expenses`)
  expect(lodgingPaid.expenses.at(-1)).toMatchObject({ amount_minor: 30000, category: 'lodging', covered_dates: ['2026-10-27'] })
  // 填表时住宿改了：已勾的入住日期清掉，请游客看清现在是哪家再勾，不会把这笔记到刚换的那家名下。
  await entry.getByRole('button', { name: '记一笔已付费用' }).click()
  await entry.getByLabel('已付费用类别').selectOption('lodging')
  await entry.getByLabel('费用按日期还是按项目').selectOption('dates')
  await entry.getByLabel('费用对应 2026-10-28').check()
  const second = page.getByTestId('overnight-row').nth(1)
  await second.getByLabel('住宿方式').selectOption('custom_location')
  await selectEndpoint(second, '住宿', home.name, '高德地点')
  await second.getByRole('button', { name: '保存该晚住宿' }).click()
  await expect(second.getByTestId('lodging-choice')).toContainText('其他落脚点')
  await expect(entry.getByLabel('费用对应 2026-10-28')).not.toBeChecked()
  await expect(entry.getByRole('status')).toContainText('住宿刚改过')
  await expect(entry.locator('.v2-check').filter({ has: page.getByLabel('费用对应 2026-10-28') }).locator('.v2-expense-stay')).toHaveText(home.name)
  await noOverflow(page)
})

for (const { reason, amount } of [
  { reason: 'party_breakdown_needed', amount: null },
  { reason: 'full_price_no_breakdown', amount: 24000 },
]) {
  test(`party pricing links to a muted breakdown note (${reason})`, async ({ page }) => {
    const travel = await seedPage(page)
    await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
    const job = await finished(travel)
    const candidateId = job.result_ref!.candidate_id!
    const candidate = await travel.request(`/candidates/${candidateId}`)
    candidate.costs.items[0] = { ...candidate.costs.items[0], known: amount !== null, amount_minor: amount, reason }
    candidate.costs.full_price_estimate_count = amount === null ? 0 : 1
    await page.route(`**/api/v2/candidates/${candidateId}`, (route) => route.fulfill({ json: candidate }))
    try {
      await page.goto(`/trip/candidates/${candidateId}`)
      await page.getByRole('link', { name: '填写人群构成，按优惠票价估算 →' }).click()
      const party = page.locator('#party')
      const note = party.getByText('未填人群构成时门票按全价估算；填写后学生、老人、儿童可按优惠价计算。', { exact: true })
      await expect(note).toBeVisible()
      await expect(note).toHaveClass('v2-muted')
      await expect(party).not.toHaveClass(/v2-needs-attention/)
      await noOverflow(page)
    } finally {
      await page.unrouteAll({ behavior: 'ignoreErrors' })
    }
  })
}

test('F58 the conditions form waits for saved values and keeps unsaved edits when they change elsewhere', async ({ page }) => {
  const travel = await seedPage(page)
  // hold the first requirements read: the form is visibly loading and cannot be typed into
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  let first = true
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'GET' && first) { first = false; await held }
    await route.continue()
  })
  try {
    await page.goto('/trip/requirements')
    const end = page.getByLabel('结束日期', { exact: true })
    await expect(page.getByRole('status').filter({ hasText: '正在读取已保存的条件…' })).toBeVisible()
    await expect(end).toBeDisabled()
    await expect(page.getByRole('region', { name: '保存与生成方案' }).getByRole('button')).not.toHaveCount(0)
    for (const button of await page.getByRole('region', { name: '保存与生成方案' }).getByRole('button').all())
      await expect(button).toBeDisabled()
    release()
    await expect(end).toBeEnabled()
    await expect(end).toHaveValue('2026-10-28')
    await expect(page.getByText('正在读取已保存的条件…')).toHaveCount(0)
  } finally {
    release()
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }

  // an incomplete (not yet auto-saved) edit on this page, then the budget is changed elsewhere
  await page.getByLabel('人数', { exact: true }).fill('3')
  await page.getByLabel('填写人群构成（可不填）', { exact: true }).check()
  await page.getByLabel('成人人数', { exact: true }).fill('1')
  await expect(page.getByText('有 1 项修改还没保存')).toBeVisible()
  await travel.refresh()
  const budget = { amount_minor: 150000, currency: 'CNY', per: 'group', period: 'trip', mode: 'total',
    categories: ['tickets', 'food', 'local_transport', 'lodging'] }
  expect((await travel.saveRequirements([fieldChange('budget', { state: 'value', value: budget, strength: 'soft' })])).rejected).toEqual([])
  // recording an expense makes the page reload the trip and its (newer) conditions
  const entry = page.getByTestId('expense-entry')
  await entry.getByRole('button', { name: '记一笔已付费用' }).click()
  await entry.getByLabel('已付费用类别').selectOption('tickets')
  await entry.getByLabel('费用按日期还是按项目').selectOption('object')
  await entry.getByLabel('费用对应项目').selectOption('place:f3_garden')
  await entry.getByLabel('已付金额', { exact: true }).fill('20')
  await entry.getByRole('button', { name: '记录已付费用' }).click()
  await expect(page.locator('.v2-req-bar-status')).toContainText('有 1 项修改还没保存（别处的更新已载入，你的修改已保留）')
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('3')
  await expect(page.getByLabel('成人人数', { exact: true })).toHaveValue('1')
  await page.getByLabel('成人人数', { exact: true }).fill('3')
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('出行条件已保存')
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('已保留')
  await travel.refresh()
  expect(travel.state.requirements?.fields.party.value.size).toBe(3)
  expect(travel.state.requirements?.fields.budget.value.amount_minor).toBe(150000)
})

test('changing dates to multi-day enables hotel search immediately and auto-saves dates', async ({ page }) => {
  const travel = await seedPage(page, '2099-12-30', '2099-12-30')
  await page.goto('/trip/requirements')
  await expect(page.getByLabel('结束日期', { exact: true })).toHaveValue('2099-12-30')
  await page.getByLabel('结束日期', { exact: true }).fill('2099-12-31')
  const card = page.getByTestId('lodging-card')
  await expect(card).toBeVisible()
  await expect(card.getByText('请先保存旅行日期，再填写住宿。')).toHaveCount(0)
  const searchButton = card.getByRole('button', { name: '查询酒店' })
  await expect(searchButton).toBeEnabled()
  await card.getByLabel('入住成人数').fill('2')
  await searchButton.click()
  await expect(card).toContainText('汴梁测试客栈')
  await card.getByRole('button', { name: '选择此酒店' }).click()
  await expect(card.getByTestId('lodging-choice')).toContainText('已选择，未预订')
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toHaveCount(0)
  await travel.refresh()
  expect(travel.state.requirements?.fields.dates.value).toEqual({ start_date: '2099-12-30', end_date: '2099-12-31' })
  expect(travel.state.trip?.overnights).toHaveLength(1)
  await noOverflow(page)
})

test('confirmed itinerary keeps manual save on conditions to avoid unsolicited replanning', async ({ page }) => {
  const travel = await seedPage(page)
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  const job = await finished(travel)
  const candidate = await travel.loadCandidate(job.result_ref!.candidate_id!)
  await travel.confirmCandidate(candidate, 'confirm-manual-save-check', null, 0)
  let patches = 0
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().endsWith('/requirements')) patches++
  })
  await page.goto('/trip/requirements')
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('2')
  await page.getByLabel('人数', { exact: true }).fill('3')
  await page.waitForTimeout(900)
  expect(patches).toBe(0)
  await expect(page.getByText('有 1 项修改还没保存')).toBeVisible()
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toBeVisible()
})

test('a lodging delete made right after a dates change uses the lodging the traveller saw', async ({ page }) => {
  const travel = await seedPage(page, '2099-12-30', '2099-12-31')
  await travel.saveOvernight('2099-12-30', lodging, travel.state.trip!.lodging_revision)
  await page.goto('/trip/requirements')
  const row = page.getByTestId('overnight-row').first()
  await expect(row.getByTestId('lodging-choice')).toContainText('汴梁测试客栈')
  // 点删除时日期还没存：先存日期，存的同时另一窗口把这一晚换成了别的酒店。
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'PATCH') {
      await travel.refresh()
      await travel.saveOvernight('2099-12-30', { ...lodging, place: { ...lodging.place, label: '另一窗口换的酒店' } },
        travel.state.trip!.lodging_revision)
    }
    await route.continue()
  })
  await page.getByLabel('结束日期', { exact: true }).fill('2100-01-01')
  await row.getByRole('button', { name: '删除该晚住宿' }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('住宿已在别处更新，已刷新')
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  await travel.refresh()
  expect(travel.state.requirements?.fields.dates.value).toEqual({ start_date: '2099-12-30', end_date: '2100-01-01' })
  expect(travel.state.trip?.overnights.map((night) => night.place.label)).toEqual(['另一窗口换的酒店'])
  await expect(row.getByTestId('lodging-choice')).toContainText('另一窗口换的酒店')
})

test('clearing a saved stay length to retype it does not delete it on its own', async ({ page }) => {
  const travel = await seedPage(page)
  const targets = travel.state.snapshot!.entries.filter((entry) => entry.item_type !== 'program').slice(0, 2)
  expect(targets).toHaveLength(2)
  await travel.saveRequirements([fieldChange('visit_durations', { state: 'value', strength: null, value: {
    [targets[0].item_id]: { minutes: 60 }, [targets[1].item_id]: { minutes: 90 } } })])
  await page.goto('/trip/requirements#visit_durations')
  const first = page.getByLabel(`${targets[0].title}停留分钟`, { exact: true })
  await expect(first).toHaveValue('60')
  await first.fill('')
  await expect(page.locator('.v2-req-bar-status')).toContainText('清空的停留时长点保存后才改回系统估计')
  await page.waitForTimeout(900)
  await travel.refresh()
  expect(Object.keys(travel.state.requirements!.fields.visit_durations.value)).toHaveLength(2)
  await first.fill('75')
  await expect.poll(async () => {
    await travel.refresh()
    return travel.state.requirements!.fields.visit_durations.value[targets[0].item_id]?.minutes
  }).toBe(75)
})

for (const size of [2, 4]) {
  test(`UX4 meal duration controls for ${size} travelers`, async ({ page }, info) => {
    if (info.project.name === 'mobile') await page.setViewportSize({ width: 375, height: 812 })
    const travel = await seedPage(page, undefined, undefined, true)
    await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
    const party = { size, breakdown: { adult: size - 1, child: 1, senior: 0, student: 2 } }
    const saved = await travel.saveRequirements([fieldChange('party', { state: 'value', value: party, strength: null })])
    expect(saved.rejected).toEqual([])
    await page.goto('/trip/requirements')
    await page.locator('.v2-req-toggle').click()
    const durations = page.locator('#visit_durations')
    await durations.getByRole('button', { name: '添加要求' }).click()
    const mealHint = page.locator('#meal_authorizations').getByText(/4 人及以上用餐建议/)
    const durationHint = durations.getByText(/多人用餐建议/)
    const input = page.getByLabel('第一楼停留分钟')
    const presets = page.getByRole('group', { name: '第一楼用餐时长' })
    const save = async (minutes: number) => {
      await expect(input).toHaveValue(String(minutes))
      const response = page.waitForResponse(r => r.url().endsWith('/requirements') && r.request().method() === 'PATCH')
      await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
      const result = await (await response).json()
      expect(result.rejected).toEqual([])
      expect(result.fields.visit_durations.value['vendor:f3_diyilou'].minutes).toBe(minutes)
      await expect(page.getByRole('button', { name: '生成方案', exact: true })).toBeVisible()
    }
    if (size === 2) {
      await expect(mealHint).toHaveCount(0)
      await expect(durationHint).toHaveCount(0)
      await expect(durations.locator('.v2-meal-presets')).toHaveCount(0)
    } else {
      await expect(mealHint).toBeVisible()
      await expect(durationHint).toBeVisible()
      await expect(durations.locator('.v2-meal-presets')).toHaveCount(2)
      await expect(presets.getByRole('button')).toHaveText(['60 分钟', '75 分钟', '90 分钟'])
      await noOverflow(page)
      const button = presets.getByRole('button', { name: '75 分钟' })
      await button.click()
      await expect(button).toHaveAttribute('aria-pressed', 'true')
      await save(75)
      await presets.getByRole('button', { name: '60 分钟' }).click()
      await save(60)
    }
    await generate(page)
    const card = page.locator('.v2-activity').filter({ hasText: '第一楼' })
    await expect(card).toBeVisible()
    await noOverflow(page)
    if (size === 2) {
      await expect(card.getByText(/多人用餐建议/)).toHaveCount(0)
      await expect(card.locator('.v2-meal-presets')).toHaveCount(0)
      return
    }
    await expect(card.getByText('多人用餐建议留 75–90 分钟')).toBeVisible()
    await card.getByRole('link', { name: '75 分钟' }).click()
    await expect(page).toHaveURL(/duration_item=vendor(%3A|:)f3_diyilou&duration_minutes=75&duration_preset=1&duration_trip_id=[^&#]+&duration_base=[^&#]+#visit_durations$/)
    await expect(input).toBeFocused()
    await save(75)
    await page.goto('/trip/requirements#visit_durations')
    await expect(input).toHaveValue('75')
  })
}

test('UX4 party edits show dish presets only from four travelers and leave other stops unchanged', async ({ page }, info) => {
  if (info.project.name === 'mobile') await page.setViewportSize({ width: 375, height: 812 })
  const travel = await seedPage(page)
  await travel.basketWrite('food:f8_served', { priority: 'want' })
  await travel.confirmInterests()
  await page.goto('/trip/requirements#visit_durations')
  const dish = page.locator('[data-duration-item="food:f8_served"]')
  await expect(dish).toBeVisible()
  const party = page.getByLabel('人数', { exact: true })
  const buttons = page.locator('#visit_durations .v2-meal-presets button')
  await party.clear()
  await expect(buttons).toHaveCount(0)
  await party.fill('3')
  await expect(buttons).toHaveCount(0)
  await party.fill('4')
  await expect(buttons).toHaveText(['60 分钟', '75 分钟', '90 分钟'])
  await buttons.last().click()
  await expect(dish).toHaveValue('90')
  await expect(page.locator('[data-duration-item="place:f3_garden"]')).toHaveValue('120')
  await noOverflow(page)
})

for (const preset of [false, true]) {
  test(`UX4 editing a different stop preserves saved meal duration (${preset ? 'preset' : 'adjust'})`, async ({ page }) => {
    const travel = await seedPage(page, undefined, undefined, true)
    const vendor = 'vendor:f3_diyilou'
    const garden = 'place:f3_garden'
    const saved = await travel.saveRequirements([
      fieldChange('party', { state: 'value', value: { size: 4 }, strength: null }),
      fieldChange('visit_durations', { state: 'value', value: { [vendor]: { minutes: 45 } }, strength: null }),
    ])
    expect(saved.rejected).toEqual([])
    await page.goto(`/trip/requirements?duration_item=${vendor}&duration_minutes=${preset ? `75&duration_preset=1&duration_trip_id=${travel.state.trip!.trip_id}&duration_base=45` : '90'}#visit_durations`)
    const meal = page.locator(`[data-duration-item="${vendor}"]`)
    await expect(meal).toHaveValue(preset ? '75' : '45')
    const patch = () => page.waitForResponse(r => r.url().endsWith('/requirements') && r.request().method() === 'PATCH')
    const autosave = patch()
    await page.locator(`[data-duration-item="${garden}"]`).fill('130')
    const response = await autosave
    const expected = { [vendor]: { minutes: 45 }, [garden]: { minutes: 130 } }
    expect(response.request().postDataJSON()).toMatchObject({
      autosave: true, changes: [{ field: 'visit_durations', value: expected }],
    })
    expect((await response.json()).fields.visit_durations.value).toEqual(expected)
    await expect(page.locator('.v2-req-bar-status')).not.toContainText('正在自动保存')
    const save = page.getByRole('button', { name: '保存出行条件', exact: true })
    if (preset) {
      await expect(meal).toHaveValue('75')
      const manual = patch()
      await save.click()
      expect((await (await manual).json()).fields.visit_durations.value).toEqual({ ...expected, [vendor]: { minutes: 75 } })
    }
    await expect(save).toHaveCount(0)
    await page.goto('/trip/requirements#visit_durations')
    await expect(meal).toHaveValue(preset ? '75' : '45')
  })
}

const mealId = 'vendor:f3_diyilou'
const mealChange = (minutes: number) => fieldChange('visit_durations', {
  state: 'value', value: { [mealId]: { minutes } }, strength: null,
})
const partyOfFour = () => fieldChange('party', { state: 'value', value: { size: 4 }, strength: null })
const mealPreset = (tripId: string, base = '45') =>
  `/trip/requirements?duration_item=${mealId}&duration_minutes=75&duration_preset=1&duration_trip_id=${tripId}&duration_base=${base}#visit_durations`

test('UX4 historical candidate and copied preset cannot change a different trip', async ({ page }) => {
  const travel = await seedPage(page, undefined, undefined, true)
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  expect((await travel.saveRequirements([partyOfFour(), mealChange(75)])).rejected).toEqual([])
  await page.goto('/trip/requirements')
  await generate(page)
  const candidate = page.url()
  const card = page.locator('.v2-activity').filter({ hasText: '第一楼' })
  const link = card.getByRole('link', { name: '75 分钟' })
  await expect(link).toBeVisible()
  const href = await link.getAttribute('href')
  await card.getByRole('button', { name: '调整这一站' }).click()
  await expect(card.getByLabel('停留分钟数')).toHaveValue('75')
  await expect(card.getByLabel('停留分钟数')).toHaveAttribute('step', '1')
  await travel.newTrip()
  await multidaySetup(travel, undefined, undefined, true)
  expect((await travel.saveRequirements([partyOfFour()])).rejected).toEqual([])
  await page.evaluate(id => localStorage.setItem('bl-v2-trip', id), travel.state.trip!.trip_id)
  await page.reload()
  await expect(page).toHaveURL(candidate)
  await expect(card).toBeVisible()
  await expect(link).toHaveCount(0)
  await page.goto(href!)
  await expect(page.getByLabel('第一楼停留分钟')).toHaveValue('')
  await expect(page).not.toHaveURL(/duration_preset|duration_minutes|duration_trip_id|duration_base/)
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toHaveCount(0)
  const patch = page.waitForResponse(r => r.url().endsWith('/requirements') && r.request().method() === 'PATCH')
  await page.locator('[data-duration-item="place:f3_garden"]').fill('130')
  expect((await (await patch).json()).fields.visit_durations.value).toEqual({ 'place:f3_garden': { minutes: 130 } })
  await travel.refresh()
  expect(travel.state.requirements!.fields.visit_durations.value?.[mealId]).toBeUndefined()
})

test('UX4 refresh drops a pending preset when another client changes this meal', async ({ page }) => {
  const travel = await seedPage(page, undefined, undefined, true)
  expect((await travel.saveRequirements([partyOfFour(), mealChange(45)])).rejected).toEqual([])
  await page.goto(mealPreset(travel.state.trip!.trip_id))
  const input = page.getByLabel('第一楼停留分钟')
  await expect(input).toHaveValue('75')
  expect((await travel.saveRequirements([mealChange(90)])).rejected).toEqual([])
  await page.evaluate(async () => {
    const storePath = '/src/v2/store.ts'
    const { travel } = await import(storePath)
    await travel.refresh()
  })
  await expect(input).toHaveValue('90')
  await expect(page.getByText(/这家店的用餐时长已在别处改过/)).toBeVisible()
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toHaveCount(0)
  await expect(page).not.toHaveURL(/duration_preset|duration_minutes|duration_trip_id|duration_base/)
  const patch = page.waitForResponse(r => r.url().endsWith('/requirements') && r.request().method() === 'PATCH')
  await page.locator('[data-duration-item="place:f3_garden"]').fill('130')
  expect((await (await patch).json()).fields.visit_durations.value[mealId].minutes).toBe(90)
})

test('UX4 a full reload drops a preset whose meal was changed elsewhere', async ({ page }) => {
  const travel = await seedPage(page, undefined, undefined, true)
  expect((await travel.saveRequirements([partyOfFour(), mealChange(45)])).rejected).toEqual([])
  await page.goto(mealPreset(travel.state.trip!.trip_id))
  const input = page.getByLabel('第一楼停留分钟')
  await expect(input).toHaveValue('75')
  expect((await travel.saveRequirements([mealChange(90)])).rejected).toEqual([])
  await page.reload()
  await expect(input).toHaveValue('90')
  await expect(page.getByText(/这家店的用餐时长已在别处改过/)).toBeVisible()
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toHaveCount(0)
  await expect(page).not.toHaveURL(/duration_preset|duration_minutes|duration_trip_id|duration_base/)
})

test('UX4 saving consumes the preset and reload keeps only the meal anchor', async ({ page }) => {
  const travel = await seedPage(page, undefined, undefined, true)
  expect((await travel.saveRequirements([partyOfFour(), mealChange(45)])).rejected).toEqual([])
  await page.goto(mealPreset(travel.state.trip!.trip_id))
  const input = page.getByLabel('第一楼停留分钟')
  await expect(input).toHaveValue('75')
  const patch = page.waitForResponse(r => r.url().endsWith('/requirements') && r.request().method() === 'PATCH')
  await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
  expect((await (await patch).json()).fields.visit_durations.value[mealId].minutes).toBe(75)
  await expect(page).toHaveURL(/requirements\?duration_item=vendor(%3A|:)f3_diyilou#visit_durations$/)
  await travel.refresh()
  expect((await travel.saveRequirements([mealChange(90)])).rejected).toEqual([])
  await page.reload()
  await expect(input).toHaveValue('90')
  await expect(input).toBeFocused()
})
