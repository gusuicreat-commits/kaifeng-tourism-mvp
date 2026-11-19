import { expect, test, type Locator, type Page } from '@playwright/test'
import { localDate } from '../../src/v2/utils'

const today = localDate()
const yesterday = new Date(Date.parse(today) - 86400000).toISOString().slice(0, 10)
const park = { lat: 34.81, lon: 114.31, coordinate_system: 'gcj02', label: '测试景区' }
const activity = (id: string, title: string, start: number, place: typeof park, date = today) => ({
  activity_id: id, title, date, start, end: start + 60, kind: 'visit', place, origin: 'basket', progress: { state: 'pending' },
})
const row = activity('park', park.label, 540, park)
const day = { date: today, start: { ...park, lon: 114.30, label: '测试起点' },
  activities: [row, activity('unknown', '坐标未知站', 650, { ...park, coordinate_system: 'unknown' })],
  transfers: [{ from_activity_id: null, to_activity_id: row.activity_id, estimate: { mode: 'taxi', minutes: 10 } }],
}
const days = [{ date: yesterday, activities: [activity('previous', '前一日景区', 540, park, yesterday)] }, day]

async function mockAmap(page: Page, mode: 'gps' | 'denied' | 'failed' = 'gps') {
  await page.route('**/api/v2/maps/config', (route) => route.fulfill({ json: {
    configured: true, version: '2.0', key: 'offline', service_host: '/api/v2/maps/_AMapService',
  } }))
  await page.route('https://webapi.amap.com/maps?*', (route) => mode === 'failed' ? route.abort() : route.fulfill({
    contentType: 'application/javascript', body: `(() => {
      class Map {
        constructor(node) { this.node = node; this.handlers = {}; setTimeout(() => this.handlers.complete?.(), 0); }
        on(event, handler) { this.handlers[event] = handler; }
        add(value) {
          for (const overlay of [value].flat()) {
            const node = overlay.options.content ?? document.createElement('span');
            if (overlay.options.radius != null) node.dataset.accuracy = overlay.options.radius;
            if (overlay.options.path) node.dataset.line = JSON.stringify(overlay.options.path);
            if (overlay.options.title) node.dataset.markerTitle = overlay.options.title;
            this.node.append(node); overlay.node = node;
          }
        }
        remove(value) { for (const overlay of [value].flat()) overlay.node?.remove(); }
        setCenter(point) { this.node.dataset.center = point.join(','); }
        setFitView() {}
        setZoom() {}
        destroy() { this.node.replaceChildren(); }
      }
      class Marker {
        constructor(options) { this.options = options; }
        on() {}
        setPosition(position) { this.options.position = position; }
        getPosition() {
          const [lon, lat] = this.options.position;
          return { getLng: () => lon, getLat: () => lat };
        }
      }
      class Geolocation {
        getCurrentPosition(callback) {
          callback(${JSON.stringify(mode === 'denied' ? 'error' : 'complete')}, {
            position: { lng: 114.34, lat: 34.82 }, accuracy: 200, location_type: 'gps',
          });
        }
      }
      window.AMap = { Map, Marker, Geolocation, Circle: Marker, Polyline: Marker, plugin: (_, callback) => callback() };
    })();`,
  }))
}

