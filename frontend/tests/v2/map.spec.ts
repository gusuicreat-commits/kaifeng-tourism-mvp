import { expect, test, type Locator, type Page } from '@playwright/test'
import type { Job, PlanMeal } from '../../src/v2/types'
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
  const requests = { config: 0, sdk: 0 }
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname === '/api/v2/maps/config') requests.config++
    if (url.hostname === 'webapi.amap.com') requests.sdk++
  })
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
        resize() { this.node.dataset.resizeWidth = this.node.getBoundingClientRect().width; }
        setFitView(overlays, immediately, padding) {
          this.node.dataset.fitPoints = JSON.stringify(overlays.map((overlay) => overlay.options.position).sort());
          this.node.dataset.fitPadding = padding.join(',');
          this.node.dataset.fitRuns = Number(this.node.dataset.fitRuns || 0) + 1;
          this.node.dataset.fitResizeWidth = this.node.dataset.resizeWidth;
        }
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
  return requests
}

async function mockTrip(page: Page, { formal = true, question = false, itineraryDays = days, meals,
  job = { status: 'succeeded', result_ref: { candidate_id: 'preview' } }, confirmable = true, openStart = false }:
  { formal?: boolean; question?: boolean; itineraryDays?: typeof days; meals?: PlanMeal[];
    job?: Pick<Job, 'status' | 'result_ref'> | null; confirmable?: boolean; openStart?: boolean } = {}) {
  const writes: { kind: string; location?: unknown }[] = []
  const answers: unknown[] = []
  let state = 'pending'
  const requirements = {
    revision: 1, missing_key_requirements: [], needs_recheck: [],
    fields: openStart ? { start_point: { state: 'unlimited', value: null, strength: null } } : {},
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
          current_itinerary_version_id: formal ? 'formal' : null,
          latest_job: job && { job_id: 'preview-job', status: job.status, is_current_input: true } }
        break
      case '/trips/map-trip/requirements': json = requirements; break
      case '/planning-jobs/preview-job':
        json = { ...job, job_id: 'preview-job', trip_id: 'map-trip', is_current_input: true,
          business_result: job?.result_ref?.candidate_id ? 'feasible' : null, input: { progress_version: 0 } }
        break
      case '/candidates/preview':
        json = { trip_id: 'map-trip', candidate_id: 'preview', job_id: 'preview-job', status: 'confirmable',
          is_current_input: true, confirmable, meals, days: [{ ...day, activities: [{ ...row, title: '候选景区' }] }] }
        break
      case '/trips/map-trip/itinerary/confirm':
        expect(route.request().method()).toBe('POST')
        expect(route.request().postDataJSON().candidate_id).toBe('preview')
        formal = true
        json = {}
        break
      case '/trips/map-trip/itinerary':
        json = { itinerary_version_id: 'formal', lifecycle: 'in_progress', date: today, version_no: 1,
          progress_version: writes.length, versions: [], affected: [], meals, days: itineraryDays.map((planDay) => ({ ...planDay,
            activities: planDay.activities.map((item) => item.activity_id === row.activity_id ? { ...item, progress: { state } } : item),
          })) }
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
      case '/trips/map-trip/providers/regeo':
        json = { status: 'ok', data: { formatted_address: '测试地址', nearest_poi: { name: '定位附近地点' } } }
        break
      case '/catalog/place:park':
        json = { item_type: 'place', item_id: 'place:park', title: park.label, latitude: park.lat, longitude: park.lon,
          coordinate_system: 'gcj02', status: {} }
        break
      case '/catalog/vendor:shop':
        json = { item_type: 'vendor', item_id: 'vendor:shop', title: '测试门店', status: {},
          place: { place_id: 'shop', name: '测试门店', longitude: null, latitude: null,
            coordinate_system: 'unknown', address: null, has_coordinates: false } }
        break
      case '/catalog/vendor:located-shop':
        json = { item_type: 'vendor', item_id: 'vendor:located-shop', title: '已定位门店', status: {},
          place: { place_id: 'located-shop', name: '已定位门店', longitude: 114.35, latitude: 34.79,
            coordinate_system: 'gcj02', address: '测试门店地址', has_coordinates: true } }
        break
      case '/catalog': json = { items: [], total: 0 }; break
      case '/trips/map-trip/providers/poi':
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

async function openMobileMap(page: Page, project: string) {
  if (project === 'mobile') await page.getByRole('button', { name: '展开地图' }).click()
}

test.beforeEach(async ({ page }) => {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('S20-fix2 shows an omitted meal and still confirms the candidate', async ({ page }) => {
  const reason = '按当天出发时间和路程放不下，未安排早饭'
  await mockTrip(page, { formal: false, meals: [{ need_id: 'breakfast', date: today, meal: 'breakfast',
    satisfied: false, reason_text: reason }] })
  await page.goto('/trip/candidates/preview')
  const omitted = page.getByTestId('omitted-meals')
  await expect(omitted).toContainText(`早饭（${reason}）`)
  await page.getByRole('button', { name: '确认这个方案' }).click()
  await expect(page).toHaveURL(/\/trip\/itinerary$/)
  const timeline = page.getByTestId('plan-days')
  await expect(timeline.getByRole('tab', { name: new RegExp(today), selected: true })).toBeVisible()
  await expect(omitted).toContainText(`早饭（${reason}）`)
  await timeline.getByRole('tab', { name: new RegExp(yesterday) }).click()
  await expect(omitted).toHaveCount(0)
})

for (const view of [
  { name: 'itinerary', path: '/trip/itinerary', marker: /1 测试景区/, formal: true, count: '2 站' },
  { name: 'candidate', path: '/trip/candidates/preview', marker: /1 候选景区/, formal: false, count: '1 站' },
]) {
  test(`${view.name} map precedes the timeline and opens on demand on mobile`, async ({ page }, testInfo) => {
    const { writes } = await mockTrip(page, { formal: view.formal })
    const requests = await mockAmap(page)
    await page.goto(view.path)
    const map = page.getByRole('region', { name: '行程地图' })
    const toggle = map.getByRole('button', { name: /^(展开|收起)地图$/ })
    const marker = map.getByRole('button', { name: view.marker })
    const canvas = map.getByLabel('行程站点')
    const timeline = page.getByTestId('plan-days')
    const firstStation = timeline.locator('[data-activity-kind]').first()
    const mobile = testInfo.project.name === 'mobile'
    await expect(firstStation).toBeVisible()
    await expect(timeline.getByRole('tabpanel').getByRole('region', { name: '行程地图' })).toBeVisible()
    expect(await map.evaluate((element) => element.nextElementSibling?.matches('.v2-timeline'))).toBe(true)

    if (mobile) {
      await expect(toggle).toHaveAccessibleName('展开地图')
      await expect(toggle).toHaveAttribute('aria-expanded', 'false')
      await expect(map.getByText(view.count, { exact: true })).toBeVisible()
      await expect(canvas).toHaveCount(0)
      await expect(map.getByRole('button', { name: '定位我的位置' })).toHaveCount(0)
      if (view.formal) {
        await timeline.getByRole('tab', { name: new RegExp(today) }).click()
        const station = timeline.locator('#activity-park')
        await station.getByRole('button', { name: '到达', exact: true }).click()
        await expect(station.getByTestId('progress-state')).toHaveText('已到达')
        expect(writes[0]).not.toHaveProperty('location')
        expect((await navigation(timeline.getByTestId('transfer-row').getByRole('link'))).get('to'))
          .toBe('114.31,34.81,测试景区')
      }
      await expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(requests).toEqual({ config: 0, sdk: 0 })
      await toggle.click()
    }

    await expect(toggle).toHaveAccessibleName('收起地图')
    await expect(toggle).toHaveAttribute('aria-expanded', 'true')
    await expect(marker).toBeVisible()
    expect((await map.boundingBox())!.y).toBeLessThan((await firstStation.boundingBox())!.y)
    expect(requests).toEqual({ config: 1, sdk: 1 })
    await marker.click()
    await map.getByRole('button', { name: '查看时间轴' }).click()
    const target = timeline.locator('#activity-park')
    await expect(target).toBeFocused()
    await expect.poll(() => target.evaluate((element) => {
      const headerBottom = document.querySelector('.site-header')!.getBoundingClientRect().bottom
      const top = element.getBoundingClientRect().top
      return top >= headerBottom && top < innerHeight
    })).toBe(true)

    if (mobile) {
      const fitRuns = Number(await canvas.getAttribute('data-fit-runs'))
      await toggle.click()
      await expect(toggle).toHaveAccessibleName('展开地图')
      await expect(toggle).toHaveAttribute('aria-expanded', 'false')
      await expect(canvas).toBeHidden()
      await expect(marker).toBeHidden()
      await toggle.click()
      await expect(marker).toBeVisible()
      await expect(canvas).toHaveAttribute('data-fit-runs', String(fitRuns + 1))
      const dimensions = await canvas.evaluate((element) => {
        const { width, height } = element.getBoundingClientRect()
        return { width, height, maxHeight: innerHeight * 0.45, fits: document.documentElement.scrollWidth <= innerWidth }
      })
      await expect(canvas).toHaveAttribute('data-fit-resize-width', String(dimensions.width))
      expect(dimensions.height).toBeLessThanOrEqual(dimensions.maxHeight)
      expect(dimensions.fits).toBe(true)
      expect(requests).toEqual({ config: 1, sdk: 1 })
      await page.reload()
      await expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(requests).toEqual({ config: 1, sdk: 1 })
    }
  })
}

test('itinerary map dates, marker, line, timeline and navigation share the current trip', async ({ page }, testInfo) => {
  await mockTrip(page)
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  await openMobileMap(page, testInfo.project.name)
  const map = page.getByRole('region', { name: '行程地图' })
  await expect(page.getByRole('tab', { name: new RegExp(today), selected: true })).toBeVisible()
  await expect(map.getByLabel('地图日期')).toHaveCount(0)
  await expect(map.getByRole('button', { name: '1 测试景区 · 下一站' })).toBeVisible()
  await expect(map.getByRole('list', { name: '地图图例' })).toBeHidden()
  await map.locator('summary').filter({ hasText: '地图图例' }).click()
  await expect(map.getByRole('list', { name: '地图图例' })).toContainText('正在游览')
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
  await page.getByRole('tab', { name: new RegExp(yesterday) }).click()
  await expect(map.getByRole('button', { name: /1 前一日景区/ })).toBeVisible()
  await expect(map.getByRole('button', { name: '收起地图' })).toHaveAttribute('aria-expanded', 'true')
})

test('three dates and the first stop fit a narrow itinerary', async ({ page }, info) => {
  test.skip(info.project.name !== 'mobile', 'Checks the smallest phone layout')
  await page.setViewportSize({ width: 320, height: 667 })
  const tomorrow = new Date(Date.parse(today) + 86400000).toISOString().slice(0, 10)
  const title = '邢家锅贴老店（开封大梁门总店）'
  await mockTrip(page, { itineraryDays: [...days, { date: tomorrow, activities: [activity('last', title, 720, park, tomorrow)] }] })
  await page.goto('/trip/itinerary')
  const tabs = page.getByRole('tablist', { name: '行程日期' }).getByRole('tab')
  await expect(tabs).toHaveCount(3)
  for (const tab of await tabs.all()) await expect(tab).toBeInViewport({ ratio: 1 })
  const boxes = await tabs.evaluateAll((buttons) => buttons.map((button) => button.getBoundingClientRect().top))
  expect(new Set(boxes).size).toBe(1)
  await tabs.last().click()
  const stop = page.getByRole('heading', { name: title })
  await expect(stop).toBeInViewport({ ratio: 1 })
  const stopBox = (await stop.boundingBox())!
  expect(stopBox.y + stopBox.height)
    .toBeLessThan((await page.getByRole('navigation', { name: '主导航' }).boundingBox())!.y)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await expect(page.getByRole('button', { name: '展开地图' })).toHaveAttribute('aria-expanded', 'false')
})

test('map merges a shared origin and destination into one marker with both meanings', async ({ page }, testInfo) => {
  const sharedEndpoint = { ...day, end: { ...day.start, label: '测试终点' },
    activities: [row, ...Array.from({ length: 4 }, (_, index) => activity(`extra-${index}`, `测试站点 ${index + 2}`,
      650 + index * 60, { ...park, lon: 114.35 + index * 0.01 }))] }
  await mockTrip(page, { itineraryDays: [sharedEndpoint] })
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  await openMobileMap(page, testInfo.project.name)
  const map = page.getByRole('region', { name: '行程地图' })
  const canvas = map.getByLabel('行程站点')
  const boundary = canvas.locator('button.is-boundary')
  await expect(canvas.locator('button.v2-map-marker')).toHaveCount(6)
  await expect(boundary).toHaveCount(1)
  await expect(boundary).toHaveText('起 / 终')
  await boundary.click()
  const popup = map.getByRole('group', { name: '站点详情' })
  await expect(popup.getByRole('listitem')).toHaveText([/起点\s+测试起点/, /终点\s+测试终点/])
})

test('map fits all points before and after locating and when changing dates', async ({ page }, testInfo) => {
  const end = { ...day.start, lon: 114.3001, label: '附近终点' }
  const stay = { ...park, lon: 114.32, label: '测试住宿' }
  const withStay = { ...day, end, overnight: { place: stay, night_date: today, booked: false,
    kind: 'custom_location', booking: 'not_booked', quote: { known: false, unit: 'room_night' } } }
  await mockTrip(page, { itineraryDays: [days[0], withStay] })
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  await openMobileMap(page, testInfo.project.name)
  const map = page.getByRole('region', { name: '行程地图' })
  const canvas = map.getByLabel('行程站点')
  const dayPoints = [day.start, park, end, stay].map(({ lon, lat }) => [lon, lat])
  const locationPoint = [114.34, 34.82]
  const fitPoints = (...points: number[][]) => JSON.stringify(points.sort())

  await expect(canvas).toHaveAttribute('data-fit-points', fitPoints(...dayPoints))
  await expect(canvas).toHaveAttribute('data-fit-padding', '32,32,32,32')
  await map.getByRole('button', { name: '定位我的位置' }).click()
  await expect(canvas).toHaveAttribute('data-fit-points', fitPoints(...dayPoints, locationPoint))
  await expect(canvas).not.toHaveAttribute('data-center', /.+/)
  await page.getByRole('tab', { name: new RegExp(yesterday) }).click()
  await expect(canvas).toHaveAttribute('data-fit-points', fitPoints([park.lon, park.lat], locationPoint))
})

test('map location draws a textless dot and an accuracy circle and attaches position only to explicit progress', async ({ page }, testInfo) => {
  const { writes } = await mockTrip(page)
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  await page.getByRole('tab', { name: new RegExp(today) }).click()
  const station = page.locator('#activity-park')
  await station.getByRole('button', { name: '到达', exact: true }).click()
  await expect(station.getByTestId('progress-state')).toHaveText('已到达')
  expect(writes[0]).not.toHaveProperty('location')
  await openMobileMap(page, testInfo.project.name)
  await page.getByRole('button', { name: '定位我的位置' }).click()
  const map = page.getByRole('region', { name: '行程地图' })
  const dot = map.getByLabel('行程站点').getByRole('button', { name: '我的位置', exact: true })
  const popup = map.getByRole('group', { name: '定位详情' })
  await expect(dot).toBeVisible()
  await expect(dot).toHaveText('')
  await expect(map.getByLabel('地图图例')).toContainText('我的位置')
  await expect(popup).toBeHidden()
  await dot.hover()
  await expect(popup).toHaveText('我的位置')
  await map.getByRole('button', { name: '收起地图' }).hover()
  await expect(popup).toBeHidden()
  await dot.click()
  await map.getByRole('button', { name: '收起地图' }).hover()
  await expect(popup).toHaveText('我的位置')
  await expect(page.locator('[data-accuracy="200"]')).toHaveCount(1)
  expect((await navigation(page.getByTestId('transfer-row').getByRole('link'))).get('from')).toBe('114.34,34.82,我的位置')
  await station.getByRole('button', { name: '开始', exact: true }).click()
  await expect(station.getByTestId('progress-state')).toHaveText('进行中')
  expect(writes[1].location).toEqual({ lat: 34.82, lon: 114.34, coordinate_system: 'gcj02', label: '我的位置',
    accuracy_m: 200, obtained_at: expect.any(String) })
  expect(await page.evaluate(() => Object.values(localStorage).some((value) => value.includes('114.34')))).toBe(false)
})

for (const mode of ['denied', 'failed'] as const) {
  test(`map ${mode} leaves itinerary progress available`, async ({ page }, testInfo) => {
    const { writes } = await mockTrip(page)
    await mockAmap(page, mode)
    await page.goto('/trip/itinerary')
    await openMobileMap(page, testInfo.project.name)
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

test('a trip that started at its first stop still saves the place picked for the replan location card', async ({ page }) => {
  const { answers } = await mockTrip(page, { question: true, openStart: true })
  await mockAmap(page)
  await page.goto('/assistant')
  const card = page.getByTestId('assistant-question')
  await expect(card.getByText('从首个景点开始游玩')).toHaveCount(0)
  await card.getByRole('button', { name: '使用当前定位' }).click()
  await expect(card.getByRole('textbox', { name: /位置名称/ })).toHaveValue('定位附近地点')
  await card.getByRole('button', { name: '保存答案' }).click()
  await expect.poll(() => answers).toHaveLength(1)
  expect(answers[0]).toMatchObject({ answers: [{ state: 'value', value: { label: '定位附近地点' } }] })
})

test('itinerary and guide link to a pending candidate preview without showing its map', async ({ page }, testInfo) => {
  await mockTrip(page, { formal: false })
  await mockAmap(page)
  await page.goto('/trip/itinerary')
  const map = page.getByRole('region', { name: '行程地图' })
  const pending = page.getByRole('heading', { name: '你有一份方案还没确认' })
  const preview = page.getByRole('link', { name: '查看方案并确认' })
  await expect(pending).toBeVisible()
  await expect(preview).toHaveAttribute('href', '/trip/candidates/preview')
  await expect(map).toHaveCount(0)
  await page.getByRole('link', { name: '地图', exact: true }).click()
  await expect(page.getByRole('heading', { name: '此行地图' })).toBeVisible()
  await expect(pending).toBeVisible()
  await expect(map).toHaveCount(0)
  await preview.click()
  await expect(page).toHaveURL(/\/trip\/candidates\/preview$/)
  await expect(page.getByRole('heading', { name: '方案预览' })).toBeVisible()
  await openMobileMap(page, testInfo.project.name)
  await expect(map.getByRole('button', { name: /1 候选景区/ })).toBeVisible()
  await expect(page.locator('#activity-park')).toContainText('候选景区')
  await expect(page.getByRole('button', { name: '确认这个方案' })).toBeVisible()
})

test('itinerary and guide show the formal itinerary when a candidate also exists', async ({ page }) => {
  await mockTrip(page)
  await mockAmap(page)
  await page.goto('/guide')
  const map = page.getByRole('region', { name: '行程地图' })
  await expect(map.getByRole('button', { name: /1 测试景区/ })).toBeVisible()
  await map.getByLabel('地图日期').selectOption(yesterday)
  await expect(map.getByRole('button', { name: /1 前一日景区/ })).toBeVisible()
  await expect(page.getByRole('link', { name: '查看方案并确认' })).toHaveCount(0)
  await page.getByRole('link', { name: '查看行程时间轴' }).click()
  await page.getByRole('button', { name: '行程管理' }).click()
  await expect(page.getByText('当前正式版本', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: new RegExp(today) }).click()
  await expect(page.locator('#activity-park')).toContainText(park.label)
  await expect(page.getByRole('link', { name: '查看方案并确认' })).toHaveCount(0)
})

for (const { title, job, confirmable } of [
  { title: 'a running job', job: { status: 'solving', result_ref: null }, confirmable: true },
  { title: 'a completed job without a candidate', job: { status: 'succeeded', result_ref: {} }, confirmable: true },
  { title: 'a candidate the backend says cannot be confirmed',
    job: { status: 'succeeded', result_ref: { candidate_id: 'preview' } }, confirmable: false },
]) {
  test(`itinerary and guide link to the job for ${title}`, async ({ page }) => {
    await mockTrip(page, { formal: false, job, confirmable })
    await page.goto('/trip/itinerary')
    const taskLink = page.getByRole('link', { name: '继续查看方案任务', exact: true })
    await expect(taskLink).toHaveAttribute('href', '/trip/jobs/preview-job')
    await page.getByRole('link', { name: '地图', exact: true }).click()
    await expect(taskLink).toHaveAttribute('href', '/trip/jobs/preview-job')
    await expect(page.getByRole('region', { name: '行程地图' })).toHaveCount(0)
  })
}

test('itinerary and guide link to the basket before any planning job', async ({ page }) => {
  await mockTrip(page, { formal: false, job: null })
  await page.goto('/trip/itinerary')
  const basket = page.getByRole('link', { name: '去素材篮', exact: true })
  await expect(basket).toHaveAttribute('href', '/basket')
  await page.getByRole('link', { name: '地图', exact: true }).click()
  await expect(basket).toHaveAttribute('href', '/basket')
  await expect(page.getByRole('region', { name: '行程地图' })).toHaveCount(0)
})

test('detail maps use catalog coordinates or scoped Amap name search', async ({ page }) => {
  await mockTrip(page, { formal: false })
  await mockAmap(page)
  await page.goto('/item/place:park')
  const map = page.getByRole('region', { name: '地点地图' })
  await expect(map.locator('[data-marker-title="测试景区"]')).toHaveCount(1)
  const position = map.getByRole('link', { name: '高德位置' })
  const directions = map.getByRole('link', { name: '前往路线' })
  await expect(position).toHaveAttribute('href', /^https:\/\/uri\.amap\.com\/marker\?/)
  await expect(directions).toHaveAttribute('href', /^https:\/\/uri\.amap\.com\/navigation\?/)
  expect(Object.fromEntries(await navigation(position))).toEqual({ position: '114.31,34.81', name: '测试景区',
    coordinate: 'gaode', src: 'bianliangyouji', callnative: '1' })
  expect((await navigation(directions)).get('to')).toBe('114.31,34.81,测试景区')
  await page.goto('/item/vendor:shop')
  await expect(map.getByText('位置与入口以高德搜索结果为准')).toBeVisible()
  await expect(map.locator('[data-marker-title="测试门店"]')).toHaveCount(1)
  await expect(position).toHaveAttribute('href', /^https:\/\/uri\.amap\.com\/search\?/)
  const search = await navigation(position)
  expect(Object.fromEntries(search)).toEqual({ keyword: '测试门店', city: '开封' })
  const searchDirections = map.getByRole('link', { name: '在高德搜索路线' })
  await expect(searchDirections).toHaveAttribute('href', (await position.getAttribute('href'))!)
  await expect(directions).toHaveCount(0)
})

test('vendor detail uses its place coordinates without a catalog place or POI lookup', async ({ page }) => {
  await mockTrip(page, { formal: false })
  await mockAmap(page)
  const lookups: string[] = []
  page.on('request', (request) => {
    const path = decodeURIComponent(new URL(request.url()).pathname)
    if (path.startsWith('/api/v2/catalog/place:') || path === '/api/v2/providers/poi') lookups.push(path)
  })
  await page.goto('/item/vendor:located-shop')
  const map = page.getByRole('region', { name: '地点地图' })
  await expect(map.locator('[data-marker-title="已定位门店"]')).toHaveCount(1)
  expect((await navigation(map.getByRole('link', { name: '高德位置' }))).get('position')).toBe('114.35,34.79')
  expect((await navigation(map.getByRole('link', { name: '前往路线' }))).get('to')).toBe('114.35,34.79,已定位门店')
  await expect(map.getByText('位置与入口以高德搜索结果为准')).toHaveCount(0)
  expect(lookups).toEqual([])
})
