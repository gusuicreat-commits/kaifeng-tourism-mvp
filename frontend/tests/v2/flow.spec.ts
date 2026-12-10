import { test, expect, type Page, type TestInfo } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { mockEndpoints, selectEndpoint } from './endpoint-helpers'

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

async function screenshot(page: Page, info: TestInfo, name: string) {
  const directory = path.resolve('test-results/v2-screens')
  await mkdir(directory, { recursive: true })
  await page.evaluate(() => {
    for (const image of document.images) image.loading = 'eager'
  })
  await page
    .waitForFunction(() => Array.from(document.images).every((image) => image.complete), undefined, {
      timeout: 5000,
    })
    .catch((error) => {
      if (error.name !== 'TimeoutError') throw error
    })
  await page.screenshot({
    path: path.join(directory, `${info.project.name}-${name}.png`),
    fullPage: false,
  })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
}
async function headers(page: Page) {
  return { 'X-BL-Owner': (await page.evaluate(() => localStorage.getItem('bl-v2-test-owner')))! }
}
async function api(page: Page, endpoint: string) {
  const response = await page.request.get(`/api/v2${endpoint}`, { headers: await headers(page) })
  expect(response.ok(), await response.text()).toBe(true)
  return response.json()
}
async function initial(page: Page) {
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('一城风物，随心入行')
  // 只是打开首页不建行程；第一次加素材、填条件时才建。
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-trip'))).toBeNull()
  await expect(page.locator('.v2-catalog-grid article').first()).toBeVisible()
}
async function interests(page: Page, info?: TestInfo, missingEnd = false) {
  await initial(page)
  if (info) await screenshot(page, info, 'home')
  await page.getByRole('link', { name: '发现', exact: true }).click()
  await page.getByLabel('搜索目录').fill('清明')
  await page.getByRole('button', { name: '搜索', exact: true }).click()
  const card = page
    .locator('.v2-catalog-grid article')
    .filter({ has: page.getByRole('heading', { name: '清明上河园', exact: true }) })
  await expect(card).toBeVisible()
  if (info) await screenshot(page, info, 'catalog')
  await card.getByRole('link').click()
  await page.getByLabel('查看日期').fill('2026-10-27')
  await expect(page.getByRole('heading', { name: '2026-10-27 开放时间' })).toBeVisible()
  await page.getByLabel('兴趣等级').selectOption('must')
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(page.locator('.v2-basket-feedback')).toHaveText('已加入素材篮 · 必去')
  if (info) await screenshot(page, info, 'detail')
  const parkPath = new URL(page.url()).pathname
  const park = await api(
    page,
    `/catalog/${decodeURIComponent(parkPath.split('/').pop()!)}?date=2026-10-27`,
  )
  let program: any = null
  for (const brief of park.programs) {
    if (missingEnd && brief.program_id !== 'prg_hist_qms_program_055') continue
    const detail = await api(page, `/catalog/program:${brief.program_id}?date=2026-10-27`)
    if (missingEnd && detail.sessions.items.some((session: any) => session.ends_at)) continue
    if (
      detail.sessions.items.some(
        (session: any) =>
          (missingEnd ? !session.ends_at : !!session.ends_at) &&
          session.starts_at.slice(11, 16) >= '09:00' &&
          (missingEnd ? session.starts_at.slice(11, 16) <= '18:00' : session.ends_at.slice(11, 16) <= '21:00'),
      )
    ) {
      program = detail
      break
    }
  }
  expect(
    program,
    `Imported garden data must have a dated program ${missingEnd ? 'without' : 'with'} an end`,
  ).toBeTruthy()
  const programs = page.getByRole('region', { name: '园内节目', exact: true })
  await programs.getByLabel('筛选园内节目').fill(program.name)
  await programs.getByRole('link', { name: program.name, exact: true }).click()
  await expect(page.getByTestId('dated-session').first()).toBeVisible()
  if (missingEnd) await page.getByLabel('兴趣等级').selectOption('must')
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(page.locator('.v2-basket-feedback')).toHaveText(`已加入素材篮 · ${missingEnd ? '必去' : '想去'}`)
  await page.getByRole('link', { name: /^旅行素材篮（2 项）$/ }).click()
  await page.getByRole('button', { name: '确定此行兴趣点' }).click()
  await expect(page.getByText('兴趣确认于', { exact: false })).toBeVisible()
  if (info) await screenshot(page, info, 'basket')
  await page.getByRole('link', { name: '填写出行条件' }).click()
  return { park, program }
}
async function openMore(page: Page) {
  const toggle = page.locator('.v2-req-toggle')
  await expect(toggle).toBeVisible()
  if (await toggle.getAttribute('aria-expanded') === 'false') await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
}
async function conditions(page: Page, park: any, duration: boolean) {
  await mockEndpoints(page)
  await expect(page.getByLabel('日期状态：待填写', { exact: true })).toBeVisible()
  await page.getByLabel('开始日期', { exact: true }).fill('2026-10-27')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-10-27')
  await page.locator('#day_windows').getByRole('button', { name: '调整', exact: true }).click()
  await page.getByLabel('每日开始', { exact: true }).fill('09:00')
  await page.getByLabel('每日结束', { exact: true }).fill('21:00')
  await selectEndpoint(page.locator('#start_point'), '起点', park.title, '目录地点')
  await page.locator('#end_point').getByRole('button', { name: '与起点相同' }).click()
  await page.getByLabel('人数', { exact: true }).fill('2')
  await page.getByLabel('出租车', { exact: true }).uncheck()
  await page.getByLabel('不用帮我安排吃饭', { exact: true }).check()
  await page.getByLabel('预算不限', { exact: true }).check()
  await expect(page.locator('#meal_authorizations').getByLabel('午餐', { exact: true })).toBeDisabled()
  await expect(page.getByLabel('预算金额', { exact: true })).toBeDisabled()
  if (duration) {
    await openMore(page)
    await page.locator('#visit_durations').getByRole('button', { name: '添加要求', exact: true }).click()
    await page.getByLabel(`${park.title}停留分钟`, { exact: true }).fill('240')
  }
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await expect(page.getByText('还缺：', { exact: false })).toHaveCount(0)
  await expect(page.locator('.v2-missing')).toHaveCount(0)
  await expect(page.getByLabel('交给我们安排的餐次状态：不安排')).toBeAttached()
  await expect(page.getByLabel('预算状态：不限')).toBeAttached()
}

