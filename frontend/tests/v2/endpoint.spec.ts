import { expect, test, type Page } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import { mockEndpoints, inn, selectEndpoint, station } from './endpoint-helpers'

// 浏览器端到端测试走后端的测试身份入口（BL_TEST_OWNER_HEADER=mixed），每个页面一个随机身份，测试之间互不影响。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
})


async function openRequirements(page: Page) {
  await page.goto('/trip/requirements')
  await expect(page.getByRole('link', { name: '填写起点 →' })).toBeVisible()
}

async function currentTrip(page: Page) {
  return page.evaluate(() => ({
    owner: localStorage.getItem('bl-v2-test-owner')!, trip: localStorage.getItem('bl-v2-trip')!,
  }))
}

async function savedRequirements(page: Page) {
  const { owner, trip } = await currentTrip(page)
  const response = await page.request.get(`/api/v2/trips/${trip}/requirements`, { headers: { 'X-BL-Owner': owner } })
  expect(response.ok()).toBe(true)
  return (await response.json()).fields
}

async function saveRequirements(page: Page) {
  await page.getByRole('button', { name: '保存出行条件', exact: true }).click()
  await expect(page.locator('.v2-feedback [role=status]')).toContainText('出行条件已保存')
}

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
  await mockEndpoints(page, [station, inn])
})

test('choose a station, confirm the map fallback, and persist GCJ-02 and POI identity', async ({ page }) => {
  await openRequirements(page)
  const start = page.locator('#start_point')
  await selectEndpoint(start, '起点', station.name, '高德地点')
  const card = start.locator('.v2-endpoint-confirmation')
  await expect(card).toContainText(station.name)
  await expect(card).toContainText(station.address!)
  const link = card.getByRole('link', { name: '在高德地图中查看' })
  await expect(link).toHaveAttribute('href', `https://uri.amap.com/marker?position=114.35,34.8&name=${encodeURIComponent(station.name)}`)
  await expect(link).toHaveAttribute('target', '_blank')
  await saveRequirements(page)
  expect((await savedRequirements(page)).start_point.value).toMatchObject({
    label: station.name, address: station.address, poi_id: station.poi_id,
    source: 'amap_poi', coordinate_system: 'gcj02', lon: 114.35, lat: 34.8,
  })
})

test('save a catalog destination with the keyboard, then copy the start point', async ({ page }, info) => {
  await openRequirements(page)
  const start = page.locator('#start_point'), end = page.locator('#end_point')
  await selectEndpoint(start, '起点', station.name, '高德地点')
  await expect(start.getByRole('link', { name: '在高德地图中查看' })).toBeVisible()
  const search = end.getByRole('combobox', { name: '搜索终点' })
  await search.fill('开封府')
  const option = end.getByRole('option', { name: '开封府 目录地点', exact: true }).first()
  await expect(option).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.locator('#start_point').evaluate((section) => window.scrollBy(0, section.getBoundingClientRect().top - 82))
  await mkdir('test-results/v2-screens', { recursive: true })
  await page.screenshot({ path: `test-results/v2-screens/f5-${info.project.name}.png` })
  await search.press('ArrowDown')
  await expect(option).toHaveAttribute('aria-selected', 'true')
  await search.press('Enter')
  await saveRequirements(page)
  const fields = await savedRequirements(page)
  expect(fields.end_point.value).toMatchObject({ label: '开封府', source: 'catalog', coordinate_system: 'unknown' })
  expect(fields.end_point.value.place_id).toBeTruthy()
  expect(fields.end_point.value.lon).toBeNull()
  await end.getByRole('button', { name: '与起点相同' }).click()
  await saveRequirements(page)
  const copied = await savedRequirements(page)
  expect(copied.end_point.value).toEqual(copied.start_point.value)
})

