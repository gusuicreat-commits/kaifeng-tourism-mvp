import { mkdir } from 'node:fs/promises'
import { expect, test, type Page, type Route } from '@playwright/test'
import { mockEndpoints, station } from './endpoint-helpers'

// 省力模式页面（SM2）：测试后端离线、查不到路程，推荐必然为空；推荐列表、换一项、方向这些显示用拦截的卡片验证。
// 字段形状照 SM1 报告里的真实响应。
const ITEM = (item_id: string, title: string, reason: string, group: 'play' | 'eat' = 'play') =>
  ({ item_id, title, group, source: 'assistant_recommended', reason })
const A = ITEM('place:a', '山陕甘会馆', '先看会馆')
const B = ITEM('vendor:b', '李记四味菜馆', '再到四味菜馆歇脚', 'eat')
const C = ITEM('place:c', '书店街夜市', '最后走书店街')
const D = ITEM('vendor:d', '第一楼', '灌汤包老店', 'eat')
const NORTH = { label: '开封北站', coordinate_system: 'gcj02', source: 'catalog', place_id: 'north' }

const SET = (items: any[], set_id = 'guild-food') =>
  ({ set_id, title: '会馆、四味菜与书店街', reason: '先逛会馆，再吃饭，最后走书店街。', items, finish_by: '18:40' })

function card(over: Record<string, any> = {}) {
  const items = over.items ?? [A, B, C]
  const days = over.days ?? [{ date: '2026-11-29', window: over.window ?? { start: '15:15', end: '19:15' },
    recommendation: over.recommendation === null ? null : SET(items), note: over.note ?? null }]
  return {
    card_id: over.card_id ?? '20261129090000.' + 'a'.repeat(32) + '.' + 'b'.repeat(32),
    state: over.state ?? 'needs_input',
    inputs: { date: '2026-11-29', start: '15:15', end: '19:15', ...(over.inputs ?? {}) },
    known: over.known ?? {}, revisions: over.revisions ?? {}, dates: { start_date: days[0].date, end_date: days.at(-1).date }, days,
    start_point: null, start_label: '从首个景点开始游玩',
    end_point: over.end_point ?? null, end_label: over.end_point ? null : '在最后一个景点结束',
    basket: over.basket ?? [], pending_changes: [],
    adoption_preview: { add_items: days.flatMap((day: any) => day.recommendation?.items ?? []), confirm_changes: [], conditions: {} },
    notes: over.notes ?? ['暂不设硬预算，显示费用估算。'], can_submit: over.can_submit ?? true,
  }
}

async function ready(page: Page) {
  await page.clock.install({ time: new Date('2026-11-29T09:00:00+08:00') })
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
}
test.afterEach(async ({ page }) => { await page.unrouteAll({ behavior: 'ignoreErrors' }) })

test('arrange card: pick party, swap one stop, change focus, submit the card inputs as shown', async ({ page }, info) => {
  await ready(page)
  const previews: any[] = []
  const submits: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card() }))
  await page.route('**/arrange/card/preview', async (route: Route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    const inputs = { ...body.base_inputs, ...body.inputs }
    const items = inputs.picks?.['2026-11-29']?.replacements?.['vendor:b'] === 'vendor:d' ? [A, D, C] : [A, B, C]
    await route.fulfill({ json: card({ inputs, items }) })
  })
  await page.route('**/arrange/alternatives', (route) => route.fulfill({ json: { item_id: 'vendor:b',
    alternatives: [{ ...D, set_id: 'guild-food', replacements: { 'vendor:b': 'vendor:d' }, finish_by: '18:50' }] } }))
  await page.route('**/arrange/submit', async (route) => {
    submits.push(route.request().postDataJSON())
    await route.fulfill({ json: { job: { job_id: '00000000-0000-4000-8000-000000000001' }, added_items: [], requirement_revision: 2 } })
  })
  await page.route('**/planning-jobs/00000000-0000-4000-8000-000000000001', (route) => route.fulfill({ status: 404, json: { detail: 'job_not_found' } }))

  await page.goto('/trip/arrange')
  await expect(page.getByTestId('arrange-window')).toHaveText('今天 15:15–19:15')
  const recs = page.getByTestId('arrange-recommended')
  await expect(recs).toHaveCount(3)
  await expect(recs.first()).toContainText('第一站')
  await expect(page.getByText('按这组走，约 18:40 结束。')).toBeVisible()
  const go = page.getByRole('button', { name: '用这些生成行程' })
  await expect(go).toBeDisabled()
  await expect(page.getByRole('region', { name: '生成行程' })).toContainText('选一下几个人去')

  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('2 人').click()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0]).toEqual({ base_inputs: card().inputs, inputs: { party_size: 2 } })
  await expect(go).toBeEnabled()
  await expect(page.getByRole('region', { name: '生成行程' })).toContainText('加入 3 个推荐 · 2 人 · 今天 15:15–19:15')

  await page.getByRole('button', { name: '换掉李记四味菜馆' }).click()
  await page.getByRole('button', { name: /第一楼/ }).click()
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].inputs).toEqual({ picks: { '2026-11-29': { set_id: 'guild-food', replacements: { 'vendor:b': 'vendor:d' } } } })
  expect(previews[1].base_inputs.party_size).toBe(2)
  await expect(recs.nth(1)).toContainText('第一楼')

  await page.getByRole('radiogroup', { name: '推荐方向' }).getByRole('radio', { name: '看演出' }).click()
  await expect.poll(() => previews.length).toBe(3)
  expect(previews[2].inputs).toEqual({ focus: 'show' })

  const width = await page.evaluate(() => [document.documentElement.clientWidth, document.documentElement.scrollWidth])
  expect(width[1]).toBe(width[0])
  await mkdir('test-results/v2-screens', { recursive: true })
  await page.screenshot({ path: `test-results/v2-screens/sm2-${info.project.name}-card.png`, fullPage: true })

  await go.click()
  await expect(page).toHaveURL(/\/trip\/jobs\/00000000-0000-4000-8000-000000000001$/)
  expect(submits).toHaveLength(1)
  expect(submits[0].card_id).toBe(card().card_id)
  expect(submits[0].inputs).toMatchObject({ party_size: 2, focus: 'show' })
  expect(submits[0].submission_id).toMatch(/^[0-9a-f-]{36}$/)
})

