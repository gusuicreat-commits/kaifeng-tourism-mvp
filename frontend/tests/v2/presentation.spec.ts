import { test, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'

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
    await expect(launcher).toBeHidden()
  } else await expect(launcher).toBeVisible()
  await page.getByRole('link', { name: '地图', exact: true }).click()
  await page.locator(mobile ? '.v2-mobile-chat-entry' : '.xiaobianliang-launcher').click()
  await expect(page.getByRole('heading', { name: '小汴梁', exact: true })).toBeVisible()
  if (mobile) await expect(page).toHaveURL(/\/assistant$/)
  else await expect(page.getByRole('dialog', { name: '小汴梁对话面板' })).toBeVisible()
})

test('HTTPS covers load as images and missing or failed media show a type placeholder', async ({ page }) => {
  const source = 'https://media.example.test/scenic.jpg'
  const photo = await readFile(new URL('../../public/images/scenics/qingming.jpg', import.meta.url))
  await page.route(source, (route) => route.fulfill({ contentType: 'image/jpeg', body: photo }))
  await page.route('**/images/missing-cover.jpg', (route) => route.fulfill({ status: 404, body: '' }))
  await page.route('**/api/v2/catalog?**', (route) =>
    route.fulfill({
      json: {
        total: 3,
        items: [
          {
            item_id: 'place:photo',
            item_type: 'place',
            title: '有图景区',
            cover: { kind: 'image', path: source },
          },
          { item_id: 'food:none', item_type: 'food', title: '无图美食', cover: null },
          {
            item_id: 'program:broken',
            item_type: 'program',
            title: '失效节目',
            cover: { kind: 'image', path: '/images/missing-cover.jpg' },
          },
        ].map((item) => ({ ...item, summary: null, place: null, status: {} })),
      },
    }),
  )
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
  for (const [title, label] of [
    ['无图美食', '美食'],
    ['失效节目', '节目'],
  ]) {
    const card = page.locator('.v2-catalog-grid article').filter({ hasText: title })
    await expect(card.getByRole('img', { name: `${title}图片待补` })).toBeVisible()
    await expect(card).toContainText(`${label}图片待补`)
    await expect(card.locator('.v2-cover img')).toHaveCount(0)
  }
})