test('start and end can be left open: from the first stop, ending at the last stop', async ({ page }) => {
  await openRequirements(page)
  const start = page.locator('#start_point'), end = page.locator('#end_point')
  await expect(start.getByRole('radio', { name: '自定义出发地点' })).toBeChecked()
  await start.getByRole('radiogroup', { name: '起点' }).getByText('从首个景点开始游玩').click()
  await expect(start.getByRole('combobox', { name: '搜索起点', exact: true })).toBeHidden()
  await end.getByRole('radiogroup', { name: '终点' }).getByText('在最后一个景点结束').click()
  await expect(end.getByRole('combobox', { name: '搜索终点', exact: true })).toBeHidden()
  await saveRequirements(page)
  let fields = await savedRequirements(page)
  expect([fields.start_point.state, fields.end_point.state]).toEqual(['unlimited', 'unlimited'])
  await page.reload()
  await expect(start.getByRole('radio', { name: '从首个景点开始游玩' })).toBeChecked()
  await expect(end.getByRole('radio', { name: '在最后一个景点结束' })).toBeChecked()
  // 改回自定义：搜索框回来，选定的地点照常保存
  await start.getByRole('radiogroup', { name: '起点' }).getByText('自定义出发地点').click()
  await selectEndpoint(start, '起点', station.name, '高德地点')
  await saveRequirements(page)
  fields = await savedRequirements(page)
  expect(fields.start_point).toMatchObject({ state: 'value', value: { poi_id: station.poi_id } })
  expect(fields.end_point.state).toBe('unlimited')
})

test('common places: a station shortcut searches that station', async ({ page }) => {
  await openRequirements(page)
  const start = page.locator('#start_point')
  await start.getByRole('group', { name: '常用起点' }).getByRole('button', { name: '开封北站' }).click()
  await expect(start.getByRole('combobox', { name: '搜索起点', exact: true })).toHaveValue('开封北站')
  await start.getByRole('option', { name: `${station.name} 高德地点` }).click()
  await expect(start.locator('.v2-endpoint-confirmation')).toContainText(station.name)
})

test('catalog selection remains clickable when Amap fails, including on mobile', async ({ page }) => {
  await mockEndpoints(page, [], true)
  await openRequirements(page)
  const start = page.locator('#start_point')
  await start.getByRole('combobox', { name: '搜索起点' }).fill('开封府')
  await expect(start.getByText('高德搜索暂时不可用')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await start.getByRole('option', { name: '开封府 目录地点', exact: true }).first().click()
  await expect(start.locator('.v2-endpoint-confirmation')).toContainText('开封府')
  await saveRequirements(page)
  expect((await savedRequirements(page)).start_point.value).toMatchObject({ source: 'catalog' })
})

test('booked lodging uses the same POI selection and saves a room-night choice', async ({ page }) => {
  await openRequirements(page)
  await page.getByLabel('开始日期', { exact: true }).fill('2099-12-30')
  await page.getByLabel('结束日期', { exact: true }).fill('2099-12-31')
  await saveRequirements(page)
  const row = page.getByTestId('overnight-row')
  await row.getByLabel('住宿方式').selectOption('user_booked')
  await selectEndpoint(row, '住宿', inn.name, '高德地点')
  await expect(row.locator('.v2-endpoint-confirmation')).toContainText(inn.address!)
  const written = page.waitForResponse((response) => response.request().method() === 'PUT' && response.url().includes('/overnights/'))
  await row.getByRole('button', { name: '保存该晚住宿' }).click()
  const response = await written
  expect(response.ok()).toBe(true)
  expect((await response.json()).overnight).toMatchObject({ kind: 'user_booked', booked: true,
    place: { label: inn.name, lon: 114.35, lat: 34.8, coordinate_system: 'gcj02', source: 'amap_poi' },
  })
  await expect(row.getByTestId('lodging-choice')).toContainText('我已订好')
  await expect(row.getByTestId('lodging-choice')).toContainText(inn.name)
})

test('legacy coordinates open in the saved-location card with a link only for GCJ-02', async ({ page }) => {
  await openRequirements(page)
  const { owner, trip } = await currentTrip(page)
  const response = await page.request.patch(`/api/v2/trips/${trip}/requirements`, {
    headers: { 'X-BL-Owner': owner },
    data: { expected_revision: 0, changes: [
      { field: 'start_point', state: 'value', value: { label: '旧起点', lon: 114.35, lat: 34.8, coordinate_system: 'gcj02' },
        strength: null, provenance: { channel: 'text' } },
      { field: 'end_point', state: 'value', value: { label: '旧终点', lon: 114.36, lat: 34.81, coordinate_system: 'wgs84' },
        strength: null, provenance: { channel: 'text' } },
    ] },
  })
  expect(response.ok()).toBe(true)
  expect((await response.json()).rejected).toEqual([])
  await page.reload()
  const start = page.locator('#start_point'), end = page.locator('#end_point')
  await expect(start.locator('.v2-endpoint-confirmation')).toContainText('已保存的位置')
  await expect(end.locator('.v2-endpoint-confirmation')).toContainText('已保存的位置')
  await expect(start.getByRole('link', { name: '在高德地图中查看' })).toBeVisible()
  await expect(end.getByRole('link', { name: '在高德地图中查看' })).toHaveCount(0)
  await end.getByRole('button', { name: '更换地点' }).click()
  await expect(end.getByRole('combobox', { name: '搜索终点' })).toBeFocused()
})

async function saveNameOnlyStart(page: Page) {
  const { owner, trip } = await currentTrip(page)
  const response = await page.request.patch(`/api/v2/trips/${trip}/requirements`, {
    headers: { 'X-BL-Owner': owner },
    data: { expected_revision: 0, changes: [
      { field: 'start_point', state: 'value', value: { label: station.name, coordinate_system: 'unknown' },
        strength: null, provenance: { channel: 'text' } },
    ] },
  })
  expect(response.ok()).toBe(true)
  expect((await response.json()).missing_key_requirements).toContain('start_point')
  await page.reload()
}

function poiRequests(page: Page) {
  const keywords: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.endsWith('/providers/poi')) keywords.push(url.searchParams.get('keywords') ?? '')
  })
  return keywords
}

