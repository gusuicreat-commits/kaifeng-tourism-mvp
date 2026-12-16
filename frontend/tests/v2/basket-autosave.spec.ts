import { expect, test, type Page } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1:)/, (route) => route.abort())
})

async function add(page: Page, path: string) {
  await page.goto(path)
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(page.getByRole('button', { name: /^✓ 已加入/ })).toBeVisible()
}

async function basketItems(page: Page) {
  return page.evaluate(async () => {
    const trip = localStorage.getItem('bl-v2-trip')
    const view = await (await fetch(`/api/v2/trips/${trip}`, { headers: { 'X-BL-CSRF': '1' } })).json()
    const items: Record<string, { priority: string; rank: number | null; note: string | null; expression: unknown }> = {}
    for (const group of Object.values(view.basket) as Record<string, { item_id: string; priority: string; rank: number | null; note: string | null; expression: unknown }[]>[])
      for (const list of Object.values(group)) for (const item of list) items[item.item_id] = item
    return items
  })
}

// 在浏览器里用另一个“窗口”直接改素材篮（如小汴梁或另一台设备），这一页还拿着旧内容。
async function changeElsewhere(page: Page, itemId: string, values: Record<string, unknown>) {
  await page.evaluate(async ({ itemId, values }) => {
    const trip = localStorage.getItem('bl-v2-trip')
    const view = await (await fetch(`/api/v2/trips/${trip}`, { headers: { 'X-BL-CSRF': '1' } })).json()
    const response = await fetch(`/api/v2/trips/${trip}/basket/items/${encodeURIComponent(itemId)}`, {
      method: 'PUT', headers: { 'content-type': 'application/json', 'X-BL-CSRF': '1' },
      body: JSON.stringify({ ...values, expected_revision: view.basket_revision }),
    })
    if (!response.ok) throw new Error(await response.text())
  }, { itemId, values })
}

async function openBasketWithTwo(page: Page) {
  await add(page, '/item/food:f8_served')
  const dish = (await page.getByRole('heading', { level: 1 }).textContent())!.trim()
  await add(page, '/item/vendor:f8_first')
  const shop = (await page.getByRole('heading', { level: 1 }).textContent())!.trim()
  await page.goto('/basket')
  await expect(page.getByLabel(`${dish}优先级`)).toBeVisible()
  return { dish, shop }
}

test('basket edits save themselves without a save button, and survive a reload', async ({ page }) => {
  const { dish, shop } = await openBasketWithTwo(page)
  await expect(page.getByRole('button', { name: '保存修改' })).toHaveCount(0)
  await page.getByLabel(`${dish}优先级`).selectOption('must')
  // 改了等级，这一项挪到“必吃”下面。
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].priority).toBe('must')
  await expect(page.getByText(`${dish}已移到「必吃」`)).toBeVisible()
  // 备注打字时不用离开输入框，停手一会儿就存。
  await page.getByLabel(`${dish}备注`).fill('要排队也想吃')
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].note).toBe('要排队也想吃')
  await expect(page.getByLabel(`${dish}备注`)).toBeFocused()
  // 紧接着改另一项也不会撞版本。
  await page.getByLabel(`${shop}同档顺序`).fill('2')
  await page.getByLabel(`${shop}同档顺序`).press('Enter')
  await expect.poll(async () => {
    const items = await basketItems(page)
    return [items['food:f8_served'], items['vendor:f8_first']].map((item) => [item.priority, item.rank, item.note])
  }).toEqual([['must', null, '要排队也想吃'], ['want', 2, null]])
  await expect(page.locator('.v2-error')).toHaveCount(0)
  await page.reload()
  await expect(page.getByLabel(`${dish}优先级`)).toHaveValue('must')
  await expect(page.getByLabel(`${dish}备注`)).toHaveValue('要排队也想吃')
  await expect(page.getByLabel(`${shop}同档顺序`)).toHaveValue('2')
})

test('a note still being typed is saved when leaving the basket', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  await page.getByLabel(`${dish}备注`).pressSequentially('趁热')
  await page.getByRole('link', { name: '继续浏览 →' }).click()
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].note).toBe('趁热')
})

