import { expect, test, type Page, type Route } from '@playwright/test'
import type { Candidate, Job } from '../../src/v2/types'

const date = '2031-11-27'
const faster = 'time-saving', cheaper = 'cost-saving'
const candidateUrl = (id: string) => `/trip/candidates/${id}`
const confirmLabel = '确认这个方案'
const costLabel = '换成省钱的'
const timeLabel = '换回省时的'
const costSummary = '少花约 119 元，路上多约 30 分钟。部分价格未知。'
const timeSummary = '路上少约 30 分钟，多花约 119 元。部分价格未知。'

function makeCandidate(id: string): Candidate {
  const isCheaper = id === cheaper
  const start = isCheaper ? 570 : 540
  return {
    candidate_id: id, job_id: `${id}-job`, trip_id: 'tradeoff-trip',
    status: 'confirmable', is_current_input: true, confirmable: true,
    day: { date, activities: [{ activity_id: 'visit', date, title: '清明上河园',
      start, end: start + 60, kind: 'visit', origin: 'basket', parent_activity_id: null, selected_vendor: null }] },
    costs: {}, assumptions: [], interest_outcomes: [], review: { confirmable: true, issues: [] },
    tradeoff_options: [{ candidate_id: isCheaper ? faster : cheaper, kind: isCheaper ? faster : cheaper,
      summary: isCheaper ? timeSummary : costSummary, action_label: isCheaper ? timeLabel : costLabel }],
  }
}

async function mockTrip(page: Page, options: {
  overrides?: Record<string, Partial<Candidate>>
  holdCheaper?: (route: Route) => void
} = {}) {
  const reads: string[] = []
  const writes: Record<string, unknown>[] = []
  let confirmed: string | undefined
  await page.route('**/api/v2/**', async (route) => {
    const apiPath = new URL(route.request().url()).pathname.replace('/api/v2', '')
    if (apiPath.startsWith('/candidates/')) {
      const id = apiPath.split('/').at(-1)!
      reads.push(id)
      if (id === cheaper && options.holdCheaper) {
        options.holdCheaper(route)
        return
      }
      const candidate = { ...makeCandidate(id), ...options.overrides?.[id] }
      if (confirmed) {
        candidate.status = confirmed === id ? 'confirmed' : 'superseded'
        candidate.is_current_input = false
        candidate.confirmable = false
      }
      await route.fulfill({ json: candidate })
      return
    }
    if (apiPath.startsWith('/planning-jobs/')) {
      const jobId = apiPath.split('/').at(-1)!
      const id = jobId.replace(/-job$/, '')
      // Deliberately distinct inputs to detect a previous view's confirmation versions leaking into this view.
      const input = id === cheaper ? { base_itinerary_version_id: 'base-2', progress_version: 4 }
        : { base_itinerary_version_id: null, progress_version: 0 }
      const job: Partial<Job> = { job_id: jobId, kind: id === 'trial' ? 'trial' : 'initial',
        status: 'succeeded', is_current_input: true, business_result: 'feasible', result_ref: { candidate_id: id }, input }
      await route.fulfill({ json: job })
      return
    }
    let json: unknown = {}
    switch (apiPath) {
      case '/trips':
      case '/trips/tradeoff-trip':
        json = { trip_id: 'tradeoff-trip', lifecycle: confirmed ? 'confirmed' : 'draft', overnights: [],
          current_itinerary_version_id: confirmed ? 'formal' : null,
          basket: { play: { must: [], want: [], backup: [] }, eat: { must: [], want: [], backup: [] } } }
        break
      case '/trips/tradeoff-trip/requirements': json = { fields: {}, open_questions: [] }; break
      case '/trips/tradeoff-trip/itinerary/confirm': {
        expect(route.request().method()).toBe('POST')
        const body = route.request().postDataJSON()
        writes.push(body)
        confirmed = body.candidate_id
        break
      }
      case '/trips/tradeoff-trip/itinerary':
        json = { itinerary_version_id: 'formal', source_candidate_id: confirmed, version_no: 1, lifecycle: 'confirmed',
          affected: [], versions: [], date, days: [makeCandidate(confirmed!).day] }
        break
    }
    await route.fulfill({ json })
  })
  return { reads, writes }
}

