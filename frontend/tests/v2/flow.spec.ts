import { test, expect, type Page, type TestInfo } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { mockEndpoints, selectEndpoint } from './endpoint-helpers'

async function screenshot(page: Page, info: TestInfo, name: string) {
  const directory = path.resolve('test-results/v2-screens')
  await mkdir(directory, { recursive: true })
  await page.evaluate(() => {
    for (const image of document.images) image.loading = 'eager'
  })
  await page
    .waitForFunction(() => Array.from(document.images).every((image) => image.complete), undefined, {
      timeout: 5000,
    })
    .catch((error) => {
      if (error.name !== 'TimeoutError') throw error
    })
  await page.screenshot({
    path: path.join(directory, `${info.project.name}-${name}.png`),
    fullPage: false,
  })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
}
async function headers(page: Page) {
  return { 'X-BL-Owner': (await page.evaluate(() => localStorage.getItem('bl-v2-owner')))! }
}
async function api(page: Page, endpoint: string) {
  const response = await page.request.get(`/api/v2${endpoint}`, { headers: await headers(page) })
  expect(response.ok(), await response.text()).toBe(true)
  return response.json()
}
async function initial(page: Page) {
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('一城风物，随心入行')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  await expect(page.locator('.v2-catalog-grid article').first()).toBeVisible()
}
async function interests(page: Page, info?: TestInfo) {
  await initial(page)
  if (info) await screenshot(page, info, 'home')
  await page.getByRole('link', { name: '发现', exact: true }).click()
  await page.getByLabel('搜索目录').fill('清明')
  await page.getByRole('button', { name: '搜索', exact: true }).click()
  const card = page
    .locator('.v2-catalog-grid article')
    .filter({ has: page.getByRole('heading', { name: '清明上河园', exact: true }) })
  await expect(card).toBeVisible()
  if (info) await screenshot(page, info, 'catalog')
  await card.getByRole('link').click()
  await page.getByLabel('查看日期').fill('2026-10-27')
  await expect(page.getByRole('heading', { name: '2026-10-27 开放时间' })).toBeVisible()
  await page.getByLabel('兴趣等级').selectOption('must')
  await page.getByRole('button', { name: '加入素材篮' }).click()
  await expect(page.getByRole('status')).toContainText('素材篮已更新')
  if (info) await screenshot(page, info, 'detail')
  const parkPath = new URL(page.url()).pathname
  const park = await api(
    page,
    `/catalog/${decodeURIComponent(parkPath.split('/').pop()!)}?date=2026-10-27`,
  )
  let program: any = null
  for (const brief of park.programs) {
    const detail = await api(page, `/catalog/program:${brief.program_id}?date=2026-10-27`)
    if (
      detail.sessions.items.some(
        (session: any) =>
          session.ends_at &&
          session.starts_at.slice(11, 16) >= '09:00' &&
          session.ends_at.slice(11, 16) <= '21:00',
      )
    ) {
      program = detail
      break
    }
  }
  expect(
    program,
    'Imported real garden data must have a dated program with an actual end',
  ).toBeTruthy()
  const programs = page.getByRole('region', { name: '园内节目', exact: true })
  const programLink = programs.getByRole('link', { name: program.title })
  if (!(await programLink.count())) await programs.getByRole('button', { name: /^展开全部 \d+ 项$/ }).click()
  await programLink.first().click()
  await expect(page.getByTestId('dated-session').first()).toBeVisible()
  await page.getByRole('button', { name: '加入素材篮' }).click()
  await expect(page.getByRole('status')).toContainText('素材篮已更新')
  await page.getByRole('link', { name: /^旅行素材篮（2 项）$/ }).click()
  await page.getByRole('button', { name: '确定此行兴趣点' }).click()
  await expect(page.getByText('快照时间：', { exact: false })).toBeVisible()
  if (info) await screenshot(page, info, 'basket')
  await page.getByRole('link', { name: '填写出行条件' }).click()
  return { park, program }
}
async function conditions(page: Page, park: any, duration: boolean) {
  await mockEndpoints(page)
  await expect(page.getByLabel('日期设置', { exact: true })).toBeVisible()
  for (const label of ['日期', '每日时间窗', '起点', '终点', '人数', '交通方式'])
    await page.getByLabel(`${label}设置`, { exact: true }).selectOption('value')
  await page.getByLabel('开始日期', { exact: true }).fill('2026-10-27')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-10-27')
  await page.getByLabel('每日开始', { exact: true }).fill('09:00')
  await page.getByLabel('每日结束', { exact: true }).fill('21:00')
  await selectEndpoint(page.locator('#start_point'), '起点', park.title, '目录地点')
  await page.locator('#end_point').getByRole('button', { name: '与起点相同' }).click()
  await page.getByLabel('人数', { exact: true }).fill('2')
  await page.getByLabel('补餐授权设置', { exact: true }).selectOption('unlimited')
  await page.getByLabel('预算设置', { exact: true }).selectOption('unlimited')
  if (duration) {
    await page.getByLabel('停留时长设置', { exact: true }).selectOption('value')
    await page.getByLabel(`${park.title}停留分钟`, { exact: true }).fill('240')
  }
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await expect(page.getByText('还缺：关键条件已齐', { exact: true })).toBeVisible()
}