test('choosing a start point, then going back to the first stop, drops it from the next preview', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, start_point: NORTH } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) })
  })
  await page.goto('/trip/arrange')
  await page.getByRole('radiogroup', { name: '起点' }).getByText('从首个景点开始游玩').click()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].base_inputs.start_point).toBeUndefined()
})

test('with a picked start point, the trip can also end at the last stop, and switching back drops it', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, start_point: NORTH } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) })
  })
  await page.goto('/trip/arrange')
  const end = page.getByRole('radiogroup', { name: '终点' })
  await expect(end.getByRole('radio')).toHaveCount(3)
  await expect(end.getByRole('radio', { name: '回到出发地点' })).toBeChecked()
  await end.getByText('在最后一个景点结束').click()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ end_point: 'last_stop' })
  await expect(end.getByRole('radio', { name: '在最后一个景点结束' })).toBeChecked()
  await end.getByText('回到出发地点').click()
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].base_inputs.end_point).toBeUndefined()
  await expect(end.getByRole('radio', { name: '回到出发地点' })).toBeChecked()
  // 从首个景点开始时只有两种：在最后一个景点结束、另选终点
  await page.getByRole('radiogroup', { name: '起点' }).getByText('从首个景点开始游玩').click()
  await expect(end.getByRole('radio')).toHaveCount(2)
})

test('ending at the last stop is sent explicitly, so a start picked later does not become the end', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, end_point: NORTH } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) })
  })
  await page.goto('/trip/arrange')
  await page.getByRole('radiogroup', { name: '终点' }).getByText('在最后一个景点结束').click()
  await expect.poll(() => previews.length).toBe(1)
  expect({ ...previews[0].base_inputs, ...previews[0].inputs }.end_point).toBe('last_stop')
})

test('choosing a custom start or end without picking a place keeps the card from being generated', async ({ page }) => {
  await ready(page)
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2 } }) }))
  await page.goto('/trip/arrange')
  const go = page.getByRole('button', { name: '用这些生成行程' })
  const bar = page.getByRole('region', { name: '生成行程' })
  await expect(go).toBeEnabled()
  await page.getByRole('radiogroup', { name: '起点' }).getByText('自定义出发地点').click()
  await expect(go).toBeDisabled()
  await expect(bar).toContainText('在地图上选定起点')
  await page.getByRole('radiogroup', { name: '起点' }).getByText('从首个景点开始游玩').click()
  await expect(go).toBeEnabled()
  await page.getByRole('radiogroup', { name: '终点' }).getByText('另选终点').click()
  await expect(go).toBeDisabled()
  await expect(bar).toContainText('在地图上选定终点')
})

