import { test, expect, type Page } from '@playwright/test'
import { createTravelStore, safeStorage } from '../../src/v2/store'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})

async function setup(page: Page, confirm = true) {
  await page.goto('/trip/requirements')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  const identity = await page.evaluate(() => ({
    owner: localStorage.getItem('bl-v2-test-owner')!, trip: localStorage.getItem('bl-v2-trip')!,
  }))
  const persistence = safeStorage(() => { throw new Error('isolated coverage session') })
  persistence.set('bl-v2-test-owner', identity.owner)
  persistence.set('bl-v2-trip', identity.trip)
  const travel = createTravelStore(((url, init) =>
    fetch(new URL(String(url), 'http://127.0.0.1:8127'), init)) as typeof fetch, persistence)
  await travel.ensureTrip()
  if (confirm) {
    await travel.basketWrite('place:f3_garden', { priority: 'want' })
    await travel.confirmInterests()
  }
  const offers = [{ group: 'play', allowed: true, blocking_must_items: [] }]
  const job = {
    job_id: 'coverage', trip_id: identity.trip, kind: 'initial', status: 'succeeded',
    business_result: 'proven_conflict', is_current_input: true,
    input: { base_itinerary_version_id: null, progress_version: 0 },
    result_ref: { conflict_report_id: 'coverage-report', coverage_exception_offers: offers }, events: [],
  }
  await page.route('**/api/v2/planning-jobs/coverage', (route) => route.fulfill({ json: job }))
  await page.route('**/api/v2/conflict-reports/coverage-report', (route) => route.fulfill({
    json: { scope: '本次条件与候选范围', involved: { items: [] }, constraints: ['coverage:play'], explanation_facts: {} },
  }))
  await page.route('**/api/v2/candidates/draft', (route) => route.fulfill({
    json: {
      candidate_id: 'draft', trip_id: identity.trip, job_id: 'coverage', status: 'draft',
      is_current_input: true, confirmable: false, coverage_exception_offers: offers,
      day: { date: '2026-10-27', activities: [] }, review: { confirmable: false, issues: [] },
      assumptions: [], interest_outcomes: [], costs: {},
    },
  }))
  return { tripId: identity.trip, snapshotId: travel.state.trip!.current_interest_snapshot?.snapshot_id, job }
}

for (const [name, path] of [['job', '/trip/jobs/coverage'], ['candidate', '/trip/candidates/draft']]) {
  test(`${name} accepts a coverage exception with the current snapshot before regenerating`, async ({ page }) => {
    const { tripId, snapshotId, job } = await setup(page)
    expect(snapshotId).toBeTruthy()
    let accepted = false, starts = 0
    await page.route(`**/api/v2/trips/${tripId}/coverage-exceptions`, async (route) => {
      const body = route.request().postDataJSON()
      expect(body).toMatchObject({ group: 'play', source_job_id: 'coverage', provenance: { channel: 'card' } })
      expect(body.interest_snapshot_id).toBe(snapshotId)
      expect(body.idempotency_key).toBeTruthy()
      accepted = true
      await route.fulfill({ json: { exception_id: 'exception', status: 'active' } })
    })
    await page.route(`**/api/v2/trips/${tripId}/planning-jobs`, async (route) => {
      expect(accepted).toBe(true)
      starts++
      await route.fulfill({ json: { job: { ...job, job_id: 'regenerated', status: 'queued', business_result: null, result_ref: null } } })
    })
    await page.route('**/api/v2/planning-jobs/regenerated', (route) => route.fulfill({
      json: { ...job, job_id: 'regenerated', status: 'queued', result_ref: null, business_result: null },
    }))
    await page.goto(path)
    await expect(page.getByRole('heading', { name: '想玩的项目排不进去' })).toBeVisible()
    await page.getByRole('button', { name: '本次只安排吃', exact: true }).click()
    await expect(page.getByRole('status').filter({ hasText: '已记录，可重新生成' })).toBeVisible()
    expect(starts).toBe(0)
    await page.getByRole('button', { name: '重新生成', exact: true }).click()
    await expect(page).toHaveURL(/\/trip\/jobs\/regenerated$/)
    expect(starts).toBe(1)
  })

  test(`${name} disables coverage acceptance until the current snapshot is available`, async ({ page }) => {
    const { tripId, snapshotId } = await setup(page, false)
    expect(snapshotId).toBeUndefined()
    let requests = 0
    await page.route(`**/api/v2/trips/${tripId}/coverage-exceptions`, async (route) => {
      requests++
      await route.fulfill({ json: { exception_id: 'unexpected' } })
    })
    await page.goto(path)
    const button = page.getByRole('button', { name: '本次只安排吃', exact: true })
    await expect(button).toBeDisabled()
    await expect(page.getByRole('status').filter({ hasText: '请刷新后再试' })).toBeVisible()
    await button.dispatchEvent('click')
    await expect(button).toBeDisabled()
    expect(requests).toBe(0)
  })
}
