import type { FieldValue, Json } from './types'
import { localDate } from './utils'

export const REQUIRED_FIELDS = new Set([
  'dates',
  'day_windows',
  'start_point',
  'end_point',
  'party',
  'transport_modes',
])
export const VARIABLE_STRENGTH = new Set([
  'walking_limit',
  'spiciness',
  'dietary_exclusions',
  'budget',
  'session_preferences',
])
export const SOFT_FIELDS = new Set([
  'pace',
  'play_eat_focus',
  'taste_preferences',
  'crowd_preferences',
])
export const MEAL_SUGGESTIONS = {
  breakfast: { window: { start: '07:00', end: '09:00' }, stay_min: 30 },
  lunch: { window: { start: '11:30', end: '13:30' }, stay_min: 45 },
  dinner: { window: { start: '17:30', end: '19:30' }, stay_min: 45 },
}
export function defaultFields(): Record<string, FieldValue> {
  const defaults: Json = {
    dates: { start_date: localDate(), end_date: localDate() },
    day_windows: { default: { start: '09:00', end: '21:00' }, overrides: {} },
    start_point: { label: '', coordinate_system: 'unknown' },
    end_point: { label: '', coordinate_system: 'unknown' },
    party: { size: 2, breakdown: null },
    transport_modes: ['walk'],
    pace: 'balanced',
    walking_limit: { max_km: 3 },
    rest: { needed: false, windows: [] },
    play_eat_focus: 'balanced',
    spiciness: { max: 'mild' },
    taste_preferences: [],
    dietary_exclusions: [],
    meal_authorizations: { meals: [], snack_substitutions: [] },
    budget: {
      amount_minor: 10000,
      currency: 'CNY',
      per: 'group',
      period: 'trip',
      mode: 'total',
      categories: ['tickets', 'food', 'local_transport', 'lodging'],
    },
    crowd_preferences: { avoid_crowds: false, avoid_queues: false },
    visit_durations: {},
    entry_authorizations: [],
  }
  return Object.fromEntries(
    Object.entries(defaults).map(([field, value]) => [
      field,
      { state: 'unset', value, strength: null },
    ]),
  )
}
export function fieldChange(name: string, field: FieldValue): Json {
  return {
    field: name,
    state: field.state,
    value: field.state === 'value' ? field.value : null,
    strength:
      field.state === 'value' && VARIABLE_STRENGTH.has(name) ? field.strength || 'soft' : null,
    provenance: { channel: 'text' },
  }
}
export function dateRange(start: string, end: string): string[] {
  const first = new Date(`${start}T00:00:00Z`),
    last = new Date(`${end}T00:00:00Z`)
  const days = (last.getTime() - first.getTime()) / 86400000
  if (!Number.isInteger(days) || days < 0 || days > 2) return []
  return Array.from({ length: days + 1 }, (_, i) =>
    new Date(first.getTime() + i * 86400000).toISOString().slice(0, 10),
  )
}