test('a start point named in chat without a location waits for a picked point or the first stop', async ({ page }) => {
  await ready(page)
  await mockEndpoints(page, [station])
  const previews: any[] = []
  const pois: string[] = []
  page.on('request', (request) => { if (/providers\/poi\?/.test(request.url())) pois.push(request.url()) })
  // 后端对只有名字的起点：不沿用、不补第一站，卡片不能提交
  await page.route('**/arrange/card', (route) => route.fulfill({ json: {
    ...card({ inputs: { party_size: 2 }, can_submit: false }), start_point: null, start_label: null } }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) })
  })
  await page.goto('/trip/requirements')
  await expect(page.getByRole('link', { name: '填写起点 →' })).toBeVisible()
  const { owner, trip } = await page.evaluate(() => ({
    owner: localStorage.getItem('bl-v2-test-owner')!, trip: localStorage.getItem('bl-v2-trip')!,
  }))
  const saved = await page.request.patch(`/api/v2/trips/${trip}/requirements`, { headers: { 'X-BL-Owner': owner }, data: {
    expected_revision: 0, changes: [{ field: 'start_point', state: 'value', strength: null, provenance: { channel: 'text' },
      value: { label: station.name, coordinate_system: 'unknown' } }],
  } })
  expect(saved.ok()).toBe(true)
  await page.goto('/trip/arrange')
  const start = page.getByRole('radiogroup', { name: '起点' })
  const go = page.getByRole('button', { name: '用这些生成行程' })
  await expect(start.getByRole('radio', { name: '自定义出发地点' })).toBeChecked()
  await expect(page.getByRole('combobox', { name: '搜索起点', exact: true })).toHaveValue(station.name)
  await expect(go).toBeDisabled()
  await expect(page.getByRole('region', { name: '生成行程' })).toContainText('在地图上选定起点')
  await page.waitForTimeout(800)
  expect(pois).toEqual([])
  await page.getByRole('button', { name: '搜索高德地点' }).click()
  await expect(page.getByRole('option', { name: `${station.name} 高德地点` })).toBeVisible()
  expect(pois).toHaveLength(1)
  await start.getByText('从首个景点开始游玩').click()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ start_point: 'first_stop' })
  await expect(go).toBeEnabled()
})

test('a latest arrival time goes with the chosen end point, and waits for one when there is none', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  let inputs: Record<string, unknown> = { party_size: 2, start_point: NORTH, end_point: 'same' }
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) })
  })
  const arriveBy = page.getByRole('checkbox', { name: /要按时到车站或别处/ })
  const go = page.getByRole('button', { name: '用这些生成行程' })
  // 选过“回到出发地点”：一勾上就按“回到出发地点”和显示的时间核对，改时间也跟着重新核对
  await page.goto('/trip/arrange')
  await arriveBy.check()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ arrive_by: '18:00', end_point: 'same' })
  await page.getByLabel('最晚到达时间').fill('17:30')
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].inputs).toEqual({ arrive_by: '17:30', end_point: 'same' })
  await expect(go).toBeEnabled()
  // 还没有终点，或从首个景点开始、没有出发地点可回：不核对，也不能按旧条件生成
  for (const missing of [{ party_size: 2 }, { party_size: 2, start_point: 'first_stop', end_point: 'same' }]) {
    inputs = missing
    await page.goto('/trip/arrange')
    await arriveBy.check()
    await expect(page.getByRole('region', { name: '生成行程' })).toContainText('先选一下要回到哪里')
    await expect(go).toBeDisabled()
  }
  expect(previews).toHaveLength(2)
})

test('a change that fails to check keeps the old card from being submitted until it is fixed', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, start_point: NORTH, end_point: 'same', arrive_by: '18:00' } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    if (body.inputs.arrive_by === '15:00') return route.fulfill({ status: 422, json: { detail: 'invalid_arrange_window' } })
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) })
  })
  const go = page.getByRole('button', { name: '用这些生成行程' })
  const bar = page.getByRole('region', { name: '生成行程' })
  await page.goto('/trip/arrange')
  await expect(go).toBeEnabled()
  await page.getByLabel('最晚到达时间').fill('15:00')
  await expect(bar).toContainText('结束时间要晚于开始时间')
  await expect(bar).toContainText('刚改的条件没有生效')
  await expect(go).toBeDisabled()
  // 改别的选项时，没核对成功的那次修改一起带上，不会被旧卡片悄悄盖掉
  const sent = (index: number) => ({ ...previews[index].base_inputs, ...previews[index].inputs })
  await page.getByRole('radiogroup', { name: '几个人去' }).getByText('3 人').click()
  await expect.poll(() => previews.length).toBe(2)
  expect(sent(1)).toMatchObject({ arrive_by: '15:00', end_point: 'same', party_size: 3 })
  await expect(bar).toContainText('结束时间要晚于开始时间')
  await expect(go).toBeDisabled()
  await page.getByLabel('最晚到达时间').fill('18:30')
  await expect.poll(() => previews.length).toBe(3)
  expect(sent(2)).toMatchObject({ arrive_by: '18:30', end_point: 'same', party_size: 3 })
  await expect(go).toBeEnabled()
  await expect(bar).not.toContainText('刚改的条件没有生效')
  // 撤掉“赶时间回去”时，不再带上之前没核对成功的最晚到达
  await page.getByLabel('最晚到达时间').fill('15:00')
  await expect.poll(() => previews.length).toBe(4)
  await expect(bar).toContainText('结束时间要晚于开始时间')
  await page.getByRole('checkbox', { name: /要按时到车站或别处/ }).uncheck()
  await expect.poll(() => previews.length).toBe(5)
  expect(sent(4).arrive_by).toBeUndefined()
  expect(sent(4).party_size).toBe(3)
  await expect(go).toBeEnabled()
})

