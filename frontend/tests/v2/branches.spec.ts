import { test, expect, type Page } from '@playwright/test'
import { finished, lodging, memoryStore, multidaySetup } from './multiday-helpers'
import type { Candidate, Job, OpeningIssue, Trip } from '../../src/v2/types'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1(?::\d+)?\/)/, (route) => route.abort())
})

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

async function ready(page: Page) {
  await page.goto('/trip/requirements')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
}
function job(result: string | null, status = 'succeeded') {
  return {
    job_id: 'branch',
    trip_id: 't',
    status,
    business_result: result,
    is_current_input: true,
    cancel_requested: false,
    events: [],
    input: {},
    error: status === 'failed' ? { code: 'handler_failed' } : null,
    result_ref: {
      needs: [{ field: 'overnights', date: '2026-10-27', nights: ['2026-10-27'], requirement: 'blocking' }],
      gaps: [{ field: 'opening_rules', object_id: 'place:test', date: '2026-11-20' }],
      conflict_report_id: result === 'proven_conflict' ? 'report' : null,
    },
  }
}

test('planning checklist follows the real job stage, counts route lookups and only moves the bar forward', async ({ page }) => {
  await ready(page)
  await page.clock.setFixedTime(new Date('2026-11-23T09:02:00+08:00'))
  let status = 'queued'
  let progress: Record<string, unknown> | null = null
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: { ...job(null, status), progress } }))
  const box = page.getByTestId('planning-progress')
  const step = (key: string) => box.locator(`li[data-step="${key}"]`)
  const bar = box.getByRole('progressbar')
  const steps = async () => box.locator('li').evaluateAll((rows) => rows.map((row) => `${row.getAttribute('data-step')}:${row.getAttribute('data-state')}`))
  let lastPercent = 0
  const barValue = async () => Number(await bar.getAttribute('aria-valuenow'))
  const barMovedOn = async () => {
    await expect.poll(barValue).toBeGreaterThan(lastPercent)
    lastPercent = await barValue()
  }
  await page.goto('/trip/jobs/branch')
  await expect(page.getByRole('heading', { name: '正在为你安排行程' })).toBeVisible()
  await expect(step('start')).toHaveAttribute('data-state', 'current')
  await expect(step('start')).toContainText('排队中，马上开始')
  expect(await steps()).toEqual(['start:current', 'routes:pending', 'plan:pending', 'review:pending'])
  expect(await barValue()).toBe(0)

  status = 'preparing'
  progress = { stage: 'solve' }
  await expect(step('lodging')).toHaveAttribute('data-state', 'current')
  expect(await steps()).toEqual(['start:done', 'lodging:current', 'routes:pending', 'plan:pending', 'review:pending'])
  await barMovedOn()
  progress = { stage: 'routes', for_lodging: true, day_index: 1, day_count: 1, total: 40, done: 5, started_at: '2026-11-23T09:01:00+08:00' }
  await expect(step('lodging').getByRole('status')).toHaveText('已查 5/40 段')
  await barMovedOn()
  progress = { stage: 'solve' }
  await expect(step('lodging').getByRole('status')).toHaveCount(0)
  await barMovedOn()

  progress = { stage: 'routes', day_index: 2, day_count: 3, total: 270, done: 19, started_at: '2026-11-23T09:00:00+08:00' }
  await expect(step('routes').getByRole('status')).toHaveText('第 2/3 天：已查 19/270 段')
  expect(await steps()).toEqual(['start:done', 'lodging:done', 'routes:current', 'plan:pending', 'review:pending'])
  progress = { ...progress, done: 120 }
  await expect(step('routes').getByRole('status')).toHaveText('第 2/3 天：已查 120/270 段，这一天约还需 3 分钟')
  progress = { ...progress, done: 260 }
  await expect(step('routes').getByRole('status')).toHaveText('第 2/3 天：已查 260/270 段，这一天约还需不到 1 分钟')
  await barMovedOn()

  status = 'solving'
  progress = { stage: 'solve', started_at: '2026-11-23T09:01:52+08:00', max_seconds: 25 }
  await expect(step('plan').getByRole('status')).toHaveText('已用 8 秒，最多约 25 秒')
  expect(await steps()).toEqual(['start:done', 'lodging:done', 'routes:done', 'plan:current', 'review:pending'])
  await barMovedOn()
  await page.clock.setFixedTime(new Date('2026-11-23T09:02:30+08:00'))
  await expect(step('plan').getByRole('status')).toHaveText('已用 38 秒，快好了')
  await barMovedOn()

  // 求解时发现要换店会回头补查路程：清单如实回到这一步，进度条不倒退。
  progress = { stage: 'routes', day_index: 1, day_count: 3, total: 30, done: 2, started_at: '2026-11-23T09:02:20+08:00' }
  await expect(step('routes')).toHaveAttribute('data-state', 'current')
  await expect(step('plan')).toHaveAttribute('data-state', 'pending')
  expect(await barValue()).toBe(lastPercent)

  status = 'reviewing'
  progress = null
  await expect(step('review')).toHaveAttribute('data-state', 'current')
  expect(await steps()).toEqual(['start:done', 'lodging:done', 'routes:done', 'plan:done', 'review:current'])
  await barMovedOn()
  await expect(page.getByRole('button', { name: '取消' })).toBeVisible()
})

