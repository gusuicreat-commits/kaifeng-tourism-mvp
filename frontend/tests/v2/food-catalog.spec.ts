import { expect, test } from '@playwright/test'
import { mkdir } from 'node:fs/promises'

test('food discovery links both ways and saves the selected dish or shop', async ({ page }, info) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  const screenshot = async (name: string) => {
    const width = await page.evaluate(() => ({
      viewport: document.documentElement.clientWidth,
      document: document.documentElement.scrollWidth,
    }))
    expect(width.document).toBe(width.viewport)
    const directory = 'test-results/v2-screens'
    await mkdir(directory, { recursive: true })
    await page.screenshot({ path: `${directory}/f8-${info.project.name}-${name}.png`, fullPage: true, animations: 'disabled' })
  }
  const tabs = page.getByLabel('类型筛选')
  const name = 'F8 测试灌汤包'
  const shop = '第一楼 · F8 用例'
  await page.goto('/')
  await expect(tabs.getByRole('button', { name: '门店', exact: true })).toHaveCount(0)
  await expect(page.getByRole('region', { name: '门店', exact: true })).toHaveCount(0)
  const foodRail = page.getByRole('region', { name: '美食', exact: true })
  await expect(foodRail.getByRole('link', { name: new RegExp(name) })).toContainText('1 家店有售')
  await foodRail.getByRole('button', { name: '查看全部美食' }).click()
  await expect(page.getByRole('link', { name: new RegExp(name) })).toContainText('1 家店有售')
  await expect(page.getByText('F8 未补门店', { exact: true })).toHaveCount(0)
  await screenshot('home-food')
  await page.getByRole('link', { name: new RegExp(name) }).click()
  const listing = page.getByRole('region', { name: '哪里能吃到' })
  const shopCard = listing.getByRole('article').filter({ hasText: shop })
  await expect(shopCard).toContainText('F8 测试地址')
  await expect(shopCard).toContainText(/常规营业时间：\s*10:00–20:00/)
  await expect(shopCard).toContainText('人均 30 元')
  await expect(shopCard).toContainText('依据店名，未见菜单')
  await screenshot('food-detail')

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
