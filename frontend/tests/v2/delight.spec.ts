import { expect, test, type Page } from '@playwright/test'
import { festivalOn } from '../../src/v2/festival'
import { readFileSync } from 'node:fs'
import type { KaifengStory } from '../../src/v2/stories'

const KAIFENG_STORIES: KaifengStory[] = JSON.parse(readFileSync(new URL('../../src/v2/data/kaifengStories.json', import.meta.url), 'utf8'))
const basketWrite = '**/api/v2/trips/*/basket/items/*'
const toast = (page: Page) => page.locator('.v2-basket-feedback[aria-live="polite"]')
const badge = (page: Page) => page.locator('.v2-basket-badge')

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})

async function hold(page: Page, name: string | RegExp, ms = 800) {
  const button = page.getByRole('button', { name, exact: typeof name === 'string' })
  await button.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  const box = (await button.boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await page.waitForTimeout(ms)
  await page.mouse.up()
}

test('holding the add button saves the item as 必吃 with a single write', async ({ page }) => {
  let writes: unknown[] = []
  page.on('request', (request) => {
    if (request.method() === 'PUT' && request.url().includes('/basket/items/')) writes.push(request.postDataJSON())
  })
  await page.goto('/item/food:f8_served')
  const add = page.getByRole('button', { name: '加入素材篮', exact: true })
  await expect(add).toHaveAttribute('title', '长按可直接设为必去')
  await hold(page, '加入素材篮')
  await expect(toast(page)).toHaveText('已加入素材篮 · 必吃')
  await expect(badge(page)).toHaveText('1')
  await expect(page.getByLabel('兴趣等级')).toHaveValue('must')
  expect(writes).toEqual([expect.objectContaining({ priority: 'must' })])
  // Already 必吃: no more holding, and a short press still goes to the basket.
  await expect(page.getByRole('button', { name: '✓ 已加入', exact: true })).not.toHaveAttribute('title', /.+/)
  writes = []
  await page.getByRole('button', { name: '✓ 已加入', exact: true }).click()
  await expect(page).toHaveURL(/\/basket$/)
  expect(writes).toEqual([])
})

test('a short press adds as 想吃 and a later hold upgrades it without touching the note', async ({ page }) => {
  const bodies: Record<string, unknown>[] = []
  await page.route(basketWrite, async (route) => {
    if (route.request().method() === 'PUT') bodies.push(route.request().postDataJSON())
    await route.continue()
  })
  await page.goto('/item/food:f8_served')
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃')
  await hold(page, '✓ 已加入')
  await expect(toast(page)).toHaveText('已改为必吃')
  await expect(page.getByLabel('兴趣等级')).toHaveValue('must')
  expect(bodies.map(({ priority }) => priority)).toEqual(['want', 'must'])
  expect(Object.keys(bodies[1]).sort()).toEqual(['expected_revision', 'priority'])
})

test('releasing early cancels the hold and the click adds as usual', async ({ page }) => {
  await page.goto('/item/food:f8_served')
  await hold(page, '加入素材篮', 150)
  await expect(toast(page)).toHaveText('已加入素材篮 · 想吃')
})

test('stories follow the collection rules: kinds, length, sources, legends marked', () => {
  const kinds = ['典故', '传说', '人物', '美食来历', '风物']
  expect(KAIFENG_STORIES.length).toBeGreaterThanOrEqual(20)
  expect(new Set(KAIFENG_STORIES.map((row) => row.id)).size).toBe(KAIFENG_STORIES.length)
  for (const kind of kinds) expect(KAIFENG_STORIES.filter((row) => row.kind === kind).length, kind).toBeGreaterThanOrEqual(3)
  for (const row of KAIFENG_STORIES) {
    expect(kinds, row.id).toContain(row.kind)
    expect([...row.title].length, row.id).toBeLessThanOrEqual(10)
    expect([...row.body].length, row.id).toBeGreaterThanOrEqual(60)
    expect([...row.body].length, row.id).toBeLessThanOrEqual(130)
    expect(row.sources.length, row.id).toBeGreaterThan(0)
    for (const source of row.sources) expect(source.url, row.id).toMatch(/^https?:\/\//)
    if (row.legend) expect(row.body, row.id).toMatch(/相传|民间|传说|戏|《/)
    if (row.place_item_id) expect(row.place_item_id, row.id).toMatch(/^place:/)
  }
})

test('waiting page tells Kaifeng stories with sources, legends marked and a way to the place', async ({ page }) => {
  await page.route('**/api/v2/planning-jobs/*', (route) => route.fulfill({ json: {
    job_id: 'job-wait', trip_id: 'trip-wait', is_current_input: true, status: 'solving', cancel_requested: false, business_result: null, result_ref: null,
    progress: null, error: null, created_at: '2026-11-25T10:00:00+08:00', updated_at: '2026-11-25T10:00:01+08:00',
  } }))
  await page.goto('/trip/jobs/job-wait')
  const card = page.getByRole('region', { name: '等待时听个开封小故事' })
  await expect(card.getByRole('heading', { name: '趁这会儿，听个开封小故事' })).toBeVisible()
  await expect(card.locator('.v2-story-count')).toHaveText(`1 / ${KAIFENG_STORIES.length}`)
  const byTitle = new Map(KAIFENG_STORIES.map((row) => [row.title, row]))
  const seen = new Set<string>()
  for (let i = 0; i < KAIFENG_STORIES.length; i++) {
    await expect(card.locator('.v2-story-count')).toHaveText(`${i + 1} / ${KAIFENG_STORIES.length}`)
    const title = await card.locator('article h3').innerText()
    const story = byTitle.get(title)
    expect(story, title).toBeTruthy()
    seen.add(story!.id)
    const leaf = card.locator('article')
    await expect(leaf.locator('.v2-story-body')).toHaveText(story!.body)
    await expect(leaf.locator('.v2-story-legend')).toHaveCount(story!.legend ? 1 : 0)
    await expect(leaf.locator('.v2-story-source a')).toHaveCount(story!.sources.length)
    // a story tied to a place must lead to that published place
    if (story!.place_item_id) await expect(leaf.locator('.v2-story-visit')).toHaveAttribute('href', `/item/${story!.place_item_id}`)
    await card.getByRole('button', { name: '下一个故事' }).click()
    await expect(card.locator('article h3')).not.toHaveText(title)
  }
  expect(seen.size).toBe(KAIFENG_STORIES.length)
  await expect(card.locator('.v2-story-count')).toHaveText(`1 / ${KAIFENG_STORIES.length}`)
})

test('confirming presses a real seal: the stamp falls, lifts away, and leaves 已定 on the itinerary sheet', async ({ page }) => {
  await page.goto('/')
  const run = page.evaluate(async () => {
    const { pressSeal } = await import('/src/v2/effects.ts')
    const lift = await pressSeal('已定', '11月26日 — 11月27日 · 共 9 处')
    const stamp = document.querySelector('.v2-fx-seal-stamp') as HTMLElement
    const state = {
      caption: document.querySelector('.v2-fx-seal-caption')?.textContent,
      chars: [...document.querySelectorAll('.v2-fx-seal text')].map((node) => node.textContent).join(''),
      imprint: getComputedStyle(document.querySelector('.v2-fx-seal')!).opacity,
      stampGone: stamp.getAnimations().every((animation) => animation.playState === 'finished') && getComputedStyle(stamp).opacity === '0',
      inks: document.querySelectorAll('.v2-fx-seal-ink').length,
    }
    lift()
    return state
  })
  // while it plays, the stamp object is on screen above the sheet
  await expect(page.locator('.v2-fx-seal-stamp svg')).toBeAttached()
  await expect(page.locator('.v2-fx-seal-paper')).toBeVisible()
  const state = await run
  expect(state).toEqual({ caption: '11月26日 — 11月27日 · 共 9 处', chars: '已定', imprint: '1', stampGone: true, inks: 7 })
  await expect(page.locator('.v2-fx-seal-layer')).toHaveCount(0)
})

test('the seal is skipped under reduced motion', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/')
  const layers = await page.evaluate(async () => {
    const { pressSeal } = await import('/src/v2/effects.ts')
    ;(await pressSeal('已定'))()
    return document.querySelectorAll('.v2-fx-seal-layer').length
  })
  expect(layers).toBe(0)
})

test('the brand mark is the 汴 seal drawn as outlines, in the header and the tab icon', async ({ page }) => {
  await page.goto('/')
  const seal = page.locator('.brand .v2-brand-seal')
  await expect(seal).toBeVisible()
  // outlines, not text: the mark must look the same without Songti installed
  await expect(seal.locator('text')).toHaveCount(0)
  await expect(seal.locator('path')).toHaveCount(1)
  const box = (await seal.boundingBox())!
  expect(box.width).toBeGreaterThanOrEqual(34)
  const favicon = readFileSync(new URL('../../public/favicon.svg', import.meta.url), 'utf8')
  expect(favicon).not.toContain('<text')
  expect(favicon).toContain('#b23a2e')
})

test('festival marks cover fixed and lunar holidays only', () => {
  expect(festivalOn(new Date(2026, 9, 3))?.mark).toBe('国')
  expect(festivalOn(new Date(2026, 8, 25))?.greeting).toBe('中秋快乐')
  expect(festivalOn(new Date(2027, 1, 6))?.mark).toBe('春')
  expect(festivalOn(new Date(2026, 10, 25))).toBeNull()
})

test('assistant status slips are tinted by kind and bare replies drop the bubble', async ({ page }) => {
  await page.goto('/assistant')
  await page.getByLabel('给小汴梁的消息').waitFor()
  await page.evaluate(async () => {
    const { travel } = await import('/src/v2/store.ts')
    travel.state.messages = [
      { id: 'u1', role: 'user', text: '加入万岁山' },
      { id: 'a1', role: 'assistant', text: '', visible_answer: '', outcome_lines: [
        { kind: 'saved', text: '已把「万岁山武侠城」加入想去', action: 'view_basket' },
        { kind: 'proposal', text: '提议：移除「铁塔景区」' },
        { kind: 'not_applied', text: '预算口径不明确' }] },
      { id: 'a2', role: 'assistant', text: '', visible_answer: '万岁山以武侠演出为主。', outcome_lines: [] },
    ]
  })
  const bare = page.locator('.v2-chat-assistant').first()
  await expect(bare).toHaveClass(/v2-chat-bare/)
  await expect(page.locator('.v2-chat-assistant').last()).not.toHaveClass(/v2-chat-bare/)
  const look = (kind: string) => bare.locator(`[data-kind="${kind}"]`).evaluate((element) => {
    const style = getComputedStyle(element)
    return { edge: style.borderLeftColor, icon: !!element.querySelector('svg.v2-outcome-icon[aria-hidden="true"]') }
  })
  const [saved, proposal, rejected] = await Promise.all(['saved', 'proposal', 'not_applied'].map(look))
  expect(new Set([saved.edge, proposal.edge, rejected.edge]).size).toBe(3)
  expect([saved.icon, proposal.icon, rejected.icon]).toEqual([true, true, true])
  expect(await bare.evaluate((element) => getComputedStyle(element).borderTopWidth)).toBe('0px')
  await expect(bare.getByRole('link', { name: '去素材篮看看 →' })).toHaveClass(/v2-chat-pill/)
})

test('both paper kites start at their button and end on the basket, not short of it', async ({ page }) => {
  const centre = (r: { x: number; y: number; width: number; height: number }) => ({ x: r.x + r.width / 2, y: r.y + r.height / 2 })
  await page.goto('/item/food:f8_served')
  const add = page.getByRole('button', { name: '加入素材篮', exact: true })
  await add.evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().top - window.innerHeight / 2))
  const from = centre((await add.boundingBox())!)
  await add.click()
  const flight = page.locator('.v2-basket-flight')
  await expect(flight).toHaveCount(1)
  // freeze the add-to-basket flight at its start and at the moment it reaches the path end (88% of 900ms)
  const at = (ms: number) => flight.evaluate((el, ms) => {
    for (const animation of el.getAnimations({ subtree: true })) { animation.pause(); animation.currentTime = ms }
    const r = el.querySelector('.v2-basket-kite-window')!.getBoundingClientRect()
    const b = document.querySelector('.v2-basket-icon')!.getBoundingClientRect()
    return { kite: { x: r.x + r.width / 2, y: r.y + r.height / 2 }, basket: { x: b.x + b.width / 2, y: b.y + b.height / 2 } }
  }, ms)
  const start = await at(0)
  expect(Math.hypot(start.kite.x - from.x, start.kite.y - from.y)).toBeLessThan(16)
  const end = await at(800)
  expect(Math.hypot(end.kite.x - end.basket.x, end.kite.y - end.basket.y)).toBeLessThan(10)

  // the generate / confirm kite (flyKite) ends just above the basket and drops in
  const trail = await page.evaluate(async () => {
    const { flyKite } = await import('/src/v2/effects.ts')
    const rows: { x: number; y: number }[] = []
    let on = true
    const tick = () => {
      const el = document.querySelector('.v2-fx-kite')
      if (el) { const r = el.getBoundingClientRect(); rows.push({ x: r.x + r.width / 2, y: r.y + r.height / 2 }) }
      if (on) requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
    await flyKite(document.querySelector('.v2-detail-actions button, main button'))
    on = false
    const b = document.querySelector('.v2-basket-icon')!.getBoundingClientRect()
    return { last: rows.at(-1), basket: { x: b.x + b.width / 2, y: b.y + b.height / 2 }, frames: rows.length }
  })
  expect(trail.frames).toBeGreaterThan(5)
  expect(Math.abs(trail.last!.x - trail.basket.x)).toBeLessThan(14)
  expect(Math.abs(trail.last!.y - trail.basket.y)).toBeLessThan(24)
})