test('business branches retain conflict numbers, retry unfinished calculation and distinguish invalidation/failure', async ({
  page,
}) => {
  await ready(page)
  let current = job('proven_conflict'),
    retries = 0,
    cancels = 0
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: current }))
  await page.route('**/api/v2/conflict-reports/report', (route) =>
    route.fulfill({
      json: {
        scope: '当前日期与可用场次',
        involved: { items: ['目标甲', '目标乙'] },
        constraints: ['day_window'],
        explanation_facts: { available_minutes: 120, required_minutes: 150 },
      },
    }),
  )
  await page.route('**/api/v2/planning-jobs/branch/retry', async (route) => {
    retries++
    await route.fulfill({ json: { job: { ...job(null, 'queued'), job_id: 'retry' } } })
  })
  await page.route('**/api/v2/planning-jobs/retry', (route) =>
    route.fulfill({ json: { ...job(null, 'queued'), job_id: 'retry' } }),
  )
  await page.goto('/trip/jobs/branch')
  const conflict = page.getByTestId('proven-conflict')
  await expect(conflict).toContainText('按现在的条件排不下')
  await expect(conflict).toContainText('活动超出了你选的当天时间')
  await expect(conflict).not.toContainText(/day_window|available_minutes|required_minutes/)
  await page.goto('/trip/jobs/branch?debug=1')
  await expect(page.locator('.v2-facts')).toContainText('120')
  await expect(page.locator('.v2-facts')).toContainText('150')
  current = job('not_found_yet')
  await page.goto('/trip/jobs/branch')
  await expect(page.getByTestId('not-found-yet')).toContainText('这次还没找到合适的方案')
  await page.getByRole('button', { name: '再试一次' }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\/retry$/)
  expect(retries).toBe(1)
  current = job(null, 'invalidated')
  await page.goto('/trip/jobs/branch')
  await expect(page.getByRole('heading', { name: '条件已变化，此结果作废' })).toBeVisible()
  current = job(null, 'failed')
  await page.reload()
  await expect(page.getByText('这次没能排好行程，请重试', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '重试', exact: true })).toBeVisible()
  current = job(null, 'queued')
  await page.route('**/api/v2/planning-jobs/branch/cancel', async (route) => {
    cancels++
    current = job(null, 'cancelled')
    await route.fulfill({ json: { job: current } })
  })
  await page.reload()
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByRole('heading', { name: '任务已取消' })).toBeVisible()
  expect(cancels).toBe(1)
})

test('opening conflicts group consecutive closed days and show each segment outside the trip window', async ({ page }) => {
  await ready(page)
  const travel_window = { start: '14:30', end: '17:00' }
  const title = '开封府'
  const opening_issues: OpeningIssue[] = [{
    item_id: 'place:office', title, item_type: 'place',
    days: [
      ...['2026-12-01', '2026-12-02'].map((date) => ({
        date, reason: 'closed' as const, travel_window, places: [{ name: title, reason: 'closed' }],
      })),
      {
        date: '2026-12-03', reason: 'outside_hours', travel_window,
        places: [{
          name: title, reason: 'outside_hours', hours: [
            { start: 630, end: 840 },
            { start: 1050, end: 1260, last_entry: 1230 },
          ],
        }],
      },
    ],
  }]
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: {
    ...job('proven_conflict'), result_ref: { conflict_report_id: 'report', opening_issues },
  } }))
  await page.route('**/api/v2/conflict-reports/report', (route) => route.fulfill({ json: {
    constraints: ['opening_hours'], explanation_facts: { opening_issues },
  } }))

  await page.goto('/trip/jobs/branch')
  const conflict = page.getByTestId('proven-conflict')
  await expect(conflict.getByRole('heading', { name: '所选日期无法安排' })).toBeVisible()
  await expect(conflict.getByRole('listitem')).toHaveCount(2)
  const closed = conflict.getByRole('listitem').filter({ hasText: '2026-12-01、2026-12-02' })
  await expect(closed).toContainText(title)
  await expect(closed).toContainText('当日不开放')
  await expect(closed).not.toContainText('2026-12-03')

  const outsideHours = conflict.getByRole('listitem').filter({ hasText: '2026-12-03' })
  await expect(outsideHours).toContainText(title)
  await expect(outsideHours).toContainText('10:30–14:00、17:30–21:00（最晚入场 20:30）')
  await expect(outsideHours).toContainText(/14:30–17:00.*错开/)
  await expect(outsideHours).not.toContainText('当日不开放')
  await expect(conflict).toContainText('已保留你的选择')
  await expect(conflict).not.toContainText(/outside_hours|opening_hours/)
  await expect(page.getByTestId('need-facts')).toHaveCount(0)

  await conflict.getByRole('link', { name: '调整出游日期' }).click()
  await expect(page).toHaveURL(/\/trip\/requirements(?:#dates)?$/)
  await expect(page.getByLabel('开始日期', { exact: true })).toBeVisible()
  await page.goto('/trip/jobs/branch')
  await conflict.getByRole('link', { name: '查看素材篮' }).click()
  await expect(page).toHaveURL(/\/basket$/)
  await expect(page.getByRole('heading', { name: '旅行素材篮' })).toBeVisible()
})