async function mockTrip(page: Page, { formal = true, question = false }: { formal?: boolean; question?: boolean } = {}) {
  const writes: { kind: string; location?: unknown }[] = []
  const answers: unknown[] = []
  let state = 'pending'
  const requirements = {
    revision: 1, fields: {}, missing_key_requirements: [], needs_recheck: [],
    open_questions: question ? [{ question_id: 'position', fields: ['start_point'], status: 'open',
      card: { title: '你现在在哪里？', purpose: 'replan_location' } }] : [],
  }
  await page.route('**/api/v2/**', (route) => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname).replace('/api/v2', '')
    let json: unknown
    switch (path) {
      case '/trips':
      case '/trips/map-trip':
        json = { trip_id: 'map-trip', lifecycle: 'in_progress', overnights: [],
          basket: { play: { must: [], want: [], backup: [] }, eat: { must: [], want: [], backup: [] } },
          current_itinerary_version_id: formal ? 'formal' : null, latest_job: { job_id: 'preview-job' } }
        break
      case '/trips/map-trip/requirements': json = requirements; break
      case '/planning-jobs/preview-job':
        json = { result_ref: { candidate_id: 'preview' }, input: { progress_version: 0 } }
        break
      case '/candidates/preview':
        json = { trip_id: 'map-trip', candidate_id: 'preview', job_id: 'preview-job', status: 'confirmable',
          is_current_input: true, confirmable: true, days: [{ ...day, activities: [{ ...row, title: '候选景区' }] }] }
        break
      case '/trips/map-trip/itinerary':
        json = { itinerary_version_id: 'formal', lifecycle: 'in_progress', date: today, version_no: 1,
          progress_version: writes.length, versions: [], affected: [], days: [days[0], { ...day,
            activities: [{ ...row, progress: { state } }, day.activities[1]] }] }
        break
      case '/trips/map-trip/progress-events': {
        const event = route.request().postDataJSON()
        writes.push(event)
        state = { arrived: 'arrived', started: 'in_progress', completed: 'completed' }[event.kind as string] || state
        json = event
        break
      }
      case '/questions/position/answers':
        answers.push(route.request().postDataJSON())
        requirements.open_questions = []
        json = { ...requirements, applied: [], rejected: [] }
        break
      case '/providers/regeo':
        json = { status: 'ok', data: { formatted_address: '测试地址', nearest_poi: { name: '定位附近地点' } } }
        break
      case '/catalog/place:park':
        json = { item_type: 'place', item_id: 'place:park', title: park.label, latitude: park.lat, longitude: park.lon,
          coordinate_system: 'gcj02', status: {} }
        break
      case '/catalog/vendor:shop':
        json = { item_type: 'vendor', item_id: 'vendor:shop', title: '测试门店', status: {} }
        break
      case '/catalog': json = { items: [], total: 0 }; break
      case '/providers/poi': json = { status: 'ok', data: [{ name: '测试门店', location: park }] }; break
      default: return route.fulfill({ status: 404, json: { detail: 'offline_fixture_missing' } })
    }
    return route.fulfill({ json })
  })
  return { writes, answers }
}

async function navigation(link: Locator) {
  await expect(link).toHaveAttribute('target', '_blank')
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  return new URL((await link.getAttribute('href'))!).searchParams
}

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('itinerary map dates, marker, line, timeline and navigation share the current trip', async ({ page }) => {
  await mockTrip(page)
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  const map = page.getByRole('region', { name: '行程地图' })
  await expect(map.getByLabel('地图日期')).toHaveValue(today)
  await expect(map.getByRole('button', { name: '1 测试景区 · 下一站' })).toBeVisible()
  await expect(map.getByLabel('地图图例')).toContainText('正在游览')
  await expect(map.getByText('坐标未知站（缺坐标）', { exact: false })).toBeVisible()
  await expect(map.locator('[data-line]')).toHaveCount(1)
  await map.getByRole('button', { name: '1 测试景区 · 下一站' }).click()
  const popup = map.getByRole('group', { name: '站点详情' })
  await expect(popup).toContainText('09:00–10:00')
  expect(Object.fromEntries(await navigation(popup.getByRole('link', { name: '导航到这里' })))).toEqual({
    to: '114.31,34.81,测试景区', mode: 'car', coordinate: 'gaode', src: 'bianliangyouji', callnative: '1',
  })
  const viewport = await map.locator('.v2-map-canvas').evaluate((element) => ({
    height: element.getBoundingClientRect().height, windowHeight: innerHeight, fits: document.documentElement.scrollWidth <= innerWidth,
  }))
  expect(viewport.height).toBeLessThanOrEqual(viewport.windowHeight * 0.45)
  expect(viewport.fits).toBe(true)
  await popup.getByRole('button', { name: '查看时间轴' }).click()
  await expect(page.locator('#activity-park')).toBeFocused()
  const leg = page.getByTestId('transfer-row').getByRole('link', { name: '导航' })
  expect((await navigation(leg)).get('to')).toBe('114.31,34.81,测试景区')
  expect((await navigation(leg)).get('mode')).toBe('car')
  await map.getByLabel('地图日期').selectOption(yesterday)
  await expect(map.getByRole('button', { name: /1 前一日景区/ })).toBeVisible()
})

