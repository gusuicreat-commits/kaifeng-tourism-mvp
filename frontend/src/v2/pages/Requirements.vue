<script setup lang="ts">
import { flyKite, kiteOrigin, type KiteOrigin } from '../effects'
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronDown } from 'lucide-vue-next'
import FieldCard from '../components/FieldCard.vue'
import MealWindowInputs from '../components/MealWindowInputs.vue'
import RequirementInputs from '../components/RequirementInputs.vue'
import EndpointInput from '../components/EndpointInput.vue'
import LodgingCard from '../components/LodgingCard.vue'
import TravelerNotes from '../components/TravelerNotes.vue'
import ExpenseEntry from '../components/ExpenseEntry.vue'
import { ApiError, errorMessage } from '../client'
import {
  dateRange,
  draftState,
  emptyFormFields,
  fieldChange,
  isPrefilledDates,
  isRequiredField,
  mealDraft,
  mealDraftValue,
  MEAL_LABELS as mealNames,
  MEAL_SUGGESTIONS,
  MEAL_MINUTES,
  groupDining,
  isDiningItem,
  requirementDefaults,
  UNLIMITED_LABELS,
  CUSTOM_LABELS,
  validFieldValue,
  VARIABLE_STRENGTH,
} from '../requirements'
import { travel } from '../store'
import { fieldLabel, localDate, requirementLink } from '../utils'
import { needsPartyBreakdown } from '../tripDetails'
import type { CatalogItem, FieldValue, Gap, Json } from '../types'
const router = useRouter(),
  route = useRoute()
const fields = reactive(emptyFormFields()),
  expanded = reactive(new Set<string>()),
  dirty = reactive(new Set<string>()),
  errors = ref<Record<string, string[]>>({})
const places = ref<CatalogItem[]>([]),
  reasons = ref<Json[]>([]),
  saving = ref(false),
  autoSaving = ref(false),
  autoSaved = ref(false)
const AUTO_SAVE_DELAY = 600
let autoSaveTimer: ReturnType<typeof setTimeout> | null = null
let inFlightSave: Promise<boolean> | null = null
let pendingAfterFlight = false
let unmounted = false
const rejectedPayloads = new Map<string, string>()
// 每项记下表单内容依据的是这一项的哪个版本，保存时一起发出；这一项在别处改过时后端拒收，不会用旧内容盖回去。
const bases = new Map<string, number>()
function serverRevision(name: string) {
  return travel.state.requirements?.fields[name]?.updated_revision ?? 0
}
function withBase(name: string, change: Json): Json {
  return { ...change, base_revision: bases.get(name) ?? serverRevision(name) }
}
// 只有点了“清空”才自动保存“未设置”；输入框暂时删空（如改预算金额）不算，免得重置预算基准。
const clearedByUser = new Set<string>()
// 行程已在别处确认时停下自动保存，改为等游客核对后手动保存。
const autoPaused = ref('')
const taste = ref(''),
  exclusions = ref(''),
  breakdown = ref(false)
const breakdownValues = reactive<Json>({ adult: 0, child: 0, senior: 0, student: 0 })
const mealDrafts = reactive<Record<string, Json>>({})
const requirements = computed(() => travel.state.requirements)
const defaultValues = computed(() => requirementDefaults(travel.state.requirements))
// Until the saved conditions arrive the form only shows defaults; editing then would be overwritten when they load.
const loaded = computed(() => !!travel.state.requirements)
onMounted(() => {
  if (!travel.state.trip)
    void travel.ensureTrip().catch((error) => { travel.state.error = error instanceof Error ? error.message : '行程暂时打不开' })
})
// set when newer saved conditions were loaded underneath this page's unsaved edits; cleared once they are saved
const keptEdits = ref(false)
const days = computed(() => fields.dates.state === 'value'
  ? dateRange(fields.dates.value.start_date, fields.dates.value.end_date) : [])
const datesSaved = computed(() => fields.dates.state === 'value' && !dirty.has('dates') &&
  travel.state.requirements?.fields.dates?.state === 'value' &&
  travel.state.requirements.fields.dates.value.start_date === fields.dates.value.start_date &&
  travel.state.requirements.fields.dates.value.end_date === fields.dates.value.end_date)
const datesValid = computed(() => fields.dates.state === 'value' && !startPassed.value && days.value.length > 1)
const datesActionable = computed(() => datesSaved.value || (!hasItinerary.value && datesValid.value))
const partyNeeded = computed(() => !travel.state.requirements?.fields.party?.value?.breakdown &&
  needsPartyBreakdown(travel.state.candidate, travel.state.job, travel.state.itinerary))
const outdatedWindows = computed(() =>
  Object.keys(fields.day_windows.value.overrides).filter((day) => !days.value.includes(day)),
)
const outdatedMeals = computed(() =>
  Object.values(mealDrafts).filter((meal) => meal.enabled && !days.value.includes(meal.date)),
)
const groupMeal = computed(() => groupDining({
  size: fields.party.value.size, breakdown: breakdown.value ? breakdownValues : null,
}))
const durationTargets = computed(() =>
  (travel.state.snapshot?.entries || []).filter((entry) => entry.item_type !== 'program'),
)
const snackTargets = computed(() =>
  (travel.state.snapshot?.entries || []).filter((entry) => entry.interest_group === 'eat'),
)
const entryGaps = computed<Gap[]>(() =>
  travel.state.job?.is_current_input
    ? (travel.state.job.result_ref?.needs || []).filter(
        (gap) => gap.field === 'entry_authorizations',
      )
    : [],
)
const names = computed(() =>
  Object.keys(fields).filter(
    (name) =>
      name !== 'entry_authorizations' || entryGaps.value.length || fields[name].state !== 'unset' || expanded.has(name),
  ),
)
const BASIC_FIELDS = ['entry_authorizations', 'dates', 'party', 'start_point', 'end_point', 'budget']
const ARRANGED_FIELDS = ['day_windows', 'meal_authorizations', 'transport_modes', 'free_days']
const MORE_FIELDS = ['pace', 'rest', 'walking_limit', 'play_eat_focus', 'visit_durations', 'spiciness',
  'taste_preferences', 'dietary_exclusions', 'crowd_preferences']
const CHECKLIST_FIELDS = new Set(['free_days', 'entry_authorizations'])
const ALWAYS_OPEN = new Set(['free_days', 'transport_modes', 'meal_authorizations'])
const NUMERALS = ['壹', '贰', '叁', '肆']
const moreOpen = ref(false),
  moreOrder = ref<string[]>([...MORE_FIELDS]),
  showEndEditor = ref(false)
const moreSetCount = computed(() => MORE_FIELDS.filter((name) => fields[name].state !== 'unset').length)
const sections = computed(() => {
  const list = [
    { id: 'basics', title: '这趟怎么走', hint: '这几项填好，就能生成方案', fields: BASIC_FIELDS },
    { id: 'arranged', title: '已经帮你安排好的', hint: '按默认安排就能出发，需要时再调整', fields: ARRANGED_FIELDS },
    ...(days.value.length > 1 ? [{ id: 'lodging', title: '住宿', hint: '可以留空，生成方案时会帮你查酒店', fields: [] }] : []),
    { id: 'more', title: '更多偏好', hint: '都可以不填', fields: moreOrder.value },
  ]
  return list.map((section, index) => ({ ...section, numeral: NUMERALS[index] }))
})
function shortDate(day: string) {
  const [, month, date] = day.split('-').map(Number)
  const weekday = '日一二三四五六'[new Date(`${day}T00:00:00`).getDay()]
  return `${month}月${date}日 周${weekday}`
}
const tripSummary = computed(() => {
  const parts: string[] = []
  if (days.value.length) {
    const first = shortDate(days.value[0]).split(' ')[0]
    const last = shortDate(days.value[days.value.length - 1]).split(' ')[0]
    parts.push(days.value.length > 1 ? `${first} – ${last} · ${days.value.length} 天` : `${first} · 1 天`)
  }
  if (fields.party.value.size) parts.push(`${fields.party.value.size} 人同行`)
  if (fields.start_point.state === 'value' && fields.start_point.value.label) parts.push(`${fields.start_point.value.label}出发`)
  return parts
})
const startPassed = computed(() => fields.dates.state === 'value' && !travel.state.trip?.current_itinerary_version_id &&
  !!fields.dates.value.start_date && fields.dates.value.start_date < localDate())
