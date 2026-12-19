import { expect, test, type Page } from '@playwright/test'

// 省力模式（SM1 + SM2）真实后端：首页入口、卡片读写、提交建任务，以及和「自己细选」共用同一趟数据。
// 测试后端离线查不到路程，所以推荐为空；这里用游客在详细模式里手选的项目来提交。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
test.afterEach(async ({ page }) => { await page.unrouteAll({ behavior: 'ignoreErrors' }) })

async function api(page: Page, endpoint: string, method = 'GET', data?: unknown) {
  const owner = (await page.evaluate(() => localStorage.getItem('bl-v2-test-owner')))!
  const response = await page.request.fetch(`/api/v2${endpoint}`, {
    method, data, headers: { 'X-BL-Owner': owner, 'X-BL-CSRF': '1' },
  })
  expect(response.ok(), await response.text()).toBe(true)
  return response.status() === 204 ? null : response.json()
}
async function tripId(page: Page) {
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  return (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
}
async function pickUserItem(page: Page, trip: string) {
  const garden = (await api(page, '/catalog?type=place&q=清明')).items.find((item: any) => item.title === '清明上河园')
  const view = await api(page, `/trips/${trip}`)
  await api(page, `/trips/${trip}/basket/items/${encodeURIComponent(garden.item_id)}`, 'PUT',
    { expected_revision: view.basket_revision, priority: 'must' })
  return garden
}
// 用例按真实“今天”运行：日期写死会在前一天变成“明天”而失败，所以取一周后的日子。
function daysAhead(days: number) {
  return new Date(Date.now() + days * 86_400_000).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
}
function dayText(date: string) {
  const [, month, day] = date.split('-').map(Number)
  return `${month} 月 ${day} 日`
}
async function chooseDay(page: Page, date: string) {
  await page.getByRole('radiogroup', { name: '什么时候出发' }).getByText('指定日期').click()
  await expect(page.getByLabel('出发日期')).toBeVisible()
  await page.getByLabel('出发日期').fill(date)
  await page.getByLabel('出发日期').dispatchEvent('change')
  const [, month, day] = date.split('-').map(Number)
  await expect(page.getByTestId('arrange-window')).toContainText(`${month} 月 ${day} 日`)
  await page.getByLabel('开始时间', { exact: true }).fill('09:00')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await expect(page.getByTestId('arrange-window')).toContainText('09:00')
}

test('home entry → arrange card → submit creates a planning job and the detailed mode sees the same data', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('link', { name: '自己细选' }).first()).toHaveAttribute('href', '/basket')
  await page.getByRole('link', { name: /帮我安排/ }).first().click()
  await expect(page).toHaveURL(/\/trip\/arrange$/)
  await expect(page.getByTestId('arrange-window')).toBeVisible()
  const trip = await tripId(page)

  const garden = await pickUserItem(page, trip)
  await page.reload()
  await expect(page.getByTestId('arrange-manual')).toContainText(['清明上河园'])
  await expect(page.getByTestId('arrange-manual').first()).toContainText('必去')

  const day = daysAhead(7)
  await chooseDay(page, day)
  await page.getByRole('radiogroup', { name: '每天玩多久' }).getByText('半天').click()
  await expect(page.getByTestId('arrange-window')).toHaveText(`${dayText(day)} 09:00–13:00`)
  const go = page.getByRole('button', { name: '用这些生成行程' })
  await expect(page.getByRole('region', { name: '生成行程' })).toContainText('选一下几个人去')
  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('2 人').click()
  await expect(go).toBeEnabled()

  await go.click()
  await expect(page).toHaveURL(/\/trip\/jobs\/[0-9a-f-]{36}$/)
  const jobId = page.url().split('/').pop()!

  const view = await api(page, `/trips/${trip}`)
  expect(view.latest_job?.job_id).toBe(jobId)
  const item = view.basket.play.must.find((row: any) => row.item_id === garden.item_id)
  expect(item).toMatchObject({ source: 'user' })
  const requirements = await api(page, `/trips/${trip}/requirements`)
  expect(requirements.fields.party.value.size).toBe(2)
  expect(requirements.fields.dates.value).toEqual({ start_date: day, end_date: day })
  expect(requirements.fields.day_windows.value.overrides[day]).toEqual({ start: '09:00', end: '13:00' })
  expect(requirements.fields.budget.state).toBe('unlimited')

  // 详细模式的条件页读到的是同一份条件。
  await page.goto('/trip/requirements')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await expect(page.locator('.v2-req-summary')).toContainText('2 人')

  // 再进省力模式：条件和兴趣都已确认，直接生成。
  await page.goto('/trip/arrange')
  await expect(page.getByRole('heading', { name: '条件都齐了' })).toBeVisible()
  await expect(page.getByRole('button', { name: '直接生成行程' })).toBeEnabled()
})

