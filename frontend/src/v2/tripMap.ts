import type { Endpoint, PlanDay } from './types'
import type { MapPoint } from './endpoint'
import { minuteToClock } from './utils'

export const STATION_LABELS = {
  in_progress: '正在游览', next: '下一站', completed: '已完成', skipped: '已跳过', pending: '未开始',
}

export const BOUNDARY_LABELS: Record<string, string> = { start: '起点', end: '终点', stay: '住宿' }

export interface MapStop {
  id: string
  name: string
  badge: string
  state: keyof typeof STATION_LABELS | 'boundary'
  place?: Endpoint | null
  mode?: string | null
  time?: string
  activityId?: string
}

type LocatedStop = { stop: MapStop; point: MapPoint }
export type MapMarkerGroup = [LocatedStop, ...LocatedStop[]]

const earthRadiusMeters = 6_371_008.8
const radiansPerDegree = Math.PI / 180

function distanceMeters(first: MapPoint, second: MapPoint) {
  const latitudeDelta = (second[1] - first[1]) * radiansPerDegree
  const longitudeDelta = (second[0] - first[0]) * radiansPerDegree
  const haversine = Math.sin(latitudeDelta / 2) ** 2 + Math.sin(longitudeDelta / 2) ** 2 *
    Math.cos(first[1] * radiansPerDegree) * Math.cos(second[1] * radiansPerDegree)
  return 2 * earthRadiusMeters * Math.asin(Math.min(1, Math.sqrt(haversine)))
}

export function groupMapMarkers(stops: MapStop[], points: (MapPoint | null)[]): MapMarkerGroup[] {
  const groups: MapMarkerGroup[] = []
  for (const [index, stop] of stops.entries()) {
    const point = points[index]
    if (!point) continue
    const nearby = stop.state === 'boundary' && groups.find((group) => group[0].stop.state === 'boundary' &&
      group.every((member) => distanceMeters(member.point, point) < 30))
    if (nearby) nearby.push({ stop, point })
    else groups.push([{ stop, point }])
  }
  return groups
}

export function tripMapStops(day: PlanDay): MapStop[] {
  const activities = [...day.activities].sort((first, second) => first.start - second.start)
  const next = activities.find((row) => (row.progress?.state ?? 'pending') === 'pending')?.activity_id
  const transfers = new Map(day.transfers?.flatMap((leg) => leg ? [[leg.to_activity_id, leg.estimate?.mode] as const] : []))
  const stops: MapStop[] = activities.map((row, index) => {
    const state = row.progress?.state
    return {
      id: row.activity_id, name: row.title, badge: String(index + 1), place: row.place,
      time: `${minuteToClock(row.start)}–${minuteToClock(row.end)}`, activityId: row.activity_id,
      state: state === 'in_progress' || state === 'completed' || state === 'skipped' ? state
        : row.activity_id === next ? 'next' : 'pending',
      mode: transfers.get(row.activity_id),
    }
  })
  if (day.start) stops.unshift({ id: 'start', name: day.start.label, badge: '起', state: 'boundary', place: day.start })
  if (day.end) stops.push({ id: 'end', name: day.end.label, badge: '终', state: 'boundary', place: day.end, mode: transfers.get(null) })
  if (day.overnight) stops.push({ id: 'stay', name: day.overnight.place.label, badge: '住', state: 'boundary', place: day.overnight.place })
  return stops
}