test('direct conditions persist values, clear fields and stay within the viewport', async ({ page }, info) => {
  await page.goto('/trip/requirements')
  const missing = page.locator('.v2-missing')
  const firstDate = page.getByLabel('开始日期', { exact: true })
  const party = page.getByLabel('人数', { exact: true })
  const walking = page.locator('#walking_limit')
  const save = page.getByRole('button', { name: '保存出行条件', exact: true })
  const notice = page.locator('.v2-feedback [role=status]')
  const basicFields = ['日期', '人数']
  const defaultedFields = ['每天的时间', '交通方式']
  const directory = 'test-results/v2-screens'
  await mkdir(directory, { recursive: true })
  async function capture(stage: string) {
    await page.evaluate(() => scrollTo(0, 0))
    expect(await page.evaluate(() => document.body.innerText)).not.toMatch(/未设置|明确填写/)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: `${directory}/f6-${info.project.name}-${stage}.png`, fullPage: true })
  }
  await expect(missing.locator('strong')).toHaveText(/^还缺：日期(?:、|$)/)
  for (const name of basicFields) {
    await expect(missing.getByRole('link', { name: `填写${name} →`, exact: true })).toBeVisible()
    await expect(page.getByLabel(`${name}状态：待填写`)).toBeVisible()
  }
  for (const name of defaultedFields) {
    await expect(missing.getByRole('link', { name: `填写${name} →`, exact: true })).toHaveCount(0)
    await expect(page.getByLabel(`${name}状态：默认安排`)).toBeAttached()
  }
  await expect(firstDate).toHaveValue('2026-10-27')
  await expect(party).toHaveValue('')
  await expect(walking.getByLabel('步行上限状态：可不填')).toBeAttached()
  await capture('initial')

  await missing.getByRole('link', { name: '填写日期 →', exact: true }).click()
  await expect(firstDate).toBeFocused()
  await firstDate.fill('2026-10-27')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-10-27')
  await page.locator('#day_windows').getByRole('button', { name: '调整', exact: true }).click()
  await page.getByLabel('每日开始', { exact: true }).fill('09:00')
  await page.getByLabel('每日结束', { exact: true }).fill('21:00')
  await party.fill('2')
  await page.getByLabel('公交', { exact: true }).check()
  const budgetAmount = page.getByLabel('预算金额', { exact: true })
  const unlimitedBudget = page.getByLabel('预算不限', { exact: true })
  await budgetAmount.fill('120')
  await unlimitedBudget.check()
  await expect(budgetAmount).toBeDisabled()
  await unlimitedBudget.uncheck()
  await expect(budgetAmount).toBeEnabled()
  await expect(budgetAmount).toHaveValue('120')
  await budgetAmount.fill('')
  await openMore(page)
  await walking.getByRole('button', { name: '添加要求', exact: true }).click()
  const pendingWalking = walking.getByLabel('步行上限状态：待填写')
  await expect(pendingWalking).toBeVisible()
  await expect(pendingWalking).toHaveClass(/\bis-pending\b/)
  await walking.getByLabel('最多步行公里').fill('3')
  await save.click()
  await expect(notice).toContainText('出行条件已保存')
  for (const name of [...basicFields, ...defaultedFields]) {
    await expect(missing.getByRole('link', { name: `填写${name} →`, exact: true })).toHaveCount(0)
    await expect(page.getByLabel(`${name}状态：已填写`)).toBeAttached()
  }
  const trip = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  expect((await api(page, `/trips/${trip}/requirements`)).fields.walking_limit)
    .toMatchObject({ state: 'value', value: { max_km: 3 } })
  await capture('partial')
  await page.reload()
  await expect(walking.getByLabel('最多步行公里')).toHaveValue('3')
  await openMore(page)
  await walking.getByRole('button', { name: '不设要求', exact: true }).click()
  await party.fill('')
  await expect(page.getByLabel('人数状态：待填写')).toBeVisible()
  await save.click()
  await expect(notice).toContainText('出行条件已保存')
  await expect(walking.getByLabel('步行上限状态：可不填')).toBeAttached()
  await expect(walking.getByLabel('最多步行公里')).toBeHidden()
  await expect(missing.getByRole('link', { name: '填写人数 →', exact: true })).toBeVisible()
  const { fields } = await api(page, `/trips/${trip}/requirements`)
  expect(fields.walking_limit).toMatchObject({ state: 'unset', value: null })
  expect(fields.party).toMatchObject({ state: 'unset', value: null })
})