test('real imported data: browse, confirm interests, plan, preview, confirm once, progress and correction', async ({
  page,
}, info) => {
  const errors: string[] = [],
    oldRequests: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    if (
      new URL(request.url()).pathname.startsWith('/api/') &&
      !new URL(request.url()).pathname.startsWith('/api/v2')
    )
      oldRequests.push(request.url())
  })
  const { park } = await interests(page, info)
  await conditions(page, park, true)
  await screenshot(page, info, 'requirements')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await screenshot(page, info, 'job')
  await page.getByRole('link', { name: '发现', exact: true }).click()
  await page.getByRole('link', { name: '继续查看方案任务', exact: true }).click()
  await expect(page).toHaveURL(/\/trip\/jobs\//)
  await page.reload()
  await expect(page.getByTestId('feasible')).toBeVisible({ timeout: 30000 })
  await screenshot(page, info, 'job-result')
  await page.getByRole('link', { name: '预览方案' }).click()
  await expect(page.locator('[data-activity-kind=park_visit]')).toContainText('清明上河园')
  await expect(
    page.locator('[data-activity-kind=park_visit] [data-activity-kind=session]'),
  ).toHaveCount(1)
  await expect(page.getByText(/园内场次间隔为估计缓冲/)).toBeVisible()
  await screenshot(page, info, 'candidate')
  let confirmations = 0
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/itinerary/confirm')) confirmations++
  })
  await page.getByRole('button', { name: '确认这个方案' }).evaluate((button: HTMLButtonElement) => {
    button.click()
    button.click()
  })
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  await expect(page.getByRole('heading', { name: '版本 1', exact: true })).toBeVisible()
  const tripId = await page.evaluate(() => localStorage.getItem('bl-v2-trip'))
  expect((await api(page, `/trips/${tripId}/itinerary`)).versions).toHaveLength(1)
  expect(confirmations).toBe(1)
  await page.getByRole('button', { name: '出发', exact: true }).click()
  const parkRow = page.locator('[data-activity-kind=park_visit]')
  await parkRow.getByRole('button', { name: '到达', exact: true }).first().click()
  await expect(parkRow.locator(':scope > article > [data-testid=progress-state]')).toHaveText(
    '已到达',
  )
  await parkRow.getByRole('button', { name: '完成', exact: true }).first().click()
  await expect(parkRow.locator(':scope > article > [data-testid=progress-state]')).toHaveText(
    '已完成',
  )
  await screenshot(page, info, 'itinerary')
  await parkRow.getByRole('button', { name: '更正上一条', exact: true }).first().click()
  await parkRow.getByRole('button', { name: '保存更正', exact: true }).first().click()
  await expect(parkRow.locator(':scope > article > [data-testid=progress-state]')).toHaveText(
    '已到达',
  )
  await page.getByLabel('版本历史').selectOption('1')
  await expect(page.getByRole('heading', { name: '版本 1', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '结束旅行', exact: true }).click()
  await expect(page.getByText('旅行已结束', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: '地图', exact: true }).click()
  await expect(page.getByRole('heading', { name: '地图将在后续版本接入' })).toBeVisible()
  await screenshot(page, info, 'map')
  const mobile = page.viewportSize()!.width <= 768
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
  await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  await screenshot(page, info, 'assistant')
  await page.getByRole('button', { name: mobile ? '返回页面' : '关闭对话' }).click()
  await page.getByRole('link', { name: '我的', exact: true }).click()
  await screenshot(page, info, 'me')
  const owner = await page.locator('.v2-owner').textContent()
  await page.getByRole('button', { name: '换一个身份' }).click()
  await expect(page.locator('.v2-owner')).not.toHaveText(owner!)
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-trip'))).toBeNull()
  expect(oldRequests).toEqual([])
  expect(errors).toEqual([])
})

test('missing duration links to its card; changing date exposes facts without reusing historical sessions', async ({
  page,
}, info) => {
  const { park, program } = await interests(page)
  await conditions(page, park, false)
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('need-user-info')).toContainText('停留时长', { timeout: 30000 })
  await screenshot(page, info, 'need-user-info')
  await page.getByRole('link', { name: '去补停留时长' }).first().click()
  await expect(page).toHaveURL(/#visit_durations$/)
  await page.getByLabel('停留时长设置', { exact: true }).selectOption('value')
  await page.getByLabel(`${park.title}停留分钟`, { exact: true }).fill('240')
  await page.getByLabel('开始日期', { exact: true }).fill('2026-11-20')
  await page.getByLabel('结束日期', { exact: true }).fill('2026-11-20')
  await page.getByRole('button', { name: '保存出行条件' }).click()
  await expect(page.getByRole('status')).toContainText('出行条件已保存')
  await page.getByRole('button', { name: '生成方案', exact: true }).click()
  await expect(page.getByTestId('need-facts')).toContainText('开放时间', { timeout: 30000 })
  await expect(page.getByTestId('need-facts')).toContainText('2026-11-20')
  await screenshot(page, info, 'need-facts')
  await page.goto(`/item/${program.item_id}?date=2026-11-20`)
  await expect(page.getByTestId('no-sessions')).toHaveText(
    '该日期没有场次资料，最近有资料的日期：2026-10-27',
  )
  await expect(page.getByTestId('dated-session')).toHaveCount(0)
  await screenshot(page, info, 'detail-no-date')
})
