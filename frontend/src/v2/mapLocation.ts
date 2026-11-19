import { amapMarkerLink, gcjPoint, type MapPoint, type PlaceLocation } from './endpoint'

export const KAIFENG_CENTER: MapPoint = [114.307, 34.799]
export const LOCATION_MAX_AGE = 15 * 60 * 1000
export const LOCATION_ROUGH = '只取得粗略位置，请手动选择当前位置'
export const LOCATION_FAILED = '无法获取定位，可以手动选择当前位置'

export interface MapLocation extends PlaceLocation {
  lat: number
  lon: number
  label: '我的位置'
  accuracy_m: number | null
  obtained_at: string
  method: string
}

export function locationUsable(location: MapLocation | null, now = Date.now()): location is MapLocation {
  if (!location || !gcjPoint(location) || location.coordinate_system !== 'gcj02') return false
  const age = now - Date.parse(location.obtained_at)
  const accuracy = location.accuracy_m
  return age >= 0 && age < LOCATION_MAX_AGE && accuracy !== null && accuracy >= 0 && accuracy <= 200 &&
    !/ip/i.test(location.method)
}

const navigationModes: Record<string, string> = {
  walk: 'walk', taxi: 'car', drive: 'car', transit: 'bus', bike: 'ride',
}
const uriParams = { coordinate: 'gaode', src: 'bianliangyouji', callnative: '1' }

export function markerUrl(point: MapPoint, name: string) {
  return `${amapMarkerLink(point, name.replaceAll(',', '，'))}&${new URLSearchParams(uriParams)}`
}

export function navigationUrl(to: MapPoint, name: string, mode?: string | null, from?: MapLocation | null) {
  if (!gcjPoint({ lon: to[0], lat: to[1], coordinate_system: 'gcj02' })) return ''
  const params = new URLSearchParams({
    to: `${to[0]},${to[1]},${name.replaceAll(',', '，')}`, mode: navigationModes[mode || ''] || 'car',
    ...uriParams,
  })
  if (from && locationUsable(from)) params.set('from', `${from.lon},${from.lat},${from.label}`)
  return `https://uri.amap.com/navigation?${params}`
}

export function amapSearchUrl(name: string) {
  const params = new URLSearchParams({ keyword: name, city: '开封' })
  return `https://uri.amap.com/search?${params}`
}