const dayWindowSummary = computed(() => {
  const window = fields.day_windows.value.default
  const base = window.start && window.end ? `每天 ${window.start} – ${window.end}` : '每天按默认时间安排'
  const count = Object.keys(fields.day_windows.value.overrides).length
  return count ? `${base}，另有 ${count} 天单独设置` : base
})
function samePoint(a?: Json | null, b?: Json | null) {
  return !!a?.label && a.label === b?.label && (a.place_id ?? null) === (b?.place_id ?? null) &&
    (a.lon ?? null) === (b?.lon ?? null) && (a.lat ?? null) === (b?.lat ?? null)
}
const endSameAsStart = computed(() => fields.start_point.state === 'value' && fields.end_point.state === 'value' &&
  samePoint(fields.start_point.value, fields.end_point.value))
const hasItinerary = computed(() => !!travel.state.trip?.current_itinerary_version_id)
const missing = computed(() => requirements.value?.missing_key_requirements || [])
const needsInterests = computed(() => !hasItinerary.value && !!travel.state.trip?.needs_interest_confirmation)
const INTERESTS_PENDING = '条件已存好，还要先确认这次的兴趣'
// 快捷预设只影响显示和保存按钮，自动保存和离页补存始终读取真实草稿。
const pendingPreset = ref<{ itemId: string; minutes: number; savedMinutes?: number } | null>(null)
const unsavedCount = computed(() => dirty.size + (pendingPreset.value && !dirty.has('visit_durations') ? 1 : 0))
const barStatus = computed(() => {
  if (!loaded.value) return '正在读取已保存的条件…'
  if (autoSaving.value) return '正在自动保存…'
  if (unsavedCount.value && (autoPaused.value || manualNote.value))
    return `有 ${unsavedCount.value} 项修改还没保存：${autoPaused.value || manualNote.value}`
  if (unsavedCount.value) return `有 ${unsavedCount.value} 项修改还没保存${keptEdits.value ? '（别处的更新已载入，你的修改已保留）' : ''}`
  if (startPassed.value) return '开始日期已经过去，请先改日期'
  if (missing.value.length) return `${autoSaved.value ? '已自动保存 · ' : ''}还缺：${missing.value.map(fieldLabel).join('、')}`
  if (hasItinerary.value) return '条件已保存'
  // 素材篮改过、兴趣还没确认时，生成会被退回；不能说“条件已齐”
  if (needsInterests.value) return INTERESTS_PENDING
  return autoSaved.value ? '已自动保存，可以生成方案' : '条件已齐，可以生成方案'
})
// keepEdits: the saved conditions changed (elsewhere, or as a side effect of this page's own save) while this page
// had unsaved edits. Load the new values and put the user's own edits back on top, except for a field that was
// changed elsewhere since the edit began: that one shows the newest content instead of overwriting it later.
function hydrate(keepEdits = false, announce = keepEdits): string[] {
  const editing = keepEdits ? [...dirty].filter((name) => !(name === 'dates' && isPrefilledDates(fields.dates))) : []
  // 按天的设置照着当时的日期生成：别处改了日期，它们也不再是照着最新内容改的。
  const datesMoved = (bases.get('dates') ?? serverRevision('dates')) !== serverRevision('dates')
  const overtaken = editing.filter((name) => (bases.get(name) ?? serverRevision(name)) !== serverRevision(name) ||
    (datesMoved && dependsOnDates(name)))
  const kept = editing.filter((name) => !overtaken.includes(name))
    .map((name) => [name, JSON.parse(JSON.stringify(fields[name]))] as const)
  const drafts = { taste: taste.value, exclusions: exclusions.value, breakdown: breakdown.value,
    breakdownValues: { ...breakdownValues }, meals: JSON.parse(JSON.stringify(mealDrafts)) }
  const defaults = emptyFormFields(defaultValues.value)
  if (!keepEdits) expanded.clear()
  for (const name of Object.keys(defaults)) {
    const saved = travel.state.requirements?.fields[name]
    fields[name] = saved
      ? {
          ...JSON.parse(JSON.stringify(saved)),
          value:
            saved.state === 'value'
              ? JSON.parse(JSON.stringify(saved.value))
              : defaults[name].value,
        }
      : defaults[name]
    if (saved?.state === 'value' && !isRequiredField(name)) expanded.add(name)
  }
  taste.value = fields.taste_preferences.value.join('、')
  exclusions.value = fields.dietary_exclusions.value.map((v: Json) => v.text).join('、')
  breakdown.value = !!fields.party.value.breakdown
  Object.assign(
    breakdownValues,
    { adult: 0, child: 0, senior: 0, student: 0 },
    fields.party.value.breakdown || {},
  )
  for (const key of Object.keys(mealDrafts)) delete mealDrafts[key]
  for (const meal of fields.meal_authorizations.value.meals) {
    mealDrafts[`${meal.date}:${meal.meal}`] = mealDraft(meal.date, meal.meal, fields.meal_authorizations)
  }
  dirty.clear()
  for (const name of Object.keys(defaults)) bases.set(name, serverRevision(name))
  if (isPrefilledDates(fields.dates)) dirty.add('dates')
  for (const [name, field] of kept) {
    fields[name] = field
    dirty.add(name)
    if (name === 'taste_preferences') taste.value = drafts.taste
    if (name === 'dietary_exclusions') exclusions.value = drafts.exclusions
    if (name === 'party') { breakdown.value = drafts.breakdown; Object.assign(breakdownValues, drafts.breakdownValues) }
    if (name === 'meal_authorizations') Object.assign(mealDrafts, drafts.meals)
  }
  for (const name of overtaken) {
    delete errors.value[name]
    rejectedPayloads.delete(name)
    clearedByUser.delete(name)
  }
  if (overtaken.length)
    travel.state.notice = `${overtaken.map(fieldLabel).join('、')}刚在别处改过，已换成最新内容；需要的话请再改一次`
  const preset = pendingPreset.value
  if (preset && route.query.duration_trip_id === travel.state.trip?.trip_id &&
      savedDuration(preset.itemId) !== preset.savedMinutes) {
    discardPreset()
    travel.state.notice = '这家店的用餐时长已在别处改过，已显示最新值，请重新选择'
  }
  if (announce) keptEdits.value = kept.length > 0
  if (!keepEdits) {
    showEndEditor.value = false
    moreOrder.value = [...MORE_FIELDS].sort((a, b) =>
      Number(fields[b].state !== 'unset') - Number(fields[a].state !== 'unset'))
  }
  ensureMeals()
  return overtaken
}
function ensureMeals() {
  if (fields.meal_authorizations.state === 'unset') {
    for (const [key, meal] of Object.entries(mealDrafts)) {
      if (!days.value.includes(meal.date)) delete mealDrafts[key]
    }
  }
  for (const day of days.value)
    for (const meal of Object.keys(MEAL_SUGGESTIONS) as Array<keyof typeof MEAL_SUGGESTIONS>) {
      const key = `${day}:${meal}`
      mealDrafts[key] ??= mealDraft(day, meal, fields.meal_authorizations)
    }
}
watch(
  () => `${travel.state.trip?.trip_id}:${travel.state.requirements?.revision}`,
  (now, before) => {
    const sameTrip = !!before && now.split(':')[0] === before.split(':')[0] && !before.endsWith(':undefined')
    if (!saving.value) hydrate(sameTrip)
  },
  { immediate: true },
)
// 改日期时不动已勾选的自由活动日，只显示和保存落在新日期里的；日期改回来，原来的勾选还在。
watch(days, ensureMeals)
const adjustedItem = computed(() => route.hash === '#visit_durations' && typeof route.query.duration_item === 'string'
  ? route.query.duration_item : null)
