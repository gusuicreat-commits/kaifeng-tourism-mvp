import { expect, test, type Page } from '@playwright/test'
import { mockEndpoints, selectEndpoint, station, home } from './endpoint-helpers'

const day = '2026-10-27'

test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-10-26T16:30:00Z'))
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
  await mockEndpoints(page, [station, home])
})

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

async function openRequirements(page: Page) {
  await page.goto('/trip/requirements')
  await expect(page.getByRole('link', { name: '填写日期 →', exact: true })).toBeVisible()
}

async function saveRequirements(page: Page) {
  const receipt = page.waitForResponse((response) =>
    response.url().endsWith('/requirements') && response.request().method() === 'PATCH',
  )
  await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
  const response = await receipt
  expect(response.ok(), await response.text()).toBe(true)
  const result = await response.json()
  expect(result.rejected).toEqual([])
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toHaveCount(0)
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('还没保存')
  return result.fields
}

async function fill(page: Page, label: string, value: string) {
  const input = page.getByLabel(label, { exact: true })
  await input.fill(value)
  await expect(input).toHaveValue(value)
}

const MORE_FIELDS = ['pace', 'rest', 'walking_limit', 'play_eat_focus', 'visit_durations', 'spiciness',
  'taste_preferences', 'dietary_exclusions', 'crowd_preferences']
async function openMore(page: Page) {
  const toggle = page.locator('.v2-req-toggle')
  await expect(toggle).toBeVisible()
  if (await toggle.getAttribute('aria-expanded') === 'false') await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
}

async function openDetails(page: Page, field: string, summary: RegExp) {
  const details = page.locator(`#${field} details`).filter({ has: page.locator('summary', { hasText: summary }) })
  if (!(await details.evaluate((node: HTMLDetailsElement) => node.open))) await details.locator('summary').click()
}

async function expand(page: Page, field: string) {
  if (MORE_FIELDS.includes(field)) await openMore(page)
  const card = page.locator(`#${field}`)
  if (field === 'transport_modes') return card
  await card.getByRole('button', { name: field === 'day_windows' ? '调整' : '添加要求', exact: true }).click()
  return card
}

test('F23 saves today from the conditions page without touching either date', async ({ page }) => {
  await openRequirements(page)
  const dates = page.locator('#dates')
  const hint = dates.getByText('已按今天填好，玩多天就改结束日期（最多 3 天）', { exact: true })
  const missingDate = page.getByRole('link', { name: '填写日期 →', exact: true })
  const freeDays = page.locator('#free_days').getByRole('checkbox')
  const meals = page.locator('#meal_authorizations').getByLabel('午餐', { exact: true })
  const windows = await expand(page, 'day_windows')
  await windows.getByText('分别调整每天的时间', { exact: true }).click()
  const override = windows.getByLabel(day, { exact: true })

  await expect(dates.getByLabel('开始日期')).toHaveValue(day)
  await expect(dates.getByLabel('结束日期')).toHaveValue(day)
  await expect(hint).toBeVisible()
  await expect(page.getByText('有 1 项修改还没保存')).toBeVisible()
  await expect(page.getByRole('button', { name: '生成方案', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '保存并生成方案', exact: true })).toBeEnabled()
  await expect(freeDays).toHaveCount(0)
  await expect(override).toHaveCount(0)
  await expect(meals).toHaveCount(0)

  const saved = await saveRequirements(page)
  expect(saved.dates).toMatchObject({ state: 'value', value: { start_date: day, end_date: day } })
  expect(saved.meal_authorizations.state).toBe('unset')
  await expect(missingDate).toHaveCount(0)
  await expect(hint).toHaveCount(0)
  await expect(freeDays).toHaveCount(1)
  await expect(override).toBeVisible()
  await expect(meals).toBeChecked()
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByRole('link', { name: '去填人数' })).toBeVisible()
  await expect(page.getByRole('link', { name: '去填日期' })).toHaveCount(0)
})

test('F23 enforces date limits and keeps saved dates after today changes', async ({ page }) => {
  await openRequirements(page)
  const start = page.getByLabel('开始日期', { exact: true })
  const end = page.getByLabel('结束日期', { exact: true })
  await expect(start).toHaveAttribute('min', day)
  await expect(end).toHaveAttribute('min', day)
  await start.fill('2026-10-26')
  await expect(start).toHaveValue(day)
  await start.fill('2026-10-29')
  await expect(end).toHaveValue('2026-10-29')
  await expect(end).toHaveAttribute('min', '2026-10-29')
  await end.fill('2026-10-28')
  await expect(end).toHaveValue('2026-10-29')
  await end.fill('2026-10-30')

  const saved = await saveRequirements(page)
  expect(saved.dates).toMatchObject({ state: 'value', value: { start_date: '2026-10-29', end_date: '2026-10-30' } })
  await page.clock.setFixedTime(new Date('2026-10-31T08:00:00+08:00'))
  await page.reload()
  await expect(start).toHaveValue('2026-10-29')
  await expect(end).toHaveValue('2026-10-30')
  await expect(start).toHaveAttribute('min', '2026-10-31')
  await expect(page.getByText(/项修改还没保存/)).toHaveCount(0)
})