test('no feasible recommendation shows the reason; a stale submit refreshes the card', async ({ page }) => {
  await ready(page)
  const note = '这段时间排不下合适的地点，可以换个日期、延长时间，或去「自己细选」。'
  let stale = true
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2 } }) }))
  await page.route('**/arrange/submit', async (route) => {
    if (!stale) return route.fulfill({ json: { job: { job_id: '00000000-0000-4000-8000-000000000002' }, added_items: [], requirement_revision: 1 } })
    stale = false
    await route.fulfill({ status: 409, json: { detail: 'arrange_card_stale',
      card: card({ recommendation: null, note, can_submit: false, inputs: { party_size: 3 } }) } })
  })
  await page.goto('/trip/arrange')
  await page.getByRole('button', { name: '用这些生成行程' }).click()
  await expect(page.getByRole('status').filter({ hasText: '卡片已刷新' })).toBeVisible()
  await expect(page.getByRole('radiogroup', { name: '几个人去' }).getByRole('radio', { name: '3 人' })).toBeChecked()
  await expect(page.locator('.v2-arrange-empty')).toHaveText(note)
  await expect(page.getByTestId('arrange-recommended')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '用这些生成行程' })).toBeDisabled()
})

test('late at night, picking another day starts at 09:00 instead of the current clock', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-11-29T00:20:00+08:00') })
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  const previews: any[] = []
  const night = (inputs: Record<string, any>) => card({ inputs, days: [{ date: inputs.date ?? '2026-11-29',
    window: { start: inputs.start ?? '00:30', end: inputs.end ?? '02:30' }, recommendation: SET([A, B, C]), note: null }] })
  await page.route('**/arrange/card', (route) => route.fulfill({ json: night({ date: '2026-11-29', start: '00:30', end: '02:30' }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    const inputs = { ...body.base_inputs, ...body.inputs }
    if (body.inputs.start) inputs.end = `${String(Number(body.inputs.start.slice(0, 2)) + 2).padStart(2, '0')}${body.inputs.start.slice(2)}`
    await route.fulfill({ json: night(inputs) })
  })
  await page.goto('/trip/arrange')
  await page.getByRole('radiogroup', { name: '什么时候出发' }).getByText('指定日期').click()
  await page.getByLabel('出发日期').fill('2026-12-05')
  await page.getByLabel('出发日期').dispatchEvent('change')
  await expect(page.getByTestId('arrange-window')).toHaveText('12 月 5 日 09:00–11:00')
  // 换日期按全天、当天往返。
  expect(previews.at(-1).inputs).toEqual({ departure: 'specified', date: '2026-12-05', return_date: '2026-12-05', start: '09:00', duration: 'day' })
  // 再把开始时间填成卡上已有的值，不应再发一次预览。
  const sent = previews.length
  await page.getByLabel('开始时间', { exact: true }).fill('09:00')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await page.waitForTimeout(300)
  expect(previews.length).toBe(sent)
})

test('in the evening, a now-card cut off at 23:00 does not carry its end time to another day', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-11-29T21:40:00+08:00') })
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  const previews: any[] = []
  // 与 12-03 演示实测一致：“现在出发”卡的输入里带着后端算出的起止（22:30–23:00 这类被截到 23:00 的窗口）。
  const evening = (inputs: Record<string, any>) => card({ inputs, days: [{ date: inputs.date,
    window: { start: inputs.start, end: inputs.end }, recommendation: SET([A, B, C]), note: null }] })
  await page.route('**/arrange/card', (route) => route.fulfill({ json: evening({ date: '2026-11-29', start: '21:45', end: '23:00' }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    // 与后端 Preview.merged 一致：改了时长才丢掉原来的结束时间，否则沿用。
    const base = { ...body.base_inputs }
    if ('duration' in body.inputs) delete base.end
    const inputs = { ...base, ...body.inputs }
    if (inputs.duration === 'day' && !('end' in body.inputs)) inputs.end = '21:30'
    await route.fulfill({ json: evening(inputs) })
  })
  await page.goto('/trip/arrange')
  await expect(page.getByTestId('arrange-window')).toHaveText('今天 21:45–23:00')
  await page.getByRole('radiogroup', { name: '什么时候出发' }).getByText('指定日期').click()
  await page.getByLabel('出发日期').fill('2026-12-05')
  await page.getByLabel('出发日期').dispatchEvent('change')
  await expect(page.getByTestId('arrange-window')).toHaveText('12 月 5 日 09:00–21:30')
  expect(previews.at(-1).inputs).toEqual({ departure: 'specified', date: '2026-12-05', return_date: '2026-12-05', start: '09:00', duration: 'day' })
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('a focus the time slot cannot fit says so above the fallback recommendation', async ({ page }) => {
  await ready(page)
  // 选了“吃点特色”，但推荐回来的组合里没有吃饭的地方。
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, focus: 'food' }, items: [A, C] }) }))
  await page.goto('/trip/arrange')
  await expect(page.getByRole('note')).toHaveText('这个时段排不下吃饭的组合，先推荐了下面这组；换个时间或延长一点再试。')
  await page.unroute('**/arrange/card')
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, focus: 'food' } }) }))
  await page.reload()
  await expect(page.getByTestId('arrange-recommended')).toHaveCount(3)
  await expect(page.locator('.v2-arrange-focus-miss')).toHaveCount(0)
})