test('opening conflicts distinguish the last admission from the closing time', async ({ page }) => {
  await ready(page)
  const title = '开封府'
  const date = '2026-12-01'
  const opening_issues: OpeningIssue[] = [{
    item_id: 'place:office', title, item_type: 'place',
    days: [{
      date, reason: 'outside_hours', travel_window: { start: '20:45', end: '21:30' },
      places: [{ name: title, reason: 'outside_hours', hours: [{ start: 1050, end: 1260, last_entry: 1230 }] }],
    }],
  }]
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: {
    ...job('proven_conflict'), result_ref: { opening_issues },
  } }))

  await page.goto('/trip/jobs/branch')
  const entry = page.getByTestId('proven-conflict').getByRole('listitem').filter({ hasText: date })
  await expect(entry).toContainText(title)
  await expect(entry).toContainText('营业时段为 17:30–21:00（最晚入场 20:30）')
  await expect(entry).toContainText('20:45–21:30 与营业时段有重叠，但重叠时段已停止入场')
  await expect(entry).not.toContainText(/错开|当日不开放/)
})

test('a cancelled booked performance, known closure and missing hours produce different messages', async ({ page }) => {
  await ready(page)
  const date = '2026-12-01'
  const opening_issues: OpeningIssue[] = [{
    item_id: 'program:show', title: '水上演出', item_type: 'program',
    days: [{ date, reason: 'session_cancelled', travel_window: { start: '09:00', end: '21:30' } }],
  }]
  let current: Job = {
    ...job('proven_conflict'),
    result_ref: { conflict_report_id: 'report', opening_issues },
  }
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: current }))
  await page.route('**/api/v2/conflict-reports/report', (route) => route.fulfill({ json: {
    constraints: ['opening_hours'], explanation_facts: { opening_issues },
  } }))

  await page.goto('/trip/jobs/branch')
  const conflict = page.getByTestId('proven-conflict')
  await expect(conflict.getByRole('heading', { name: '所选日期无法安排' })).toBeVisible()
  await expect(conflict.getByRole('listitem')).toContainText('水上演出')
  await expect(conflict.getByRole('listitem')).toContainText(date)
  await expect(conflict).toContainText('你预订的这场演出已取消')
  await expect(conflict).not.toContainText(/当日不开放|session_cancelled/)
  await expect(page.getByRole('heading', { name: '任务已取消' })).toHaveCount(0)

  const itemId = 'place:f3_fu'
  const travel = memoryStore()
  await travel.basketWrite(itemId, { priority: 'must' })
  await travel.confirmInterests()
  const { title } = travel.state.snapshot!.entries[0]
  await page.evaluate(({ owner, tripId }) => {
    localStorage.setItem('bl-v2-test-owner', owner)
    localStorage.setItem('bl-v2-trip', tripId)
  }, { owner: travel.state.owner, tripId: travel.state.trip!.trip_id })
  const closedDate = '2026-12-02'
  const travel_window = { start: '09:00', end: '21:30' }
  current = {
    ...job('need_facts'),
    result_ref: {
      gaps: [{
        field: 'opening_rules', object_type: 'catalog_item', item_id: itemId,
        object_id: itemId, reason: 'dated_rule_missing', requirement: 'blocking', date,
      }],
      opening_issues: [{
        item_id: itemId, title, item_type: 'place',
        days: [
          { date, reason: 'unknown', travel_window, places: [{ name: title, reason: 'unknown' }] },
          { date: closedDate, reason: 'closed', travel_window, places: [{ name: title, reason: 'closed' }] },
        ],
      }],
    },
  }
  await page.reload()
  const missing = page.getByTestId('need-facts')
  await expect(missing.getByRole('heading', { name: '还缺资料，暂时排不了' })).toBeVisible()
  const unknown = missing.getByRole('listitem')
  await expect(unknown).toContainText(title)
  await expect(unknown).toContainText(date)
  await expect(unknown).toContainText('你把这项设为必去，系统缺少这些日期可用于排程的开放时间。')
  await expect(unknown).not.toContainText(/2026-12-02|当日不开放/)
  const closed = missing.getByText('按现有营业规则，当日不开放。')
  await expect(closed).toContainText(title)
  await expect(closed).toContainText(closedDate)
  await expect(closed).not.toContainText(date)
  await expect(missing).not.toContainText(/已取消|dated_rule_missing/)
  await expect(conflict).toHaveCount(0)
})