test('S19 saves a free day and allows disabling relaxed default rest', async ({ page }) => {
  await openRequirements(page)
  const freeDays = page.locator('#free_days')
  const optional = freeDays.getByLabel('自由活动日状态：可不填')
  await expect(optional).toBeAttached()
  await expect(optional).not.toHaveClass(/\bis-pending\b/)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', '2026-10-29')
  const free = freeDays.getByLabel('2026-10-28 这天留空 / 自由活动')
  await free.check()
  await expect(freeDays.getByLabel('自由活动日状态：已填写')).toBeAttached()
  const pace = await expand(page, 'pace')
  await pace.getByLabel('节奏', { exact: true }).selectOption('relaxed')
  await expect(page.getByText(/默认休息共 60 分钟/)).toBeVisible()
  const rest = page.getByLabel('关闭默认休息')
  await rest.check()
  const saved = await saveRequirements(page)
  expect(saved.free_days).toMatchObject({ state: 'value', strength: 'soft', value: ['2026-10-28'] })
  expect(saved.rest.value).toEqual({ needed: false, windows: [] })
  await page.reload()
  await openMore(page)
  await rest.uncheck()
  await free.uncheck()
  await expect(optional).toBeAttached()
  const cleared = await saveRequirements(page)
  expect(cleared.free_days.state).toBe('unset')
  expect(cleared.rest.state).toBe('unset')

  await free.check()
  await freeDays.getByRole('button', { name: '不设要求', exact: true }).click()
  await expect(free).not.toBeChecked()
  await expect(freeDays.getByLabel('自由活动日状态：无偏好')).toBeAttached()
  expect((await saveRequirements(page)).free_days).toMatchObject({ state: 'unlimited', value: null })
})

test('transport and budget categories keep first choices, clear to unset and can be selected again', async ({ page }) => {
  await openRequirements(page)
  await expect(page.getByLabel('交通方式状态：默认安排')).toBeAttached()
  await expect(page.getByRole('link', { name: '填写交通方式 →', exact: true })).toHaveCount(0)
  await expand(page, 'transport_modes')
  const walk = page.getByLabel('步行', { exact: true })
  const taxi = page.getByLabel('出租车', { exact: true })
  const transit = page.getByLabel('公交', { exact: true })
  await expect(walk).toBeChecked()
  await expect(taxi).toBeChecked()
  await transit.check()
  await taxi.uncheck()
  await expect(walk).toBeChecked()
  await expect(transit).toBeChecked()

  const budget = page.locator('#budget')
  await expect(budget.locator('label:has(input[type="checkbox"][value])')).toHaveText([
    '门票', '餐饮', '市内交通', '住宿', '购物', '其他',
  ])
  const shopping = budget.getByLabel('购物', { exact: true })
  await expect(budget.getByLabel('预算状态：待填写')).toBeVisible()
  await openDetails(page, 'budget', /^更多预算选项$/)
  await shopping.check()
  await fill(page, '预算金额', '120.5')
  await expect(shopping).toBeChecked()
  for (const label of ['门票', '餐饮', '市内交通', '住宿']) {
    const category = budget.getByLabel(label, { exact: true })
    await expect(category).toBeChecked()
    await category.uncheck()
  }
  const filled = await saveRequirements(page)
  expect(filled.transport_modes).toMatchObject({ state: 'value', value: ['walk', 'transit'] })
  expect(filled.budget).toMatchObject({ state: 'value', value: { amount_minor: 12050, categories: ['shopping'] } })

  await walk.uncheck()
  await transit.uncheck()
  await shopping.uncheck()
  const cleared = await saveRequirements(page)
  expect(cleared.transport_modes).toMatchObject({ state: 'unset', value: null })
  expect(cleared.budget).toMatchObject({ state: 'unset', value: null })
  await expect(page.getByLabel('交通方式状态：默认安排')).toBeAttached()
  await expect(page.getByLabel('预算金额', { exact: true })).toHaveValue('120.5')

  await transit.check()
  await walk.uncheck()
  await taxi.uncheck()
  await shopping.check()
  const reselected = await saveRequirements(page)
  expect(reselected.transport_modes).toMatchObject({ state: 'value', value: ['transit'] })
  expect(reselected.budget).toMatchObject({ state: 'value', value: { amount_minor: 12050, categories: ['shopping'] } })
})

test('a saved intercity-only budget shows defaults and can be cleared', async ({ page }) => {
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    const response = await route.fetch()
    const result = await response.json()
    result.fields.budget = { ...result.fields.budget, state: 'value', value: {
      amount_minor: 10000, currency: 'CNY', per: 'group', period: 'trip', mode: 'total', categories: ['intercity_transport'],
    } }
    await route.fulfill({ response, json: result })
  }, { times: 1 })
  await openRequirements(page)
  const budget = page.locator('#budget')
  await openDetails(page, 'budget', /^更多预算选项$/)
  for (const label of ['门票', '餐饮', '市内交通', '住宿']) {
    const category = budget.getByLabel(label, { exact: true })
    await expect(category).toBeChecked()
    await category.uncheck()
  }
  const saved = await saveRequirements(page)
  expect(saved.budget).toMatchObject({ state: 'unset', value: null })
})