test('the paper kite flies from the button into the basket, and is skipped under reduced motion', async ({ page }) => {
  await page.goto('/item/food:f8_served')
  const add = page.getByRole('button', { name: '加入素材篮', exact: true })
  await add.waitFor()
  const fly = () => page.evaluate(async () => {
    const { flyKite } = await import('/src/v2/effects.ts')
    const button = [...document.querySelectorAll('button')].find((row) => row.textContent?.includes('加入素材篮'))
    const seen = new Promise<boolean>((resolve) => {
      const watch = new MutationObserver(() => {
        if (document.querySelector('.v2-fx-kite svg text')?.textContent === '汴') { watch.disconnect(); resolve(true) }
      })
      watch.observe(document.body, { childList: true, subtree: true })
      setTimeout(() => { watch.disconnect(); resolve(false) }, 400)
    })
    await flyKite(button)
    return { seen: await seen, left: document.querySelectorAll('.v2-fx-kite, .v2-fx-kite-ghost').length }
  })
  expect(await fly()).toEqual({ seen: true, left: 0 })
  await expect(page.locator('.v2-basket-icon svg.v2-basket-catch')).toHaveCount(1)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  expect(await fly()).toEqual({ seen: false, left: 0 })
})

test('captioned fields and buttons in one row line up, including the basket row actions', async ({ page }) => {
  const box = async (name: string | RegExp, role: 'button' | 'combobox' = 'button') => {
    const element = role === 'combobox' ? page.getByLabel(name as string) : page.getByRole('button', { name, exact: true })
    return (await element.first().boundingBox())!
  }
  const lined = (a: { y: number; height: number }, b: { y: number; height: number }) => {
    expect(Math.abs(a.y + a.height - (b.y + b.height))).toBeLessThanOrEqual(1)
    expect(Math.abs(a.height - b.height)).toBeLessThanOrEqual(1)
  }
  await page.goto('/item/food:f8_served')
  lined(await box('兴趣等级', 'combobox'), await box('加入素材篮'))
  await page.getByRole('button', { name: '加入素材篮', exact: true }).click()
  await expect(page.getByRole('button', { name: '✓ 已加入', exact: true })).toBeVisible()
  await page.goto('/basket')
  // 素材篮每项改完自动保存，只剩“删除”一个按钮。
  await expect(page.getByRole('button', { name: '删除', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '保存修改' })).toHaveCount(0)
})