test('a ready facts task resumes only after a click and renders the returned job', async ({ page }) => {
  await ready(page)
  const tripId = (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
  const source = { ...job('need_facts'), trip_id: tripId }
  const next = {
    ...job('feasible'), kind: 'resume_after_facts', trip_id: tripId, job_id: 'resumed',
    result_ref: { candidate_id: 'resumed-preview' },
  }
  let releaseTrip!: () => void
  const delayedTrip = new Promise<void>(resolve => { releaseTrip = resolve })
  let latestJob: NonNullable<Trip['latest_job']> = source
  let submissions = 0
  await page.route(`**/api/v2/trips/${tripId}`, async (route) => {
    const response = await route.fetch()
    await delayedTrip
    await route.fulfill({ response, json: {
      ...await response.json(), latest_job: latestJob,
      facts_resume: { state: 'ready', resolved: 1, open_blocking: 0, job_id: source.job_id },
    } })
  })
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: source }))
  await page.route('**/api/v2/planning-jobs/resumed', (route) => route.fulfill({ json: next }))
  await page.route(`**/api/v2/trips/${tripId}/planning-jobs`, async (route) => {
    submissions++
    expect(route.request().method()).toBe('POST')
    expect(route.request().postDataJSON()).toEqual({
      kind: 'resume_after_facts', resume_of_job_id: source.job_id, idempotency_key: expect.any(String),
    })
    expect(route.request().postDataJSON().idempotency_key).not.toBe('')
    latestJob = next
    await route.fulfill({ status: 201, json: { job: next } })
  })
  await page.goto('/trip/jobs/branch')
  try {
    await expect(page.getByTestId('need-facts')).toBeVisible()
    expect(submissions).toBe(0)
  } finally {
    releaseTrip()
  }
  await expect(page.getByRole('heading', { name: '资料已补齐' })).toBeVisible()
  await expect(page.getByTestId('need-facts')).toHaveCount(0)
  expect(submissions).toBe(0)
  await page.getByRole('button', { name: '继续生成', exact: true }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\/resumed$/)
  await expect(page.getByRole('heading', { name: '已找到可预览的方案' })).toBeVisible()
  await expect(page.getByRole('link', { name: '预览方案' })).toHaveAttribute('href', '/trip/candidates/resumed-preview')
  expect(submissions).toBe(1)

  await page.goBack()
  await expect(page.getByRole('link', { name: '查看最新任务' })).toHaveAttribute('href', '/trip/jobs/resumed')
  await expect(page.getByRole('button', { name: '继续生成', exact: true })).toHaveCount(0)
  expect(submissions).toBe(1)
})

