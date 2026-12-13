import { expect, test, type Locator, type Page } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})

async function add(page: Page, card: Locator, tier: string) {
  const title = await card.getByRole('heading').innerText()
  const button = card.getByRole('button', { name: `加入素材篮：${title}`, exact: true })
  await expect(button).toBeEnabled()
  const url = page.url()
  const badge = page.locator('.v2-basket-badge')
  const count = Number(await badge.innerText())
  expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(40)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  if (tier.startsWith('必')) await button.click({ delay: 750 })
  else await button.click()
  await expect(page.locator('.v2-basket-feedback[aria-live="polite"]')).toHaveText(`已加入素材篮 · ${tier}`)
  await expect(card.getByRole('button')).toHaveText('✓ 已加入')
  await expect(badge).toHaveText(String(count + 1))
  await expect(page).toHaveURL(url)
}

for (const [region, action] of [['游览景点', '去'], ['美食', '吃']]) {
  test(`首页${region}横排点按和长按直接加入，封面仍打开详情`, async ({ page }) => {
    await page.goto('/')
    const cards = page.getByRole('region', { name: region, exact: true }).getByRole('article')
    await add(page, cards.first(), '想' + action)
    await add(page, cards.nth(1), '必' + action)
    await cards.first().locator('.card-art').click()
    await expect(page).toHaveURL(/\/item\//)
  })
}

for (const [query, title, tier] of [
  ['type=food', 'F8 测试灌汤包', '想吃'],
  ['type=place', '清明上河园', '想去'],
  ['q=测试短剧甲', '测试短剧甲', '想去'],
  ['q=第一楼', '第一楼 · F8 用例', '想吃'],
]) {
  test(`目录或搜索直接加入${title}，刷新保留状态，标题仍打开详情`, async ({ page }) => {
    await page.goto('/catalog?' + query)
    const heading = page.getByRole('heading', { name: title, exact: true })
    const card = page.locator('.catalog-card').filter({ has: heading })
    await add(page, card, tier)
    await page.reload()
    await expect(card.getByRole('button')).toHaveText('✓ 已在素材篮')
    await heading.click()
    await expect(page).toHaveURL(/\/item\//)
  })
}
