import type { FieldState, FieldValue, Json, Requirements } from './types'
import { localDate } from './utils'
import { endpointLocated } from './endpoint'

export const MEAL_MINUTES = [60, 75, 90] as const

export function isDiningItem(id?: string | null) {
  return !!id && (id.startsWith('food:') || id.startsWith('vendor:'))
}

export function groupDining(party?: Json | null) {
  // 学生已包含在年龄分组中。
  const ages = party?.breakdown
  const total = Number(ages?.adult || 0) + Number(ages?.child || 0) + Number(ages?.senior || 0)
  return (Number(party?.size) || total) >= 4
}

export const REQUIRED_FIELDS = new Set([
  'dates',
  'start_point',
  'end_point',
  'party',
])
export const UNLIMITED_LABELS: Record<string, string> = {
  meal_authorizations: '不用帮我安排吃饭',
  budget: '预算不限',
  start_point: '从首个景点开始游玩',
  end_point: '在最后一个景点结束',
}
// 不限和填写是两种并列的选法时（起点、终点），“填写”那一项的说法；其余字段的不限是一个勾选框。
export const CUSTOM_LABELS: Record<string, string> = {
  start_point: '自定义出发地点',
  end_point: '自定义结束地点',
}
export function isRequiredField(name: string) {
  return REQUIRED_FIELDS.has(name) || name === 'budget'
}
export function requirementDefaults(requirements: (Requirements & { default_values?: Record<string, Json> }) | null) {
  return requirements?.default_values ?? {}
}
export const VARIABLE_STRENGTH = new Set([
  'walking_limit',
  'spiciness',
  'dietary_exclusions',
  'budget',
  'session_preferences',
])
export const SOFT_FIELDS = new Set([
  'pace',
  'free_days',
  'play_eat_focus',
  'taste_preferences',
  'crowd_preferences',
])
export const MEAL_SUGGESTIONS = {
  breakfast: { window: { start: '07:00', end: '08:30' }, stay_min: 30 },
  lunch: { window: { start: '11:00', end: '13:30' }, stay_min: 60 },
  dinner: { window: { start: '17:00', end: '19:00' }, stay_min: 60 },
}
export const MEAL_LABELS: Record<string, string> = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐' }

export function mealDraft(day: string, name: keyof typeof MEAL_SUGGESTIONS, field: FieldValue) {
  const defaults = MEAL_SUGGESTIONS[name]
  const saved = field.state === 'value' ? field.value.meals.find((row: Json) => row.date === day && row.meal === name) : undefined
  const substitution = field.value?.snack_substitutions?.find((row: Json) => row.date === day && row.meal === name)
  return {
    date: day, meal: name, enabled: field.state !== 'value' || !!saved,
    window: { ...(saved?.window ?? defaults.window) }, stay_min: saved?.stay_min ?? defaults.stay_min,
    snack_item: substitution?.item_id || '', required: saved?.required === true,
  }
}

export function mealDraftValue(drafts: Json[]) {
  const selected = drafts.filter((meal) => meal.enabled)
  return {
    meals: selected.map(({ date, meal, window, stay_min, required }) =>
      ({ date, meal, window, stay_min, ...(required ? { required: true } : {}) })),
    snack_substitutions: selected.filter((meal) => meal.snack_item)
      .map(({ date, meal, snack_item }) => ({ date, meal, item_id: snack_item })),
  }
}
export function defaultFields(): Record<string, FieldValue> {
  const today = localDate()
  const defaults: Json = {
    dates: { start_date: today, end_date: today },
    day_windows: { default: { start: '', end: '' }, overrides: {} },
    start_point: { label: '', coordinate_system: 'unknown' },
    end_point: { label: '', coordinate_system: 'unknown' },
    party: { size: 2, breakdown: null },
    transport_modes: ['walk'],
    pace: 'balanced',
    free_days: [],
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

export function emptyFormFields(defaultValues: Record<string, Json> = {}): Record<string, FieldValue> {
  const fields = defaultFields()
  fields.party.value.size = ''
  fields.transport_modes.value = []
  fields.budget.value.amount_minor = ''
  fields.walking_limit.value.max_km = ''
  fields.pace.value = ''
  fields.play_eat_focus.value = ''
  fields.spiciness.value.max = ''
  for (const [name, value] of Object.entries(defaultValues)) {
    if (name !== 'dates' && fields[name]) fields[name].value = JSON.parse(JSON.stringify(value))
  }
  return fields
}

export function isPrefilledDates(field: FieldValue) {
  return field.state === 'unset' && draftState('dates', field.value) === 'value'
}

export function draftState(name: string, value: Json, unlimited = false): FieldState {
  if (unlimited && Object.hasOwn(UNLIMITED_LABELS, name)) return 'unlimited'
  switch (name) {
    case 'dates': return value.start_date && value.end_date ? 'value' : 'unset'
    case 'day_windows': return value.default.start && value.default.end ? 'value' : 'unset'
    case 'start_point':
    case 'end_point': return value.label?.trim() ? 'value' : 'unset'
    case 'party': return value.size === '' ? 'unset' : 'value'
    case 'budget': return value.amount_minor !== '' && value.categories.length ? 'value' : 'unset'
    case 'meal_authorizations': return 'value'
    case 'walking_limit': return value.max_km === '' ? 'unset' : 'value'
    case 'spiciness': return value.max ? 'value' : 'unset'
    case 'pace':
    case 'play_eat_focus': return value ? 'value' : 'unset'
    case 'visit_durations': return Object.keys(value).length ? 'value' : 'unset'
    case 'crowd_preferences': return value.avoid_crowds || value.avoid_queues ? 'value' : 'unset'
    default: return Array.isArray(value) && !value.length ? 'unset' : 'value'
  }
}

export function formFieldStatus(
  state: FieldState, required: boolean, expanded: boolean, valid: boolean, alwaysOpen = false,
) {
  if (state === 'unlimited') return required ? '不限' : '无偏好'
  if (state === 'value' && valid) return '已填写'
  const pending = required || (alwaysOpen ? state === 'value' : expanded)
  return pending ? '待填写' : '可不填'
}

function validWindow(window: Json) {
  return !!window.start && !!window.end && window.start < window.end
}

export function validFieldValue(name: string, value: Json): boolean {
  switch (name) {
    case 'dates': return !!dateRange(value.start_date, value.end_date).length
    case 'day_windows': return validWindow(value.default) && Object.values<Json>(value.overrides || {}).every(validWindow)
    case 'party': {
      if (!Number.isInteger(value.size) || value.size < 1 || value.size > 20) return false
      if (!value.breakdown) return true
      // 成人、儿童、老人按年龄分，加起来等于总人数；学生算在成人或儿童里。
      const [adult, child, senior, student] = ['adult', 'child', 'senior', 'student'].map((key) => value.breakdown[key] ?? 0)
      return [adult, child, senior, student].every((count) => Number.isInteger(count) && count >= 0) &&
        adult + child + senior === value.size && student <= adult + child
    }
    case 'budget': return value.amount_minor > 0 && !!value.per && !!value.period && !!value.mode
    case 'walking_limit': return value.max_km > 0
    case 'start_point':
    case 'end_point': return endpointLocated(value)
    case 'meal_authorizations': return value.meals.every((meal: Json) =>
      validWindow(meal.window) && Number.isInteger(meal.stay_min) && meal.stay_min > 0,
    )
    case 'rest': return !value.needed || value.windows.every((window: Json) =>
      validWindow(window) && Number.isInteger(window.duration_min) && window.duration_min > 0,
    )
    default: return true
  }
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
