import { mkdir } from 'node:fs/promises'
import { expect, test, type Page, type Route } from '@playwright/test'

// 省力模式页面（SM2）：后端 SM1 未合并前，用拦截的卡片接口验证页面交互；SM1 合并后另有真实后端用例。
const ITEM = (item_id: string, title: string, reason: string, group: 'play' | 'eat' = 'play') =>
  ({ item_id, title, group, item_type: group === 'eat' ? 'food' : 'place', cover: null, reason, source: 'assistant_recommended' })
const A = ITEM('a', '龙亭景区', '宋代宫城旧址，湖景开阔')
const B = ITEM('b', '天波杨府', '杨家将故事，步行 8 分钟')
const C = ITEM('c', '鼓楼小吃', '晚饭前尝一口灌汤包', 'eat')
const D = ITEM('d', '万岁山武侠城', '园内演出多，适合两人')

function card(over: Record<string, unknown> = {}) {
  const inputs = { when: 'now', duration: 'half_day', start_choice: 'first_stop', end_choice: 'same_as_start', arrive_by: null,
    party_size: null, budget_choice: 'no_hard_budget', focus: 'none', replaced: [], ...(over.inputs as object) }
  const items = (over.items as unknown[]) ?? [A, B, C]
  return {
    card_id: (over.card_id as string) ?? 'card-1', state: over.state ?? 'needs_input', inputs,
    window_label: '今天 15:15–19:15', window_note: null, echo: over.echo ?? [], missing: ['party'],
    manual_items: over.manual_items ?? [], pending_changes: [],
    recommendation: over.recommendation === null ? null : { set_id: 's1', title: '龙亭片区半天', reason: '同一片区，少走路', items },
    recommendation_note: over.recommendation_note ?? null,
    adoption_preview: { added: items, confirmed: [] },
  }
}

async function ready(page: Page) {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
}
test.afterEach(async ({ page }) => { await page.unrouteAll({ behavior: 'ignoreErrors' }) })

test('home offers both ways in; arrange card adopts a party size, swaps one stop and submits once', async ({ page }, info) => {
  await ready(page)
  const previews: any[] = []
  const submits: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card() }))
  await page.route('**/arrange/card/preview', async (route: Route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    const swapped = body.inputs.replaced.length ? [A, D, C] : [A, B, C]
    await route.fulfill({ json: card({ inputs: body.inputs, items: swapped }) })
  })
  await page.route('**/arrange/alternatives', (route) => route.fulfill({ json: { items: [D] } }))
  await page.route('**/arrange/submit', async (route) => {
    submits.push(route.request().postDataJSON())
    await route.fulfill({ json: { job: { job_id: '00000000-0000-4000-8000-000000000001' } } })
  })
  await page.route('**/planning-jobs/00000000-0000-4000-8000-000000000001', (route) => route.fulfill({ status: 404, json: { detail: 'job_not_found' } }))

  await page.goto('/')
  await expect(page.getByRole('link', { name: '自己细选' }).first()).toHaveAttribute('href', '/basket')
  await page.getByRole('link', { name: /帮我安排/ }).first().click()
  await expect(page).toHaveURL(/\/trip\/arrange$/)
  await expect(page.getByRole('heading', { level: 1, name: '帮我安排' })).toBeVisible()

  const recs = page.getByTestId('arrange-recommended')
  await expect(recs).toHaveCount(3)
  await expect(recs.first()).toContainText('第一站 · 请自行到达')
  const go = page.getByRole('button', { name: '用这些生成行程' })
  await expect(go).toBeDisabled()
  await expect(page.getByRole('region', { name: '生成行程' })).toContainText('选一下几个人去')

  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('2 人').click()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs.party_size).toBe(2)
  await expect(go).toBeEnabled()

  await page.getByRole('button', { name: '换掉天波杨府' }).click()
  await page.getByRole('button', { name: /万岁山武侠城/ }).click()
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].inputs.replaced).toEqual([{ item_id: 'b', with_item_id: 'd' }])
  await expect(recs.nth(1)).toContainText('万岁山武侠城')

  const width = await page.evaluate(() => [document.documentElement.clientWidth, document.documentElement.scrollWidth])
  expect(width[1]).toBe(width[0])
  await mkdir('test-results/v2-screens', { recursive: true })
  await page.screenshot({ path: `test-results/v2-screens/sm2-${info.project.name}-card.png`, fullPage: true })

  await go.click()
  await expect(page).toHaveURL(/\/trip\/jobs\/00000000-0000-4000-8000-000000000001$/)
  expect(submits).toHaveLength(1)
  expect(submits[0]).toMatchObject({ card_id: 'card-1', inputs: { party_size: 2 } })
  expect(submits[0].submission_id).toMatch(/^[0-9a-f-]{36}$/)
})

test('a stale card is replaced and explained; ready trips go straight to generation', async ({ page }) => {
  await ready(page)
  let stale = true
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2 } }) }))
  await page.route('**/arrange/submit', async (route) => {
    if (stale) {
      stale = false
      await route.fulfill({ status: 409, json: { detail: 'arrange_card_stale', card: card({ card_id: 'card-2', inputs: { party_size: 3 } }) } })
    } else await route.fulfill({ json: { job: { job_id: '00000000-0000-4000-8000-000000000002' } } })
  })
  await page.goto('/trip/arrange')
  await page.getByRole('button', { name: '用这些生成行程' }).click()
  await expect(page.getByRole('status').filter({ hasText: '卡片已刷新' })).toBeVisible()
  await expect(page.getByRole('radiogroup', { name: '几个人去' }).getByRole('radio', { name: '3 人' })).toBeChecked()
  await expect(page).toHaveURL(/\/trip\/arrange$/)

  await page.unroute('**/arrange/card')
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ state: 'ready', echo: [
    { field: 'dates', label: '日期', text: '12 月 5 日–6 日' }, { field: 'party', label: '人数', text: '2 人' }] }) }))
  await page.reload()
  await expect(page.getByRole('heading', { name: '条件都齐了' })).toBeVisible()
  await expect(page.getByRole('button', { name: '直接生成行程' })).toBeEnabled()
})

test('no feasible recommendation says why instead of showing an empty list', async ({ page }) => {
  await ready(page)
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ recommendation: null,
    recommendation_note: '今天这个时段大部分景点已停止入园，可以换个时间，或进入自己细选' }) }))
  await page.goto('/trip/arrange')
  await expect(page.getByText('大部分景点已停止入园')).toBeVisible()
  await expect(page.getByTestId('arrange-recommended')).toHaveCount(0)
})
