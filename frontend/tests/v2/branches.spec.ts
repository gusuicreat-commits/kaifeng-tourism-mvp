import { test, expect, type Page } from '@playwright/test'
import { finished, lodging, multidaySetup } from './multiday-helpers'

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

async function ready(page: Page) {
  await page.goto('/me')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  await expect(page.getByRole('button', { name: '换一个身份' })).toBeEnabled()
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

test('planning shows route progress and estimated time only while querying routes', async ({ page }) => {
  await ready(page)
  await page.clock.setFixedTime(new Date('2026-11-23T09:02:00+08:00'))
  let status = 'preparing'
  let done = 19
  await page.route('**/api/v2/planning-jobs/branch', (route) => route.fulfill({ json: {
    ...job(null, status),
    progress: { stage: 'routes', day_index: 2, day_count: 3, total: 270, done, started_at: '2026-11-23T09:00:00+08:00' },
  } }))
  await page.goto('/trip/jobs/branch')
  await expect(page.getByText('正在查第 2/3 天的路程：已查 19/270 段', { exact: true })).toBeVisible()
  done = 120
  await expect(page.getByText('正在查第 2/3 天的路程：已查 120/270 段，这一天约还需 3 分钟', { exact: true })).toBeVisible()
  done = 260
  await expect(page.getByText('正在查第 2/3 天的路程：已查 260/270 段，这一天约还需不到 1 分钟', { exact: true })).toBeVisible()
  status = 'solving'
  await expect(page.getByRole('heading', { name: '计算', exact: true })).toBeVisible()
  await expect(page.getByText('正在查第 2/3 天的路程', { exact: false })).toHaveCount(0)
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
  await expect(page.getByTestId('proven-conflict')).toContainText('这是对本次条件的结论')
  await expect(page.locator('.v2-facts')).toContainText('120')
  await expect(page.locator('.v2-facts')).toContainText('150')
  current = job('not_found_yet')
  await page.reload()
  await expect(page.getByTestId('not-found-yet')).toContainText('本次计算时限内还没找到方案')
  await page.getByRole('button', { name: '再试一次' }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\/retry$/)
  expect(retries).toBe(1)
  current = job(null, 'invalidated')
  await page.goto('/trip/jobs/branch')
  await expect(page.getByRole('heading', { name: '条件已变化，此结果作废' })).toBeVisible()
  current = job(null, 'failed')
  await page.reload()
  await expect(page.getByText('计算服务未能完成，请重试', { exact: true })).toBeVisible()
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
  await expect(page.getByText('这是草案，复核问题仍阻塞确认')).toBeVisible()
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

test('adding optional advice keeps the frozen candidate confirmable', async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  const travel = await multidaySetup(undefined, '2031-11-21', '2031-11-22')
  await travel.saveOvernight('2031-11-21', lodging)
  const job = await finished(travel)
  const candidateId = job.result_ref!.candidate_id!
  await page.addInitScript(({ owner, tripId }) => {
    localStorage.setItem('bl-v2-owner', owner)
    localStorage.setItem('bl-v2-trip', tripId)
  }, { owner: travel.state.owner, tripId: travel.state.trip!.trip_id })

  await page.goto(`/trip/candidates/${candidateId}`)
  const confirm = page.getByRole('button', { name: '确认这个方案' })
  await expect(confirm).toBeEnabled()
  const advice = page.getByTestId('free-time-suggestions').filter({ hasText: '书店街夜市' })
  await advice.getByRole('button', { name: '加入想去' }).click()
  await expect(advice.getByRole('button', { name: '✓ 已加入', exact: true })).toBeEnabled()
  await page.reload()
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
  await expect(page.getByRole('link', { name: '去填每日时间窗' })).toHaveCount(0)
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
  await expect(page.locator('#party')).toContainText('人群构成之和须等于人数')
  const trip = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  const owner = await page.evaluate(() => localStorage.getItem('bl-v2-owner'))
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
