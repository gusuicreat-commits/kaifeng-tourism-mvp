import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { tourSeen } from '../../playwright.v2.config'

// 真实账号流程：不设测试身份，全部走服务端发放的 Cookie（游客 → 注册 → 邮件验证 → 登录 → 换设备 → 退出）。
const OUTBOX = path.resolve('test-results/v2-outbox')

async function mailTo(email: string, purpose: 'verify-email' | 'reset-password') {
  let link = ''
  await expect.poll(async () => {
    const names = await readdir(OUTBOX).catch(() => [] as string[])
    for (const name of names.filter((file) => file.endsWith('.json'))) {
      const mail = JSON.parse(await readFile(path.join(OUTBOX, name), 'utf8'))
      if (mail.to === email && mail.link.includes(purpose)) link = mail.link
    }
    return link
  }).not.toBe('')
  const url = new URL(link)
  return `${url.pathname}${url.hash}`
}
async function guestTrip(page: Page) {
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-trip'))).toBeNull()
  await page.goto('/trip/requirements')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  return (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
}
async function login(page: Page, email: string, password: string) {
  await page.goto('/login?redirect=/me')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
}

test('guest trial carries into a verified account, follows to a second device and logs out per device', async ({ page, browser, baseURL }, info) => {
  const email = `e2e-${info.project.name}-${Date.now()}@example.com`
  const password = 'kaifeng-2026'
  const tripId = await guestTrip(page)
  expect(await page.evaluate(() => document.cookie)).not.toContain('bl_guest')

  await page.goto('/me')
  await expect(page.getByTestId('account-summary')).toContainText('还没登录')
  await expect(page.getByTestId('my-trip')).toHaveCount(1)

  await page.getByRole('link', { name: '注册', exact: true }).click()
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByLabel('再输一次密码').fill(password)
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await expect(page.getByTestId('auth-error')).toContainText('勾选同意')
  await page.getByLabel(/我已阅读并同意/).check()
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await expect(page.getByTestId('auth-sent')).toContainText('验证邮件已发出')

  await login(page, email, password)
  await expect(page.getByTestId('auth-error')).toContainText('邮箱或密码不对')

  await page.goto(await mailTo(email, 'verify-email'))
  await expect(page.getByTestId('auth-link-done')).toHaveText('邮箱已验证')
  expect(new URL(page.url()).hash).toBe('')

  await login(page, email, password)
  await expect(page).toHaveURL(/\/me$/)
  await expect(page.getByTestId('account-summary')).toContainText(email)
  await expect(page.getByTestId('my-trip')).toHaveCount(1)
  await expect(page.getByTestId('my-trip')).toContainText('正在看')
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-trip'))).toBe(tripId)

  const other = await browser.newContext({ baseURL, storageState: tourSeen })
  const device = await other.newPage()
  await device.goto('/')
  await expect(device.getByRole('heading', { level: 1 })).toBeVisible()
  await login(device, email, password)
  await expect(device).toHaveURL(/\/me$/)
  await expect.poll(() => device.evaluate(() => localStorage.getItem('bl-v2-trip'))).toBe(tripId)
  await expect(device.getByTestId('my-trip')).toContainText('正在看')

  const stranger = await browser.newContext({ baseURL, storageState: tourSeen })
  const strangerPage = await stranger.newPage()
  await guestTrip(strangerPage)
  const peek = await strangerPage.request.get(`/api/v2/trips/${tripId}`)
  expect(peek.status()).toBe(404)
  expect(await peek.json()).toEqual({ detail: 'trip_not_found' })
  const forged = await strangerPage.request.post('/api/v2/auth/logout', { headers: { Origin: 'https://evil.example', 'X-BL-CSRF': '1' } })
  expect(forged.status()).toBe(403)

  await device.getByRole('button', { name: '退出登录' }).click()
  await expect(device.getByTestId('account-summary')).toContainText('还没登录')
  await expect.poll(() => device.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBe(tripId)
  await page.reload()
  await expect(page.getByTestId('account-summary')).toContainText(email)

  await page.goto('/legal/privacy')
  await expect(page.getByRole('heading', { name: '隐私政策', level: 1 })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await other.close()
  await stranger.close()
})

test('password reset link sets a new password and signs out other devices', async ({ page, browser, baseURL }, info) => {
  const email = `reset-${info.project.name}-${Date.now()}@example.com`
  await page.goto('/login?mode=register')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill('first-pass-1')
  await page.getByLabel('再输一次密码').fill('first-pass-1')
  await page.getByLabel(/我已阅读并同意/).check()
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await page.goto(await mailTo(email, 'verify-email'))
  await expect(page.getByTestId('auth-link-done')).toBeVisible()

  const other = await browser.newContext({ baseURL, storageState: tourSeen })
  const device = await other.newPage()
  await login(device, email, 'first-pass-1')
  await expect(device.getByTestId('account-summary')).toContainText(email)

  await page.goto('/login?mode=forgot')
  await page.getByLabel('邮箱').fill(email)
  await page.getByRole('button', { name: '发送重设邮件' }).click()
  await expect(page.getByTestId('auth-sent')).toContainText('邮件已发出')
  await page.goto(await mailTo(email, 'reset-password'))
  await page.getByLabel('新密码').fill('second-pass-2')
  await page.getByLabel('再输一次').fill('second-pass-2')
  await page.getByRole('button', { name: '设置新密码' }).click()
  await expect(page.getByTestId('auth-link-done')).toHaveText('新密码已设置')

  await device.reload()
  await expect(device.getByTestId('account-summary')).toContainText('还没登录')
  await login(page, email, 'second-pass-2')
  await expect(page.getByTestId('account-summary')).toContainText(email)
  await other.close()
})

async function registerVerified(page: Page, email: string, password: string) {
  await page.goto('/login?mode=register')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByLabel('再输一次密码').fill(password)
  await page.getByLabel(/我已阅读并同意/).check()
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await expect(page.getByTestId('auth-sent')).toBeVisible()
  await page.goto(await mailTo(email, 'verify-email'))
  await expect(page.getByTestId('auth-link-done')).toBeVisible()
}

test('a trip deletion previews what goes and closing the account signs out every device', async ({ page, browser, baseURL }, info) => {
  const email = `close-${info.project.name}-${Date.now()}@example.com`
  const password = 'close-pass-1'
  const first = await guestTrip(page)
  await registerVerified(page, email, password)
  await login(page, email, password)
  await page.getByRole('button', { name: '新建一趟' }).click()
  await expect(page.getByText('已新建一趟行程', { exact: false })).toBeVisible()
  await page.goto('/me')
  await expect(page.getByTestId('my-trip')).toHaveCount(2)

  const other = await browser.newContext({ baseURL, storageState: tourSeen })
  const device = await other.newPage()
  await login(device, email, password)
  await expect(device.getByTestId('account-summary')).toContainText(email)

  const row = page.locator('.v2-trip-list li').filter({ hasNot: page.locator('.v2-trip-current') }).first()
  await row.getByRole('button', { name: /^删除「/ }).click()
  await expect(page.getByTestId('trip-deletion')).toContainText('不能恢复')
  await page.getByTestId('trip-deletion').getByRole('button', { name: '确认删除' }).click()
  await expect(page.getByTestId('my-trip')).toHaveCount(1)
  expect((await page.request.get(`/api/v2/trips/${first}`)).status()).toBe(404)

  await page.getByRole('button', { name: '注销账号' }).click()
  const closing = page.getByTestId('account-closing')
  await closing.getByLabel('当前密码').fill('wrong-password')
  await closing.getByRole('button', { name: '下一步' }).click()
  await expect(closing.getByRole('alert')).toContainText('邮箱或密码不对')
  await closing.getByLabel('当前密码').fill(password)
  await closing.getByRole('button', { name: '下一步' }).click()
  await expect(closing).toContainText('1 趟行程')
  await closing.getByRole('button', { name: '确认注销' }).click()
  await expect(page.getByTestId('account-summary')).toContainText('账号已注销')
  await expect(page.getByTestId('account-summary')).toContainText('还没登录')

  await device.reload()
  await expect(device.getByTestId('account-summary')).toContainText('还没登录')
  await other.close()

  await registerVerified(page, email, password)
  await login(page, email, password)
  await expect(page.getByTestId('account-summary')).toContainText(email)
  await expect(page.getByText('还没有行程', { exact: false })).toBeVisible()
})

test('when registration is closed both entries are hidden and the register page says so; login stays', async ({ page }) => {
  await page.route('**/api/v2/auth/options', (route) => route.fulfill({ json: { registration_open: false } }))
  await page.goto('/me')
  await expect(page.getByRole('link', { name: '登录' })).toBeVisible()
  await expect(page.getByRole('link', { name: '注册' })).toHaveCount(0)
  await page.goto('/login')
  await expect(page.getByRole('button', { name: '忘记密码' })).toBeVisible()
  await expect(page.getByRole('button', { name: '没有账号？注册' })).toHaveCount(0)
  await page.goto('/login?mode=register')
  await expect(page.getByTestId('registration-closed')).toContainText('暂不开放注册')
  await expect(page.locator('form.v2-account-form')).toHaveCount(0)
})