test('next set skips the shown set; after all are seen, start over clears the skips', async ({ page }) => {
  await ready(page)
  const seen = '这个时段能排下的组合都看过了，可以从头再看，或换日期、延长时间。'
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2 } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    const inputs = { ...body.base_inputs, ...body.inputs }
    const empty = (inputs.picks?.['2026-11-29']?.skip_sets ?? []).length > 0
    await route.fulfill({ json: empty ? card({ inputs, recommendation: null, note: seen, can_submit: false }) : card({ inputs }) })
  })
  await page.goto('/trip/arrange')
  await page.getByRole('button', { name: '换一组' }).click()
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ picks: { '2026-11-29': { skip_sets: ['guild-food'] } } })
  await expect(page.locator('.v2-arrange-empty')).toHaveText(seen)
  await page.getByRole('button', { name: '从头再看' }).click()
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].inputs).toEqual({ picks: { '2026-11-29': { skip_sets: [] } } })
  await expect(page.getByTestId('arrange-recommended')).toHaveCount(3)
})

test('editing again while a preview is in flight keeps the earlier choice instead of the stale card', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { duration: '2h', start: '09:00', end: '11:00', party_size: 2 } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await new Promise((done) => setTimeout(done, 1500))
    await route.fulfill({ json: card({ inputs: { ...body.base_inputs, ...body.inputs } }) }).catch(() => {})
  })
  await page.goto('/trip/arrange')
  await page.getByRole('radiogroup', { name: '每天玩多久' }).getByText('半天').click()
  await expect.poll(() => previews.length).toBe(1)
  await page.getByLabel('开始时间', { exact: true }).fill('13:00')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].inputs).toEqual({ start: '13:00', duration: 'half_day' })
  expect(previews[1].base_inputs.duration).toBe('half_day')
})

test('changing the start twice before the first check returns keeps the chosen end', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ window: { start: '09:00', end: '19:00' },
    inputs: { duration: 'custom', start: '09:00', end: '19:00', party_size: 2 } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await new Promise((done) => setTimeout(done, 1500))
    const inputs = { ...body.base_inputs, ...body.inputs }
    await route.fulfill({ json: card({ window: { start: inputs.start, end: inputs.end }, inputs }) }).catch(() => {})
  })
  await page.goto('/trip/arrange')
  await page.getByLabel('开始时间', { exact: true }).fill('10:00')
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ start: '10:00', duration: 'custom', end: '19:00' })
  await page.getByLabel('开始时间', { exact: true }).fill('10:30')
  await expect.poll(() => previews.length).toBe(2)
  // 后端见到时长就丢掉旧的结束，第二次也要带上游客定的 19:00。
  expect(previews[1].inputs).toEqual({ start: '10:30', duration: 'custom', end: '19:00' })
  await expect(page.getByLabel('结束时间', { exact: true })).toHaveValue('19:00')
})

