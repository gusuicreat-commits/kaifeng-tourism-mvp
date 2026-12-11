import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { finished, lodging, multidaySetup } from './multiday-helpers'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


const sectionNames = ['这趟怎么走', '已经帮你安排好的', '住宿', '更多偏好']

declare global {
  interface Window {
    f4FailedImages: WeakMap<HTMLImageElement, string>
  }
}

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await page.addInitScript(() => {
    window.f4FailedImages = new WeakMap()
    window.addEventListener('error', (event) => {
      const image = event.target
      if (image instanceof HTMLImageElement) window.f4FailedImages.set(image, image.src)
    }, true)
  })
})

test('the visitor page serves its compass favicon', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('head link[rel="icon"][href="/favicon.svg"]')).toHaveAttribute('type', 'image/svg+xml')

  const response = await page.request.get('/favicon.svg')
  expect(response.status()).toBe(200)
  expect(response.headers()['content-type']).toMatch(/^image\/svg\+xml(?:;|$)/i)
})

async function noOverflow(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width)
}

async function screenshot(page: Page, info: TestInfo, name: string) {
  await noOverflow(page)
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect.poll(() => page.evaluate(() => {
    const pending: string[] = []
    for (const image of document.images) {
      if (image.loading === 'lazy') image.loading = 'eager'
      if (!image.complete && window.f4FailedImages.get(image) !== image.src) {
        pending.push(image.currentSrc || image.getAttribute('src') || '(empty src)')
      }
    }
    return pending
  }), { message: `Images did not finish before the ${name} screenshot (pending src)` }).toEqual([])
  const directory = path.resolve('test-results/v2-screens')
  await mkdir(directory, { recursive: true })
  await page.screenshot({ path: path.join(directory, `f4-${info.project.name}-${name}.png`), animations: 'disabled' })
}

test('home rails and detail sections retain directory and dated program navigation', async ({ page }, info) => {
  const catalogRequests: URLSearchParams[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname === '/api/v2/catalog') catalogRequests.push(url.searchParams)
  })
  await page.goto('/')
  const tabs = page.getByLabel('类型筛选')
  await expect(tabs.getByRole('button', { name: '全部', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('.v2-catalog-groups .v2-rail-heading h2')).toHaveText(['游览景点', '美食'])
  await expect(tabs.getByRole('button', { name: '门店', exact: true })).toHaveCount(0)
  await expect(tabs.getByRole('button', { name: '节目', exact: true })).toHaveCount(0)
  await expect(page.locator('.v2-catalog-groups article').first()).toBeVisible()
  expect(catalogRequests.map((params) => params.get('type')).sort()).toEqual(['food', 'place'])
  for (const params of catalogRequests) {
    expect(params.get('offset')).toBe('0')
    expect(params.get('limit')).toBe('48')
  }
  expect(catalogRequests.find((params) => params.get('type') === 'food')?.get('has_vendor')).toBe('true')
  const scenicRail = page.getByRole('region', { name: '游览景点' })
  await expect(scenicRail.getByRole('article')).toHaveCount(12)
  for (const [title, file] of [['清明上河园', 'qingming'], ['万岁山武侠城', 'wansui']]) {
    const cover = scenicRail.getByRole('img', { name: title, exact: true })
    await expect(cover).toHaveAttribute('src', `/images/thumbs/scenics/${file}.webp`)
    await expect(cover).toHaveAttribute('loading', 'eager')
    await expect.poll(() => cover.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0)
  }
  await expect(page.locator('.v2-pagination')).toHaveCount(0)
  await screenshot(page, info, 'home')
  await page.getByRole('button', { name: '查看全部游览景点' }).click()
  await expect(tabs.getByRole('button', { name: '景区', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('.v2-catalog-groups')).toHaveCount(0)
  await expect(page.locator('.v2-catalog-grid article').first()).toBeVisible()
  await expect(page.locator('.v2-pagination')).toBeVisible()
  await tabs.getByRole('button', { name: '全部', exact: true }).click()
  await page.getByLabel('搜索目录').fill('清明')
  await page.getByRole('button', { name: '搜索', exact: true }).click()
  await expect(page.locator('.v2-catalog-groups')).toHaveCount(0)
  const park = page.locator('.v2-catalog-grid article').filter({ has: page.getByRole('heading', { name: '清明上河园', exact: true }) })
  await park.first().getByRole('link').click()
  await page.getByLabel('查看日期').fill('2026-10-27')
  const programs = page.getByRole('region', { name: '园内节目', exact: true })
  await expect(programs.getByRole('article')).toHaveCount(6)
  const expand = programs.getByRole('button', { name: /^展开全部 \d+ 项$/ })
  const total = Number((await expand.innerText()).match(/\d+/)?.[0])
  expect(total).toBeGreaterThan(6)
  await screenshot(page, info, 'detail')
  if (info.project.name === 'mobile') {
    const action = page.getByRole('button', { name: '加入素材篮', exact: true })
    const launcher = page.getByRole('button', { name: '问小汴梁', exact: true })
    await expect(action).toBeInViewport({ ratio: 1 })
    await expect(launcher.locator('span')).toBeHidden()
    const actionBox = (await action.boundingBox())!
    const launcherBox = (await launcher.boundingBox())!
    const navBox = (await page.getByRole('navigation', { name: '主导航' }).boundingBox())!
    expect(launcherBox.width).toBe(60)
    expect(launcherBox.height).toBe(76)
    expect(page.viewportSize()!.width - (launcherBox.x + launcherBox.width)).toBe(6)
    const figure = await launcher.locator('img').evaluate((img: HTMLImageElement) =>
      ({ fit: getComputedStyle(img).objectFit, transform: getComputedStyle(img).transform }))
    expect(figure).toEqual({ fit: 'contain', transform: 'none' })
    expect(launcherBox.y + launcherBox.height).toBeLessThanOrEqual(navBox.y)
    expect(
      actionBox.x + actionBox.width <= launcherBox.x ||
      launcherBox.x + launcherBox.width <= actionBox.x ||
      actionBox.y + actionBox.height <= launcherBox.y ||
      launcherBox.y + launcherBox.height <= actionBox.y,
    ).toBe(true)
    await action.click({ trial: true })
  }
  await expand.click()
  await expect(programs.getByRole('article')).toHaveCount(total)
  await noOverflow(page)
  await expect(programs.getByRole('link').last()).toHaveAttribute('href', /\/item\/program:.+\?date=\d{4}-\d{2}-\d{2}$/)
  await programs.getByRole('button', { name: '收起', exact: true }).click()
  await expect(programs.getByRole('article')).toHaveCount(6)
})

test('basket, empty itinerary and assistant use the shared visual language', async ({ page }, info) => {
  await page.goto('/basket')
  await expect(page.getByRole('link', { name: '旅行素材篮（0 项）' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '先收下一点心意' })).toBeVisible()
  await screenshot(page, info, 'basket')
  await page.goto('/trip/itinerary')
  await expect(page.getByRole('heading', { name: '还没有正式行程' })).toBeVisible()
  await expect(page.getByRole('link', { name: '去素材篮', exact: true })).toBeVisible()
  await screenshot(page, info, 'itinerary-empty')
  await page.getByRole('button', { name: /让小汴梁安排行程/ }).click()
  await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '发送', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '开始录音' })).toBeVisible()
  await page.getByLabel('给小汴梁的消息').fill('想去清明上河园')
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeEnabled()
  await screenshot(page, info, 'assistant')
})

