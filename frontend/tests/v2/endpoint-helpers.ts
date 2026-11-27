import type { Locator, Page } from '@playwright/test'
import type { AmapPoi } from '../../src/v2/endpoint'

export const offlinePoi = (name: string, id: string, address: string, type: string): AmapPoi => ({
  name, poi_id: id, address, type, location: { lon: 114.35, lat: 34.8, coordinate_system: 'gcj02' },
})
export const station = offlinePoi('开封北站', 'test-station', '测试地址 · 开封北站', '火车站')
export const inn = offlinePoi('汴梁测试客栈', 'test-inn', 'F3 合成地址', '住宿服务')
export const home = offlinePoi('亲友家', 'test-home', '测试地址 · 亲友家', '住宅')

export async function mockEndpoints(page: Page, pois: AmapPoi[] = [], failed = false) {
  await page.route('**/api/v2/maps/config', (route) => route.fulfill({ json: {
    configured: false, version: '2.0', key: null, service_host: '/api/v2/maps/_AMapService', reason: '测试未配置',
  } }))
  await page.route(/\/api\/v2\/(trips\/[^/]+\/)?providers\/regeo\?/, (route) => route.fulfill({ json: {
    status: 'ok', data: { formatted_address: '测试地图地址', nearest_poi: { name: '测试新位置', poi_id: 'test-nearby' } },
  } }))
  await page.route(/\/api\/v2\/(trips\/[^/]+\/)?providers\/poi\?/, (route) => {
    if (failed) return route.fulfill({ status: 503, json: { detail: 'offline_test' } })
    const keyword = new URL(route.request().url()).searchParams.get('keywords') ?? ''
    const data = pois.filter((poi) => poi.name.includes(keyword))
    return route.fulfill({ json: { status: data.length ? 'ok' : 'empty', data: data.length ? data : null } })
  })
}

export async function selectEndpoint(card: Locator, prefix: string, place: string, source: '目录地点' | '高德地点') {
  await card.getByRole('combobox', { name: `搜索${prefix}`, exact: true }).fill(place)
  await card.getByRole('option', { name: `${place} ${source}`, exact: source === '目录地点' }).first().click()
}
