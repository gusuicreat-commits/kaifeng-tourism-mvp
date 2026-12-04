import { expect, test } from '@playwright/test'

test('pitch opens the standalone deck with the original query and hash', async ({ page }) => {
  await page.goto('/pitch?x=1#s2')
  await expect(page).toHaveURL('/assets/pitch/index.html?x=1#s2')
  await expect(page).toHaveTitle('汴梁智游 · 城市旅游智能体路演')
})

test('a legacy food bookmark opens the corresponding imported dish', async ({ page }) => {
  // 鲤鱼焙面在目录里只有一条同名菜品，按名称唯一匹配后进入详情。
  await page.goto('/food/liyubeimian?from=bookmark')
  await expect(page).toHaveURL(/\/item\/food:[^?]+\?from=bookmark(&|$)/)
  await expect(page.getByRole('heading', { name: '鲤鱼焙面', exact: true })).toBeVisible()
})

test('a legacy food bookmark with duplicate dish names falls back to catalog search', async ({ page }) => {
  // 炒凉粉在目录里有两条同名菜品（food_chaoliangfen 与 food_wb_000004），不猜，回到目录搜索。
  await page.goto('/food/chaoliangfen?from=bookmark')
  await expect(page).toHaveURL('/catalog?q=%E7%82%92%E5%87%89%E7%B2%89&type=food')
})