test('a facts task does not resume another job or replace a newer job', async ({ page }) => {
  await ready(page)
  const tripId = (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
  const source = { ...job('need_facts'), trip_id: tripId }
  const next = { ...job('not_found_yet'), trip_id: tripId, job_id: 'newer' }
  let facts: Trip['facts_resume'] = { state: 'partial', resolved: 1, open_blocking: 1, job_id: source.job_id }
  let latestJob: NonNullable<Trip['latest_job']> = source
  let submissions = 0
  await page.route(`**/api/v2/trips/${tripId}`, async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...await response.json(), latest_job: latestJob, facts_resume: facts } })
  })
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: source }))
  await page.route('**/api/v2/planning-jobs/newer', (route) => route.fulfill({ json: next }))
  await page.route(`**/api/v2/trips/${tripId}/planning-jobs`, (route) => {
    submissions++
    return route.fulfill({ status: 500, json: { detail: 'unexpected_resume' } })
  })
  const resume = page.getByRole('button', { name: '继续生成', exact: true })
  async function visit() {
    await Promise.all([
      page.waitForResponse(response => response.url().endsWith(`/api/v2/trips/${tripId}`)),
      page.goto('/trip/jobs/branch'),
    ])
  }
  await visit()
  await expect(page.getByTestId('need-facts')).toBeVisible()
  await expect(resume).toHaveCount(0)

  facts = { state: 'ready', resolved: 1, open_blocking: 0, job_id: 'other' }
  await visit()
  await expect(page.getByTestId('need-facts')).toBeVisible()
  await expect(resume).toHaveCount(0)

  facts.job_id = source.job_id
  await visit()
  await expect(resume).toBeEnabled()
  latestJob = next
  await resume.click()
  await expect(page).toHaveURL(/\/trip\/jobs\/newer$/)
  await expect(page.getByRole('heading', { name: '这次还没找到合适的方案' })).toBeVisible()
  expect(submissions).toBe(0)
})

test('draft/current-input gates and version conflicts prevent confirmation from stale previews', async ({
  page,
}) => {
  await ready(page)
  let confirmable = false,
    current = true,
    writes = 0
  await page.route('**/api/v2/candidates/gated', (route) =>
    route.fulfill({
      json: {
        candidate_id: 'gated',
        job_id: 'preview-job',
        trip_id: 't',
        status: confirmable ? 'confirmable' : 'draft',
        is_current_input: current,
        confirmable,
        day: { date: '2026-10-27', activities: [] },
        costs: {},
        assumptions: [],
        interest_outcomes: [],
        review: { confirmable, issues: confirmable ? [] : [{ code: 'budget_incomplete' }] },
      },
    }),
  )
  await page.route('**/api/v2/planning-jobs/preview-job', (route) =>
    route.fulfill({ json: { input: { base_itinerary_version_id: null, progress_version: 0 } } }),
  )
  await page.route('**/api/v2/trips/t/itinerary/confirm', async (route) => {
    writes++
    current = false
    await route.fulfill({
      status: 409,
      json: { detail: 'base_version_conflict', kind: 'version_conflict' },
    })
  })
  await page.goto('/trip/candidates/gated')
  await expect(page.getByRole('region', { name: '确认方案' })).toContainText(
    '这个方案有问题，暂时不能确认。费用不完整，无法判断是否在预算内',
  )
  await expect(page.getByRole('button', { name: '确认这个方案' })).toHaveCount(0)
  confirmable = true
  current = false
  await page.reload()
  await expect(page.getByText('条件已变化，此结果作废')).toBeVisible()
  await expect(page.getByRole('button', { name: '确认这个方案' })).toHaveCount(0)
  current = true
  await page.reload()
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page.getByRole('alert')).toHaveText('版本已变化，请重新预览')
  await expect(page.getByRole('button', { name: '确认这个方案' })).toHaveCount(0)
  expect(writes).toBe(1)
})

const notesDate = '2026-10-27'
const openingHours = { code: 'regular_opening_hours', detail: '按常规营业时间，出发前请再核实。未逐日核实。' }
const hiddenAssumptions = [
  { code: 'meal_candidates_pruned', detail: '取榜单前五道菜各最近的一家可用门店' },
  { code: 'entry_overhead_estimate', detail: '进出园缓冲', minutes: 30 },
  { code: 'default_rest', detail: '采用默认休息' },
  { code: 'future_rule', detail: '新增加的内部规则' },
  ...['unavailable', 'rain', 'hot', 'severe'].map((kind) => ({
    code: `weather_${kind}`, date: notesDate, detail: '当天的天气提示',
  })),
]

async function mockCandidate(page: Page, overrides: Partial<Candidate>) {
  await ready(page)
  await page.route('**/api/v2/candidates/traveler-notes', (route) => route.fulfill({ json: {
    candidate_id: 'traveler-notes', job_id: 'notes-preview', trip_id: 't',
    status: 'confirmable', is_current_input: true, confirmable: true,
    day: { date: notesDate, activities: [] }, costs: {}, assumptions: [], interest_outcomes: [],
    review: { confirmable: true, issues: [] }, ...overrides,
  } }))
  await page.route('**/api/v2/planning-jobs/notes-preview', (route) =>
    route.fulfill({ json: { input: { base_itinerary_version_id: null, progress_version: 0 } } }),
  )
}