test('map location draws the accuracy circle and attaches position only to explicit progress', async ({ page }) => {
  const { writes } = await mockTrip(page)
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  await page.getByRole('tab', { name: new RegExp(today) }).click()
  const station = page.locator('#activity-park')
  await station.getByRole('button', { name: '到达', exact: true }).click()
  await expect(station.getByTestId('progress-state')).toHaveText('已到达')
  expect(writes[0]).not.toHaveProperty('location')
  await page.getByRole('button', { name: '定位我的位置' }).click()
  await expect(page.getByText('我的位置', { exact: true })).toBeVisible()
  await expect(page.locator('[data-accuracy="200"]')).toHaveCount(1)
  expect((await navigation(page.getByTestId('transfer-row').getByRole('link'))).get('from')).toBe('114.34,34.82,我的位置')
  await station.getByRole('button', { name: '开始', exact: true }).click()
  await expect(station.getByTestId('progress-state')).toHaveText('进行中')
  expect(writes[1].location).toEqual({ lat: 34.82, lon: 114.34, coordinate_system: 'gcj02', label: '我的位置',
    accuracy_m: 200, obtained_at: expect.any(String) })
  expect(await page.evaluate(() => Object.values(localStorage).some((value) => value.includes('114.34')))).toBe(false)
})

for (const mode of ['denied', 'failed'] as const) {
  test(`map ${mode} leaves itinerary progress available`, async ({ page }) => {
    const { writes } = await mockTrip(page)
    await mockAmap(page, mode)
    await page.goto('/trip/itinerary')
    if (mode === 'denied') {
      await page.getByRole('button', { name: '定位我的位置' }).click()
      await expect(page.getByText('无法获取定位，可以手动选择当前位置')).toBeVisible()
    } else {
      await expect(page.getByText('高德地图加载失败，请检查网络')).toBeVisible()
    }
    await page.getByRole('tab', { name: new RegExp(today) }).click()
    const station = page.locator('#activity-park')
    await station.getByRole('button', { name: '完成', exact: true }).click()
    await expect(station.getByTestId('progress-state')).toHaveText('已完成')
    expect(writes[0]).not.toHaveProperty('location')
  })
}

test('the replan location card fills a nearby place and waits for the visitor to save', async ({ page }) => {
  const { answers } = await mockTrip(page, { question: true })
  await mockAmap(page)
  await page.goto('/assistant')
  const card = page.getByTestId('assistant-question')
  await card.getByRole('button', { name: '使用当前定位' }).click()
  await expect(card.getByRole('textbox', { name: /位置名称/ })).toHaveValue('定位附近地点')
  expect(answers).toHaveLength(0)
  await card.getByRole('button', { name: '保存答案' }).click()
  await expect.poll(() => answers).toHaveLength(1)
  expect(answers[0]).toMatchObject({ answers: [{ value: { label: '定位附近地点', lon: 114.34, lat: 34.82 } }] })
  await page.goto('/trip/requirements')
  await expect(page.getByRole('heading', { name: '出行条件' })).toBeVisible()
  await expect(page.getByRole('button', { name: '使用当前定位' })).toHaveCount(0)
})

test('guide and candidate preview can show the latest candidate before confirmation', async ({ page }) => {
  await mockTrip(page, { formal: false })
  await mockAmap(page)
  await page.goto('/guide')
  const map = page.getByRole('region', { name: '行程地图' })
  await expect(map.getByRole('button', { name: /1 候选景区/ })).toBeVisible()
  await page.getByRole('link', { name: '查看方案预览' }).click()
  await expect(page.getByRole('heading', { name: '方案预览' })).toBeVisible()
  await expect(map.getByRole('button', { name: /1 候选景区/ })).toBeVisible()
})

test('detail maps use catalog coordinates or scoped Amap name search', async ({ page }) => {
  await mockTrip(page, { formal: false })
  await mockAmap(page)
  await page.goto('/item/place:park')
  const map = page.getByRole('region', { name: '地点地图' })
  await expect(map.locator('[data-marker-title="测试景区"]')).toHaveCount(1)
  expect((await navigation(map.getByRole('link', { name: '前往路线' }))).get('to')).toBe('114.31,34.81,测试景区')
  await page.goto('/item/vendor:shop')
  await expect(map.getByText('位置与入口以高德搜索结果为准')).toBeVisible()
  await expect(map.locator('[data-marker-title="测试门店"]')).toHaveCount(1)
  const search = await navigation(map.getByRole('link', { name: '高德位置' }))
  expect(Object.fromEntries(search)).toEqual({ keyword: '测试门店', city: '开封' })
})
