import { expect, test, type Locator, type Page } from '@playwright/test'

const scrollY = (page: Page) => page.evaluate(() => window.scrollY)
// 像游客那样点眼前的卡片，不让测试工具先替你把页面或横排滚动一下。
const tap = (card: Locator) => card.evaluate((element) => (element as HTMLElement).click())

test('returning to the catalog lands on the same page, tab and spot', async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await page.goto('/catalog')
  const cards = page.locator('.v2-catalog-grid .catalog-main')
  await expect(cards.first()).toBeVisible()
  await page.getByRole('button', { name: '下一页' }).click()
  await expect(page).toHaveURL(/\/catalog\?page=2$/)
  await expect(page.getByText(/第 2 页/)).toBeVisible()
  const target = cards.last()
  await target.scrollIntoViewIfNeeded()
  const before = await scrollY(page)
  expect(before).toBeGreaterThan(0)
  const title = (await target.locator('h2').textContent())!
  await tap(target)
  await expect(page).toHaveURL(/\/item\//)
  // 详情页的“返回目录”回到第 2 页的同一位置。
  await page.getByRole('link', { name: '← 返回目录' }).click()
  await expect(page).toHaveURL(/\/catalog\?page=2$/)
  await expect(page.getByText(/第 2 页/)).toBeVisible()
  await expect.poll(() => scrollY(page)).toBe(before)
  await expect(cards.last().locator('h2')).toHaveText(title)
  // 浏览器后退也一样。
  await tap(cards.last())
  await expect(page).toHaveURL(/\/item\//)
  await page.goBack()
  await expect(page).toHaveURL(/\/catalog\?page=2$/)
  await expect.poll(() => scrollY(page)).toBe(before)
  // 分类和搜索词也记在地址里，刷新后还是同一屏。
  await page.getByLabel('类型筛选').getByRole('button', { name: '美食', exact: true }).click()
  await expect(page).toHaveURL(/\/catalog\?type=food$/)
  await page.reload()
  await expect(page.getByLabel('类型筛选').getByRole('button', { name: '美食', exact: true })).toHaveAttribute('aria-pressed', 'true')
})

test('returning home keeps how far each rail was scrolled', async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await page.goto('/')
  const foodRail = page.getByRole('region', { name: '美食', exact: true })
  const rail = foodRail.locator('.v2-catalog-rail')
  await expect(rail.locator('.catalog-main').first()).toBeVisible()
  await rail.evaluate((element) => { element.scrollLeft = element.clientWidth })
  const left = await rail.evaluate((element) => element.scrollLeft)
  expect(left).toBeGreaterThan(0)
  await foodRail.scrollIntoViewIfNeeded()
  const top = await scrollY(page)
  const visible = rail.locator('.catalog-main').nth(3)
  await tap(visible)
  await expect(page).toHaveURL(/\/item\//)
  await page.getByRole('link', { name: '← 返回目录' }).click()
  await expect(page).toHaveURL(/\/$/)
  await expect.poll(() => rail.evaluate((element) => element.scrollLeft)).toBe(left)
  await expect.poll(() => scrollY(page)).toBe(top)
})

test('leaving a detail page before the trip is ready keeps the catalog address clean', async ({ page }) => {
  // 详情页要先准备好行程才把日期写进地址；游客在这之前就点了“返回目录”，日期不能写到目录的地址上。
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  let holding = 0
  await page.route(/\/api\/v2\/(trips|session|account)/, async (route) => {
    holding++
    await held
    await route.continue()
  })
  await page.goto('/catalog')
  const cards = page.locator('.v2-catalog-grid .catalog-main')
  await expect(cards.first()).toBeVisible()
  await tap(cards.first())
  await expect(page).toHaveURL(/\/item\//)
  await expect.poll(() => holding).toBeGreaterThan(0)
  await page.getByRole('link', { name: '← 返回目录' }).click()
  await expect(page).toHaveURL(/\/catalog$/)
  const settled = page.waitForResponse(/\/api\/v2\/trips/)
  release()
  await settled
  // 等详情页处理完准备好的行程（它会在下一次页面刷新前写地址）再检查。
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 200))))
  await expect(page).toHaveURL(/\/catalog$/)
})