test('candidate shows only the three traveler notes and merges defaults', async ({ page }) => {
  const parkEstimate = { code: 'in_park_transition_estimate', minutes: 18 }
  await mockCandidate(page, { assumptions: [
    ...hiddenAssumptions, openingHours, { ...openingHours, detail: '另一处景点未逐日核实' },
    parkEstimate, parkEstimate,
    { code: 'default_day_window', detail: '未填写每日时间，按 08:30–20:45 安排' },
    { code: 'default_transport_modes', detail: '未填写交通方式，按步行和打车安排' },
  ] })
  await page.goto('/trip/candidates/traveler-notes')
  const notes = page.getByRole('region', { name: '出发前提醒' })
  const openingNote = '部分景点按常规营业时间安排，出发前请再核实当天是否开放。'
  await expect(notes.getByRole('listitem')).toHaveText([
    '你没有填写每日时间和交通方式，先按 08:30–20:45、步行和打车安排。 去修改',
    openingNote,
    '园内项目之间按每次约 18 分钟走动预留，实际可能更长。',
  ])
  await expect(notes.getByRole('link', { name: '去修改' })).toHaveAttribute('href', '/trip/requirements')
  await expect(page.getByText(openingNote, { exact: true })).toHaveCount(1)
  await expect(page.getByText(/假设与说明|复核问题|取榜单前五道菜|本次方案复核通过/)).toHaveCount(0)
  await expect(page.getByRole('button', { name: '确认这个方案' })).toBeEnabled()
})

test('candidate hides the reminder section when none of the notes are visible', async ({ page }) => {
  await mockCandidate(page, { assumptions: hiddenAssumptions })
  await page.goto('/trip/candidates/traveler-notes')
  await expect(page.getByRole('button', { name: '确认这个方案' })).toBeEnabled()
  await expect(page.getByRole('heading', { name: '出发前提醒' })).toHaveCount(0)
})

for (const { assumption, text } of [
  { assumption: { code: 'default_day_window', detail: '未填写每日时间，按 09:30–20:00 安排' },
    text: '你没有填写每日时间，先按 09:30–20:00 安排。' },
  { assumption: { code: 'default_transport_modes', detail: '未填写交通方式，按步行和打车安排' },
    text: '你没有填写交通方式，先按步行和打车安排。' },
]) {
  test(`candidate explains ${assumption.code} on its own`, async ({ page }) => {
    await mockCandidate(page, { assumptions: [assumption] })
    await page.goto('/trip/candidates/traveler-notes')
    const notes = page.getByRole('region', { name: '出发前提醒' })
    await expect(notes.getByRole('listitem')).toHaveText([`${text} 去修改`])
    await expect(notes.getByRole('link', { name: '去修改' })).toHaveAttribute('href', '/trip/requirements')
  })
}

