import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { mkdir } from 'node:fs/promises'

const showDate = '2026-10-27'
const emptyDate = '2026-11-20'

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})

async function screenshot(page: Page, info: TestInfo, name: string) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.evaluate(async () => {
    await document.fonts.ready
    await Promise.all(Array.from(document.images).filter((image) => image.loading !== 'lazy')
      .map((image) => image.decode().catch(() => undefined)))
  })
  const directory = 'test-results/v2-screens'
  await mkdir(directory, { recursive: true })
  await page.screenshot({ path: `${directory}/f10-${info.project.name}-${name}.png`, animations: 'disabled' })
}

test('shows dated park programs, adds a program, and keeps search and return navigation', async ({ page }, info) => {
  await page.goto('/')
  await expect(page.getByLabel('类型筛选').getByRole('button')).toHaveText(['全部', '景区', '美食'])
  const rail = page.getByRole('region', { name: '游览景点', exact: true })
  const park = rail.getByRole('article').filter({ has: page.getByRole('heading', { name: '清明上河园', exact: true }) })
  await expect(park).toContainText(/\d+ 个节目/)
  await screenshot(page, info, 'home')
  await park.getByRole('link').click()
  await page.getByLabel('查看日期').fill(showDate)
  const programs = page.getByRole('region', { name: '园内节目', exact: true })
  await expect(programs).toContainText(showDate)
  await expect(programs.getByRole('article')).toHaveCount(6)
  await programs.getByRole('heading', { name: '园内节目' }).evaluate((heading) => heading.scrollIntoView({ block: 'start' }))
  await screenshot(page, info, 'park-programs')

  const filter = programs.getByLabel('筛选园内节目')
  await filter.fill('中华巨马')
  const show = programs.locator('#v2-program-list').getByRole('article').filter({ has: page.locator('summary') }).first()
  const title = await show.getByRole('heading').innerText()
  const showUrl = await show.getByRole('link').getAttribute('href')
  const times = show.locator('details')
  await expect(times.locator('summary')).toHaveText(/^\d{2}:\d{2} 起 \d+ 场$/)
  await expect(times).not.toHaveAttribute('open', '')
  await times.locator('summary').click()
  await expect(times.getByRole('listitem').first()).toContainText(/^\d{2}:\d{2}/)
  await expect(show.locator('.v2-related-meta')).not.toBeEmpty()
  await show.getByRole('button', { name: `加入素材篮：${title}` }).click()
  await page.getByRole('link', { name: '旅行素材篮（1 项）' }).click()
  await expect(page.getByText(title, { exact: true })).toBeVisible()

  await page.goto('/catalog')
  await expect(page.getByLabel('类型筛选').getByRole('button')).toHaveText(['全部', '景区', '美食'])
  await page.getByLabel('搜索目录').fill('中华巨马')
  await page.getByRole('button', { name: '搜索', exact: true }).click()
  const itemPath = new URL(showUrl!, page.url()).pathname
  const result = page.locator('.v2-catalog-grid article').filter({ has: page.locator(`a[href="${itemPath}"]`) })
  await expect(result.locator('.card-category')).toHaveText('节目')
  await result.getByRole('link').click()
  await page.getByLabel('查看日期').fill(showDate)
  await expect(page.getByTestId('dated-session').first()).toBeVisible()
  const back = page.getByRole('link', { name: '所属景区：清明上河园' })
  await expect(back).toHaveAttribute('href', /\?date=2026-10-27#v2-program-heading$/)
  await screenshot(page, info, 'program')
  await back.click()
  await expect(page).toHaveURL(/\?date=2026-10-27#v2-program-heading$/)
  await expect(programs.getByRole('heading', { name: '园内节目' })).toBeInViewport()

  await page.getByLabel('查看日期').fill(emptyDate)
  await expect(programs).toContainText(emptyDate)
  const unscheduled = programs.getByRole('button', { name: /该日暂无场次/ })
  await expect(unscheduled).toHaveAttribute('aria-expanded', 'false')
  await expect(programs.getByRole('article')).toHaveCount(0)
  await filter.fill('中华巨马')
  await unscheduled.click()
  await expect(programs.getByRole('link', { name: title, exact: true })).toBeVisible()
  await expect(programs.getByRole('button', { name: /加入素材篮/ })).toHaveCount(0)
  await expect(programs).toContainText('所选日期没有这些节目的场次资料')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('TI1 program detail displays ticket inclusion and separate-ticket notes', async ({ page }) => {
  await page.route('**/api/v2/catalog/program%3A*', async (route) => {
    const response = await route.fetch()
    const detail = await response.json()
    detail.ticket_inclusions = [
      {
        inclusion_id: 'pti_inc',
        inclusion_status: 'included_in_park_ticket',
        ticket_product_id: null,
        ticket_product_name: null,
        evidence_note: '官方购票须知注明随园票观看',
        status: detail.status,
        sources: [],
      },
      {
        inclusion_id: 'pti_sep',
        inclusion_status: 'separate_ticket',
        ticket_product_id: 'tkt_combo',
        ticket_product_name: '联票',
        evidence_note: '联票游客须现场购票',
        status: detail.status,
        sources: [],
      },
      {
        inclusion_id: 'pti_unnamed_ticket',
        inclusion_status: 'included_in_park_ticket',
        ticket_product_id: 'tkt_missing_name',
        ticket_product_name: null,
        evidence_note: null,
        status: detail.status,
        sources: [],
      },
    ]
    await route.fulfill({ response, json: detail })
  })
  const search = await page.request.get('/api/v2/catalog?type=program&limit=1')
  const { items } = await search.json()
  expect(items.length).toBeGreaterThan(0)
  await page.goto(`/item/${encodeURIComponent(items[0].item_id)}?date=${showDate}`)
  const block = page.getByTestId('program-ticket-inclusion')
  await expect(block).toBeVisible()
  await expect(block).toContainText('观演收费')
  await expect(block).toContainText('已含在景区门票中 · 官方购票须知注明随园票观看')
  await expect(block).toContainText('不含在「联票」中，需另行购票 · 联票游客须现场购票')
  await expect(block).toContainText('已含在指定票种中')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
