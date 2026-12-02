import { expect, test } from '@playwright/test'

// 重启后重新打包，旧页面再点链接时页面文件已不存在：应当整页打开目标地址，而不是点了没反应。
test('a link whose page file fails to load opens the target with a full page load', async ({ page }) => {
  await page.goto('/me')
  await expect(page.getByRole('link', { name: '登录' })).toBeVisible()
  let failed = 0
  await page.route(/pages\/Login(\.vue|-[\w-]+\.js)/, (route) => (failed++ ? route.continue() : route.abort()))
  await page.getByRole('link', { name: '登录' }).click()
  await expect(page).toHaveURL(/\/login/)
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('登录')
  expect(failed).toBe(2)
})
