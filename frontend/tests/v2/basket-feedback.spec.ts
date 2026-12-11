import { expect, test, type Locator, type Page, type Request, type TestInfo } from '@playwright/test'
import { finished, lodging, memoryStore, multidaySetup } from './multiday-helpers'
import type { Candidate } from '../../src/v2/types'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


const basketWrite = '**/api/v2/trips/*/basket/items/*'
const flight = (page: Page) => page.locator('.v2-basket-flight')
const badge = (page: Page) => page.locator('.v2-basket-badge')
const toast = (page: Page) => page.locator('.v2-basket-feedback[aria-live="polite"]')
const basket = (page: Page) => page.getByRole('link', { name: /^旅行素材篮（\d+ 项）$/ })

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await page.emulateMedia({ reducedMotion: 'no-preference' })
})

async function screenshot(page: Page, info: TestInfo, frame: string) {
  await page.screenshot({ path: info.outputPath(`f11-${info.project.name}-${frame}.png`) })
}

async function openPark(page: Page) {
  await page.goto('/')
  const rail = page.getByRole('region', { name: '游览景点', exact: true })
  await rail.getByRole('article').filter({
    has: page.getByRole('heading', { name: '清明上河园', exact: true }),
  }).getByRole('link').click()
  await page.getByRole('heading', { name: '清明上河园', exact: true }).waitFor()
}

async function verifyAdd(page: Page, button: Locator, label: string, title: string,
  priority: 'must' | 'want' | 'backup', tier: string, screenshots?: TestInfo) {
  const add = button.getByRole('button', { name: label, exact: true })
  await expect(add).toBeEnabled()
  const count = Number(await badge(page).textContent())
  await page.evaluate(() => {
    const watcher = new MutationObserver(() => {
      const animation = document.querySelector('.v2-basket-flight')?.getAnimations()[0]
      if (!animation) return
      animation.pause()
      animation.currentTime = 300
      watcher.disconnect()
    })
    watcher.observe(document.body, { childList: true, subtree: true })
  })
  await add.click()
  const added = button.getByRole('button', { name: /^✓ 已加入(?:：.*)?$/ })
  await expect(added).toBeEnabled()
  await expect(toast(page)).toHaveText(`已加入素材篮 · ${tier}`)
  await expect(flight(page)).toBeVisible()
  await expect(badge(page)).toHaveText(String(count))
  if (screenshots) {
    await expect(flight(page).locator('img')).toHaveAttribute('src', /qingming/)
    await screenshot(page, screenshots, 'flight')
  }
  await flight(page).evaluate((element) => element.getAnimations()[0].play())
  await expect(flight(page)).toHaveCount(0)
  await expect(badge(page)).toHaveText(String(count + 1))
  await expect(badge(page)).toHaveClass(/v2-basket-highlight/)
  if (screenshots) await screenshot(page, screenshots, 'added')
  await expect(toast(page)).toBeEmpty({ timeout: 3500 })
  await added.click()
  await expect(page).toHaveURL(/\/basket$/)
  await expect(page.getByLabel(`${title}优先级`)).toHaveValue(priority)
}

test('scenic detail flies a cover, lands and highlights the badge', async ({ page }, info) => {
  await openPark(page)
  await page.getByLabel('兴趣等级').selectOption('must')
  await verifyAdd(page, page.locator('.v2-detail-hero'), '加入素材篮', '清明上河园', 'must', '必去', info)
})

for (const entry of [
  { path: '/item/food:f8_served', priority: 'must', tier: '必吃' },
  { path: '/item/vendor:f8_first', priority: 'backup', tier: '候补' },
  { path: '/item/program:s17_show1?date=2026-11-21', priority: 'want', tier: '想去' },
] as const) {
  test(`detail feedback for ${entry.path}`, async ({ page }) => {
    await page.goto(entry.path)
    const title = await page.locator('main h1').innerText()
    await page.getByLabel('兴趣等级').selectOption(entry.priority)
    await verifyAdd(page, page.locator('.v2-detail-hero'), '加入素材篮', title, entry.priority, entry.tier)
  })
}

test('food shop shortcut adds the named shop and the dish at the selected priority', async ({ page }) => {
  await page.goto('/item/food:f8_served')
  const title = '第一楼 · F8 用例'
  const dish = await page.locator('.v2-detail-hero h1').textContent()
  const card = page.getByRole('article').filter({ has: page.getByRole('heading', { name: title }) })
  await page.getByLabel('兴趣等级').selectOption('must')
  const count = Number(await badge(page).textContent())
  await card.getByRole('button', { name: '去这家吃', exact: true }).click()
  await expect(toast(page)).toHaveText('已加入素材篮 · 必吃 · 就在这家吃这道菜')
  await expect(badge(page)).toHaveText(String(count + 2))
  await expect(page.locator('.v2-detail-hero').getByRole('button', { name: '✓ 已在素材篮', exact: true })).toBeVisible()
  await page.goto('/basket')
  await expect(page.getByLabel(`${title}优先级`)).toHaveValue('must')
  await expect(page.getByLabel(`${dish!.trim()}优先级`)).toHaveValue('must')
})