test('an edit elsewhere to another item is kept and this page still saves its own edit', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  await changeElsewhere(page, 'vendor:f8_first', { priority: 'backup' })
  // 这页还拿着旧的素材篮版本：第一次保存被拒，刷新后这一项没被别处动过，就按新版本重存。
  await page.getByLabel(`${dish}优先级`).selectOption('must')
  await expect.poll(async () => {
    const items = await basketItems(page)
    return [items['food:f8_served'].priority, items['vendor:f8_first'].priority]
  }).toEqual(['must', 'backup'])
  await expect(page.locator('.v2-error')).toHaveCount(0)
})

test('an edit elsewhere to the same item is not overwritten; the page shows the latest', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  await changeElsewhere(page, 'food:f8_served', { note: '小汴梁记下的' })
  await page.getByLabel(`${dish}备注`).fill('我自己写的')
  await page.getByLabel(`${dish}备注`).blur()
  await expect(page.getByText(`${dish}刚在别处改过，已换成最新内容；需要的话请再改一次`)).toBeVisible()
  await expect(page.getByLabel(`${dish}备注`)).toHaveValue('小汴梁记下的')
  expect((await basketItems(page))['food:f8_served'].note).toBe('小汴梁记下的')
  // 再改一次就照常保存。
  await page.getByLabel(`${dish}备注`).fill('我自己写的')
  await page.getByLabel(`${dish}备注`).blur()
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].note).toBe('我自己写的')
})

test('changing a note back while the first save is still on its way saves the latest text', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  const notes: unknown[] = []
  await page.route('**/api/v2/trips/*/basket/items/*', async (route) => {
    if (route.request().method() === 'PUT') {
      notes.push(route.request().postDataJSON().note)
      if (notes.length === 1) await held
    }
    await route.continue()
  })
  const box = page.getByLabel(`${dish}备注`)
  await box.fill('新备注')
  await box.blur()
  await expect(page.getByText('正在保存…')).toBeVisible()
  await box.fill('')
  await box.blur()
  release()
  // 第一笔存下“新备注”后，按最新的内容（清空）补存一笔。
  await expect.poll(() => notes).toEqual(['新备注', null])
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].note).toBe(null)
  await expect(box).toHaveValue('')
})

test('changing only the level keeps the order number', async ({ page }) => {
  const { shop } = await openBasketWithTwo(page)
  await page.getByLabel(`${shop}同档顺序`).fill('2')
  await page.getByLabel(`${shop}同档顺序`).press('Enter')
  await expect.poll(async () => (await basketItems(page))['vendor:f8_first'].rank).toBe(2)
  await page.getByLabel(`${shop}优先级`).selectOption('must')
  await expect.poll(async () => {
    const item = (await basketItems(page))['vendor:f8_first']
    return [item.priority, item.rank]
  }).toEqual(['must', 2])
})

test('only looking at the basket writes nothing, even with spaces in a note', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  await changeElsewhere(page, 'food:f8_served', { note: '  趁热  ' })
  await page.reload()
  await expect(page.getByLabel(`${dish}备注`)).toHaveValue('  趁热  ')
  const writes: string[] = []
  page.on('request', (request) => { if (request.method() === 'PUT' && request.url().includes('/basket/items/')) writes.push(request.url()) })
  await page.getByLabel(`${dish}备注`).focus()
  await page.getByLabel(`${dish}备注`).blur()
  await page.getByRole('link', { name: '继续浏览 →' }).click()
  await expect(page).toHaveURL(/\/catalog/)
  expect(writes).toEqual([])
  expect((await basketItems(page))['food:f8_served'].note).toBe('  趁热  ')
})