test('grouped conditions protect the last action and the formal itinerary renders at both widths', async ({ page }, info) => {
  const travel = await multidaySetup()
  const trip = travel.state.trip!.trip_id
  const owner = travel.state.owner
  await page.addInitScript(({ owner, trip }) => {
    localStorage.setItem('bl-v2-test-owner', owner)
    localStorage.setItem('bl-v2-trip', trip)
  }, { owner, trip })
  await page.goto('/trip/requirements')
  for (const name of sectionNames) await expect(page.getByRole('region', { name, exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: '住宿', exact: true }).getByTestId('lodging-card')).toBeVisible()
  await expect(page.getByLabel('步行上限状态：可不填', { exact: true })).toBeAttached()
  const walking = page.locator('#walking_limit input')
  await expect(walking).toBeHidden()
  await screenshot(page, info, 'requirements')
  if (info.project.name === 'mobile') {
    const action = page.getByRole('button', { name: '生成方案', exact: true })
    const launcher = page.getByRole('button', { name: '问小汴梁', exact: true })
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))
    await expect(action).toBeInViewport({ ratio: 1 })
    const actionBox = (await action.boundingBox())!
    const launcherBox = (await launcher.boundingBox())!
    const apart = actionBox.y + actionBox.height <= launcherBox.y || launcherBox.y + launcherBox.height <= actionBox.y ||
      actionBox.x + actionBox.width <= launcherBox.x || launcherBox.x + launcherBox.width <= actionBox.x
    expect(apart).toBe(true)
    await action.click({ trial: true })
  }
  await travel.saveOvernight('2026-10-27', lodging, travel.state.trip!.lodging_revision)
  const job = await finished(travel)
  await travel.loadCandidate(job.result_ref!.candidate_id!)
  await travel.confirmCandidate(travel.state.candidate!, crypto.randomUUID(), null, 0)
  await page.goto('/trip/itinerary')
  await expect(page.getByRole('heading', { name: '我的行程', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '行程管理' })).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByRole('tablist', { name: '行程日期' }).getByRole('tab')).toHaveCount(2)
  await screenshot(page, info, 'itinerary-confirmed')
})