test('a shop already in the basket still brings in the dish from its food page', async ({ page }) => {
  await page.goto('/item/vendor:f8_first')
  await page.locator('.v2-detail-hero').getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃')
  await page.goto('/item/food:f8_served')
  const card = page.getByRole('article').filter({ has: page.getByRole('heading', { name: '第一楼 · F8 用例' }) })
  await expect(card.getByRole('button', { name: '✓ 已在素材篮', exact: true })).toBeVisible()
  await card.getByRole('button', { name: '✓ 已在素材篮', exact: true }).click()
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃 · 就在这家吃这道菜')
  await expect(page.locator('.v2-detail-hero').getByRole('button', { name: '✓ 已在素材篮', exact: true })).toBeVisible()
})

test('park program row adds the program at the selected priority', async ({ page }) => {
  await page.goto('/item/place:s17_garden?date=2026-11-21')
  const title = '测试短剧甲'
  const row = page.getByRole('region', { name: '园内节目' }).getByRole('article').filter({ hasText: title })
  await page.getByLabel('兴趣等级').selectOption('backup')
  await verifyAdd(page, row, `加入素材篮：${title}`, title, 'backup', '候补')
})

test('free-time play and food suggestions keep the card source and default tiers', async ({ page }) => {
  const travel = await multidaySetup(memoryStore(), '2031-11-21', '2031-11-22')
  await travel.saveOvernight('2031-11-21', lodging, travel.state.trip!.lodging_revision)
  const candidateId = (await finished(travel)).result_ref!.candidate_id!
  const candidateUrl = `/trip/candidates/${candidateId}`
  const owner = travel.state.owner
  const { trip_id: tripId, basket_revision: revision } = travel.state.trip!
  await page.addInitScript(({ owner, tripId }) => {
    localStorage.setItem('bl-v2-test-owner', owner)
    localStorage.setItem('bl-v2-trip', tripId)
  }, { owner, tripId })
  await page.route(`**/api/v2/candidates/${candidateId}`, async (route) => {
    const response = await route.fetch()
    const json: Candidate = await response.json()
    const period = json.days?.[0]?.free_time_suggestions?.find((slot) =>
      slot.items.some((item) => item.item_id === 'place:s18_market'),
    )
    const sample = period?.items.find((item) => item.item_id === 'place:s18_market')
    if (period && sample) period.items.push({
      ...sample, item_id: 'vendor:f8_first', item_type: 'vendor', title: '第一楼 · F8 用例',
      category_label: '门店', venue: null,
    })
    await route.fulfill({ response, json })
  })
  const writes: Request[] = []
  page.on('request', (request) => {
    if (request.method() === 'PUT' && request.url().includes('/basket/items/')) writes.push(request)
  })
  const suggestions = [
    { itemId: 'place:s18_market', title: '书店街夜市 · S18 合成用例', tier: '想去' },
    { itemId: 'vendor:f8_first', title: '第一楼 · F8 用例', tier: '想吃' },
  ]
  for (const { title, tier } of suggestions) {
    await page.goto(candidateUrl)
    const row = page.getByTestId('free-time-suggestions').getByRole('listitem').filter({ hasText: title })
    await verifyAdd(page, row, `加入${tier}`, title, 'want', tier)
  }
  expect(writes.map((request) => ({
    path: new URL(request.url()).pathname,
    owner: request.headers()['x-bl-owner'],
    body: request.postDataJSON(),
  }))).toEqual(suggestions.map(({ itemId }, index) => ({
    path: `/api/v2/trips/${tripId}/basket/items/${encodeURIComponent(itemId)}`,
    owner,
    body: { expected_revision: revision + index, priority: 'want', rank: null,
      expression: { channel: 'card', quote: '来自空闲建议' } },
  })))
})

