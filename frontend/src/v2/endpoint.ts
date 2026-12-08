import type { CatalogItem, Endpoint } from './types'

export type MapPoint = [longitude: number, latitude: number]
export type PlaceLocation = { lon?: number | null; lat?: number | null; coordinate_system: string }
export type CatalogLocation = { longitude: number | null; latitude: number | null; coordinate_system: string; address: string | null }
export interface AmapPoi {
  name: string
  address: string | null
  poi_id: string
  type: string | null
  location: PlaceLocation | null
}
export type SearchResult =
  | { source: 'catalog'; id: string; label: string }
  | { source: 'amap_poi'; id: string; label: string; address: string | null; type: string | null; point: MapPoint }

export const emptyEndpoint = (): Endpoint => ({ label: '', coordinate_system: 'unknown' })

export function gcjPoint(location: PlaceLocation | null): MapPoint | null {
  const lon = location?.lon, lat = location?.lat
  return location?.coordinate_system?.trim().toLowerCase() === 'gcj02' &&
    typeof lon === 'number' && typeof lat === 'number' && Math.abs(lon) <= 180 && Math.abs(lat) <= 90
    ? [lon, lat] : null
}

export function hasMapCoordinates(location?: PlaceLocation | null): boolean {
  return !!(location && (gcjPoint(location) || (location.coordinate_system === 'wgs84' &&
    gcjPoint({ ...location, coordinate_system: 'gcj02' }))))
}

/** 起终点要有目录地点或坐标才能规划；对话里只说了名字的，还要在地图上选定。 */
export function endpointLocated(point?: { place_id?: string | null; lon?: number | null; lat?: number | null } | null): boolean {
  return !!point && (!!point.place_id || (typeof point.lon === 'number' && typeof point.lat === 'number'))
}

export function searchResults(query: string, places: CatalogItem[], pois: AmapPoi[]): SearchResult[] {
  const keyword = query.trim().toLowerCase()
  if (keyword.length < 2) return []
  const rank = (name: string) => name === keyword ? 0 : name.startsWith(keyword) ? 1 : 2
  const catalog: SearchResult[] = places
    .filter((place) => place.item_id.startsWith('place:') && place.title.toLowerCase().includes(keyword))
    .sort((first, second) => rank(first.title.toLowerCase()) - rank(second.title.toLowerCase()))
    .slice(0, 5)
    .map((place) => ({ source: 'catalog', id: place.item_id.slice(6), label: place.title }))
  const amap = pois.flatMap((poi): SearchResult[] => {
    const point = gcjPoint(poi.location)
    if (!point || !poi.poi_id.trim()) return []
    return [{ source: 'amap_poi', id: poi.poi_id, label: poi.name, point,
      address: typeof poi.address === 'string' ? poi.address : null, type: typeof poi.type === 'string' ? poi.type : null }]
  })
  return [...catalog, ...amap]
}

export function endpointFromResult(result: SearchResult): Endpoint {
  if (result.source === 'catalog') {
    return { place_id: result.id, label: result.label, source: 'catalog', coordinate_system: 'unknown' }
  }
  return { label: result.label, address: result.address, poi_id: result.id, lon: result.point[0], lat: result.point[1],
    coordinate_system: 'gcj02', source: 'amap_poi' }
}

export function endpointFromMap(point: MapPoint, label: string, address: string | null = null): Endpoint {
  return { label, address, lon: point[0], lat: point[1], coordinate_system: 'gcj02', source: 'map_pick' }
}

export function amapMarkerLink(point: MapPoint, label: string): string {
  return `https://uri.amap.com/marker?position=${point.join(',')}&name=${encodeURIComponent(label)}`
}