test('real imported data: browse, confirm interests, plan, preview, confirm once, progress and correction', async ({
  page,
}, info) => {
  const errors: string[] = [],
    oldRequests: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    if (
      new URL(request.url()).pathname.startsWith('/api/') &&
      !new URL(request.url()).pathname.startsWith('/api/v2')
    )
      oldRequests.push(request.url())
  })
  const { park } = await interests(page, info, true)
  await conditions(page, park, true)
  await screenshot(page, info, 'requirements')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await screenshot(page, info, 'job')
  await page.getByRole('link', { name: '发现', exact: true }).click()
  await page.getByRole('link', { name: '继续查看方案任务', exact: true }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await page.reload()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await screenshot(page, info, 'job-result')
  await page.getByRole('link', { name: '预览方案' }).click()
  await expect(page.locator('[data-activity-kind=park_visit]')).toContainText('清明上河园')
  await expect(
    page.locator('[data-activity-kind=park_visit] [data-activity-kind=session]'),
  ).toHaveCount(1)
  await expect(page.getByRole('region', { name: '出发前提醒' })).toContainText(
    '园内项目之间按每次约 15 分钟走动预留，实际可能更长。',
  )
  await screenshot(page, info, 'candidate')
  let confirmations = 0
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/itinerary/confirm')) confirmations++
  })
  await page.getByRole('button', { name: '确认这个方案' }).evaluate((button: HTMLButtonElement) => {
    button.click()
    button.click()
  })
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await page.getByRole('button', { name: '行程管理' }).click()
  await expect(page.getByRole('heading', { name: '版本 1', exact: true })).toBeVisible()
  const tripId = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  expect((await api(page, `/trips/${tripId}/itinerary`)).versions).toHaveLength(1)
  expect(confirmations).toBe(1)
  await page.getByRole('button', { name: '出发', exact: true }).click()
  const parkRow = page.locator('[data-activity-kind=park_visit]')
  await parkRow.getByRole('button', { name: '到达', exact: true }).first().click()
  await expect(parkRow.locator(':scope > article > [data-testid=progress-state]')).toHaveText(
    '已到达',
  )
  await parkRow.getByRole('button', { name: '完成', exact: true }).first().click()
  await expect(parkRow.locator(':scope > article > [data-testid=progress-state]')).toHaveText(
    '已完成',
  )
  await screenshot(page, info, 'itinerary')
  await parkRow.getByRole('button', { name: '更正上一条', exact: true }).first().click()
  await parkRow.getByRole('button', { name: '保存更正', exact: true }).first().click()
  await expect(parkRow.locator(':scope > article > [data-testid=progress-state]')).toHaveText(
    '已到达',
  )
  await page.getByLabel('版本历史').selectOption('1')
  await expect(page.getByRole('heading', { name: '版本 1', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '结束旅行', exact: true }).click()
  await expect(page.getByText('旅行已结束', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: '地图', exact: true }).click()
  await expect(page.getByRole('heading', { name: '行程地图', exact: true })).toBeVisible()
  await screenshot(page, info, 'map')
  const mobile = page.viewportSize()!.width <= 768
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
  await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  await screenshot(page, info, 'assistant')
  await page.getByRole('button', { name: mobile ? '返回页面' : '关闭对话' }).click()
  await page.getByRole('link', { name: '我的', exact: true }).click()
  await screenshot(page, info, 'me')
  const before = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  await page.getByRole('button', { name: '新建一趟' }).click()
  await expect(page.getByRole('status').filter({ hasText: '已新建一趟行程' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).toMatch(/^[\da-f-]{36}$/)
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBe(before)
  expect(oldRequests).toEqual([])
  expect(errors).toEqual([])
})

test('R2 affected itinerary shows delay and opens the existing assistant', async ({ page }, info) => {
  const { park } = await interests(page, info, true)
  await conditions(page, park, true)
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案' }).click()
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await page.getByRole('button', { name: '出发', exact: true }).click()
  await expect(page.getByText('旅行中', { exact: true })).toBeVisible()
  await page.route('**/api/v2/trips/*/itinerary', async (route) => {
    try {
      const response = await route.fetch()
      const itinerary = await response.json()
      const activity = itinerary.days.flatMap((day: { activities: { activity_id: string }[] }) => day.activities)
      await route.fulfill({ response, json: { ...itinerary, affected: [
        { activity_id: activity[0].activity_id, reason: 'projected_late', minutes: 25 },
        { activity_id: activity[1].activity_id, reason: 'time_passed' },
      ] } })
    } catch {
      await route.continue().catch(() => {})
    }
  })
  try {
    await page.reload()
    const adjust = page.getByRole('button', { name: '可以让小汴梁重新安排今天后面的行程' })
    await adjust.waitFor({ state: 'visible', timeout: 10000 })
    await expect(page.getByText('预计晚到约 25 分钟', { exact: true })).toBeVisible()
    await expect(page.getByText('计划时间已过', { exact: true })).toBeVisible()
    await adjust.click()
    await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  } finally {
    await page.unrouteAll({ behavior: 'ignoreErrors' })
  }
})

test('estimated duration links to adjustment; changing date still exposes missing facts', async ({
  page,
}, info) => {
  const { park, program } = await interests(page, undefined, true)
  await conditions(page, park, false)
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await expect(page.getByTestId('need-user-info')).toHaveCount(0)
  const estimates = page.getByTestId('duration-estimates')
  await expect(estimates).not.toHaveAttribute('open', '')
  await estimates.getByText('可调整的估计').click()
  await expect(estimates.getByText(/约 \d+ 分钟（估计：/)).toBeVisible()
  await expect(estimates.getByText(/按你选的 1 个项目估算：入园 45 分钟/)).toBeVisible()
  const jobUrl = page.url()
  await page.getByRole('link', { name: '预览方案' }).click()
  await expect(page.getByText('演出时长为估计值，以现场为准')).toBeVisible()
  await expect(page.getByText(/按你选的 1 个项目估算：入园 45 分钟/)).toBeVisible()
  await screenshot(page, info, 's17-estimated-show')
  await page.goto(jobUrl)
  await estimates.getByText('可调整的估计').click()
  const adjust = estimates.getByRole('link', { name: '调整', exact: true })
  const minutes = new URL(await adjust.getAttribute('href') ?? '', page.url()).searchParams.get('duration_minutes')!
  await adjust.click()
  await expect(page).toHaveURL(/duration_item=.*#visit_durations$/)
  await expect(page.getByLabel(`${park.title}停留分钟`, { exact: true })).toHaveValue(minutes)
  await page.getByLabel('开始日期', { exact: true }).fill('2026-11-20')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-11-20')
  await expect(page.locator('.v2-missing')).toHaveCount(0)
  await expect(page.locator('.v2-req-bar-status')).toContainText('有 1 项修改还没保存')
  await expect(page.getByText('还缺：', { exact: false })).toHaveCount(0)
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('need-facts')).toContainText('开放时间', { timeout: 30000 })
  await expect(page.getByTestId('need-facts')).toContainText('2026-11-20')
  await screenshot(page, info, 'need-facts')
  await page.goto(`/item/${program.item_id}?date=2026-11-20`)
  await expect(page.getByTestId('no-sessions')).toHaveText(
    '该日期没有场次资料，最近有资料的日期：2026-10-27',
  )
  await expect(page.getByTestId('dated-session')).toHaveCount(0)
  await screenshot(page, info, 'detail-no-date')
})

test('AJ1 stop adjustments on the candidate re-plan through the shared endpoint', async ({ page }, info) => {
  const { park } = await interests(page)
  await conditions(page, park, true)
  await page.getByLabel('预算不限', { exact: true }).uncheck()
  await page.getByLabel('预算金额', { exact: true }).fill('1000')
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  const tripId = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  const budgetRequests: string[] = [], budgetStatuses: number[] = []
  const budgetPath = `/api/v2/trips/${tripId}/budget-summary`
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname === budgetPath) budgetRequests.push(url.searchParams.get('candidate_id') || '')
  })
  page.on('response', (response) => {
    if (new URL(response.url()).pathname === budgetPath) budgetStatuses.push(response.status())
  })
  const viewedCandidates: string[] = []
  async function preview() {
    await page.getByRole('link', { name: '预览方案' }).click()
    await expect(page.getByTestId('budget-summary').locator('dl')).toBeVisible()
    viewedCandidates.push(new URL(page.url()).pathname.split('/').at(-1)!)
  }
  const parkStop = page.locator('.v2-station').filter({ has: page.getByRole('heading', { name: park.title, exact: true }) }).first()
  // 改停留时长
  await preview()
  await parkStop.getByRole('button', { name: '调整这一站' }).click()
  await expect(parkStop.getByText('改动后会重新安排整份方案')).toBeVisible()
  await parkStop.getByLabel('停留分钟数').fill('180')
  await screenshot(page, info, 'aj1-stop-adjust')
  await parkStop.getByRole('button', { name: '改时长' }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  const requirements = await api(page, `/trips/${tripId}/requirements`)
  expect(requirements.fields.visit_durations.value[park.item_id].minutes).toBe(180)
  // 改到下午
  await preview()
  await parkStop.getByRole('button', { name: '调整这一站' }).click()
  await parkStop.getByRole('group', { name: '改到哪个时段' }).getByRole('button', { name: '下午' }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  expect(JSON.stringify((await api(page, `/trips/${tripId}`)).basket)).toContain('"time_label":"下午"')
  // 删掉这一站
  await preview()
  await parkStop.getByRole('button', { name: '调整这一站' }).click()
  await parkStop.getByRole('button', { name: '删掉这一站' }).click()
  await parkStop.getByRole('button', { name: '确认删掉' }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  expect(JSON.stringify((await api(page, `/trips/${tripId}`)).basket)).not.toContain(park.item_id)
  expect(budgetRequests).toEqual(viewedCandidates)
  expect(budgetStatuses).toEqual([200, 200, 200])
})

test('scripted show estimates and project totals stay readable on the candidate and itinerary', async ({ page }, info) => {
  await initial(page)
  const result = await page.evaluate(async () => {
    const storePath = '/src/v2/store.ts'
    const requirementsPath = '/src/v2/requirements.ts'
    const { travel } = await import(storePath)
    const { fieldChange } = await import(requirementsPath)
    const date = '2026-11-21'
    const endpoint = { place_id: 's17_garden', label: '清明上河园 · S17 合成用例', coordinate_system: 'unknown' }
    for (const item of ['place:s17_garden', 'program:s17_show1', 'program:s17_show2'])
      await travel.basketWrite(item, { priority: 'must' })
    await travel.confirmInterests()
    const values = { dates: { start_date: date, end_date: date }, party: { size: 1 }, transport_modes: ['walk'],
      day_windows: { default: { start: '09:00', end: '18:00' } }, start_point: endpoint, end_point: endpoint }
    const requirements = await travel.saveRequirements([
      ...Object.entries(values).map(([field, value]) => fieldChange(field, { state: 'value', value, strength: null })),
      ...['meal_authorizations', 'budget'].map((field) => fieldChange(field, { state: 'unlimited', value: null, strength: null })),
    ])
    return { rejected: requirements.rejected, job: await travel.startJob() }
  })
  expect(result.rejected).toEqual([])
  await page.goto(`/trip/jobs/${result.job.job_id}`)
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案' }).click()
  await expect(page.getByText('约 25 分钟（估计：小汴梁估计）')).toBeVisible()
  await expect(page.getByText('约 20 分钟（估计：小汴梁估计）')).toBeVisible()
  await expect(page.getByText(/园区停留共 125 分钟：自由游览 65 分钟（含入园）/)).toBeVisible()
  await screenshot(page, info, 's17-scripted-candidate')
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary/)
  await expect(page.getByText('演出时长为估计值，以现场为准')).toHaveCount(2)
  await screenshot(page, info, 's17-scripted-itinerary')
})

