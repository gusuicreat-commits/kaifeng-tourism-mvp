import { test, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import type { CatalogItem } from '../../src/v2/types'

test('mobile home fills the content width and the assistant remains reachable without covering content', async ({
  page,
}) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await page.goto('/')
  await expect(page.locator('.v2-catalog-grid article').first()).toBeVisible()
  const mobile = page.viewportSize()!.width <= 768
  const launcher = page.locator('.xiaobianliang-launcher')
  if (mobile) {
    const dimensions = await page.locator('.home-banner').evaluate((banner) => {
      const container = banner.parentElement!
      const style = getComputedStyle(container)
      return {
        banner: banner.getBoundingClientRect().width,
        content: container.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
      }
    })
    expect(Math.abs(dimensions.banner - dimensions.content)).toBeLessThanOrEqual(1)
  }
  await expect(launcher).toBeVisible()
  await expect(launcher).toHaveAccessibleName('问小汴梁')
  await page.getByRole('link', { name: '地图', exact: true }).click()
  await expect(page.getByRole('heading', { name: '还没有正式行程' })).toBeVisible()
  await expect(page.getByRole('link', { name: '去素材篮', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
  await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  if (mobile) await expect(page).toHaveURL(/\/assistant$/)
  else await expect(page.getByRole('dialog', { name: '小汴梁对话面板' })).toBeVisible()
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('card covers load small thumbnails and fall back to the original when a thumbnail is missing', async ({ page }) => {
  await page.route('**/images/thumbs/scenics/qingming.webp', (route) => route.fulfill({ status: 404, body: '' }))
  await page.goto('/')
  const rail = page.getByRole('region', { name: '游览景点' })
  const thumb = rail.getByRole('img', { name: '万岁山武侠城', exact: true })
  await expect(thumb).toHaveAttribute('src', '/images/thumbs/scenics/wansui.webp')
  await expect.poll(() => thumb.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0)
  const original = rail.getByRole('img', { name: '清明上河园', exact: true })
  await expect(original).toHaveAttribute('src', '/images/scenics/qingming.jpg')
  await expect.poll(() => original.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0)
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('covers use HTTPS media, real-data illustrations and type placeholders', async ({ page }) => {
  const demoFoods: CatalogItem[] = JSON.parse(await readFile(new URL('./fixtures/demo-catalog-foods.json', import.meta.url), 'utf8'))
  const source = 'https://media.example.test/scenic.jpg'
  const photo = await readFile(new URL('../../public/images/scenics/qingming.jpg', import.meta.url))
  await page.route(source, (route) => route.fulfill({ contentType: 'image/jpeg', body: photo }))
  await page.route('**/images/missing-cover.jpg', (route) => route.fulfill({ status: 404, body: '' }))
  const catalog = [
    ...demoFoods,
    ...[
      { item_id: 'place:photo', item_type: 'place', title: '有图景区', cover: { kind: 'image', path: source } },
      { item_id: 'place:missing', item_type: 'place', title: '开封府', cover: { kind: 'image', path: '/images/missing-cover.jpg' } },
      { item_id: 'food:none', item_type: 'food', title: '无图美食', cover: null },
      { item_id: 'program:broken', item_type: 'program', title: '失效节目', cover: { kind: 'image', path: '/images/missing-cover.jpg' } },
    ].map((item) => ({ ...item, summary: null, place: null, status: {} })),
  ]
  await page.route('**/api/v2/catalog?**', (route) => {
    const params = new URL(route.request().url()).searchParams
    const type = params.get('type')
    const query = params.get('q') || ''
    const items = catalog.filter((item) => type ? item.item_type === type : item.title.includes(query))
    return route.fulfill({ json: { total: items.length, items } })
  })
  await page.goto('/')
  const photoCard = page.locator('.v2-catalog-grid article').filter({ hasText: '有图景区' })
  const image = photoCard.getByRole('img', { name: '有图景区', exact: true })
  await expect(image).toBeVisible()
  await expect(image).toHaveAttribute('src', source)
  await expect
    .poll(() =>
      image.evaluate((element: HTMLImageElement) => element.complete && element.naturalWidth > 0),
    )
    .toBe(true)
  await expect(photoCard.locator('.v2-cover-placeholder')).toHaveCount(0)
  for (const [title, path] of [
    ['炒凉粉', '/images/thumbs/foods/chaoliangfen.webp'],
    ['小笼灌汤包子', '/images/thumbs/foods/xiaolongbao.webp'],
    ['开封府', '/images/thumbs/scenics/kaifengfu.webp'],
  ]) {
    const illustration = page.getByRole('img', { name: title, exact: true })
    await expect(illustration).toHaveAttribute('src', path)
    await illustration.scrollIntoViewIfNeeded()
    await expect.poll(() => illustration.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBeGreaterThan(0)
  }
  for (const [title, label] of [
    ['无图美食', '美食'],
    ['失效节目', '节目'],
  ]) {
    if (label === '节目') {
      await page.getByLabel('搜索目录').fill(title)
      await page.getByRole('button', { name: '搜索', exact: true }).click()
    }
    const card = page.locator('.v2-catalog-grid article').filter({ hasText: title })
    await expect(card.getByRole('img', { name: `${title}图片待补` })).toBeVisible()
    await expect(card).toContainText(`${label}图片待补`)
    await expect(card.locator('.v2-cover img')).toHaveCount(0)
  }
  await page.unroute('**/api/v2/catalog?**')
  await page.route('**/api/v2/catalog?**', (route) => route.fulfill({ json: { items: [], total: 0 } }))
  // 搜索词记在地址里，刷新会停在搜索结果；回首页看空目录的横排。
  await page.goto('/')
  await expect(page.getByRole('region', { name: '美食', exact: true })).toContainText('暂无资料')
})
