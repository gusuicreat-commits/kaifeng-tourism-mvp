import { expect, test, type Page } from '@playwright/test'

test.use({ storageState: { cookies: [], origins: [] } })

const TITLES = ['欢迎来到汴梁智游', '四个主要页面', '挑喜欢的加进素材篮', '整理素材篮', '开始排行程', '随时问小汴梁']
const TARGETS: Record<string, string> = {
  四个主要页面: 'nav[aria-label="主导航"]',
  挑喜欢的加进素材篮: '.catalog-card',
  整理素材篮: '.v2-basket-link',
  开始排行程: '.home-banner-action a[href="/trip/arrange"]',
  随时问小汴梁: '.xiaobianliang-launcher',
}

async function expectHighlighted(page: Page, selector: string) {
  const hole = page.locator('.v2-tour-hole')
  await expect(hole).toBeVisible()
  await expect.poll(async () => {
    const [frame, target] = await Promise.all([hole.boundingBox(), page.locator(selector).first().boundingBox()])
    if (!frame || !target) return false
    // 高亮框贴着屏幕边缘时会收进 4 像素，允许这点出入。
    return frame.x <= target.x + 5 && frame.y <= target.y + 5 &&
      frame.x + frame.width >= target.x + target.width - 5 && frame.y + frame.height >= target.y + target.height - 5
  }).toBe(true)
  // 说明卡片完整留在屏幕里，不挡住被介绍的按钮。
  const card = await page.getByRole('dialog').boundingBox()
  const size = page.viewportSize()!
  expect(card!.x).toBeGreaterThanOrEqual(0)
  expect(card!.y).toBeGreaterThanOrEqual(0)
  expect(card!.x + card!.width).toBeLessThanOrEqual(size.width)
  expect(card!.y + card!.height).toBeLessThanOrEqual(size.height)
  const target = (await page.locator(selector).first().boundingBox())!
  const overlaps = card!.x < target.x + target.width && target.x < card!.x + card!.width &&
    card!.y < target.y + target.height && target.y < card!.y + card!.height
  expect(overlaps).toBe(false)
}

test('第一次进首页按步骤介绍主要功能，完成后不再出现', async ({ page }) => {
  await page.goto('/')
  const dialog = page.getByRole('dialog')
  for (const [index, title] of TITLES.entries()) {
    await expect(dialog.getByRole('heading', { name: title })).toBeVisible()
    await expect(dialog).toContainText(`${index + 1} / ${TITLES.length}`)
    if (TARGETS[title]) await expectHighlighted(page, TARGETS[title])
    else await expect(page.locator('.v2-tour-hole')).toHaveCount(0)
    if (index === 1) {
      await dialog.getByRole('button', { name: '上一步' }).click()
      await expect(dialog.getByRole('heading', { name: TITLES[0] })).toBeVisible()
      await dialog.getByRole('button', { name: '下一步' }).click()
    }
    if (index < TITLES.length - 1) await dialog.getByRole('button', { name: '下一步' }).click()
  }
  await expect(dialog.getByRole('button', { name: '跳过' })).toHaveCount(0)
  await dialog.getByRole('button', { name: '完成引导' }).click()
  await expect(dialog).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('跳过后不再出现，可以在“我的”里重看', async ({ page }) => {
  await page.goto('/catalog')
  await page.getByRole('dialog').getByRole('button', { name: '跳过' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)

  await page.goto('/me')
  await page.getByRole('button', { name: '重看新手引导 →' }).click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('dialog').getByRole('heading', { name: TITLES[0] })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('从别的页面进来时不弹引导', async ({ page }) => {
  await page.goto('/basket')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('短屏第 3 步完整展示加入按钮和说明框，避开底部主导航', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 600 })
  await page.goto('/')
  const next = page.getByRole('dialog').getByRole('button', { name: '下一步' })
  await next.click()
  await next.click()
  await expect(page.getByRole('heading', { name: TITLES[2] })).toBeVisible()
  const selector = '.catalog-card .v2-add-basket'
  await expectHighlighted(page, selector)
  const nav = (await page.getByRole('navigation', { name: '主导航' }).boundingBox())!
  const button = (await page.locator(selector).first().boundingBox())!
  await expect.poll(async () => (await page.locator('.v2-tour-hole').boundingBox())!.height)
    .toBeCloseTo(button.height + 12, 0)
  for (const target of [page.locator(selector).first(), page.locator('.v2-tour-hole'), page.getByRole('dialog')]) {
    const box = (await target.boundingBox())!
    expect(box.x).toBeGreaterThanOrEqual(0)
    expect(box.x + box.width).toBeLessThanOrEqual(375)
    expect(box.y).toBeGreaterThanOrEqual(0)
    expect(box.y + box.height).toBeLessThanOrEqual(nav.y)
  }
})
