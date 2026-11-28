import { expect, test } from '@playwright/test'
import { mkdir } from 'node:fs/promises'

test('food discovery links both ways and saves the selected dish or shop', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  const screenshot = async (name: string, task = 'f8') => {
    const width = await page.evaluate(() => ({
      viewport: document.documentElement.clientWidth,
      document: document.documentElement.scrollWidth,
    }))
    expect(width.document).toBe(width.viewport)
    const directory = 'test-results/v2-screens'
    await mkdir(directory, { recursive: true })
    await page.screenshot({ path: `${directory}/${task}-${info.project.name}-${name}.png`, fullPage: true, animations: 'disabled' })
  }
  const tabs = page.getByLabel('类型筛选')
  const name = 'F8 测试灌汤包'
  const shop = '第一楼 · F8 用例'
  await page.goto('/')
  await expect(tabs.getByRole('button', { name: '门店', exact: true })).toHaveCount(0)
  await expect(page.getByRole('region', { name: '门店', exact: true })).toHaveCount(0)
  const foodRail = page.getByRole('region', { name: '美食', exact: true })
  // The home rail leads with illustrated dishes; the fixture dish is checked in the full food grid below.
  await expect(foodRail.getByRole('link').filter({ hasText: /\d+ 家店有售/ }).first()).toBeVisible()
  await foodRail.getByRole('button', { name: '查看全部美食' }).click()
  await expect(page.getByRole('link', { name: new RegExp(name) })).toContainText('2 家店有售')
  await expect(page.getByText('F8 未补门店', { exact: true })).toHaveCount(0)
  await screenshot('home-food')
  await page.getByRole('link', { name: new RegExp(name) }).click()
  const listing = page.getByRole('region', { name: '哪里能吃到' })
  const shopCard = listing.getByRole('article').filter({ hasText: shop })
  const menuCard = listing.getByRole('article').filter({ hasText: '灌汤包馆 · F9 用例' })
  await expect(listing.getByRole('article')).toHaveCount(2)
  await expect(shopCard.locator('.v2-supply-tag')).toHaveText(['依据店名'])
  await expect(menuCard.locator('.v2-supply-tag')).toHaveText(['菜单可见'])
  await expect(listing.getByRole('button', { name: '来源', expanded: false })).toHaveCount(2)
  await expect(shopCard).toContainText('F8 测试地址')
  await expect(shopCard).toContainText('10:00–20:00 · 常规时间，出发前请核实')
  await expect(shopCard).toContainText('人均约 ¥65（高德参考）')
  await expect(menuCard).toContainText('营业时间待补')
  await expect(menuCard).not.toContainText(/价格参考|人均约|unknown/)
  await expect(listing).not.toContainText(/按 MVP 参考准入|供应依据：|非菜品单价|依据店名，未见菜单/)
  const sources = page.getByRole('region', { name: '资料来源' })
  await expect(sources).toContainText('营业时间与菜品供应请在出发前向门店核实。人均价格仅供参考')
  await screenshot('food-detail', 'f9')

  const toggle = menuCard.getByRole('button', { name: '来源' })
  const collapsedHeight = (await menuCard.boundingBox())!.height
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(menuCard).toContainText('分店平台菜式有图文条目，实际供应以店内为准。')
  await expect(menuCard).toContainText('热门餐点图文条目：灌汤包。')
  await expect(menuCard).toContainText('已有团队或公开来源资料，按 MVP 参考准入；不等于人工核实、实时营业、当日供应或现场通行保证。')
  await expect(menuCard).toContainText('队员回填该分店供应灌汤包；作为分店供应参考，现场售罄情况未知。')
  await expect(menuCard.getByRole('link', { name: 'F9 分店菜单' })).toHaveAttribute('href', 'https://example.invalid/f9/menu')
  expect((await menuCard.boundingBox())!.height).toBeGreaterThan(collapsedHeight + 48)
  await screenshot('food-detail-source', 'f9')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(menuCard).not.toContainText('按 MVP 参考准入')

  const write = (itemId: string) => page.waitForResponse((response) =>
    response.request().method() === 'PUT' && decodeURIComponent(new URL(response.url()).pathname).endsWith(`/basket/items/${itemId}`),
  )
  const shopWrite = write('vendor:f8_first')
  await shopCard.getByRole('button', { name: '去这家吃', exact: true }).click()
  expect((await shopWrite).ok()).toBe(true)
  const foodWrite = write('food:f8_served')
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  expect((await foodWrite).ok()).toBe(true)

  await shopCard.getByRole('link', { name: '门店详情' }).click()
  await expect(page).toHaveURL(/\/item\/vendor:f8_first/)
  await expect(page.getByRole('heading', { name: shop, exact: true })).toBeVisible()
  const signature = page.getByRole('region', { name: '招牌菜' })
  await expect(signature.getByRole('heading', { name, exact: true })).toBeVisible()
  await expect(signature.getByText('依据店名', { exact: true })).toBeVisible()
  await expect(signature).not.toContainText('依据店名，未见菜单')
  await signature.getByRole('button', { name: '来源' }).click()
  await expect(signature).toContainText('依据店名，未见菜单')
  await expect(signature).toContainText('待核实')
  await signature.getByRole('button', { name: '来源' }).click()
  await screenshot('vendor-detail')
  await signature.getByRole('link', { name: '美食详情' }).click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()

  await page.getByRole('link', { name: /查看旅行素材篮/ }).click()
  await expect(page.getByText(name, { exact: true })).toBeVisible()
  await expect(page.getByText(shop, { exact: true })).toBeVisible()
  await page.goto('/catalog')
  await expect(tabs.getByRole('button', { name: '门店', exact: true })).toHaveCount(0)
  await expect(page.getByRole('article').first()).toBeVisible()
  await expect(page.locator('.catalog-card .card-category', { hasText: /^门店$/ })).toHaveCount(0)
  await tabs.getByRole('button', { name: '美食', exact: true }).click()
  await expect(page.getByRole('link', { name: new RegExp(name) })).toBeVisible()
  await page.getByLabel('搜索目录').fill('第一楼')
  await page.getByRole('button', { name: '搜索', exact: true }).click()
  const result = page.getByRole('article').filter({ hasText: shop })
  await expect(result.getByText('门店', { exact: true })).toBeVisible()
  await result.getByRole('link').click()
  await expect(page.getByRole('heading', { name: shop, exact: true })).toBeVisible()
})