test('reduced motion and rapid clicks issue one write, and the existing item only gives feedback', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  let writes = 0
  let releaseWrite!: () => void
  const release = new Promise<void>((resolve) => { releaseWrite = resolve })
  await page.route(basketWrite, async (route) => {
    writes++
    await release
    await route.continue()
  })
  await page.goto('/item/food:f8_served')
  const add = page.getByRole('button', { name: '加入素材篮', exact: true })
  await add.evaluate((element: HTMLButtonElement) => { element.click(); element.click() })
  try {
    await expect(page.getByRole('button', { name: '正在加入…' })).toHaveAttribute('aria-busy', 'true')
    await expect(page.getByRole('button', { name: '正在加入…' })).toBeDisabled()
    await expect(badge(page)).toHaveText('0')
  } finally {
    releaseWrite()
  }
  await expect(page.getByRole('button', { name: '✓ 已加入', exact: true })).toBeEnabled()
  await expect(badge(page)).toHaveText('1')
  await expect(flight(page)).toHaveCount(0)
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃')
  await expect(page.locator('.v2-basket-landed')).toHaveCount(0)
  for (const reducedMotion of ['reduce', 'no-preference'] as const) {
    await page.emulateMedia({ reducedMotion })
    await page.reload()
    await page.getByRole('button', { name: '✓ 已在素材篮', exact: true }).click()
    await expect(toast(page)).toHaveText('已在素材篮里')
    await expect(page.locator('.v2-basket-duplicate')).toHaveCount(reducedMotion === 'reduce' ? 0 : 1)
    await expect(flight(page)).toHaveCount(0)
    await expect(badge(page)).toHaveText('1')
    expect(writes).toBe(1)
  }
})

for (const status of [409, 500]) {
  test(`basket write ${status} restores the button and keeps the count`, async ({ page }) => {
    await page.route(basketWrite, (route) => route.fulfill({ status, json: status === 409
      ? { detail: 'revision_conflict', current_revision: 0 } : {} }), { times: 1 })
    await page.goto('/item/food:f8_served')
    const add = page.getByRole('button', { name: '加入素材篮', exact: true })
    await add.click()
    await expect(toast(page)).toHaveText(status === 409 ? '内容已在别处更新，已刷新' : '操作未完成，请稍后再试')
    await expect(add).toBeEnabled()
    await expect(badge(page)).toHaveText('0')
    await expect(flight(page)).toHaveCount(0)
    await verifyAdd(page, page.locator('.v2-detail-hero'), '加入素材篮', 'F8 测试灌汤包', 'want', '想吃')
  })
}

test('fixed basket stays in the upper-right after scrolling and clears navigation and launcher', async ({ page }, info) => {
  await openPark(page)
  await page.locator('main').evaluate((main) => {
    const spacer = document.createElement('div')
    spacer.style.height = '100vh'
    spacer.style.flexShrink = '0'
    spacer.setAttribute('aria-hidden', 'true')
    main.append(spacer)
    window.scrollTo({ top: 0, behavior: 'instant' })
  })
  const rect = (locator: Locator) => locator.evaluate((element) => element.getBoundingClientRect().toJSON())
  const before = await rect(basket(page))
  const { width } = page.viewportSize()!
  expect(before.top).toBeGreaterThanOrEqual(0)
  expect(before.bottom).toBeLessThanOrEqual(info.project.name === 'mobile' ? 64 : 78)
  expect(width - before.right).toBeLessThanOrEqual(24)
  await page.evaluate(() => window.scrollTo({ top: 240, behavior: 'instant' }))
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0)
  await expect.poll(() => rect(basket(page))).toEqual(before)
  const launcher = await rect(page.getByRole('button', { name: '问小汴梁' }))
  const nav = await rect(page.getByRole('navigation', { name: '主导航' }))
  expect(before.bottom).toBeLessThanOrEqual(launcher.top)
  if (info.project.name === 'mobile') {
    expect(launcher.bottom).toBeLessThanOrEqual(nav.top)
    expect((await rect(page.locator('.site-header'))).height).toBeLessThanOrEqual(64)
  } else expect(nav.right).toBeLessThanOrEqual(before.left)
  await screenshot(page, info, 'scrolled')
})

test('an empty basket tier links straight to the matching catalog list', async ({ page }) => {
  await openPark(page)
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(page.getByRole('button', { name: '✓ 已加入', exact: true })).toBeVisible()
  await page.goto('/basket')
  const play = page.getByRole('region', { name: '玩 · 此行风景' })
  await expect(play.getByRole('link', { name: '去挑景点 →' })).toHaveCount(2)
  await play.getByRole('link', { name: '去挑景点 →' }).first().click()
  await expect(page).toHaveURL(/\/catalog\?type=place$/)
  await expect(page.getByRole('button', { name: '景区', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await page.goBack()
  const eat = page.getByRole('region', { name: '吃 · 此行风味' })
  await expect(eat.getByRole('link', { name: '去挑美食 →' })).toHaveCount(3)
  await eat.getByRole('link', { name: '去挑美食 →' }).first().click()
  await expect(page).toHaveURL(/\/catalog\?type=food$/)
  await expect(page.getByRole('button', { name: '美食', exact: true })).toHaveAttribute('aria-pressed', 'true')
})
