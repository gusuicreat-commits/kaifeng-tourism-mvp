import { expect, test } from '@playwright/test'

// 万岁山园区立体导览（WS1，独立静态页 /parks/wansui/）：真实后端。
// 详情页入口 → 全园图 → 打开一处细景 → 关闭 → 返回详情；「此行地图」只在素材篮 / 行程里有万岁山时放入口。
const WANSUI = '/item/place:pl_wb_000002'
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('Wansui detail opens the park atlas, a landmark scene, and comes back', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(WANSUI)
  const entry = page.getByRole('link', { name: /万岁山园区立体地图/ })
  await expect(entry).toBeVisible()
  await entry.click()
  await expect(page).toHaveURL(/\/parks\/wansui\/index\.html\?from=detail$/)
  await expect(page.getByRole('heading', { level: 1, name: '万岁山武侠城' })).toBeVisible()
  const cards = page.locator('#cards .scene-card')
  await expect(cards).toHaveCount(8)
  await cards.filter({ hasText: '飞仙桥' }).click()
  const scene = page.locator('dialog#detail')
  await expect(scene).toBeVisible()
  await expect(scene.locator('#detailTitle')).toHaveText('飞仙桥')
  await scene.locator('#leaveScene').click()
  await expect(scene).toBeHidden()
  await page.getByRole('button', { name: '← 景区详情' }).click()
  await expect(page).toHaveURL(new RegExp(`${WANSUI}(\\?.*)?$`))
  await expect(page.getByRole('link', { name: /万岁山园区立体地图/ })).toBeVisible()
  expect(errors).toEqual([])
})

test('the trip map shows the atlas entry only when the trip includes Wansui', async ({ page }) => {
  await page.goto('/guide')
  await expect(page.getByRole('heading', { name: '此行地图' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  await expect(page.getByRole('link', { name: /万岁山园区立体地图/ })).toHaveCount(0)

  await page.goto(WANSUI)
  await page.getByRole('button', { name: /加入素材篮/ }).first().click()
  await expect(page.getByRole('button', { name: /已加入/ }).first()).toBeVisible()
  await page.goto('/guide')
  const entry = page.getByRole('link', { name: /万岁山园区立体地图/ })
  await expect(entry).toBeVisible()
  await expect(entry).toHaveAttribute('href', '/parks/wansui/index.html?from=guide')
})

test('a landmark scene adds Wansui to the current trip basket and links to its named programs', async ({ page }) => {
  // 没有行程时：引导去景区详情加入，不在导览页自己建行程。
  await page.goto('/parks/wansui/index.html')
  await page.locator('#cards .scene-card').filter({ hasText: '十里洋场' }).click()
  const plan = page.getByRole('region', { name: '安排进行程' })
  await expect(plan).toBeVisible()
  await expect(plan.getByRole('link', { name: '去景区详情加入素材篮 →' })).toBeVisible()
  await expect(plan.getByRole('button', { name: '把万岁山加入素材篮' })).toBeHidden()
  // 节目只列名字里原样带“十里洋场”的，与资料库一致。
  const owner = (await page.evaluate(() => localStorage.getItem('bl-v2-test-owner')))!
  const detail = await (await page.request.get('/api/v2/catalog/place:pl_wb_000002', { headers: { 'X-BL-Owner': owner } })).json()
  const named = (detail.programs ?? []).map((program: any) => program.name).filter((name: string) => name?.includes('十里洋场'))
  if (named.length) {
    await expect(plan.locator('#namedList li')).toHaveText(named)
    await expect(plan.getByRole('link', { name: '看园内节目 →' })).toHaveAttribute('href', `/item/place:pl_wb_000002?program=${encodeURIComponent('十里洋场')}#v2-program-heading`)
  } else {
    await expect(plan.locator('#namedPrograms')).toBeHidden()
  }

  // 有行程时：直接加入素材篮，再开别的景显示“已在素材篮”，此行地图随之出现入口。
  await page.goto('/guide')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  await page.goto('/parks/wansui/index.html')
  await page.locator('#cards .scene-card').filter({ hasText: '飞仙桥' }).click()
  await plan.getByRole('button', { name: '把万岁山加入素材篮' }).click()
  await expect(plan.getByRole('status')).toHaveText('已加入素材篮（想去）。回到行程页就能安排。')
  await page.locator('#leaveScene').click()
  await page.locator('#cards .scene-card').filter({ hasText: '桃花林' }).click()
  await expect(plan.getByRole('status')).toHaveText('万岁山已在素材篮（想去）。')
  await expect(plan.locator('#namedPrograms')).toBeHidden()
  await page.goto('/guide')
  await expect(page.getByRole('link', { name: /万岁山园区立体地图/ })).toBeVisible()

  // “看园内节目”带上景观名时，详情页节目筛选预先填好。
  await page.goto(`/item/place:pl_wb_000002?program=${encodeURIComponent('十里洋场')}`)
  await expect(page.getByLabel('筛选园内节目')).toHaveValue('十里洋场')
})