test('a day whose time was said in chat keeps it when every day is changed on the card', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  // 三天，对话里说第 2 天 16:00 结束、另一回说第 2 天 13:00 开始：卡上改“每天”的时间时，第 2 天说过的那一头不跟着变。
  const threeDays = (inputs: Record<string, any>, second: { start: string, end: string }) => card({ inputs, days: [
    { date: '2026-11-29', window: { start: '09:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: second, recommendation: SET([B]), note: null },
    { date: '2026-12-01', window: { start: '09:00', end: '21:30' }, recommendation: SET([C]), note: null },
  ] })
  const base = { date: '2026-11-29', return_date: '2026-12-01', time_date: '2026-11-30', duration: 'custom' }
  let said = threeDays({ ...base, end: '16:00' }, { start: '09:00', end: '16:00' })
  await page.route('**/arrange/card', (route) => route.fulfill({ json: said }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    // 每天 17:00 开始而第 2 天说好 16:00 结束：核对不通过。
    if (body.inputs.start === '17:00' && body.inputs.day_ends) return route.fulfill({ status: 422, json: { detail: 'invalid_arrange_window' } })
    // 每天 12:00 结束而第 2 天说好 13:00 开始：核对不通过。
    if (body.inputs.end === '12:00' && body.inputs.day_starts) return route.fulfill({ status: 422, json: { detail: 'invalid_arrange_window' } })
    // 这次核对慢，游客等不及接着改。
    if (body.inputs.start === '10:30') await new Promise((done) => setTimeout(done, 1500))
    await route.fulfill({ json: said })
  })
  await page.goto('/trip/arrange')
  await expect(page.getByText('每天几点开始')).toBeVisible()
  // 每天的结束显示的是别的几天的 21:30，不是第 2 天说的 16:00。
  await expect(page.getByLabel('结束时间', { exact: true })).toHaveValue('21:30')
  await page.getByLabel('开始时间', { exact: true }).fill('10:00')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ start: '10:00', duration: 'custom', end: '21:30', day_ends: { '2026-11-30': '16:00' } })

  said = threeDays({ ...base, start: '13:00' }, { start: '13:00', end: '21:30' })
  await page.reload()
  await expect(page.getByLabel('开始时间', { exact: true })).toHaveValue('09:00')
  await page.getByLabel('结束时间', { exact: true }).fill('19:00')
  await expect.poll(() => previews.find((body) => body.inputs.end === '19:00')?.inputs)
    .toEqual({ end: '19:00', duration: 'custom', day_starts: { '2026-11-30': '13:00' } })

  // 两天，第一天 14:00 到、第 2 天对话里说 16:00 结束：“第 2 天起几点结束”照样能改，框里是第 2 天的 16:00。
  said = card({ inputs: { date: '2026-11-29', return_date: '2026-11-30', depart_at: '14:00', duration: 'custom', day_ends: { '2026-11-30': '16:00' } }, days: [
    { date: '2026-11-29', window: { start: '14:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: { start: '09:00', end: '16:00' }, recommendation: SET([B]), note: null },
  ] })
  await page.reload()
  await expect(page.getByText('第 2 天起几点结束')).toBeVisible()
  await expect(page.getByLabel('结束时间', { exact: true })).toHaveValue('16:00')
  await page.getByLabel('结束时间', { exact: true }).fill('18:00')
  await expect.poll(() => previews.find((body) => body.inputs.end === '18:00')?.inputs)
    .toEqual({ end: '18:00', duration: 'custom', day_ends: { '2026-11-29': '21:30' } })

  // 第 2 天自己定了 16:00 结束、又按赶车 15:00 到算成 14:20 结束：改每天开始时带的是那天自己的 16:00，取消赶车后能恢复。
  said = card({ inputs: { date: '2026-11-29', return_date: '2026-11-30', duration: 'custom', arrive_by: '15:00', day_ends: { '2026-11-30': '16:00' } }, days: [
    { date: '2026-11-29', window: { start: '09:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: { start: '09:00', end: '14:20' }, recommendation: SET([B]), note: null },
  ] })
  await page.reload()
  await page.getByLabel('开始时间', { exact: true }).fill('10:00')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await expect.poll(() => previews.find((body) => body.inputs.start === '10:00' && body.base_inputs?.arrive_by)?.inputs)
    .toEqual({ start: '10:00', duration: 'custom', end: '21:30', day_ends: { '2026-11-30': '16:00' } })

  // 缩短成一天后（第一天 14:00 到、记着 18:00 结束），改选全天就按全天算，不再带着 18:00。
  said = card({ inputs: { date: '2026-11-29', return_date: '2026-11-29', depart_at: '14:00', duration: 'custom', day_ends: { '2026-11-29': '18:00' } }, days: [
    { date: '2026-11-29', window: { start: '14:00', end: '18:00' }, recommendation: SET([A]), note: null },
  ] })
  await page.reload()
  await page.getByRole('radiogroup', { name: '每天玩多久' }).getByText('全天').click()
  await expect.poll(() => previews.find((body) => body.inputs.duration === 'day')?.inputs).toEqual({ duration: 'day' })

  // 改每天开始没通过核对，接着改每天结束：两次一起算，第 2 天说过的 16:00 已被这次的结束盖掉，不再带回来。
  said = card({ inputs: { date: '2026-11-29', return_date: '2026-11-30', time_date: '2026-11-30', end: '16:00', duration: 'custom' }, days: [
    { date: '2026-11-29', window: { start: '09:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: { start: '09:00', end: '16:00' }, recommendation: SET([B]), note: null },
  ] })
  await page.reload()
  const rejected = page.waitForResponse((response) => response.url().endsWith('/arrange/card/preview') && response.status() === 422)
  await page.getByLabel('开始时间', { exact: true }).fill('17:00')
  await rejected
  await expect(page.getByText('刚改的条件没有生效')).toBeVisible()
  await page.getByLabel('结束时间', { exact: true }).fill('19:00')
  await page.getByLabel('结束时间', { exact: true }).dispatchEvent('change')
  await expect.poll(() => previews.find((body) => body.inputs.end === '19:00' && body.inputs.start)?.inputs)
    .toEqual({ start: '17:00', end: '19:00', duration: 'custom' })

  // 改每天开始还在核对时接着改每天结束：刚填的开始不丢，第 2 天说过的那组时间不再参与。
  said = card({ inputs: { date: '2026-11-29', return_date: '2026-11-30', time_date: '2026-11-30', end: '16:00', duration: 'custom' }, days: [
    { date: '2026-11-29', window: { start: '09:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: { start: '09:00', end: '16:00' }, recommendation: SET([B]), note: null },
  ] })
  await page.reload()
  await page.getByLabel('开始时间', { exact: true }).fill('10:30')
  await expect.poll(() => previews.some((body) => body.inputs.start === '10:30')).toBe(true)
  await page.getByLabel('结束时间', { exact: true }).fill('19:30')
  await expect.poll(() => previews.find((body) => body.inputs.end === '19:30')).toBeTruthy()
  const quick = previews.find((body) => body.inputs.end === '19:30')
  expect(quick.inputs).toEqual({ end: '19:30', duration: 'custom' })
  expect(quick.base_inputs).toMatchObject({ start: '10:30', end: '21:30' })
  expect(quick.base_inputs).not.toHaveProperty('time_date')
  expect(quick.base_inputs).not.toHaveProperty('day_ends')

  // 改每天结束没通过核对，接着改每天开始：刚填的结束照旧，不被卡上旧的结束盖掉。
  said = card({ inputs: { date: '2026-11-29', return_date: '2026-11-30', time_date: '2026-11-30', start: '13:00', end: '16:00', duration: 'custom' }, days: [
    { date: '2026-11-29', window: { start: '09:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: { start: '13:00', end: '16:00' }, recommendation: SET([B]), note: null },
  ] })
  await page.reload()
  const refused = page.waitForResponse((response) => response.url().endsWith('/arrange/card/preview') && response.status() === 422)
  await page.getByLabel('结束时间', { exact: true }).fill('12:00')
  await refused
  await page.getByLabel('开始时间', { exact: true }).fill('10:00')
  await expect.poll(() => previews.find((body) => body.inputs.end === '12:00' && body.inputs.start)?.inputs)
    .toEqual({ end: '12:00', duration: 'custom', start: '10:00' })

  // 只挪出发日期：对话里说的“第 2 天 13 点开始玩两小时”那天还在行程里，整段 13:00–15:00 照旧，不变成全天。
  said = card({ inputs: { departure: 'specified', date: '2026-12-24', return_date: '2026-12-25', time_date: '2026-12-25', start: '13:00', duration: '2h' }, days: [
    { date: '2026-12-24', window: { start: '09:00', end: '21:30' }, recommendation: SET([A]), note: null },
    { date: '2026-12-25', window: { start: '13:00', end: '15:00' }, recommendation: SET([B]), note: null },
  ] })
  await page.reload()
  await page.getByLabel('出发日期').fill('2026-12-25')
  await page.getByLabel('出发日期').dispatchEvent('change')
  await expect.poll(() => previews.find((body) => body.inputs.date === '2026-12-25')?.inputs)
    .toMatchObject({ date: '2026-12-25', return_date: '2026-12-26', day_starts: { '2026-12-25': '13:00' }, day_ends: { '2026-12-25': '15:00' } })
})

test('after the first day gets its own start, changing the later start keeps each day its own end', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  // 三天，第一天到得晚（14:00 开始），各天结束本来就不同：17:00、20:00、16:00。
  const threeDays = (inputs: Record<string, any>) => card({ inputs, days: [
    { date: '2026-11-29', window: { start: '14:00', end: '17:00' }, recommendation: SET([A]), note: null },
    { date: '2026-11-30', window: { start: inputs.start ?? '09:00', end: '20:00' }, recommendation: SET([B]), note: null },
    { date: '2026-12-01', window: { start: inputs.start ?? '09:00', end: '16:00' }, recommendation: SET([C]), note: null },
  ] })
  const base = { date: '2026-11-29', return_date: '2026-12-01', depart_at: '14:00', duration: 'custom' }
  await page.route('**/arrange/card', (route) => route.fulfill({ json: threeDays(base) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: threeDays({ ...body.base_inputs, ...body.inputs }) })
  })
  await page.goto('/trip/arrange')
  await expect(page.getByText('第 2 天起几点开始')).toBeVisible()
  await page.getByLabel('开始时间', { exact: true }).fill('10:00')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await expect.poll(() => previews.length).toBe(1)
  // 不带统一的结束时间（免得把第 3 天的 16:00 改成 20:00），只带上第一天现在的结束。
  expect(previews[0].inputs).toEqual({ start: '10:00', duration: 'custom', day_ends: { '2026-11-29': '17:00' } })
})

test('a return date makes a multi-day card: one set per day, each day swapped on its own, arrival on the return day', async ({ page }) => {
  await ready(page)
  const previews: any[] = []
  const alternatives: any[] = []
  const twoDays = (inputs: Record<string, any>) => card({ inputs, end_point: NORTH, days: [
    { date: '2026-11-29', window: inputs.depart_at ? { start: inputs.depart_at, end: '18:00' } : { start: '15:15', end: '21:30' },
      recommendation: SET([A, B]), note: null },
    { date: '2026-11-30', window: { start: '09:00', end: inputs.arrive_by ?? '21:30' }, recommendation: SET([C, D], 'old-town'), note: null },
  ] })
  await page.route('**/arrange/card', (route) => route.fulfill({ json: card({ inputs: { party_size: 2, duration: 'day' }, window: { start: '15:15', end: '21:30' } }) }))
  await page.route('**/arrange/card/preview', async (route) => {
    const body = route.request().postDataJSON()
    previews.push(body)
    await route.fulfill({ json: twoDays({ ...body.base_inputs, ...body.inputs }) })
  })
  await page.route('**/arrange/alternatives', async (route) => {
    alternatives.push(route.request().postDataJSON())
    await route.fulfill({ json: { item_id: 'place:c', alternatives: [] } })
  })
  await page.goto('/trip/arrange')
  // 每天玩多久：半天、全天、自选，没有 2 小时。
  const length = page.getByRole('radiogroup', { name: '每天玩多久' })
  await expect(length.getByRole('radio')).toHaveCount(3)
  await expect(length.getByRole('radio', { name: '全天' })).toBeChecked()
  await expect(page.getByLabel('返程日期')).toHaveAttribute('max', '2026-12-01')
  await expect(page.getByLabel('第一天开始时间')).toHaveCount(0)
  await page.getByLabel('返程日期').fill('2026-11-30')
  await page.getByLabel('返程日期').dispatchEvent('change')
  await expect.poll(() => previews.length).toBe(1)
  expect(previews[0].inputs).toEqual({ return_date: '2026-11-30' })
  await expect(page.getByTestId('arrange-window')).toHaveText('今天–明天，共 2 天')
  await expect(page.getByTestId('arrange-day-windows')).toHaveText(['今天 15:15–21:30', '明天 09:00–21:30'].join(''))
  const days = page.getByTestId('arrange-day')
  await expect(days).toHaveCount(2)
  await expect(days.nth(0).getByRole('heading')).toHaveText('第 1 天 · 今天')
  await expect(days.nth(1)).toContainText('按这组走，约 18:40 到开封北站。')
  await expect(days.nth(0)).toContainText('按这组走，约 18:40 结束。')
  await page.getByRole('button', { name: '第 2 天换一组' }).click()
  await expect.poll(() => previews.length).toBe(2)
  expect(previews[1].inputs).toEqual({ picks: { '2026-11-30': { skip_sets: ['old-town'] } } })
  await page.getByRole('button', { name: '换掉书店街夜市' }).click()
  await expect.poll(() => alternatives.length).toBe(1)
  expect(alternatives[0]).toMatchObject({ item_id: 'place:c', date: '2026-11-30' })
  // 自选时只改开始，结束照旧，不按之前的时长往后推。
  await length.getByRole('radio', { name: '自选' }).click()
  await page.getByLabel('开始时间', { exact: true }).fill('10:00')
  await expect.poll(() => previews.length).toBe(3)
  expect(previews[2].inputs).toEqual({ start: '10:00', duration: 'custom', end: '21:30' })
  // 第一天到得晚：在起点旁单独改第一天的开始时间。
  const firstStart = page.getByLabel('第一天开始时间')
  await expect(firstStart).toHaveValue('15:15')
  await firstStart.fill('14:00')
  await firstStart.dispatchEvent('change')
  await expect.poll(() => previews.length).toBe(4)
  expect(previews[3].inputs).toEqual({ depart_at: '14:00' })
  // 第一天单独存了 18:00 结束：再改“第 2 天起几点开始”，自选时带的是第 2 天的结束，并带上第一天现在的结束、第一天不跟着变。
  await expect(page.getByText('第 2 天起几点开始')).toBeVisible()
  await expect(page.getByText('第 2 天起几点结束')).toBeVisible()
  await page.getByLabel('开始时间', { exact: true }).fill('10:30')
  await page.getByLabel('开始时间', { exact: true }).dispatchEvent('change')
  await expect.poll(() => previews.length).toBe(5)
  expect(previews[4].inputs).toEqual({ start: '10:30', duration: 'custom', end: '21:30', day_ends: { '2026-11-29': '18:00' } })
  // 赶时间回去写明是返程那天。
  await page.getByRole('checkbox', { name: '返程那天要按时到车站或别处（比如赶火车）' }).check()
  await expect(page.getByText('明天最晚几点到')).toBeVisible()
  const width = await page.evaluate(() => [document.documentElement.clientWidth, document.documentElement.scrollWidth])
  expect(width[1]).toBe(width[0])
})
