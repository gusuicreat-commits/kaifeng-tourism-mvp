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

test('a landmark scene adds Wansui to the current trip basket and lists programs by its stages', async ({ page }) => {
  // 没有行程时：引导去景区详情加入，不在导览页自己建行程。
  await page.goto('/parks/wansui/index.html')
  await page.locator('#cards .scene-card').filter({ hasText: '空中花海营地' }).click()
  const plan = page.getByRole('region', { name: '安排进行程' })
  await expect(plan).toBeVisible()
  await expect(plan.getByRole('link', { name: '去景区详情加入素材篮 →' })).toBeVisible()
  await expect(plan.getByRole('button', { name: '把万岁山加入素材篮' })).toBeHidden()
  await expect(plan.getByRole('link', { name: '看园内节目 →' })).toHaveAttribute('href', '/item/place:pl_wb_000002#v2-program-heading')
  // 节目按舞台列：营地四处舞台合并、同一节目只列一次并注明在哪处；与接口数据逐条一致。
  const owner = (await page.evaluate(() => localStorage.getItem('bl-v2-test-owner')))!
  const { stages } = await (await page.request.get('/api/v2/catalog/place:pl_wb_000002/stages', { headers: { 'X-BL-Owner': owner } })).json()
  const camp = stages.filter((stage: any) => stage.stage_name.startsWith('空中花海营地·'))
  const where = new Map<string, { name: string; at: string[] }>()
  for (const stage of camp) for (const program of stage.programs) {
    const row = where.get(program.program_id) ?? { name: program.name, at: [] }
    row.at.push(stage.stage_name.replace('空中花海营地·', ''))
    where.set(program.program_id, row)
  }
  const expected = [...where.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh'))
    .map((row) => camp.length > 1 ? `${row.name}（${row.at.join('、')}）` : row.name)
  expect(expected.length).toBeGreaterThan(0)
  await expect(plan.locator('#namedTitle')).toHaveText('在空中花海营地演过的节目')
  await expect(plan.locator('#namedList li')).toHaveText(expected)
  await expect(plan.locator('#namedNote')).toContainText('以景区详情和现场公告为准')

  // 有行程时：直接加入素材篮，再开别的景显示“已在素材篮”，此行地图随之出现入口。
  await page.goto('/guide')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  await page.goto('/parks/wansui/index.html')
  await page.locator('#cards .scene-card').filter({ hasText: '飞仙桥' }).click()
  await plan.getByRole('button', { name: '把万岁山加入素材篮' }).click()
  await expect(plan.getByRole('status')).toHaveText('已加入素材篮（想去）。回到行程页就能安排。')
  // 飞仙桥没有对得上的舞台：不列节目。
  await expect(plan.locator('#namedPrograms')).toBeHidden()
  await page.locator('#leaveScene').click()
  await page.locator('#cards .scene-card').filter({ hasText: '桃花林' }).click()
  await expect(plan.getByRole('status')).toHaveText('万岁山已在素材篮（想去）。')
  await page.goto('/guide')
  await expect(page.getByRole('link', { name: /万岁山园区立体地图/ })).toBeVisible()
})

test('home lists Wansui first among sights, tagged with its 3D park map', async ({ page }) => {
  await page.goto('/')
  const sights = page.getByRole('region', { name: '游览景点' })
  const first = sights.locator('.catalog-card').first()
  await expect(first.getByRole('heading', { name: '万岁山武侠城' })).toBeVisible()
  await expect(first.getByTestId('card-atlas-tag')).toBeVisible()
  await expect(first.getByTestId('card-atlas-tag')).toHaveText('立体地图')
  await expect(page.getByTestId('card-atlas-tag')).toHaveCount(1)
  await first.locator('.catalog-main').click()
  await expect(page).toHaveURL(/\/item\/place:pl_wb_000002(\?|$)/)
  await expect(page.getByRole('link', { name: /万岁山园区立体地图/ })).toBeVisible()
})