test('a note that failed to save on leaving is still there to retry when coming back', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  let failing = true
  await page.route('**/api/v2/trips/*/basket/items/*', (route) =>
    route.request().method() === 'PUT' && failing
      ? route.fulfill({ status: 503, json: { detail: { code: 'service_unavailable' } } })
      : route.continue())
  await page.getByLabel(`${dish}备注`).pressSequentially('趁热')
  await page.getByRole('link', { name: '继续浏览 →' }).click()
  await expect(page).toHaveURL(/\/catalog/)
  await page.getByRole('link', { name: /^旅行素材篮（\d+ 项）$/ }).click()
  await expect(page.getByLabel(`${dish}备注`)).toHaveValue('趁热')
  await expect(page.getByText('没存上')).toBeVisible()
  failing = false
  await page.getByRole('button', { name: '重试' }).click()
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].note).toBe('趁热')
  await expect(page.getByText('没存上')).toHaveCount(0)
})

test('a save that fails can be retried, and the basket is not confirmed with the old content meanwhile', async ({ page }) => {
  const { dish } = await openBasketWithTwo(page)
  let failing = true
  await page.route('**/api/v2/trips/*/basket/items/*', (route) =>
    route.request().method() === 'PUT' && failing
      ? route.fulfill({ status: 503, json: { detail: { code: 'service_unavailable' } } })
      : route.continue())
  await page.getByLabel(`${dish}优先级`).selectOption('must')
  await expect(page.getByText('没存上')).toBeVisible()
  await page.getByRole('button', { name: '确定此行兴趣点' }).click()
  await expect(page.getByText('素材篮还有改动没存上，请先点那一项的“重试”')).toBeVisible()
  expect((await page.evaluate(async () => {
    const trip = localStorage.getItem('bl-v2-trip')
    return (await (await fetch(`/api/v2/trips/${trip}`, { headers: { 'X-BL-CSRF': '1' } })).json()).current_interest_snapshot
  }))).toBeNull()
  failing = false
  await page.getByRole('button', { name: '重试' }).click()
  await expect(page.getByText(`${dish}已移到「必吃」`)).toBeVisible()
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].priority).toBe('must')
  await page.getByRole('button', { name: '确定此行兴趣点' }).click()
  await expect(page.getByText('此行兴趣点已确认')).toBeVisible()
})

test('a time written in a note becomes the timing preference only after one tap', async ({ page }) => {
  const { dish, shop } = await openBasketWithTwo(page)
  await page.getByLabel(`${dish}备注`).fill('我想早上吃这个')
  const ask = page.getByText('备注里说想早上，按这个时间排？')
  await expect(ask).toBeVisible()
  // 没点之前不算偏好，规划照旧不看。
  expect((await basketItems(page))['food:f8_served'].expression).toEqual({})
  await page.getByRole('button', { name: '按这个排' }).click()
  await expect(ask).toHaveCount(0)
  await expect(page.locator('.pill', { hasText: '早上' })).toBeVisible()
  await expect.poll(async () => (await basketItems(page))['food:f8_served'].expression).toEqual({
    timing: { start: '08:00', end: '12:00', time_label: '早上' }, timing_quote: '早上',
  })
  // 说“不用”的时间这次不再问（离开素材篮再回来也一样），备注改成别的时段再问。
  await page.getByLabel(`${shop}备注`).fill('晚上去')
  await expect(page.getByText('备注里说想晚上，按这个时间排？')).toBeVisible()
  await page.getByRole('button', { name: '不用' }).click()
  await expect(page.getByText('备注里说想晚上，按这个时间排？')).toHaveCount(0)
  await page.getByRole('link', { name: '继续浏览 →' }).click()
  await page.getByRole('link', { name: /^旅行素材篮/ }).first().click()
  await expect(page.getByLabel(`${shop}备注`)).toHaveValue('晚上去')
  await expect(page.getByText(/备注里说想/)).toHaveCount(0)
  expect((await basketItems(page))['vendor:f8_first'].expression).toEqual({})
  await page.getByLabel(`${shop}备注`).fill('下午去')
  await expect(page.getByText('备注里说想下午，按这个时间排？')).toBeVisible()
  await page.getByRole('button', { name: '不用' }).click()
  // 改回说过“不用”的时间也不再问。
  await page.getByLabel(`${shop}备注`).fill('还是晚上去')
  await expect.poll(async () => (await basketItems(page))['vendor:f8_first'].note).toBe('还是晚上去')
  await expect(page.getByText(/备注里说想/)).toHaveCount(0)
})