test('changing the basket elsewhere makes the open card stale; submitting refreshes it instead of writing', async ({ page }) => {
  await page.goto('/trip/arrange')
  const trip = await tripId(page)
  await pickUserItem(page, trip)
  await page.reload()
  await chooseDay(page, daysAhead(8))
  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('1 人').click()
  await expect(page.getByRole('button', { name: '用这些生成行程' })).toBeEnabled()

  const before = await api(page, `/trips/${trip}`)
  const tower = (await api(page, '/catalog?type=place&q=铁塔')).items[0]
  await api(page, `/trips/${trip}/basket/items/${encodeURIComponent(tower.item_id)}`, 'PUT',
    { expected_revision: before.basket_revision, priority: 'want' })

  await page.getByRole('button', { name: '用这些生成行程' }).click()
  await expect(page.getByRole('status').filter({ hasText: '卡片已刷新' })).toBeVisible()
  await expect(page).toHaveURL(/\/trip\/arrange$/)
  const after = await api(page, `/trips/${trip}`)
  expect(after.latest_job ?? null).toBeNull()
  expect(after.requirement_revision).toBe(before.requirement_revision)
})

test('switching to 自己细选 keeps the dates, time and party picked on the card, and saves nothing untouched', async ({ page }) => {
  await page.goto('/trip/arrange')
  const trip = await tripId(page)
  await expect(page.getByTestId('arrange-window')).toBeVisible()
  // 没动过卡片就切过去：按“现在”算的日期不替游客定下。
  await page.locator('.v2-arrange-switch').click()
  await expect(page).toHaveURL(/\/basket$/)
  expect((await api(page, `/trips/${trip}/requirements`)).fields.dates.state).toBe('unset')

  await page.goto('/trip/arrange')
  const day = daysAhead(9)
  await chooseDay(page, day)
  await page.getByRole('radiogroup', { name: '每天玩多久' }).getByText('半天').click()
  await expect(page.getByTestId('arrange-window')).toHaveText(`${dayText(day)} 09:00–13:00`)
  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('2 人').click()
  await expect(page.getByRole('region', { name: '生成行程' })).not.toContainText('选一下几个人去')
  await page.locator('.v2-arrange-switch').click()
  await expect(page).toHaveURL(/\/basket$/)

  const requirements = await api(page, `/trips/${trip}/requirements`)
  expect(requirements.fields.dates.value).toEqual({ start_date: day, end_date: day })
  expect(requirements.fields.day_windows.value.overrides[day]).toEqual({ start: '09:00', end: '13:00' })
  expect(requirements.fields.party.value.size).toBe(2)
  // 预算不带过去，不替游客定成“不限”
  expect(requirements.fields.budget.state).toBe('unset')
  await page.goto('/trip/requirements')
  await expect(page.locator('.v2-req-summary')).toContainText('2 人')
})

test('switching to 自己细选 does not overwrite a condition changed elsewhere after the card was made', async ({ page }) => {
  await page.goto('/trip/arrange')
  const trip = await tripId(page)
  await chooseDay(page, daysAhead(10))
  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('2 人').click()
  await expect(page.getByRole('region', { name: '生成行程' })).not.toContainText('选一下几个人去')
  // 卡片之后，别处（如小汴梁）把人数改成 3
  const before = await api(page, `/trips/${trip}/requirements`)
  await api(page, `/trips/${trip}/requirements`, 'PATCH', { expected_revision: before.revision, changes: [
    { field: 'party', state: 'value', value: { size: 3 }, strength: null, provenance: { channel: 'text' } }] })
  // 之后再在卡片上改别的（重新预览）也不能把人数的依据换成新的
  await page.getByRole('radiogroup', { name: '每天玩多久' }).getByText('半天').click()
  await expect(page.getByTestId('arrange-window')).toContainText('09:00–13:00')

  await page.locator('.v2-arrange-switch').click()
  await expect(page).toHaveURL(/\/basket$/)
  await expect(page.getByText('卡片上选的条件没有全部带过去')).toBeVisible()
  const after = await api(page, `/trips/${trip}/requirements`)
  expect(after.fields.party.value.size).toBe(3)
  expect(after.fields.dates.state).toBe('unset')
})