const suggestedMinutes = computed(() => {
  const minutes = Number(route.query.duration_minutes)
  return Number.isInteger(minutes) && minutes >= 10 && minutes <= 600 ? minutes : ''
})
function savedDuration(itemId: string): number | undefined {
  return travel.state.requirements?.fields.visit_durations?.value?.[itemId]?.minutes
}
function discardPreset() {
  pendingPreset.value = null
  const query = { ...route.query }
  delete query.duration_preset
  delete query.duration_minutes
  delete query.duration_trip_id
  delete query.duration_base
  void router.replace({ query, hash: route.hash })
}
function chooseDuration(itemId: string, minutes: number | '') {
  if (pendingPreset.value?.itemId === itemId) discardPreset()
  fields.visit_durations.value[itemId] = { minutes }
  edit('visit_durations')
}
function displayedDuration(itemId: string) {
  if (pendingPreset.value?.itemId === itemId) return pendingPreset.value.minutes
  return fields.visit_durations.value[itemId]?.minutes ?? (itemId === adjustedItem.value && route.query.duration_preset == null ? suggestedMinutes.value : '')
}
// 只在目标首次就绪或链接变化时应用，刷新条件不能覆盖之后的手动修改。
const durationTargetReady = computed(() => loaded.value && durationTargets.value.some(target => target.item_id === adjustedItem.value))
watch([adjustedItem, suggestedMinutes, durationTargetReady, () => route.query.duration_preset,
  () => route.query.duration_trip_id, () => travel.state.trip?.trip_id],
([itemId, minutes, ready, preset, sourceTrip, tripId]) => {
  pendingPreset.value = null
  if (preset !== '1' || !tripId) return
  if (sourceTrip !== tripId) return discardPreset()
  if (!ready) return
  if (!itemId || !minutes || !isDiningItem(itemId) || dirty.has('visit_durations') ||
      !MEAL_MINUTES.some(value => value === minutes)) return discardPreset()
  const savedMinutes = savedDuration(itemId)
  if (savedMinutes === minutes) return discardPreset()
  if (String(savedMinutes ?? 'none') !== route.query.duration_base) {
    discardPreset()
    travel.state.notice = '这家店的用餐时长已在别处改过，已显示最新值，请重新选择'
    return
  }
  pendingPreset.value = { itemId, minutes, savedMinutes }
}, { immediate: true })

async function focusField(name: string, itemId: string | null = null): Promise<boolean> {
  if (itemId || Object.hasOwn(defaultValues.value, name)) expanded.add(name)
  if (MORE_FIELDS.includes(name)) moreOpen.value = true
  if (name === 'end_point') showEndEditor.value = true
  await nextTick()
  if (typeof document === 'undefined') return false
  const card = document.getElementById(name)
  if (!card) return false
  card.scrollIntoView({ block: 'start' })
  const itemInput = itemId && [...card.querySelectorAll<HTMLInputElement>('[data-duration-item]')]
    .find((input) => input.dataset.durationItem === itemId)
  const control = itemInput || card.querySelector<HTMLElement>(
    'input:not(:disabled), select:not(:disabled), textarea:not(:disabled)',
  ) || card.querySelector<HTMLElement>('button:not(:disabled)')
  const target = control || card
  target.focus({ preventScroll: true })
  return !!control
}
// 同一个锚点只聚焦一次：自动保存后条件版本变了，也不把光标拉回来。
let focusedAnchor = ''
watch([() => route.hash, adjustedItem, () => travel.state.requirements?.revision, durationTargets], ([hash, itemId]) => {
  const anchor = `${hash}|${itemId || ''}`
  if (anchor !== focusedAnchor) focusedAnchor = ''
  if (hash && !focusedAnchor && (!itemId || durationTargets.value.some((target) => target.item_id === itemId)))
    void focusField(hash.slice(1), itemId).then((done) => { if (done) focusedAnchor = anchor })
}, { immediate: true })