test('intercity expenses show an exclusion notice in the form and a saved total on the expense card', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', day)
  await saveRequirements(page)

  const entry = page.getByTestId('expense-entry')
  const receipt = entry.getByText('另有往返大交通 ¥123.45，不计入预算', { exact: true })
  const form = entry.locator('form')
  const notice = form.getByText('往返大交通不计入预算。预算只算在开封的花费。', { exact: true })
  await expect(entry.getByText(/^另有往返大交通/)).toHaveCount(0)
  await entry.getByRole('button', { name: '记一笔已付费用' }).click()
  const category = form.getByLabel('已付费用类别', { exact: true })
  await expect(category.getByRole('option')).toHaveCount(7)
  await expect(notice).toHaveCount(0)
  await category.selectOption({ label: '往返大交通' })
  await expect(notice).toBeVisible()
  await category.selectOption('tickets')
  await expect(notice).toHaveCount(0)
  await category.selectOption('intercity_transport')
  await form.getByLabel('已付金额', { exact: true }).fill('123.45')
  await form.getByLabel(`费用对应 ${day}`, { exact: true }).check()
  await form.getByRole('button', { name: '记录已付费用' }).click()
  await expect(form).toHaveCount(0)
  await expect(receipt).toBeVisible()
  await page.reload()
  await expect(receipt).toBeVisible()
  await expect(form).toHaveCount(0)
})

test('first dates, times, party, endpoints and meal edits stay visible and submit their values', async ({ page }) => {
  await openRequirements(page)
  await expect(page.getByRole('link', { name: '填写每天的时间 →', exact: true })).toHaveCount(0)
  await expect(page.getByLabel('每天的时间状态：默认安排')).toBeAttached()
  await expect(page.getByLabel('每日开始', { exact: true })).toHaveCount(0)
  await expand(page, 'day_windows')
  await expect(page.getByLabel('每日开始', { exact: true })).toHaveValue('09:00')
  await expect(page.getByLabel('每日结束', { exact: true })).toHaveValue('21:30')
  await fill(page, '结束日期', '')
  await expect(page.getByLabel('日期状态：待填写')).toBeVisible()
  await fill(page, '结束日期', day)
  await expect(page.getByLabel('每天的时间状态：默认安排')).toBeAttached()
  await fill(page, '每日结束', '21:00')
  await expect(page.getByLabel('每天的时间状态：已填写')).toBeAttached()
  await page.getByText('分别调整每天的时间', { exact: true }).click()
  await page.getByLabel(day, { exact: true }).check()
  await fill(page, `${day}结束`, '20:00')
  const breakdown = page.getByLabel('填写人群构成（可不填）', { exact: true })
  await breakdown.check()
  await fill(page, '人数', '2')
  await fill(page, '成人人数', '2')
  // 学生算在年龄里，不单独占人数。
  await expect(page.locator('#party')).toContainText('成人（18–59 岁）')
  await fill(page, '学生人数', '1')
  await expect(breakdown).toBeChecked()
  await expect(page.getByLabel('人数状态：已填写')).toBeAttached()
  await selectEndpoint(page.locator('#start_point'), '起点', station.name, '高德地点')
  await selectEndpoint(page.locator('#end_point'), '终点', home.name, '高德地点')
  await expect(page.locator('#start_point')).toContainText(station.name)
  await expect(page.locator('#end_point')).toContainText(home.name)

  const lunch = page.getByLabel('午餐', { exact: true })
  await expect(lunch).toBeChecked()
  await page.getByLabel('早餐', { exact: true }).uncheck()
  await page.getByLabel('晚餐', { exact: true }).uncheck()
  await openDetails(page, 'meal_authorizations', /^调整用餐时段/)
  await expect(page.getByLabel(`${day}午餐开始`, { exact: true })).toHaveValue('11:00')
  await expect(page.getByLabel(`${day}午餐结束`, { exact: true })).toHaveValue('13:30')
  await fill(page, `${day}午餐开始`, '12:00')
  await fill(page, `${day}午餐结束`, '13:00')
  await fill(page, `${day}午餐停留分钟`, '30')
  await expect(lunch).toBeChecked()

  const fields = await saveRequirements(page)
  expect(fields).toMatchObject({
    dates: { state: 'value', value: { start_date: day, end_date: day } },
    day_windows: { state: 'value', value: {
      default: { start: '09:00', end: '21:00' }, overrides: { [day]: { start: '09:00', end: '20:00' } },
    } },
    party: { state: 'value', value: { size: 2, breakdown: { adult: 2, student: 1 } } },
    start_point: { state: 'value', value: { poi_id: station.poi_id } },
    end_point: { state: 'value', value: { poi_id: home.poi_id } },
    meal_authorizations: { state: 'value', value: {
      meals: [{ date: day, meal: 'lunch', window: { start: '12:00', end: '13:00' }, stay_min: 30 }],
    } },
  })
})

