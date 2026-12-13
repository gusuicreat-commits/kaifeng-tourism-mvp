import { expect, test } from '@playwright/test'

const message = '排行程、查门票和演出，点我问问'

test('首页提示避开横幅和导航，关闭后本次会话不再提示', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('.home-banner-action a').first()).toBeVisible()
  const hint = page.locator('.v2-assistant-hint')
  await expect(hint.getByRole('button', { name: message })).toBeVisible()
  await expect(hint).toBeInViewport({ ratio: 1 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  const box = (await hint.boundingBox())!
  for (const target of await page.locator('.home-banner-action a, nav[aria-label="主导航"]').all()) {
    const rect = (await target.boundingBox())!
    expect(box.y >= rect.y + rect.height || box.y + box.height <= rect.y ||
      box.x >= rect.x + rect.width || box.x + box.width <= rect.x).toBe(true)
  }
  const launcher = page.getByRole('button', { name: '问小汴梁', exact: true })
  await expect(launcher).toHaveCSS('animation-name', 'v2-home-float')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect(launcher).toHaveCSS('animation-name', 'none')
  await page.getByRole('button', { name: '关闭小汴梁提示' }).click()
  await expect(hint).toHaveCount(0)
  await expect(launcher).toBeVisible()
  await expect(page).toHaveURL(/\/$/)
  await page.reload()
  await expect(launcher).toBeVisible()
  await expect(hint).toHaveCount(0)
})

test('详情页不显示提示，首页点击提示进入对话，返回后不再提示', async ({ page }, info) => {
  await page.goto('/')
  const prompt = page.getByRole('button', { name: message })
  await expect(prompt).toBeVisible()
  await page.locator('.v2-catalog-grid article a').first().click()
  await expect(page).toHaveURL(/\/item\//)
  await expect(prompt).toHaveCount(0)
  await page.goBack()
  await prompt.click()
  const mobile = info.project.name === 'mobile'
  if (mobile) await expect(page).toHaveURL(/\/assistant$/)
  else await expect(page.getByRole('dialog', { name: '小汴梁对话面板' })).toBeVisible()
  await expect(prompt).toHaveCount(0)
  await page.getByRole('button', { name: mobile ? '返回页面' : '关闭对话' }).click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.locator('.xiaobianliang-launcher')).toBeVisible()
  await expect(prompt).toHaveCount(0)
})

test.describe('首次访问', () => {
  test.use({ storageState: { cookies: [], origins: [] } })
  test('引导结束后才显示提示', async ({ page }) => {
    await page.goto('/')
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(page.locator('.v2-assistant-hint')).toHaveCount(0)
    await dialog.getByRole('button', { name: '跳过' }).click()
    await expect(page.getByRole('button', { name: message })).toBeVisible()
  })
})