test('shows the default, switches only on request and confirms the alternative on its own', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const { reads, writes } = await mockTrip(page)
  await page.goto(`/trip/jobs/${faster}-job`)
  await page.getByRole('link', { name: /预览方案/ }).click()
  await expect(page).toHaveURL(candidateUrl(faster))
  const timeline = page.getByTestId('plan-days')
  const confirm = page.getByRole('region', { name: '确认方案' })
  await expect(timeline).toContainText('09:00')
  await expect(timeline).not.toContainText('09:30')
  await expect(confirm).toContainText(costSummary)
  const chooseCheaper = confirm.getByRole('link', { name: costLabel })
  await expect(chooseCheaper).toHaveAttribute('href', candidateUrl(cheaper))
  expect(reads).not.toContain(cheaper)

  await chooseCheaper.click()
  await expect(page).toHaveURL(candidateUrl(cheaper))
  await expect(timeline).toContainText('09:30')
  await expect(timeline).not.toContainText('09:00')
  await expect(confirm).toContainText(timeSummary)
  await expect(confirm.getByRole('link', { name: timeLabel })).toHaveAttribute('href', candidateUrl(faster))
  expect(writes).toHaveLength(0)

  await page.goBack()
  await expect(page).toHaveURL(candidateUrl(faster))
  await expect(timeline).toContainText('09:00')
  await page.goForward()
  await expect(page).toHaveURL(candidateUrl(cheaper))
  await expect(timeline).toContainText('09:30')
  await confirm.getByRole('button', { name: confirmLabel }).click()
  await expect(page).toHaveURL('/trip/itinerary')
  await expect(page.getByRole('heading', { name: '我的行程' })).toBeVisible()
  await expect(timeline).toContainText('09:30')
  expect(writes).toEqual([{ candidate_id: cheaper, expected_base_itinerary_version_id: 'base-2',
    expected_progress_version: 4, idempotency_key: expect.stringMatching(/^[\da-f-]{36}$/) }])
})

test('a delayed alternate response cannot replace the preview after going back', async ({ page }) => {
  let pending: Route | undefined
  await mockTrip(page, { holdCheaper: (route) => { pending = route } })
  await page.goto(candidateUrl(faster))
  await page.getByRole('link', { name: costLabel }).click()
  await expect.poll(() => !!pending).toBe(true)
  await expect(page.getByRole('button', { name: confirmLabel })).toHaveCount(0)
  await page.goBack()
  await expect(page).toHaveURL(candidateUrl(faster))
  await expect(page.getByRole('button', { name: confirmLabel })).toBeEnabled()
  const response = page.waitForResponse((response) => response.url().endsWith(`/candidates/${cheaper}`))
  await pending!.fulfill({ json: makeCandidate(cheaper) })
  await (await response).finished()
  await expect(page.getByTestId('plan-days')).toContainText('09:00')
  await expect(page.getByRole('link', { name: costLabel })).toBeVisible()
})

const budgetSummary = {
  paid_included_minor: 0, known_outstanding_minor: 0, unknown_outstanding: [],
  estimated_pending: { state: 'unknown' }, remaining_minor: null, complete: false, can_claim_within_hard_budget: false,
}

for (const withBudget of [false, true]) {
  test(`confirmed candidate stays valid through the seal animation (budget: ${withBudget})`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    await mockTrip(page, { overrides: { [faster]: { budget_summary: withBudget ? budgetSummary : undefined } } })
    await page.goto(candidateUrl(faster))
    const confirm = page.getByRole('button', { name: confirmLabel })
    await expect(confirm).toBeEnabled()
    // Keep a record of even brief warnings between the click and navigation.
    const warnings = await page.evaluateHandle(() => {
      const seen = new Set<string>()
      const observer = new MutationObserver(() => {
        for (const node of document.querySelectorAll('.v2-notice, .v2-error')) {
          const text = node.textContent || ''
          if (/条件已变化，此结果作废|费用已更新/.test(text)) seen.add(text)
        }
      })
      observer.observe(document.body, { childList: true, subtree: true, characterData: true })
      return { seen, observer }
    })
    await confirm.click()
    await expect(page.locator('.v2-fx-seal-paper')).toBeVisible()
    await expect(page.locator('.v2-notice').filter({ hasText: /^此方案已确认$/ })).toBeVisible()
    await expect(page).toHaveURL('/trip/itinerary')
    await expect(page.getByRole('heading', { name: '我的行程' })).toBeVisible()
    expect(await warnings.evaluate(({ seen, observer }) => {
      observer.disconnect()
      return [...seen]
    })).toEqual([])
  })
}

test('does not offer the switch for old, trial, confirmed or single candidates', async ({ page }) => {
  await mockTrip(page, { overrides: {
    stale: { is_current_input: false, confirmable: false },
    staleBudget: { status: 'draft', is_current_input: false, confirmable: false, budget_summary: budgetSummary },
    replaced: { status: 'superseded', confirmable: false },
    trial: { status: 'draft', confirmable: false },
    confirmed: { status: 'confirmed', is_current_input: false, confirmable: false },
    single: { tradeoff_options: undefined },
  } })

  for (const [id, expected] of [['stale', '条件已变化，此结果作废'], ['staleBudget', '费用已更新，请重新安排行程后再确认调整。'],
    ['replaced', '此方案已被替代'], ['trial', '这个方案有问题，暂时不能确认。'],
    ['confirmed', '此方案已确认']] as const) {
    await page.goto(candidateUrl(id))
    await expect(page.getByText(expected, { exact: true })).toBeVisible()
    await expect(page.getByRole('link', { name: costLabel })).toHaveCount(0)
  }
  await page.goto(candidateUrl('single'))
  await expect(page.getByRole('button', { name: confirmLabel })).toBeEnabled()
  await expect(page.getByRole('link', { name: costLabel })).toHaveCount(0)
})
