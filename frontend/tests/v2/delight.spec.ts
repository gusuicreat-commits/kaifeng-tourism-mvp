import { expect, test, type Page } from '@playwright/test'
import { festivalOn } from '../../src/v2/festival'

const basketWrite = '**/api/v2/trips/*/basket/items/*'
const toast = (page: Page) => page.locator('.v2-basket-feedback[aria-live="polite"]')
const badge = (page: Page) => page.locator('.v2-basket-badge')

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})

async function hold(page: Page, name: string | RegExp, ms = 800) {
  const button = page.getByRole('button', { name, exact: typeof name === 'string' })
  await button.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  const box = (await button.boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await page.waitForTimeout(ms)
  await page.mouse.up()
}

test('holding the add button saves the item as 必吃 with a single write', async ({ page }) => {
  let writes: unknown[] = []
  page.on('request', (request) => {
    if (request.method() === 'PUT' && request.url().includes('/basket/items/')) writes.push(request.postDataJSON())
  })
  await page.goto('/item/food:f8_served')
  const add = page.getByRole('button', { name: '加入素材篮', exact: true })
  await expect(add).toHaveAttribute('title', '长按可直接设为必去')
  await hold(page, '加入素材篮')
  await expect(toast(page)).toHaveText('已加入素材篮 · 必吃')
  await expect(badge(page)).toHaveText('1')
  await expect(page.getByLabel('兴趣等级')).toHaveValue('must')
  expect(writes).toEqual([expect.objectContaining({ priority: 'must' })])
  // Already 必吃: no more holding, and a short press still goes to the basket.
  await expect(page.getByRole('button', { name: '✓ 已加入', exact: true })).not.toHaveAttribute('title', /.+/)
  writes = []
  await page.getByRole('button', { name: '✓ 已加入', exact: true }).click()
  await expect(page).toHaveURL(/\/basket$/)
  expect(writes).toEqual([])
})

test('a short press adds as 想吃 and a later hold upgrades it without touching the note', async ({ page }) => {
  const bodies: Record<string, unknown>[] = []
  await page.route(basketWrite, async (route) => {
    if (route.request().method() === 'PUT') bodies.push(route.request().postDataJSON())
    await route.continue()
  })
  await page.goto('/item/food:f8_served')
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃')
  await hold(page, '✓ 已加入')
  await expect(toast(page)).toHaveText('已改为必吃')
  await expect(page.getByLabel('兴趣等级')).toHaveValue('must')
  expect(bodies.map(({ priority }) => priority)).toEqual(['want', 'must'])
  expect(Object.keys(bodies[1]).sort()).toEqual(['expected_revision', 'priority'])
})

test('releasing early cancels the hold and the click adds as usual', async ({ page }) => {
  await page.goto('/item/food:f8_served')
  await hold(page, '加入素材篮', 150)
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃')
})

test('waiting page leafs through published catalog cards', async ({ page }) => {
  await page.route('**/api/v2/planning-jobs/*', (route) => route.fulfill({ json: {
    job_id: 'job-wait', trip_id: 'trip-wait', is_current_input: true, status: 'solving', cancel_requested: false, business_result: null, result_ref: null,
    progress: null, error: null, created_at: '2026-11-25T10:00:00+08:00', updated_at: '2026-11-25T10:00:01+08:00',
  } }))
  await page.goto('/trip/jobs/job-wait')
  const cards = page.getByRole('region', { name: '等待时翻翻开封' })
  await expect(cards.getByRole('heading', { name: '趁这会儿，翻翻开封' })).toBeVisible()
  const first = await cards.locator('h3').innerText()
  await cards.getByRole('button', { name: '下一张' }).click()
  await expect(cards.locator('h3')).not.toHaveText(first)
  await expect(cards.locator('article p')).not.toBeEmpty()
})

test('festival marks cover fixed and lunar holidays only', () => {
  expect(festivalOn(new Date(2026, 9, 3))?.mark).toBe('国')
  expect(festivalOn(new Date(2026, 8, 25))?.greeting).toBe('中秋快乐')
  expect(festivalOn(new Date(2027, 1, 6))?.mark).toBe('春')
  expect(festivalOn(new Date(2026, 10, 25))).toBeNull()
})