test('S20 keeps untouched meals unset and saves a dinner opt-out', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', day)
  const meals = page.locator('#meal_authorizations')
  for (const label of ['早餐', '午餐', '晚餐']) await expect(meals.getByLabel(label, { exact: true })).toBeChecked()
  expect((await saveRequirements(page)).meal_authorizations).toMatchObject({ state: 'unset', value: null })
  await meals.getByLabel('晚餐', { exact: true }).uncheck()
  const fields = await saveRequirements(page)
  expect(fields.meal_authorizations).toMatchObject({ state: 'value', value: { meals: [
    { date: day, meal: 'breakfast', window: { start: '07:00', end: '08:30' }, stay_min: 30 },
    { date: day, meal: 'lunch', window: { start: '11:00', end: '13:30' }, stay_min: 60 },
  ] } })
})

test('expanded optional controls submit the first edit from an unset field', async ({ page }) => {
  const target = { item_id: 'place:f6-regression', item_type: 'place', title: '测试景区' }
  const entry = { place_id: 'f6-regression', date: day, for_item_id: 'program:f6-regression' }
  await page.route(/\/api\/v2\/trips\/[^/]+$/, async (route) => {
    const response = await route.fetch()
    const trip = await response.json()
    await route.fulfill({ response, json: {
      ...trip,
      current_interest_snapshot: { snapshot_id: 'f6-regression' },
      latest_job: { job_id: 'f6-regression' },
    } })
  })
  await page.route('**/interests/snapshots/f6-regression', (route) => route.fulfill({ json: { entries: [target] } }))
  await page.route('**/planning-jobs/f6-regression', (route) => route.fulfill({ json: {
    is_current_input: true,
    result_ref: { needs: [{ field: 'entry_authorizations', object_id: 'entry-test', ...entry }] },
  } }))
  await openRequirements(page)

  for (const [name, label, value] of [
    ['pace', '节奏', 'relaxed'], ['play_eat_focus', '游玩美食侧重', 'eat'], ['spiciness', '辣度', 'none'],
  ]) {
    const select = (await expand(page, name)).getByLabel(label, { exact: true })
    await expect(select).toHaveValue('')
    await select.selectOption(value)
    await expect(select).toHaveValue(value)
  }
  for (const [name, label, value] of [
    ['walking_limit', '最多步行公里', '3.5'], ['taste_preferences', '口味', '咸鲜、清淡'],
    ['dietary_exclusions', '忌口', '花生'], ['visit_durations', '测试景区停留分钟', '45'],
  ]) {
    await expand(page, name)
    await fill(page, label, value)
  }
  const rest = page.locator('#rest')
  await expect(rest.getByText(/默认休息共 60 分钟/)).toBeVisible()
  await expect(rest.getByRole('checkbox', { name: '关闭默认休息', exact: true })).toBeVisible()
  const restNeeded = rest.getByLabel('需要固定休息', { exact: true })
  await restNeeded.check()
  await expect(restNeeded).toBeChecked()
  await rest.getByRole('button', { name: '添加休息时段', exact: true }).click()
  await fill(page, '分钟', '25')
  const crowd = (await expand(page, 'crowd_preferences')).getByLabel('尽量少排队', { exact: true })
  const authorize = (await expand(page, 'entry_authorizations')).getByLabel('同意只为看这场节目入园', { exact: true })
  await crowd.check()
  await authorize.check()
  await expect(crowd).toBeChecked()
  await expect(authorize).toBeChecked()

  const fields = await saveRequirements(page)
  expect(fields).toMatchObject({
    pace: { state: 'value', value: 'relaxed' },
    play_eat_focus: { state: 'value', value: 'eat' },
    spiciness: { state: 'value', value: { max: 'none' } },
    walking_limit: { state: 'value', value: { max_km: 3.5 } },
    taste_preferences: { state: 'value', value: ['咸鲜', '清淡'] },
    dietary_exclusions: { state: 'value', value: [{ text: '花生' }] },
    visit_durations: { state: 'value', value: { [target.item_id]: { minutes: 45 } } },
    rest: { state: 'value', value: { needed: true, windows: [{ start: '14:00', end: '16:00', duration_min: 25 }] } },
    crowd_preferences: { state: 'value', value: { avoid_crowds: false, avoid_queues: true } },
    entry_authorizations: { state: 'value', value: [entry] },
  })
  await crowd.uncheck()
  await authorize.uncheck()
  const cleared = await saveRequirements(page)
  expect(cleared.crowd_preferences).toMatchObject({ state: 'unset', value: null })
  expect(cleared.entry_authorizations).toMatchObject({ state: 'unset', value: null })
})

test('F23 submits prefilled dates together with a checked optional preference', async ({ page }) => {
  await openRequirements(page)
  const crowd = (await expand(page, 'crowd_preferences')).getByLabel('尽量少排队', { exact: true })
  await crowd.check()

  const patch = page.waitForRequest((request) =>
    request.url().endsWith('/requirements') && request.method() === 'PATCH',
  )
  await saveRequirements(page)
  expect((await patch).postDataJSON().changes).toEqual(expect.arrayContaining([
    expect.objectContaining({ field: 'dates', state: 'value', value: { start_date: day, end_date: day } }),
    expect.objectContaining({
      field: 'crowd_preferences', state: 'value', value: { avoid_crowds: false, avoid_queues: true },
    }),
  ]))
})