test('S17 candidate without selected park projects jumps to the dated park programs', async ({ page }) => {
  await initial(page)
  const job = await page.evaluate(async () => {
    const storePath = '/src/v2/store.ts'
    const requirementsPath = '/src/v2/requirements.ts'
    const { travel } = await import(storePath)
    const { fieldChange } = await import(requirementsPath)
    const date = '2026-11-21'
    const endpoint = { place_id: 's17_garden', label: '清明上河园 · S17 合成用例', coordinate_system: 'unknown' }
    await travel.basketWrite('place:s17_garden', { priority: 'must' })
    await travel.confirmInterests()
    const values = { dates: { start_date: date, end_date: date }, party: { size: 1 }, transport_modes: ['walk'],
      day_windows: { default: { start: '09:00', end: '18:00' } }, start_point: endpoint, end_point: endpoint }
    const requirements = await travel.saveRequirements([
      ...Object.entries(values).map(([field, value]) => fieldChange(field, { state: 'value', value, strength: null })),
      ...['meal_authorizations', 'budget'].map((field) => fieldChange(field, { state: 'unlimited', value: null, strength: null })),
    ])
    if (requirements.rejected.length) throw new Error(JSON.stringify(requirements.rejected))
    return travel.startJob()
  })
  await page.goto(`/trip/jobs/${job.job_id}`)
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await page.getByRole('link', { name: '预览方案' }).click()
  const duration = page.getByTestId('visit-duration').filter({ hasText: '未选园内项目时的时长上限' })
  await expect(duration.getByText('未选园内项目，参考游览时长按最多 4 小时安排。', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: '选几个想看的演出或景点，我按项目帮你算时间' }).click()
  await expect(page).toHaveURL(/\?date=2026-11-21#v2-program-heading$/)
  const programs = page.getByRole('region', { name: '园内节目', exact: true })
  await expect(programs.getByRole('heading', { name: '园内节目' })).toBeInViewport()
  await expect(programs.getByRole('link', { name: '测试短剧甲' })).toBeVisible()
  await expect(programs.getByText(/10:00 · 约 \d+ 分钟（估计）/)).toBeVisible()
})