function splitEntries(text: string) {
  return text.split(/[、,，]/).map((entry) => entry.trim()).filter(Boolean)
}
function draftValue(name: string): Json {
  const value = fields[name].value
  switch (name) {
    case 'party': return { ...value, breakdown: breakdown.value ? { ...breakdownValues } : null }
    case 'taste_preferences': return splitEntries(taste.value)
    case 'dietary_exclusions': return splitEntries(exclusions.value).map((text) => ({ text }))
    case 'visit_durations': return Object.fromEntries(Object.entries(value).filter(
      ([, duration]) => (duration as Json).minutes !== '' && (duration as Json).minutes !== null,
    ))
    case 'meal_authorizations': return mealDraftValue(Object.values(mealDrafts))
    case 'free_days': return days.value.length ? value.filter((day: string) => days.value.includes(day)) : value
    default: return value
  }
}
function validDraft(name: string) {
  if (errors.value[name]?.length) return false
  if (fields[name].state !== 'value') return true
  // 对话里只记下名字的起终点也要显示待填写，不等用户先动它
  if (name === 'start_point' || name === 'end_point') return validFieldValue(name, fields[name].value)
  if (!dirty.has(name)) return true
  const value = draftValue(name)
  switch (name) {
    case 'visit_durations': return Object.values(value).every((duration) => {
      const minutes = (duration as Json).minutes
      return Number.isInteger(minutes) && minutes >= 10 && minutes <= 600
    })
    default: return validFieldValue(name, value)
  }
}
function edit(name: string) {
  if (UNLIMITED_LABELS[name] && fields[name].state === 'unlimited') return
  fields[name].state = draftState(name, draftValue(name))
  delete errors.value[name]
  rejectedPayloads.delete(name)
  clearedByUser.delete(name)
  // 勾选项取消到一个不剩（自由活动日、入园同意）是游客明确的选择，和点“清空”一样自动保存；
  // 输入框暂时删空不算。
  if (CHECKLIST_FIELDS.has(name) && fields[name].state === 'unset') clearedByUser.add(name)
  dirty.add(name)
  scheduleAutoSave()
}
function matchesEntryAuthorization(entry: Json, gap: Gap) {
  return entry.place_id === gap.place_id && entry.date === gap.date && entry.for_item_id === gap.for_item_id
}
function toggleEntryAuthorization(gap: Gap, checked: boolean) {
  const field = fields.entry_authorizations
  if (checked) {
    field.value.push({ place_id: gap.place_id, date: gap.date, for_item_id: gap.for_item_id })
  } else {
    field.value = field.value.filter((entry: Json) => !matchesEntryAuthorization(entry, gap))
  }
  edit('entry_authorizations')
}
function removeOutdatedMeals() {
  for (const meal of outdatedMeals.value) meal.enabled = false
  edit('meal_authorizations')
}
function removeOutdatedWindows() {
  for (const day of outdatedWindows.value) delete fields.day_windows.value.overrides[day]
  edit('day_windows')
}
// 第一天到得晚：只改第一天的开始时间，和“分别调整每天的时间”里的第一天是同一项；改回和每天一样就不再单独设置。
// 对话里说过、等日期定下才生效的那天时段（如“晚上自己安排”）也算第一天现有的时间，改开始时不丢它的结束。
const firstDayWindow = computed(() => {
  const windows = fields.day_windows.value, first = days.value[0]
  return windows.overrides[first] ?? requirements.value?.pending_free_periods?.find((entry) => entry.date === first)?.window ??
    windows.default
})
function setFirstDayStart(start: string) {
  if (!start || start === firstDayWindow.value.start) return
  const windows = fields.day_windows.value, first = days.value[0]
  const end = firstDayWindow.value.end
  if (start === windows.default.start && end === windows.default.end) delete windows.overrides[first]
  else windows.overrides[first] = { start, end }
  edit('day_windows')
}
function removePendingPeriod(day: string) {
  return travel.run(() => travel.saveRequirements([], [day]))
}
function toggleUnlimited(name: string, checked: boolean) {
  fields[name].state = draftState(name, draftValue(name), checked)
  delete errors.value[name]
  rejectedPayloads.delete(name)
  clearedByUser.delete(name)
  dirty.add(name)
  scheduleAutoSave()
}
function clearField(name: string) {
  if (name === 'visit_durations' && pendingPreset.value) discardPreset()
  fields[name] = emptyFormFields(defaultValues.value)[name]
  if (name === 'dates') fields.dates.value = { start_date: '', end_date: '' }
  if (name === 'free_days') fields.free_days.state = 'unlimited'
  expanded.delete(name)
  delete errors.value[name]
  rejectedPayloads.delete(name)
  clearedByUser.add(name)
  if (name === 'party') {
    breakdown.value = false
    Object.assign(breakdownValues, { adult: 0, child: 0, senior: 0, student: 0 })
  }
  if (name === 'taste_preferences') taste.value = ''
  if (name === 'dietary_exclusions') exclusions.value = ''
  if (name === 'meal_authorizations') {
    for (const key of Object.keys(mealDrafts)) delete mealDrafts[key]
    ensureMeals()
  }
  dirty.add(name)
  scheduleAutoSave()
}
function setStrength(name: string, strength: string) {
  fields[name].strength = strength as 'hard' | 'soft'
  edit(name)
}
function prepareFieldChange(name: string) {
  const field: FieldValue = { ...fields[name] }
  if (name === 'dates' && isPrefilledDates(field)) field.state = 'value'
  if (field.state === 'value') field.value = draftValue(name)
  if (name === 'free_days' && field.state === 'value' && !field.value.length) field.state = 'unset'
  let error: string | null = null
  if (name === 'dates' && field.state === 'value') {
    if (field.value.start_date < localDate()) error = '开始日期不能早于今天'
    else if (!validFieldValue(name, field.value)) error = '请选择连续 1–3 天'
  }
  return { field, change: JSON.parse(JSON.stringify(fieldChange(name, field))) as Json, error }
}
function isAutoSaveable(name: string) {
  if (!dirty.has(name)) return false
  if (name === 'dates' && Boolean(fields.dates.value.start_date) !== Boolean(fields.dates.value.end_date)) {
    return false
  }
  // 页面自动带出的日期游客还没选定，不自动保存（点保存或“查询酒店”才算选定），免得一打开页面就把日期定成今天。
  if (name === 'dates' && isPrefilledDates(fields.dates)) return false
  if (waitsForDates(name)) return false
  const { field, change, error } = prepareFieldChange(name)
  if (error) return false
  if (field.state === 'unset' && !clearedByUser.has(name)) return false
  if (name === 'dates' && field.state === 'value' && datesNeedReview(field.value)) return false
  // 剩余预算每次保存都会重定费用基准，输入中途的金额不能自动存，等游客点保存。
  if (name === 'budget' && remainingBudget()) return false
  if (name === 'visit_durations' && clearingDuration()) return false
  if (field.state === 'value') {
    if (name === 'visit_durations') {
      const valid = Object.values(field.value).every((duration) => {
        const minutes = (duration as Json).minutes
        return Number.isInteger(minutes) && minutes >= 10 && minutes <= 600
      })
      if (!valid) return false
    } else if (!validFieldValue(name, field.value)) {
      return false
    }
  }
  return rejectedPayloads.get(name) !== JSON.stringify(change)
}
// 改日期会删掉已指定到其他日子的地点或已选的自由活动日，或会处理对话里记下的待生效时段：
// 不自动保存，等游客核对后点保存（后端对自动保存也按同样的规则退回）。
function datesNeedReview(dates: Json) {
  const saved = travel.state.requirements
  if (saved?.pending_free_periods?.length) return true
  const outside = (day: string) => day < dates.start_date || day > dates.end_date
  const assignments = saved?.fields.day_assignments, freeDays = saved?.fields.free_days
  return (assignments?.state === 'value' && Object.values<string>(assignments.value || {}).some(outside)) ||
    (freeDays?.state === 'value' && (freeDays.value || []).some(outside))
}
// 按天的设置（自由活动日、各天餐次、单独某天的时间）照着表单里的日期生成；日期还不能自动保存时，
// 它们也不单独存，免得按没存的日期把已存日期里的那几天改掉，等日期保存时一起存。
function dependsOnDates(name: string) {
  return name === 'free_days' || name === 'meal_authorizations' ||
    (name === 'day_windows' && Object.keys(fields.day_windows.value.overrides || {}).length > 0)
}
function waitsForDates(name: string) {
  return dependsOnDates(name) && dirty.has('dates') && !isAutoSaveable('dates')
}
// 清空已保存的停留时长多半是要重填；自动保存不删它，点保存才恢复系统估计。
function clearingDuration() {
  const saved = travel.state.requirements?.fields.visit_durations
  return saved?.state === 'value' && Object.keys(saved.value || {}).some((item) => {
    const minutes = fields.visit_durations.value[item]?.minutes
    return minutes === '' || minutes === null || minutes === undefined
  })
}
function remainingBudget() {
  return fields.budget.value?.mode === 'remaining' || travel.state.requirements?.fields.budget?.value?.mode === 'remaining'
}
const manualNote = computed(() => {
  if (dirty.has('dates') && fields.dates.state === 'value' && !isPrefilledDates(fields.dates) &&
    datesNeedReview(fields.dates.value)) return '改日期会影响排到某天的地点、自由活动日或记下的时段，核对后点保存'
  if ([...dirty].some(waitsForDates))
    return isPrefilledDates(fields.dates) ? '选定日期后，按天的设置会一起保存' : '日期保存后，按天的设置会一起保存'
  if (dirty.has('budget') && remainingBudget()) return '剩余预算点保存后才生效'
  if (pendingPreset.value) return '点保存后采用新的用餐时长'
  if (dirty.has('visit_durations') && clearingDuration()) return '清空的停留时长点保存后才改回系统估计'
  return ''
})
function clearAutoSaveTimer() {
  if (autoSaveTimer !== null) {
    clearTimeout(autoSaveTimer)
    autoSaveTimer = null
  }
}
function scheduleAutoSave(delay = AUTO_SAVE_DELAY) {
  autoSaved.value = false
  if (unmounted || !loaded.value || hasItinerary.value || autoPaused.value) return
  if (saving.value) {
    pendingAfterFlight = true
    return
  }
  clearAutoSaveTimer()
  if (![...dirty].some(isAutoSaveable)) return
  autoSaveTimer = setTimeout(() => {
    autoSaveTimer = null
    void flushAutoSave()
  }, delay)
}
async function flushAutoSave() {
  if (unmounted || !loaded.value || hasItinerary.value || autoPaused.value) return
  if (travel.state.busy || saving.value) {
    scheduleAutoSave(300)
    return
  }
  await commitSave({ auto: true })
}
// 返回 false 表示这次保存撞上了别处的更新（页面已换上最新内容），调用方不要接着按它往下走。
async function commitSave({ auto = false, fieldsOnly = null as string[] | null } = {}): Promise<boolean> {
  if (!auto) {
    clearAutoSaveTimer()
    autoPaused.value = ''
  }
  const awaitedInFlight = !!inFlightSave
  let inFlightConflicted = false
  if (inFlightSave) {
    if (auto && !fieldsOnly) {
      pendingAfterFlight = true
      return true
    }
    // 在途的自动保存撞上别处的更新时，页面已换上最新内容，这次也算撞上了。
    inFlightConflicted = !(await inFlightSave)
  }
  if (!auto) {
    reasons.value = []
    errors.value = {}
  }
  const namesToSave = [...dirty].filter((name) => {
    if (fieldsOnly && !fieldsOnly.includes(name)) return false
    return auto ? isAutoSaveable(name) : true
  })
  // 存日期时，落到新日期外的自由活动日一起去掉（只有手动保存会走到这里，自动保存遇到这种日期会停下）。
  const savedFree = travel.state.requirements?.fields.free_days
  if (namesToSave.includes('dates') && !namesToSave.includes('free_days') && days.value.length &&
    savedFree?.state === 'value' && savedFree.value.some((day: string) => !days.value.includes(day))) {
    dirty.add('free_days')
    namesToSave.push('free_days')
  }
  const changes: Json[] = []
  const sentPayloads = new Map<string, string>()
  for (const name of namesToSave) {
    const { change, error } = prepareFieldChange(name)
    if (error) {
      if (!auto) errors.value[name] = [error]
      continue
    }
    changes.push(withBase(name, change))
    sentPayloads.set(name, JSON.stringify(change))
  }
  if (!changes.length) {
    if (!auto && !fieldsOnly && !dirty.size && !inFlightConflicted) {
      travel.state.notice = awaitedInFlight && !Object.keys(errors.value).length
        ? '出行条件已保存'
        : '没有未保存的条件'
    }
    return !inFlightConflicted
  }
  saving.value = true
  if (auto) autoSaving.value = true
  const sentRevision = travel.state.requirements?.revision
  let conflicted = false
  const task = (async () => {
    try {
      const result = await travel.saveRequirements(changes, [], { quiet: auto, autosave: auto })
      // 后端存下时又改了内容的项（如把记下的自由时段合进了每天时间）由后端列出。
      const adjusted: string[] = result.adjusted_fields || []
      for (const applied of result.applied as Json[]) {
        const sentPayload = sentPayloads.get(applied.field)
        if (!sentPayload) continue
        const currentPayload = JSON.stringify(prepareFieldChange(applied.field).change)
        rejectedPayloads.delete(applied.field)
        delete errors.value[applied.field]
        // 照发出的内容存下的，就是这一项的新依据，保存途中又改的下次按它继续存。后端改过内容的，
        // 途中又改的草稿不是照着它改的：依据不更新，下面换成最新内容。
        if (!adjusted.includes(applied.field)) bases.set(applied.field, applied.updated_revision)
        if (currentPayload === sentPayload) {
          dirty.delete(applied.field)
          bases.set(applied.field, applied.updated_revision)
          // 表单换成后端实际存下的状态和内容：例如存日期时去掉了日期外的自由活动日，表单里藏着的旧勾选不能留着再被写回。
          if (applied.state === 'value') fields[applied.field].value = JSON.parse(JSON.stringify(applied.value))
          else if (applied.field === 'free_days') fields.free_days.value = []
          if (applied.field === 'dates' && isPrefilledDates(fields.dates)) fields.dates.state = 'value'
          if (fields[applied.field].state === 'unset' && Object.hasOwn(defaultValues.value, applied.field))
            fields[applied.field] = emptyFormFields(defaultValues.value)[applied.field]
        }
      }
      if (!result.rejected.length && !dirty.size) {
        keptEdits.value = false
        if (auto) autoSaved.value = true
      }
      // 保存顺带改了别的项（分日安排、待生效时段），或途中别处也有更新：把没在改的项换成最新内容。
      // 已离开页面就不再载入（可能已换到别的行程），离页补存按上面更新过的依据版本发出。
      if (!unmounted && (adjusted.length || result.free_period_notices?.length || travel.state.requirements?.revision !== result.revision ||
        (result.applied as Json[]).some((applied) => !sentPayloads.has(applied.field)))) hydrate(true, false)
      for (const rejected of result.rejected) {
        errors.value[rejected.field] = [errorMessage(rejected.reason)]
        const payload = sentPayloads.get(rejected.field)
        if (payload) rejectedPayloads.set(rejected.field, payload)
      }
    } catch (error) {
      if (error instanceof ApiError) {
        for (const rejected of error.data.rejected || []) {
          errors.value[rejected.field] = [errorMessage(rejected.reason)]
          const payload = sentPayloads.get(rejected.field)
          if (payload) rejectedPayloads.set(rejected.field, payload)
        }
        if (auto && error.code === 'itinerary_already_confirmed') {
          // 别处已确认行程：改条件会触发重排，保留修改，等游客点保存。
          autoPaused.value = '行程已在别处确认，核对后点保存才会生效'
          await travel.refresh().catch(() => {})
          return
        }
        if (error.status === 409) {
          conflicted = true
          // 整笔没存。已载入最新内容：别处改过的项换成最新的，其余修改保留、照常再存；
          // 要点保存才能存的项记下这次的内容，不再自动重发。
          if (error.code === 'needs_manual_save') {
            for (const name of error.data.fields || []) {
              const payload = sentPayloads.get(name)
              if (payload) rejectedPayloads.set(name, payload)
            }
          }
          if (unmounted) return
          const overtaken = hydrate(true, false)
          if (!auto && !overtaken.length)
            travel.state.notice = '条件刚在别处更新过，已载入最新内容，你的修改还在，核对后再点保存'
          if (travel.state.requirements?.revision !== sentRevision) pendingAfterFlight = true
          return
        }
      }
      if (!auto) throw error
      if (!(error instanceof ApiError && (error.data.rejected?.length || error.status === 409))) {
        travel.state.error = error instanceof Error ? error.message : '自动保存失败'
      }
    } finally {
      saving.value = false
      autoSaving.value = false
      inFlightSave = null
      if (pendingAfterFlight && !unmounted && !hasItinerary.value) {
        pendingAfterFlight = false
        scheduleAutoSave(200)
      }
    }
  })().then(() => !conflicted)
  inFlightSave = task
  return (await task) && !inFlightConflicted
}
async function save() {
  if (pendingPreset.value) chooseDuration(pendingPreset.value.itemId, pendingPreset.value.minutes)
  return commitSave({ auto: false })
}
async function ensureDatesSaved() {
  if (inFlightSave) await inFlightSave
  if (datesSaved.value) return true
  if (!datesValid.value) return false
  if (autoPaused.value) {
    travel.state.notice = `日期还没保存：${autoPaused.value}`
    return false
  }
  if (datesNeedReview(fields.dates.value)) {
    travel.state.notice = '改日期会影响排到某天的地点、自由活动日或记下的时段，请先核对后点保存日期'
    return false
  }
  // 确定要先存日期才接管自动保存的计时，存完再照常排上其余的项。
  clearAutoSaveTimer()
  // 点“查询酒店”就是选定了这几天，页面带出的日期也一起保存。
  if (isPrefilledDates(fields.dates)) fields.dates.state = 'value'

  const targetFields = ['dates', ...(dirty.has('free_days') ? ['free_days'] : [])]
  await commitSave({ auto: true, fieldsOnly: targetFields })
  // 其余待保存的条件照常继续自动保存。
  scheduleAutoSave()
  return datesSaved.value
}
onUnmounted(() => {
  unmounted = true
  clearAutoSaveTimer()
  if (!loaded.value || hasItinerary.value || autoPaused.value) return
  // 离开页面时补存还没存的有效修改；有请求在途就等它结束（它会更新各项的依据版本）再按离开时的值发出，只写回这趟行程。
  const tripId = travel.state.trip?.trip_id
  if (!tripId || ![...dirty].some(isAutoSaveable)) return
  void (inFlightSave ?? Promise.resolve())
    .then(async () => {
      let changes = [...dirty].filter(isAutoSaveable).map((name) => withBase(name, prepareFieldChange(name).change))
      const dropped: string[] = []
      // 整份版本号旧了就按刷新后的版本号再发（各项仍带依据版本，别处改过的项照样会被拒）；
      // 别处改过或要点保存的项去掉，其余照存，并说明哪几项没存上。
      for (let attempt = 0; attempt < 3 && changes.length && !autoPaused.value; attempt++) {
        try {
          await travel.saveRequirements(changes, [], { quiet: true, autosave: true, tripId })
          break
        } catch (error) {
          if (!(error instanceof ApiError && error.status === 409) || error.code === 'itinerary_already_confirmed') throw error
          const refused: string[] = error.data.fields || []
          dropped.push(...refused)
          changes = changes.filter((change) => !refused.includes(change.field))
        }
      }
      if (dropped.length) travel.state.notice = `离开条件页前的修改里，${dropped.map(fieldLabel).join('、')}没有保存：刚在别处改过或要点保存才生效`
    })
    .catch((error) => {
      if (!(error instanceof Error && error.message === 'trip_changed'))
        travel.state.notice = '离开条件页前的修改没能保存，请回到条件页再改一次'
    })
})
watch(errors, (value) => {
  if (Object.keys(value).some((name) => MORE_FIELDS.includes(name))) moreOpen.value = true
})
async function saveAndGenerate(origin?: KiteOrigin | null) {
  if (unsavedCount.value) {
    // 保存撞上别处的更新时停在条件页，让游客先看一眼换上的最新内容。
    if (!(await save())) return
    const blocked = Object.keys(errors.value)[0] || [...dirty][0]
    if (blocked) {
      await focusField(blocked)
      return
    }
  }
  await generate(origin)
}
function onGenerate(event: MouseEvent) {
  const origin = kiteOrigin(event.currentTarget as Element | null)
  void travel.run(() => saveAndGenerate(origin))
}
async function generate(origin?: KiteOrigin | null) {
  reasons.value = []
  try {
    const job = await travel.startJob()
    await flyKite(origin)
    await router.push(`/trip/jobs/${job.job_id}`)
  } catch (error) {
    if (error instanceof ApiError) reasons.value = error.data.reasons || []
    throw error
  }
}
async function loadPlaces() {
  places.value = (
    await travel.request<{ items: CatalogItem[] }>('/catalog?type=place&limit=5000')
  ).items
}
void loadPlaces().catch((error) => {
  travel.state.error = error.message
})
</script>
<template>
  <div class="page v2-page v2-req">
    <header class="v2-req-head">
      <small>安排这趟旅行的时间与落脚点</small>
      <h1>出行条件</h1>
      <p v-if="tripSummary.length" class="v2-req-summary">
        <span v-for="part in tripSummary" :key="part">{{ part }}</span>
      </p>
    </header>
    <div
      v-if="requirements && (requirements.missing_key_requirements.length || requirements.needs_recheck.length)"
      class="v2-panel v2-missing"
    >
      <template v-if="requirements.missing_key_requirements.length">
        <strong>还缺：{{ requirements.missing_key_requirements.map(fieldLabel).join('、') }}</strong>
        <div class="v2-inline">
          <RouterLink
            v-for="name in requirements.missing_key_requirements"
            :key="name"
            :to="requirementLink(name)"
            @click="focusField(name)"
            class="text-link"
            >填写{{ fieldLabel(name) }} →</RouterLink
          >
        </div>
      </template>
      <p
        v-for="entry in requirements.needs_recheck"
        :key="entry.field"
        class="v2-error"
      >
        {{ fieldLabel(entry.field) }}需要按旅行日期重新确认
      </p>
    </div>
    <p v-if="!loaded" class="v2-muted v2-req-loading" role="status">正在读取已保存的条件…</p>
    <fieldset class="v2-req-fields" :disabled="!loaded" :aria-busy="!loaded">
    <section v-for="section in sections" :key="section.id" class="v2-req-section" :class="`v2-req-${section.id}`"
      :aria-labelledby="`v2-req-title-${section.id}`">
      <div class="v2-req-section-head">
        <span class="v2-req-numeral" aria-hidden="true">{{ section.numeral }}</span>
        <div>
          <h2 :id="`v2-req-title-${section.id}`">{{ section.title }}</h2>
          <p>{{ section.hint }}<template v-if="section.id === 'more' && moreSetCount">，已设 {{ moreSetCount }} 项</template></p>
        </div>
        <button v-if="section.id === 'more'" type="button" class="v2-req-toggle" :aria-expanded="moreOpen"
          aria-controls="v2-req-more-body" @click="moreOpen = !moreOpen">
          {{ moreOpen ? '收起' : '展开' }}<ChevronDown :size="16" aria-hidden="true" />
        </button>
      </div>
      <div v-if="section.id === 'lodging'" class="v2-req-card">
        <LodgingCard :days="days" :places="places" :dates-saved="datesSaved" :dates-actionable="datesActionable"
          :ensure-dates-saved="ensureDatesSaved" :adult-count="fields.party.value.breakdown?.adult" />
      </div>
      <form v-else v-show="section.id !== 'more' || moreOpen" :id="section.id === 'more' ? 'v2-req-more-body' : `v2-requirements-${section.id}`"
        class="v2-req-card" novalidate @submit.prevent="travel.run(save)">
        <FieldCard
          v-for="name in section.fields.filter((field) => names.includes(field))"
          :key="name"
          :name="name"
          :field="fields[name]"
          :required="isRequiredField(name)"
          :expanded="expanded.has(name) || name === 'meal_authorizations' || (name === 'rest' && fields.pace.value === 'relaxed')"
          :always-open="ALWAYS_OPEN.has(name)"
          :default-label="name === 'meal_authorizations' || Object.hasOwn(defaultValues, name) ? '默认安排' : undefined"
          :valid="validDraft(name)"
          :strength="VARIABLE_STRENGTH.has(name) && name !== 'budget'"
          :errors="errors[name]"
          :unlimited-label="UNLIMITED_LABELS[name]"
          :custom-label="CUSTOM_LABELS[name]"
          :summary="name === 'day_windows' ? dayWindowSummary : undefined"
          @edit="edit(name)"
          @expand="expanded.add(name)"
          @collapse="expanded.delete(name)"
          @clear="clearField(name)"
          @unlimited="toggleUnlimited(name, $event)"
          @strength="setStrength(name, $event)"
        >
          <template #supplement>
            <!-- 放在输入区外：选“从首个景点开始游玩”时输入区收起，第一天几点开始照样能填。 -->
            <div v-if="name === 'start_point' && days.length > 1" class="v2-first-start">
              <label>第一天几点开始玩<input type="time" :value="firstDayWindow.start" aria-label="第一天开始时间"
                @change="setFirstDayStart(($event.target as HTMLInputElement).value)" /></label>
              <p v-if="firstDayWindow.start >= firstDayWindow.end" class="v2-error" role="alert">第一天要早于 {{ firstDayWindow.end }} 开始</p>
              <small v-else>第一天到得晚就填到达的时间，第 2 天起照每天的时间。</small>
            </div>
            <div v-if="name === 'day_windows' && requirements?.pending_free_periods?.length">
              <p v-for="entry in requirements?.pending_free_periods" :key="entry.date" class="v2-field-options">
                <span>待生效：{{ entry.label }}自己安排</span>
                <button type="button" class="text-link" :aria-label="`删除${entry.label}的待生效时间`"
                  :disabled="travel.state.busy" @click="removePendingPeriod(entry.date)">删除</button>
              </p>
            </div>
          </template>
          <template v-if="name === 'dates'">
            <RequirementInputs :name="name" :field="fields[name]" />
            <p v-if="fields.dates.state === 'value' && !days.length" class="v2-error">请选择连续 1–3 天</p>
            <small v-else-if="days.length">共 {{ days.length }} 天{{ days.length > 1 ? '，下面的住宿可以留空' : '' }}</small>
            <p v-if="startPassed" class="v2-error" role="alert">开始日期已经过去，请改成今天或之后</p></template
          >
          <template v-else-if="name === 'free_days'">
            <div v-if="days.length" class="v2-inline v2-chips">
              <label v-for="day in days" :key="day" class="v2-check">
                <input v-model="fields.free_days.value" type="checkbox" :value="day"
                  :aria-label="`${day} 这天留空 / 自由活动`" />{{ shortDate(day) }}
              </label>
            </div>
            <small v-if="days.length">勾选的日子不排行程，留给你自由安排。</small>
            <small v-if="!days.length">选好旅行日期后可标记自由活动日。</small>
          </template>
          <template v-else-if="name === 'day_windows'">
            <RequirementInputs :name="name" :field="fields[name]" />
            <details>
              <summary>分别调整每天的时间</summary>
              <div v-if="outdatedWindows.length" class="v2-notice">
                这些时间已不在旅行日期内：{{ outdatedWindows.join('、') }}。
                <button type="button" class="button" @click="removeOutdatedWindows">
                  删除旧日期的时间
                </button>
              </div>
              <div v-for="day in days" :key="day">
                <label class="v2-check"
                  ><input
                    type="checkbox"
                    :checked="!!fields.day_windows.value.overrides[day]"
                    @change="
                      ($event.target as HTMLInputElement).checked
                        ? (fields.day_windows.value.overrides[day] = {
                            ...fields.day_windows.value.default,
                          })
                        : delete fields.day_windows.value.overrides[day]
                    "
                  />{{ day }}</label
                >
                <div v-if="fields.day_windows.value.overrides[day]" class="v2-form-grid">
                  <input
                    v-model="fields.day_windows.value.overrides[day].start"
                    type="time"
                    :aria-label="`${day}开始`"
                  /><input
                    v-model="fields.day_windows.value.overrides[day].end"
                    type="time"
                    :aria-label="`${day}结束`"
                  />
                </div>
              </div></details
          ></template>
          <div v-else-if="name === 'end_point' && endSameAsStart && !showEndEditor" class="v2-endpoint-same">
            <p>与起点相同<span aria-hidden="true"> · </span><strong>{{ fields.end_point.value.label }}</strong></p>
            <button type="button" class="text-link" @click="showEndEditor = true">改为其他地点</button>
          </div>
          <EndpointInput
            v-else-if="name === 'start_point' || name === 'end_point'"
            :model-value="fields[name].value"
            :name="name"
            :places="places"
            :start-point="fields.start_point.state === 'value' ? fields.start_point.value : null"
            shortcuts
            @input="$event.stopPropagation()"
            @update:model-value="fields[name].value = $event; edit(name)"
          />
          <template v-else-if="name === 'party'">
            <p v-if="partyNeeded" class="v2-muted">未填人群构成时门票按全价估算；填写后学生、老人、儿童可按优惠价计算。</p>
            <RequirementInputs :name="name" :field="fields[name]" />
            <label class="v2-check"
              ><input v-model="breakdown" type="checkbox" />填写人群构成（可不填）</label
            >
            <template v-if="breakdown">
              <p class="v2-muted">按年龄分，三栏加起来等于总人数；学生也算在年龄里。</p>
              <div class="v2-form-grid">
                <label
                  v-for="[key, label, name] in [
                    ['adult', '成人（18–59 岁）', '成人'],
                    ['child', '儿童（18 岁以下）', '儿童'],
                    ['senior', '老人（60 岁及以上）', '老人'],
                    ['student', '其中学生', '学生'],
                  ]"
                  :key="key"
                  >{{ label
                  }}<input
                    v-model.number="breakdownValues[key]"
                    type="number"
                    min="0"
                    :aria-label="name + '人数'"
                /></label></div
            ></template></template>
          <template v-else-if="name === 'rest' && fields.pace.value === 'relaxed'">
            <p>轻松节奏每天最多 4 站，系统安排的正餐除外。没有固定休息要求时，默认休息共 60 分钟，优先安排在 12:00–17:00。</p>
            <label v-if="!fields.rest.value.needed" class="v2-check">
              <input type="checkbox" :checked="fields.rest.state === 'value'"
                @change.stop="($event.target as HTMLInputElement).checked ? edit('rest') : clearField('rest')" />关闭默认休息
            </label>
            <RequirementInputs :name="name" :field="fields[name]" @edit="edit(name)" />
          </template>
          <RequirementInputs v-else-if="['transport_modes', 'pace', 'walking_limit', 'rest', 'budget'].includes(name)"
            :name="name" :field="fields[name]" @edit="edit(name)" @strength="setStrength(name, $event)" />
          <label v-else-if="name === 'play_eat_focus'"
            >侧重<select v-model="fields[name].value" aria-label="游玩美食侧重">
              <option value="" disabled>请选择侧重</option>
              <option value="balanced">两者兼顾</option>
              <option value="play">游玩为主</option>
              <option value="eat">美食为主</option>
            </select></label
          >
          <label v-else-if="name === 'spiciness'"
            >辣度上限<select v-model="fields[name].value.max" aria-label="辣度">
              <option value="" disabled>请选择辣度</option>
              <option value="none">不辣</option>
              <option value="mild">微辣</option>
              <option value="hot">可接受辣</option>
            </select></label
          >
          <label v-else-if="name === 'taste_preferences'"
            >口味（顿号分隔）<input v-model="taste" aria-label="口味" placeholder="如咸鲜、清淡"
          /></label>
          <label v-else-if="name === 'dietary_exclusions'"
            >忌口（顿号分隔）<input
              v-model="exclusions"
              aria-label="忌口"
              placeholder="逐项填写不能或不想吃的内容"
          /></label>
          <template v-else-if="name === 'meal_authorizations'">
            <p v-if="groupMeal" class="v2-muted">4 人及以上用餐建议留 75–90 分钟。可在「停留时长」里一键调整门店或美食的用餐时间。</p>
            <p v-if="!days.length" class="v2-muted">先填写旅行日期，再选择餐次。</p>
            <div v-if="outdatedMeals.length" class="v2-notice">
              这些餐次已不在旅行日期内：{{
                outdatedMeals.map((meal) => `${meal.date} ${mealNames[meal.meal]}`).join('、')
              }}。
              <button type="button" class="button" @click="removeOutdatedMeals">
                删除旧日期的餐次
              </button>
            </div>
            <table v-if="days.length" class="v2-meal-grid">
              <thead>
                <tr><th scope="col"><span class="v2-sr-only">日期</span></th>
                  <th v-for="meal in Object.keys(mealNames)" :key="meal" scope="col">{{ mealNames[meal] }}</th></tr>
              </thead>
              <tbody>
                <tr v-for="day in days" :key="day">
                  <th scope="row">{{ shortDate(day) }}</th>
                  <td v-for="meal in Object.keys(mealNames)" :key="meal">
                    <label class="v2-meal-toggle" :title="`${day} ${mealNames[meal]}`"
                      ><input v-model="mealDrafts[`${day}:${meal}`].enabled" type="checkbox" :aria-label="mealNames[meal]"
                    /><span aria-hidden="true"></span></label>
                  </td>
                </tr>
              </tbody>
            </table>
            <details v-if="days.length" class="v2-meal-details">
              <summary>调整用餐时段{{ snackTargets.length ? '或用美食代替正餐' : '' }}</summary>
              <template v-for="day in days" :key="day">
                <template v-for="meal in Object.keys(mealNames)" :key="meal">
                  <div v-if="mealDrafts[`${day}:${meal}`].enabled" class="v2-meal-row">
                    <strong>{{ shortDate(day) }} · {{ mealNames[meal] }}</strong>
                    <div class="v2-meal-inputs">
                      <MealWindowInputs :meal="mealDrafts[`${day}:${meal}`]" :label="`${day}${mealNames[meal]}`" />
                      <label v-if="snackTargets.length"
                        >用素材中的美食代餐<select
                          v-model="mealDrafts[`${day}:${meal}`].snack_item"
                          :aria-label="`${day}${mealNames[meal]}代餐`"
                        >
                          <option value="">不以美食素材代餐</option>
                          <option v-for="target in snackTargets" :key="target.item_id" :value="target.item_id">
                            {{ target.title }}
                          </option>
                        </select></label
                      >
                    </div>
                  </div>
                </template>
              </template>
            </details>
          </template>
          <template v-else-if="name === 'visit_durations'"
            ><p v-if="!durationTargets.length">请先确认素材篮中的景区或美食目标。</p>
            <p v-if="groupMeal" class="v2-muted">多人用餐建议留 75–90 分钟。</p>
            <div v-for="target in durationTargets" :key="target.item_id">
              <label>{{ target.title }} · 分钟
                <input type="number" min="10" max="600"
                  :value="displayedDuration(target.item_id)"
                  :data-duration-item="target.item_id" :aria-label="target.title + '停留分钟'"
                  @input.stop="chooseDuration(target.item_id, ($event.target as HTMLInputElement).value === ''
                    ? '' : Number(($event.target as HTMLInputElement).value))" />
              </label>
              <div v-if="groupMeal && isDiningItem(target.item_id)" class="v2-meal-presets" role="group" :aria-label="target.title + '用餐时长'">
                <button v-for="minutes in MEAL_MINUTES" :key="minutes" type="button" class="button"
                  :aria-pressed="displayedDuration(target.item_id) === minutes"
                  @click="chooseDuration(target.item_id, minutes)">{{ minutes }} 分钟</button>
              </div>
            </div><small>留空时由系统估计。填写后，保存出行条件并重新生成方案。</small></template
          >
          <template v-else-if="name === 'crowd_preferences'"
            ><label class="v2-check"
              ><input
                v-model="fields[name].value.avoid_crowds"
                type="checkbox"
              />尽量避开人多</label
            ><label class="v2-check"
              ><input v-model="fields[name].value.avoid_queues" type="checkbox" />尽量少排队</label
            ><small>偏好可保存，暂无实时客流或排队数据。</small></template
          >
          <template v-else-if="name === 'entry_authorizations'"
            ><div v-for="gap in entryGaps" :key="gap.object_id" class="v2-list-row">
              <p>{{ gap.date }} · {{ places.find((item) => item.place?.place_id === gap.place_id)?.title || (gap.reason === 'backup_vendor_requires_choice' ? '候补门店' : '节目所在景区') }} · {{ travel.state.snapshot?.entries.find((item) => item.item_id === gap.for_item_id)?.title || '你选的项目' }}</p>
              <label class="v2-check"
                ><input
                  type="checkbox"
                  :checked="fields.entry_authorizations.value.some((entry: Json) => matchesEntryAuthorization(entry, gap))"
                  @change.stop="toggleEntryAuthorization(gap, ($event.target as HTMLInputElement).checked)"
                />{{ gap.reason === 'backup_vendor_requires_choice' ? '同意去候补门店吃这道菜' : '同意只为看这场节目入园' }}</label
              >
            </div></template
          >
        </FieldCard>
        <button type="submit" hidden :disabled="travel.state.busy"></button>
      </form>
      <div v-if="section.id === 'basics'" class="v2-req-expenses">
        <ExpenseEntry />
      </div>
    </section>
    </fieldset>
    <TravelerNotes v-if="loaded" />
    <div v-if="reasons.length" class="v2-req-reasons">
      <div v-for="reason in reasons" :key="reason.code" class="v2-error">
        <p>{{ errorMessage(reason.code) }}</p>
        <RouterLink v-if="reason.code === 'interests_not_confirmed'" to="/basket" class="text-link"
          >去确认兴趣 →</RouterLink
        ><RouterLink
          v-for="field in reason.fields || []"
          :key="field"
          :to="requirementLink(field)"
          @click="focusField(field)"
          class="text-link v2-block"
          >去填{{ fieldLabel(field) }} →</RouterLink
        >
      </div>
    </div>
    <div class="v2-req-bar" role="region" aria-label="保存与生成方案">
      <div class="v2-req-bar-inner">
        <p class="v2-req-bar-status" :class="{ 'is-pending': unsavedCount || missing.length || startPassed || needsInterests }" aria-live="polite">
          <span>{{ barStatus }}</span>
          <RouterLink v-if="barStatus === INTERESTS_PENDING" to="/basket"
            class="text-link is-next">去确认兴趣 →</RouterLink>
          <RouterLink v-if="travel.state.trip?.latest_job" :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
            class="text-link">查看上次任务 →</RouterLink>
        </p>
        <div class="v2-req-bar-actions">
          <button v-if="unsavedCount" class="button" type="button" :disabled="travel.state.busy || !loaded" @click="travel.run(save)">
            保存出行条件
          </button>
          <button v-if="!hasItinerary" class="button primary" type="button" :disabled="travel.state.busy || !loaded"
            @click="onGenerate">
            {{ unsavedCount ? '保存并生成方案' : '生成方案' }}
          </button>
          <RouterLink v-else-if="travel.state.trip?.latest_adjustment" class="button primary"
            :to="`/trip/jobs/${travel.state.trip.latest_adjustment.job_id}`">查看调整方案</RouterLink>
          <RouterLink v-else class="button primary" to="/trip/itinerary">查看当前行程</RouterLink>
        </div>
      </div>
    </div>
  </div>
</template>