test('draft condition edits auto-save without clicking save and skip incomplete drafts', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', day)
  await fill(page, '人数', '2')
  await selectEndpoint(page.locator('#start_point'), '起点', station.name, '高德地点')
  await selectEndpoint(page.locator('#end_point'), '终点', home.name, '高德地点')
  await page.getByLabel('预算不限', { exact: true }).check()

  // 新行程还没确认兴趣：条件存好了也不能说“可以生成方案”，要指去确认兴趣
  await expect(page.locator('.v2-req-bar-status')).toContainText('条件已存好，还要先确认这次的兴趣')
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('可以生成方案')
  await expect(page.locator('.v2-req-bar-status').getByRole('link', { name: '去确认兴趣' })).toHaveAttribute('href', '/basket')
  await expect(page.getByRole('button', { name: '保存出行条件', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '生成方案', exact: true })).toBeEnabled()
  await expect(page.locator('.v2-missing')).toHaveCount(0)

  let patches = 0
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().endsWith('/requirements')) patches++
  })
  await page.getByLabel('填写人群构成（可不填）', { exact: true }).check()
  await fill(page, '成人人数', '1')
  await page.waitForTimeout(900)
  expect(patches).toBe(0)
  await expect(page.locator('#party')).not.toContainText('加起来要等于总人数')
  await expect(page.locator('.v2-req-bar-status')).toContainText('有 1 项修改还没保存')

  await fill(page, '成人人数', '2')
  await expect(page.locator('.v2-req-bar-status')).toContainText('条件已存好，还要先确认这次的兴趣')
  expect(patches).toBe(1)

  await page.reload()
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('2')
  await expect(page.getByLabel('成人人数', { exact: true })).toHaveValue('2')
  await expect(page.locator('#start_point')).toContainText(station.name)
  await expect(page.locator('#end_point')).toContainText(home.name)
})

async function pickDates(page: Page) {
  // 预填的日期游客没选定前不自动保存，先选一下日期。
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', day)
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
}

test('editing a field while auto-save is in flight keeps and saves the newer value', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  let releaseFirst!: () => void
  const heldFirst = new Promise<void>((resolve) => { releaseFirst = resolve })
  let firstStarted!: () => void
  const startedFirst = new Promise<void>((resolve) => { firstStarted = resolve })
  let patchCount = 0
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'PATCH') {
      patchCount++
      if (patchCount === 1) {
        firstStarted()
        await heldFirst
      }
    }
    await route.continue()
  })
  try {
    await fill(page, '人数', '2')
    await startedFirst
    await fill(page, '人数', '4')
    releaseFirst()
    await expect.poll(() => patchCount).toBe(2)
    await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
    await expect(page.getByLabel('人数', { exact: true })).toHaveValue('4')
    await page.reload()
    await expect(page.getByLabel('人数', { exact: true })).toHaveValue('4')
  } finally {
    releaseFirst?.()
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
})

test('auto-save never sends a field the traveller only emptied while typing, and marks itself as auto-save', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  const bodies: Record<string, unknown>[] = []
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().endsWith('/requirements')) bodies.push(request.postDataJSON())
  })
  await fill(page, '预算金额', '800')
  await expect.poll(() => bodies.length).toBe(1)
  expect(bodies[0]).toMatchObject({ autosave: true, changes: expect.arrayContaining([
    expect.objectContaining({ field: 'budget', state: 'value', base_revision: expect.any(Number) })]) })
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  // 改金额时先删空：不能自动存成“未设置”，否则剩余预算会按新预算重算。
  await fill(page, '预算金额', '')
  await page.waitForTimeout(900)
  expect(bodies).toHaveLength(1)
  await expect(page.locator('.v2-req-bar-status')).toContainText('有 1 项修改还没保存')
  await fill(page, '预算金额', '900')
  await expect.poll(() => bodies.length).toBe(2)
  expect(bodies[1]).toMatchObject({ changes: [expect.objectContaining({ field: 'budget', state: 'value',
    value: expect.objectContaining({ amount_minor: 90000 }) })] })
})

// 在浏览器里用另一个“窗口”的身份直接改条件（如小汴梁或另一台设备）。
async function changeElsewhere(page: Page, changes: Record<string, unknown>[]) {
  await page.evaluate(async (changes) => {
    const trip = localStorage.getItem('bl-v2-trip')
    const url = `/api/v2/trips/${trip}/requirements`
    const current = await (await fetch(url, { headers: { 'X-BL-CSRF': '1' } })).json()
    const response = await fetch(url, {
      method: 'PATCH', headers: { 'content-type': 'application/json', 'X-BL-CSRF': '1' },
      body: JSON.stringify({ expected_revision: current.revision, changes: changes.map((change) => ({ ...change, provenance: { channel: 'text' } })) }),
    })
    if (!response.ok) throw new Error(await response.text())
  }, changes)
}
async function savedFields(page: Page) {
  return page.evaluate(async () => {
    const trip = localStorage.getItem('bl-v2-trip')
    return (await (await fetch(`/api/v2/trips/${trip}/requirements`, { headers: { 'X-BL-CSRF': '1' } })).json()).fields
  })
}