test('draft confirmation card summarizes up to three review issues with activity names', async ({ page }) => {
  await mockCandidate(page, {
    status: 'draft', confirmable: false,
    day: { date: notesDate, activities: [{ activity_id: 'garden', title: '清明上河园', kind: 'park_visit',
      start: 600, end: 720, origin: 'basket', parent_activity_id: null, selected_vendor: null }] },
    review: { confirmable: false, issues: [
      { code: 'opening_rules', activity_id: 'garden' }, { code: 'budget_incomplete' },
      { code: 'sessions' }, { code: 'group_coverage' },
    ] },
  })
  await page.goto('/trip/candidates/traveler-notes')
  const card = page.getByRole('region', { name: '确认方案' })
  await expect(card).toContainText('这个方案有问题，暂时不能确认。开放时间 · 清明上河园、费用不完整，无法判断是否在预算内、场次等 4 项')
  await expect(card).toContainText('可以返回修改出行条件后重新生成。')
  await expect(card.getByRole('link', { name: '修改出行条件' })).toHaveAttribute('href', '/trip/requirements')
  await expect(card.getByRole('button', { name: '确认这个方案' })).toHaveCount(0)
  await expect(page.getByText(/\{|"code"|玩和吃都至少安排一项|复核问题/)).toHaveCount(0)
})

test('candidate explains interest outcomes and review problems without internal wording', async ({ page }) => {
  const outcomes = [
    ['not_selected_soft', 'not_selected_in_this_solution'],
    ['backup_not_used', 'backup_not_used'],
    ['diet_unverified', 'diet_unverified'],
    ['facts_missing', 'opening_rules'],
    ['user_info_missing', 'entry_authorizations'],
    ['proven_conflict', 'current_combination_infeasible'],
    ['review_rejected', 'engine_omitted_must'],
    ['not_found_yet', 'calculation_incomplete'],
    ['future_outcome', 'future_reason'],
  ]
  await mockCandidate(page, {
    status: 'draft', confirmable: false,
    interest_outcomes: outcomes.map(([status, reason], index) => ({
      item_id: `place:fixture_${index}`, group: 'play', priority: 'want', status, reason,
    })),
    review: { confirmable: false, issues: [{ code: 'opening_window' }, { code: 'meal_repeated' }, { code: 'future_issue' }] },
  })
  await page.goto('/trip/candidates/traveler-notes')
  const main = page.locator('.v2-narrow')
  await expect(main).toContainText('这次没排进去')
  await expect(main).toContainText('候补未用')
  await expect(main).toContainText('这家店是否符合你的忌口还不确定')
  const interests = page.getByRole('region', { name: '兴趣去向' })
  await expect(interests.getByRole('listitem').filter({ hasText: '缺少资料' })).toContainText('开放时间')
  await expect(interests.getByRole('listitem').filter({ hasText: '待补信息' })).toContainText('为看节目入园或为吃菜到店')
  await expect(main).toContainText('按现在的条件排不下')
  await expect(interests).toContainText('尚未排定')
  const confirmation = page.getByRole('region', { name: '确认方案' })
  await expect(confirmation).toContainText('这个方案有问题，暂时不能确认')
  await expect(confirmation).toContainText('活动排在开放时间之外')
  await expect(confirmation).toContainText('同一餐重复安排了')
  await expect(confirmation).toContainText('其他原因')
  await expect(main).not.toContainText(/硬|软|取舍|本轮|授权|口径|快照|缺口|事实|核验|草案|复核|试算|求解|约束|策略|兴趣组|覆盖|阻塞项|时间窗|资料待补|[a-z]+_[a-z]+/)
})

test('debug shows both panels below confirmation and deduplicates by code and detail', async ({ page }) => {
  await mockCandidate(page, {
    status: 'draft', confirmable: false,
    assumptions: [openingHours, openingHours, { ...openingHours, detail: '另一处景点未逐日核实' }],
    review: { confirmable: false, issues: [{ code: 'budget_incomplete' }] },
  })
  await page.goto('/trip/candidates/traveler-notes?debug=1')
  const assumptions = page.getByRole('region', { name: '假设与说明（调试）' })
  const review = page.getByRole('region', { name: '复核问题（调试）' })
  await expect(assumptions.locator('p')).toHaveText([
    `regular_opening_hours · ${openingHours.detail}`,
    'regular_opening_hours · 另一处景点未逐日核实',
  ])
  await expect(review.locator('pre')).toContainText('"code": "budget_incomplete"')
  await expect(page.locator('.v2-narrow > section').nth(-3)).toHaveAccessibleName('确认方案')
  await expect(page.locator('.v2-narrow > section').last()).toHaveAccessibleName('复核问题（调试）')
})

test('confirmed itinerary keeps traveler notes and hides the old panels', async ({ page }) => {
  await ready(page)
  const tripId = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  await page.route(`**/api/v2/trips/${tripId}`, async (route) => {
    const response = await route.fetch()
    const trip = await response.json()
    await route.fulfill({ response, json: { ...trip, current_itinerary_version_id: 'notes-version' } })
  })
  await page.route(`**/api/v2/trips/${tripId}/itinerary`, (route) => route.fulfill({ json: {
    itinerary_version_id: 'notes-version', lifecycle: 'confirmed', version_no: 1, progress_version: 0,
    date: notesDate, day: [], affected: [], versions: [], assumptions: [openingHours, ...hiddenAssumptions],
  } }))
  await page.goto('/trip/itinerary')
  await expect(page.getByRole('button', { name: '出发', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: '出发前提醒' })).toContainText(
    '部分景点按常规营业时间安排，出发前请再核实当天是否开放。',
  )
  await expect(page.getByText(/假设与说明|复核问题|本次方案复核通过/)).toHaveCount(0)
})

test('current itinerary explains withdrawn activities on the timeline', async ({ page }) => {
  await ready(page)
  const tripId = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  await page.route(`**/api/v2/trips/${tripId}`, async (route) => {
    const response = await route.fetch()
    const trip = await response.json()
    await route.fulfill({ response, json: { ...trip, current_itinerary_version_id: 'withdrawn-activities' } })
  })
  await page.route(`**/api/v2/trips/${tripId}/itinerary`, (route) => route.fulfill({ json: {
    itinerary_version_id: 'withdrawn-activities', lifecycle: 'confirmed', version_no: 1, progress_version: 0,
    date: notesDate, transfers: [], versions: [],
    day: [
      { activity_id: 'park', kind: 'park_visit', title: '清明上河园', origin: 'basket', start: 540, end: 720 },
      { activity_id: 'show', kind: 'session', parent_activity_id: 'park', title: '水上演出', origin: 'basket', start: 600, end: 630 },
    ],
    affected: [
      { activity_id: 'show', reason: 'session_withdrawn' },
      { activity_id: 'park', reason: 'item_withdrawn' },
    ],
  } }))

  await page.goto('/trip/itinerary')
  await expect(page.locator('#activity-show')).toContainText('这场演出已取消或调整，请重新安排')
  await expect(page.locator('#activity-park')).toContainText('这个地点的资料已下架，请重新安排')
  await expect(page.getByRole('button', { name: '可以让小汴梁重新安排今天后面的行程' })).toBeVisible()
  await expect(page.getByText(/session_withdrawn|item_withdrawn/)).toHaveCount(0)
})

test('adding optional advice keeps the frozen candidate confirmable', async ({ page }) => {
  const travel = await multidaySetup(undefined, '2031-11-21', '2031-11-22')
  await travel.saveOvernight('2031-11-21', lodging, travel.state.trip!.lodging_revision)
  const job = await finished(travel)
  const candidateId = job.result_ref!.candidate_id!
  await page.addInitScript(({ owner, tripId }) => {
    localStorage.setItem('bl-v2-test-owner', owner)
    localStorage.setItem('bl-v2-trip', tripId)
  }, { owner: travel.state.owner, tripId: travel.state.trip!.trip_id })

  await page.goto(`/trip/candidates/${candidateId}`)
  const confirm = page.getByRole('button', { name: '确认这个方案' })
  await expect(confirm).toBeEnabled()
  // 从详情页另加一项（不走空闲推荐的“加入并重新安排”，那会直接重排）：已生成的方案仍可确认。
  await page.goto('/item/place:s18_market')
  await page.locator('.v2-detail-hero').getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(page.locator('.v2-detail-hero').getByRole('button', { name: '✓ 已加入', exact: true })).toBeEnabled()
  await page.goto(`/trip/candidates/${candidateId}`)
  await expect(page.getByText('确认这个方案不会包含新加的项。', { exact: false })).toBeVisible()
  await expect(page.getByRole('link', { name: '去确认兴趣' })).toBeVisible()
  await confirm.click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await expect(page.getByTestId('free-time-suggestions')).toContainText('书店街夜市')
  await expect(page.locator('.v2-activity').filter({ hasText: '书店街夜市' })).toHaveCount(0)
})

test('form preserves default meals, partial adoption and prerequisites links', async ({
  page,
}) => {
  await page.clock.setFixedTime(new Date('2026-10-27T08:00:00+08:00'))
  await ready(page)
  await page.goto('/trip/requirements')
  await page.getByRole('link', { name: '填写日期 →', exact: true }).waitFor()
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByRole('link', { name: '去确认兴趣' })).toBeVisible()
  await expect(page.getByRole('link', { name: '去填人数' })).toBeVisible()
  await expect(page.getByRole('link', { name: '去填每天的时间' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: '去填交通方式' })).toHaveCount(0)
  await page.getByLabel('开始日期', { exact: true }).fill('2026-10-27')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-10-28')
  await expect(page.getByTestId('lodging-card')).toBeVisible()
  await expect(page.getByText(/多日规划即将上线/)).toHaveCount(0)
  await page.getByLabel('人数', { exact: true }).fill('2')
  await page.getByLabel('填写人群构成（可不填）').check()
  await page.getByLabel('成人' + '人数').fill('1')
  await expect(page.locator('#meal_authorizations').getByLabel('午餐', { exact: true }).first()).toBeChecked()
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.locator('#party')).toContainText('成人、儿童、老人加起来要等于总人数')
  const trip = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  const owner = await page.evaluate(() => localStorage.getItem('bl-v2-test-owner'))
  let saved = await (
    await page.request.get(`/api/v2/trips/${trip}/requirements`, {
      headers: { 'X-BL-Owner': owner! },
    })
  ).json()
  expect(saved.fields.dates.value).toEqual({ start_date: '2026-10-27', end_date: '2026-10-28' })
  expect(saved.fields.party.state).toBe('unset')
  expect(saved.fields.meal_authorizations.state).toBe('unset')
  await page.getByLabel('成人' + '人数').fill('2')
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  saved = await (
    await page.request.get(`/api/v2/trips/${trip}/requirements`, {
      headers: { 'X-BL-Owner': owner! },
    })
  ).json()
  expect(saved.fields.meal_authorizations.state).toBe('unset')
})