test('a start point named in chat without a location stays pending and searches the map only when asked', async ({ page }) => {
  const pois = poiRequests(page)
  await openRequirements(page)
  await saveNameOnlyStart(page)
  const start = page.locator('#start_point')
  await expect(start.getByRole('combobox', { name: '搜索起点', exact: true })).toHaveValue(station.name)
  await expect(start.locator('.v2-field-heading')).toContainText('待填写')
  // 对话里说的名字只填进搜索框，用户点了才拿去查高德
  await page.waitForTimeout(800)
  expect(pois).toEqual([])
  await start.getByRole('button', { name: '搜索高德地点' }).click()
  await start.getByRole('option', { name: `${station.name} 高德地点` }).click()
  expect(pois).toHaveLength(1)
  await expect(start.locator('.v2-endpoint-confirmation')).toContainText(station.address!)
  await expect(start.locator('.v2-field-heading')).toContainText('已填写')
  await saveRequirements(page)
  expect((await savedRequirements(page)).start_point.value).toMatchObject({
    label: station.name, poi_id: station.poi_id, source: 'amap_poi', lon: 114.35, lat: 34.8,
  })
})

test('typing over a chat name with an input method searches only the new words', async ({ page }) => {
  // 12-08 审查：组词时搜索词还没变，却已解除暂缓，过 400 毫秒就拿对话里的原名字去查了高德
  const pois = poiRequests(page)
  await openRequirements(page)
  await saveNameOnlyStart(page)
  const box = page.locator('#start_point').getByRole('combobox', { name: '搜索起点', exact: true })
  await expect(box).toHaveValue(station.name)
  await box.selectText()
  const ime = await page.context().newCDPSession(page)
  await ime.send('Input.imeSetComposition', { text: 'bianliang', selectionStart: 9, selectionEnd: 9 })
  await page.waitForTimeout(800)
  expect(pois).toEqual([])
  await ime.send('Input.insertText', { text: inn.name })
  await expect(box).toHaveValue(inn.name)
  await expect.poll(() => pois).toEqual([inn.name])
  await expect(page.locator('#start_point').getByRole('option', { name: `${inn.name} 高德地点` })).toBeVisible()
})