test('an update elsewhere to another field is kept and this page still saves its own edit', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  await changeElsewhere(page, [{ field: 'pace', state: 'value', value: 'relaxed' }])
  // 这页还拿着旧版本号：第一次保存被拒，载入最新内容后自动重存人数，别处改的节奏不被盖掉。
  await fill(page, '人数', '3')
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  const saved = await savedFields(page)
  expect(saved.party.value.size).toBe(3)
  expect(saved.pace.value).toBe('relaxed')
})

test('leaving the page while a save is in flight still keeps the newest edit', async ({ page }) => {
  await openRequirements(page)
  let releaseFirst!: () => void
  const heldFirst = new Promise<void>((resolve) => { releaseFirst = resolve })
  let patchCount = 0
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'PATCH' && ++patchCount === 1) await heldFirst
    await route.continue()
  })
  try {
    await fill(page, '人数', '2')
    await expect.poll(() => patchCount).toBe(1)
    await fill(page, '人数', '4')
    await page.getByRole('link', { name: '发现', exact: true }).click()
    releaseFirst()
    await expect.poll(() => patchCount).toBe(2)
  } finally {
    releaseFirst?.()
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
  await page.goto('/trip/requirements')
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('4')
})

test('auto-save leaves remaining budgets for an explicit save', async ({ page }) => {
  await openRequirements(page)
  const bodies: Record<string, unknown>[] = []
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().endsWith('/requirements')) bodies.push(request.postDataJSON())
  })
  await fill(page, '人数', '3')
  await expect.poll(() => bodies.length).toBe(1)
  // 剩余预算每次保存都会重定费用基准：输入途中不自动保存。
  await page.locator('#budget details.v2-budget-more summary').click()
  await page.getByLabel('总预算还是剩余预算', { exact: true }).selectOption('remaining')
  await fill(page, '预算金额', '1000')
  await page.waitForTimeout(900)
  expect(bodies.flatMap((body) => body.changes as { field: string }[]).map((row) => row.field)).not.toContain('budget')
  await expect(page.locator('.v2-req-bar-status')).toContainText('项修改还没保存')
})

test('opening the page does not save the suggested dates on its own', async ({ page }) => {
  let patches = 0
  page.on('request', (request) => {
    if (request.method() === 'PATCH' && request.url().endsWith('/requirements')) patches++
  })
  await openRequirements(page)
  await page.waitForTimeout(900)
  await page.getByRole('link', { name: '发现', exact: true }).click()
  await page.waitForTimeout(300)
  expect(patches).toBe(0)
})

test('a change made elsewhere to a field being edited replaces it instead of writing the stale value back', async ({ page }, info) => {
  test.skip(info.project.name === 'mobile', '手机上小汴梁是整页打开，会离开条件页')
  await openRequirements(page)
  await pickDates(page)
  await fill(page, '人数', '2')
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  // 人群构成填到一半（合计不符），这一项先不自动保存。
  await page.getByLabel('填写人群构成（可不填）', { exact: true }).check()
  await fill(page, '成人人数', '1')
  // 同时别处（如小汴梁）把人数改成 5。
  await changeElsewhere(page, [{ field: 'party', state: 'value', value: { size: 5, breakdown: null } }])
  // 打开小汴梁会刷新条件：人数换成别处的最新内容，并说明一声。
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('status').filter({ hasText: '人数刚在别处改过，已换成最新内容' })).toBeVisible()
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('5')
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('还没保存')
  expect((await savedFields(page)).party.value).toMatchObject({ size: 5 })
})

test('a stale part of a field is not written back after this page saved something else', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  await fill(page, '预算金额', '1000')
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  // 这页正在存人数时，别处把预算金额改成 2000。
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  let changed = false
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'PATCH' && !changed) {
      changed = true
      await held
    }
    await route.continue()
  })
  const budget = (await savedFields(page)).budget.value
  await fill(page, '人数', '3')
  await expect.poll(() => changed).toBe(true)
  await changeElsewhere(page, [{ field: 'budget', state: 'value', value: { ...budget, amount_minor: 200000 } }])
  release()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  // 存完后页面换上别处的新金额；再只改按全程还是每天，也不会把金额写回 1000。
  await expect(page.getByLabel('预算金额', { exact: true })).toHaveValue('2000')
  await page.getByRole('radiogroup', { name: '预算按全程还是每天' }).getByLabel('每天').check()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  expect((await savedFields(page)).budget.value.amount_minor).toBe(200000)
})

