import type { Endpoint, PlanDay } from './types'
import { minuteToClock } from './utils'

export const STATION_LABELS = {
  in_progress: '正在游览', next: '下一站', completed: '已完成', skipped: '已跳过', pending: '未开始',
}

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
  if (day.overnight) stops.push({ id: 'stay', name: day.overnight.place.label, badge: '宿', state: 'boundary', place: day.overnight.place })
  return stops
}