test('map picking and dragging preserve the SDK container and map instance', async ({ page }) => {
  await page.route('**/api/v2/maps/config', (route) => route.fulfill({ json: {
    configured: true, version: '2.0', key: 'fixture', service_host: '/api/v2/maps/_AMapService', reason: null,
  } }))
  await page.route('https://webapi.amap.com/maps?*', (route) => route.fulfill({ contentType: 'application/javascript', body: `
    (() => {
    function point(lon, lat) { return { getLng: () => lon, getLat: () => lat }; }
    class Marker {
      constructor(options) { this.options = options; this.position = options.position; this.handlers = {}; }
      on(name, handler) { this.handlers[name] = handler; }
      setPosition(position) { this.position = position; }
      getPosition() { return point(...this.position); }
    }
    let instanceCount = 0;
    class Map {
      constructor(node, { center }) {
        this.node = node;
        this.handlers = {};
        node.classList.add('amap-container');
        node.dataset.mapInstance = String(++instanceCount);
        this.setCenter(center);
        node.addEventListener('click', () => this.handlers.click({ lnglat: point(114.36, 34.81) }));
        queueMicrotask(() => this.handlers.complete());
      }
      on(name, handler) { this.handlers[name] = handler; }
      add(marker) {
        const handle = document.createElement('button');
        handle.type = 'button';
        handle.textContent = '模拟拖动标记';
        handle.disabled = !marker.options.draggable;
        handle.addEventListener('click', (event) => {
          event.stopPropagation();
          marker.setPosition([114.37, 34.82]);
          marker.handlers.dragend();
        });
        this.node.appendChild(handle);
      }
      setCenter(position) { this.node.dataset.mapCenter = position.join(','); }
      resize() { this.node.dataset.mapHeight = String(this.node.clientHeight); }
      destroy() {
        document.documentElement.dataset.destroyedMap = this.node.dataset.mapInstance;
        this.node.replaceChildren();
      }
    }
    window.AMap = { Map, Marker };
    })();
  ` }))
  await openRequirements(page)
  const start = page.locator('#start_point')
  await selectEndpoint(start, '起点', station.name, '高德地点')
  const mapFrame = start.locator('.v2-endpoint-map')
  const sdkContainer = start.locator('[data-map-instance]')
  await expect(sdkContainer).toHaveClass(/\bamap-container\b/)
  await expect(sdkContainer).toHaveAttribute('data-map-instance', '1')
  await start.getByRole('button', { name: '在地图上点选' }).click()
  await expect(mapFrame).toHaveClass(/\bis-picking\b/)
  await expect(sdkContainer).toHaveClass('amap-container')
  await sdkContainer.click()
  await expect(start.getByText('测试地图地址')).toBeVisible()
  await expect(start.getByLabel('起点位置名称')).toHaveValue('测试新位置')
  await expect(mapFrame).not.toHaveClass(/\bis-picking\b/)
  await expect(sdkContainer).toHaveClass('amap-container')
  await expect(sdkContainer).toHaveAttribute('data-map-center', '114.36,34.81')
  await expect(sdkContainer).toHaveAttribute('data-map-instance', '1')
  await start.getByRole('button', { name: '模拟拖动标记' }).click()
  await expect(start.getByText('测试地图地址')).toBeVisible()
  await expect(sdkContainer).toHaveClass('amap-container')
  await expect(sdkContainer).toHaveAttribute('data-map-center', '114.37,34.82')
  await expect(sdkContainer).toHaveAttribute('data-map-instance', '1')
  await mapFrame.evaluate((node) => { node.style.height = '180px' })
  await expect(sdkContainer).toHaveAttribute('data-map-height', '180')
  await start.getByLabel('起点位置名称').fill('我要等车的位置')
  await start.getByLabel('起点位置名称').blur()
  await saveRequirements(page)
  const point = (await savedRequirements(page)).start_point.value
  expect(point).toMatchObject({
    source: 'map_pick', label: '我要等车的位置', address: '测试地图地址', lon: 114.37, lat: 34.82,
    coordinate_system: 'gcj02', place_id: null,
  })
  expect(point).not.toHaveProperty('poi_id')
  await start.getByRole('button', { name: '更换地点' }).click()
  await expect(sdkContainer).toHaveCount(0)
  await expect(page.locator('html')).toHaveAttribute('data-destroyed-map', '1')
})