test('changing the start date for a moment keeps the chosen free days', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', '2026-10-29')
  const freeDays = page.locator('#free_days')
  await freeDays.getByLabel('2026-10-27 这天留空 / 自由活动').check()
  await freeDays.getByLabel('2026-10-28 这天留空 / 自由活动').check()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  // 把开始日期临时改到 28 日：27 日的自由活动会被去掉，所以不自动保存，提示核对后点保存。
  await fill(page, '开始日期', '2026-10-28')
  await expect(page.locator('.v2-req-bar-status')).toContainText('核对后点保存')
  await page.waitForTimeout(900)
  expect((await savedFields(page)).dates.value.start_date).toBe(day)
  // 改回原来的日期，原来的勾选都还在。
  await fill(page, '开始日期', day)
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await expect(freeDays.getByLabel('2026-10-27 这天留空 / 自由活动')).toBeChecked()
  expect((await savedFields(page)).free_days.value).toEqual(['2026-10-27', '2026-10-28'])
  // 真要缩短日期就点保存，落在日期外的自由活动日一起去掉。
  await fill(page, '开始日期', '2026-10-28')
  await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('还没保存')
  const saved = await savedFields(page)
  expect(saved.dates.value).toEqual({ start_date: '2026-10-28', end_date: '2026-10-29' })
  expect(saved.free_days.value).toEqual(['2026-10-28'])
  // 存下后表单按实际保存的内容显示：再把日期扩回 27 日，27 日不会带着旧勾选被写回去。
  await fill(page, '开始日期', day)
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await expect(freeDays.getByLabel('2026-10-27 这天留空 / 自由活动')).not.toBeChecked()
  await freeDays.getByLabel('2026-10-29 这天留空 / 自由活动').check()
  await expect.poll(async () => (await savedFields(page)).free_days.value).toEqual(['2026-10-28', '2026-10-29'])
})

test('unchecking the last free day is saved on its own', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', '2026-10-28')
  const free = page.locator('#free_days').getByLabel('2026-10-28 这天留空 / 自由活动')
  await free.check()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await free.uncheck()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  expect((await savedFields(page)).free_days.state).toBe('unset')
})

test('meals for unsaved dates wait for the dates instead of replacing the saved days', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', '2026-10-29')
  await page.locator('#free_days').getByLabel('2026-10-27 这天留空 / 自由活动').check()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  // 开始日期改到 29 日要核对后才存；这时取消 29 日早餐，餐次也不能先按只剩 29 日的样子存进去。
  await fill(page, '开始日期', '2026-10-29')
  await page.getByLabel('早餐', { exact: true }).uncheck()
  await page.waitForTimeout(900)
  expect((await savedFields(page)).meal_authorizations.state).toBe('unset')
  await expect(page.locator('.v2-req-bar-status')).toContainText('核对后点保存')
})

test('leaving right after editing still saves the edit when another field changed elsewhere', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  await changeElsewhere(page, [{ field: 'pace', state: 'value', value: 'relaxed' }])
  // 本页还拿着旧版本号，改完人数马上离开：补存被拒后按新版本号重发。
  await page.getByLabel('人数', { exact: true }).fill('3')
  await page.getByRole('link', { name: '发现', exact: true }).click()
  await expect.poll(async () => (await savedFields(page)).party.value?.size).toBe(3)
  expect((await savedFields(page)).pace.value).toBe('relaxed')
})

test('save and generate stops on the conditions page when the edit met a change made elsewhere', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  await fill(page, '人数', '2')
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await changeElsewhere(page, [{ field: 'party', state: 'value', value: { size: 5, breakdown: null } }])
  await page.getByLabel('人数', { exact: true }).fill('3')
  await page.getByRole('button', { name: '保存并生成方案', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: '人数刚在别处改过，已换成最新内容' })).toBeVisible()
  await expect(page).toHaveURL(/\/trip\/requirements/)
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('5')
})

test('free days removed by a shorter trip do not come back when the trip grows again', async ({ page }) => {
  await openRequirements(page)
  await fill(page, '开始日期', day)
  await fill(page, '结束日期', '2026-10-29')
  const freeDays = page.locator('#free_days')
  await freeDays.getByLabel('2026-10-27 这天留空 / 自由活动').check()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await fill(page, '开始日期', '2026-10-28')
  await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
  await expect(page.locator('.v2-req-bar-status')).not.toContainText('还没保存')
  expect((await savedFields(page)).free_days.state).toBe('unset')
  await fill(page, '开始日期', day)
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await expect(freeDays.getByLabel('2026-10-27 这天留空 / 自由活动')).not.toBeChecked()
  await freeDays.getByLabel('2026-10-29 这天留空 / 自由活动').check()
  await expect.poll(async () => (await savedFields(page)).free_days.value).toEqual(['2026-10-29'])
})

test('save and generate also stops when the auto-save already on its way met a change made elsewhere', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  await fill(page, '人数', '2')
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  let started = false
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'PATCH' && !started) {
      started = true
      await held
    }
    await route.continue()
  })
  await page.getByLabel('人数', { exact: true }).fill('3')
  await expect.poll(() => started).toBe(true)
  await changeElsewhere(page, [{ field: 'party', state: 'value', value: { size: 5, breakdown: null } }])
  await page.getByRole('button', { name: '保存并生成方案', exact: true }).click()
  release()
  await expect(page.getByRole('status').filter({ hasText: '人数刚在别处改过，已换成最新内容' })).toBeVisible()
  await expect(page).toHaveURL(/\/trip\/requirements/)
  await expect(page.getByLabel('人数', { exact: true })).toHaveValue('5')
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('a meal unchecked while the previous meal edit is saving stays unchecked', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  let started = false
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    if (route.request().method() === 'PATCH' && !started) {
      started = true
      await held
    }
    await route.continue()
  })
  await page.getByLabel('午餐', { exact: true }).uncheck()
  await expect.poll(() => started).toBe(true)
  await page.getByLabel('晚餐', { exact: true }).uncheck()
  release()
  await expect(page.locator('.v2-req-bar-status')).toContainText('已自动保存')
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  await expect(page.getByLabel('晚餐', { exact: true })).not.toBeChecked()
  await expect(page.getByRole('status').filter({ hasText: '刚在别处改过' })).toHaveCount(0)
  const meals = (await savedFields(page)).meal_authorizations.value.meals.map((meal: { meal: string }) => meal.meal)
  expect(meals).toEqual(['breakfast'])
})

test('meal edits drafted for the old dates are not saved after the dates changed elsewhere', async ({ page }) => {
  await openRequirements(page)
  await pickDates(page)
  // 另一窗口把一天的行程延长到两天；本页还按一天的日期改餐次。
  await changeElsewhere(page, [{ field: 'dates', state: 'value', value: { start_date: day, end_date: '2026-10-28' } }])
  await page.getByLabel('晚餐', { exact: true }).uncheck()
  await expect(page.getByRole('status').filter({ hasText: '刚在别处改过，已换成最新内容' })).toBeVisible()
  await page.waitForTimeout(900)
  expect((await savedFields(page)).meal_authorizations.state).toBe('unset')
  await expect(page.getByLabel('结束日期', { exact: true })).toHaveValue('2026-10-28')
})

test('a multi-day trip sets a later first-day start beside the start point; later days keep the daily times', async ({ page }) => {
  await openRequirements(page)
  const startCard = page.locator('#start_point')
  const firstStart = startCard.getByLabel('第一天开始时间', { exact: true })
  await expect(firstStart).toHaveCount(0)
  await fill(page, '结束日期', '2026-10-28')
  await expect(firstStart).toBeVisible()
  await expect(firstStart).toHaveValue('09:00')
  // 选“从首个景点开始游玩”时也能填。
  await startCard.getByRole('radio', { name: '从首个景点开始游玩' }).check()
  await expect(firstStart).toBeVisible()
  await startCard.getByRole('radio', { name: '自定义出发地点' }).check()
  await selectEndpoint(startCard, '起点', station.name, '高德地点')
  await firstStart.fill('14:00')
  await firstStart.dispatchEvent('change')
  await expect(page.getByLabel('每天的时间状态：已填写')).toBeAttached()
  await expect(page.locator('#day_windows')).toContainText('另有 1 天单独设置')
  let saved = await saveRequirements(page)
  expect(saved.day_windows.value).toEqual({ default: { start: '09:00', end: '21:30' }, overrides: { [day]: { start: '14:00', end: '21:30' } } })
  // 和“分别调整每天的时间”里的第一天是同一项。
  const windows = await expand(page, 'day_windows')
  await windows.getByText('分别调整每天的时间', { exact: true }).click()
  await expect(windows.getByLabel(day, { exact: true })).toBeChecked()
  await expect(windows.getByLabel(`${day}开始`, { exact: true })).toHaveValue('14:00')
  // 晚于结束时间要提示；改回和每天一样就不再单独设置。
  await firstStart.fill('22:00')
  await firstStart.dispatchEvent('change')
  await expect(startCard.getByRole('alert')).toHaveText('第一天要早于 21:30 开始')
  await firstStart.fill('09:00')
  await firstStart.dispatchEvent('change')
  await expect(startCard.getByRole('alert')).toHaveCount(0)
  await expect(windows.getByLabel(day, { exact: true })).not.toBeChecked()
  saved = await saveRequirements(page)
  expect(saved.day_windows.value.overrides).toEqual({})
  const width = await page.evaluate(() => [document.documentElement.clientWidth, document.documentElement.scrollWidth])
  expect(width[1]).toBe(width[0])
})

test('the first-day start keeps the end of an evening said in chat that waits for the dates', async ({ page }) => {
  // 对话里说过“10 月 27 日晚上自己安排”，等日期定下才生效（到 18:00 结束）。
  const pending = [{ date: day, label: '10月27日晚上', window: { start: '09:00', end: '18:00' } }]
  await page.route('**/api/v2/trips/*/requirements', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), pending_free_periods: pending } })
  })
  await openRequirements(page)
  await fill(page, '结束日期', '2026-10-28')
  const firstStart = page.locator('#start_point').getByLabel('第一天开始时间', { exact: true })
  await expect(firstStart).toHaveValue('09:00')
  await firstStart.fill('14:00')
  await firstStart.dispatchEvent('change')
  const saved = await saveRequirements(page)
  expect(saved.day_windows.value).toEqual({ default: { start: '09:00', end: '21:30' }, overrides: { [day]: { start: '14:00', end: '18:00' } } })
})
