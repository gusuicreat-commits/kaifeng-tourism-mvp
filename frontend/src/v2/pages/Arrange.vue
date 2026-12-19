<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight, RefreshCw, Shuffle, Sparkles } from 'lucide-vue-next'
import Cover from '../components/Cover.vue'
import EndpointInput from '../components/EndpointInput.vue'
import { travel } from '../store'
import { ApiError } from '../client'
import {
  DURATION_LABELS, FOCUS_LABELS, MAX_DAYS, PARTY_CHOICES, addDays, adoptionSummary, arrangeApi, changeText, dayWindowLabel,
  durationOf, echoRows, itemKind, dayLabel, focusMissedHint, missingHint, partyKnown, partySize, submissionIdFor, windowLabel,
  arrangePrefill, type ArrangeAlternative, type ArrangeCard, type ArrangeDay, type ArrangeDuration, type ArrangeInputs,
  type ArrangeItem,
} from '../arrange'
import { endpointLocated } from '../endpoint'
import { localDate } from '../utils'
import type { CatalogItem, Endpoint } from '../types'

const router = useRouter()
const card = ref<ArrangeCard | null>(null)
const loadError = ref('')
const notice = ref('')
const error = ref('')
// 刚改的条件没核对成功（输入框里已是新值，卡片还是旧的）：改好或改回、核对成功前不能按旧卡片生成；
// 这次修改带进下一次核对，免得改别的选项时被旧卡片悄悄盖掉
const unchecked = ref(false)
let failed: { change: ArrangeInputs; drop: (keyof ArrangeInputs)[] } | null = null
const busy = ref(false)
const submitting = ref(false)
const switching = ref(false)
// 游客在这张卡上定过的条件（含对话里预填的）：切去「自己细选」时存进出行条件，没动过的（如按“现在”算的日期）不替游客定下。
const touched = new Set<string>()
// 每项条件在游客头一回改它时、所看那张卡依据的版本：带过去时据此认出对话或别处是否已改过，改过就不用卡上的旧值盖掉。
const bases: Record<string, number | undefined> = {}
const WINDOW_KEYS: (keyof ArrangeInputs)[] = ['start', 'end', 'duration', 'depart_at', 'day_starts', 'day_ends', 'arrive_by', 'time_date']
// 时段跟着日期走：没定过日期时卡上的时段是按“现在”算的，不单独带过去。
// 用餐安排不带，日期变了由游客在出行条件页核对；预算不带，「自己细选」那边本来就要调，卡上改金额也会丢掉原来的计入范围。
const CARRIED: Record<string, (keyof ArrangeInputs)[]> = {
  dates: ['departure', 'date', 'return_date'],
  day_windows: ['departure', 'date', 'return_date', ...WINDOW_KEYS],
  party: ['party_size'],
  start_point: ['start_point'],
  end_point: ['end_point', 'arrive_by'],
}
function touch(keys: string[], basis = card.value) {
  for (const key of keys) {
    touched.add(key)
    for (const [name, inputs] of Object.entries(CARRIED))
      if (inputs.includes(key as keyof ArrangeInputs) && !(name in bases))
        bases[name] = basis?.revisions[name]
  }
}
const places = ref<CatalogItem[]>([])
// 只在页面上的选择：自选时长、更多人数、赶时间、选起终点、自定预算，先展开输入框，填好再发预览。
const customDuration = ref(false)
const moreParty = ref(false)
const arriveByOn = ref(false)
const pickStart = ref(false)
const pickEnd = ref(false)
const customBudget = ref(false)
const draftDate = ref('')
const draftReturn = ref('')
// 小汴梁没对上游客说的日期时（总纲 v1.7 第 7.2 节）：日期留空、不默认今天，游客选好日期（或改成现在出发）才能生成。
const dateAsk = ref<string | null>(null)
const dateAskText = computed(() => dateAsk.value
  ? `你说的“${dateAsk.value}”我没对上具体日期，请在下面选一下哪天。` : '日期我没对上，请在下面选一下哪天。')
const draftArrive = ref('18:00')
const draftBudget = ref<number | null>(null)
const swapping = ref<{ date: string; item_id: string; options: ArrangeAlternative[] | null } | null>(null)
let previewSeq = 0

const api = computed(() => (travel.state.trip ? arrangeApi(travel.request, travel.state.trip.trip_id) : null))
const hint = computed(() => {
  if (!card.value) return ''
  if (dateAsk.value != null) return '先选一下哪天'
  if (unpicked.value.length) return `在地图上选定${unpicked.value.map((name) => (name === 'start_point' ? '起点' : '终点')).join('和')}`
  if (unchecked.value) return '刚改的条件没有生效，改好后再生成'
  // 勾了“赶时间回去”但卡片里还没有最晚到达：按旧卡片生成会漏掉这个条件
  if (arriveByOn.value && !card.value.inputs.arrive_by) return '先选一下要回到哪里'
  return missingHint(card.value)
})
const summary = computed(() => (card.value ? adoptionSummary(card.value) : ''))
const duration = computed<ArrangeDuration>(() => (customDuration.value ? 'custom' : card.value ? durationOf(card.value) : 'day'))
const tripDays = computed(() => card.value?.days.length ?? 1)
const multiDay = computed(() => tripDays.value > 1)
// 单独定过这一头时间的那天：多天时单独定了开始（现在出发、到得晚）的头一天的结束，对话里单说的那天，
// 上次修改时保留下来的那几天。改“每天 / 第 2 天起”的时间时它们不跟着变。
function ownTime(day: ArrangeDay, index: number, edge: 'start' | 'end') {
  const c = card.value!
  if (edge === 'end' && index === 0 && c.inputs.depart_at && multiDay.value) return true
  return day.date === c.inputs.time_date || day.date in (c.inputs[edge === 'start' ? 'day_starts' : 'day_ends'] ?? {})
}
// 每天的开始、结束能改的那几天：不含单独定了开始时间的头一天（多天时连结束也不含）、按“赶时间回去”算的返程那天的结束。
function editableDays(edge: 'start' | 'end') {
  const c = card.value
  if (!c) return []
  const last = c.days.length - 1
  return c.days.filter((day, index) => !(index === 0 && c.inputs.depart_at && (edge === 'start' || multiDay.value)) &&
    !(edge === 'end' && index === last && c.inputs.arrive_by))
}
// 每天的开始、结束：再不看单独定过时间的那几天。
function ordinaryDays(edge: 'start' | 'end') {
  return editableDays(edge).filter((day) => !ownTime(day, card.value!.days.indexOf(day), edge))
}
// 能改的天都单独定过时间时，框里显示其中第一天的，改了就都跟着改。
function ordinaryDay(edge: 'start' | 'end') {
  return (ordinaryDays(edge)[0] ?? editableDays(edge)[0] ?? card.value?.days[0])?.window[edge]
}
// 改每天的开始、结束或时长时，带上单独定过时间的那几天现在没改的那一头：改开始时带结束（只在自选时长下，
// 半天、全天按开始重算结束），改结束、时长时带开始。单独定了开始的头一天，结束一直不变。
function keepOwnDays(edited: 'start' | 'end' | 'duration', custom: boolean) {
  const c = card.value
  if (!c) return {}
  // 返程那天赶时间回去时，卡上显示的是按到达时间算的结束，要带的是那天原来自己定的结束。
  const own = (day: ArrangeDay, index: number, edge: 'start' | 'end') => edge === 'end' && index === c.days.length - 1 && c.inputs.arrive_by
    ? c.inputs.day_ends?.[day.date] ?? (day.date === c.inputs.time_date ? c.inputs.end : undefined) : day.window[edge]
  const kept = (edge: 'start' | 'end') => Object.fromEntries(c.days.flatMap((day, index) => {
    const time = own(day, index, edge)
    return time && ownTime(day, index, edge) && (edge === 'start' || custom || index === 0 && c.inputs.depart_at && multiDay.value) ? [[day.date, time]] : []
  }))
  const starts = edited === 'start' ? {} : kept('start')
  const ends = edited === 'end' ? (multiDay.value && c.inputs.depart_at ? { [c.days[0].date]: c.days[0].window.end } : {}) : kept('end')
  return { ...(Object.keys(starts).length ? { day_starts: starts } : {}), ...(Object.keys(ends).length ? { day_ends: ends } : {}) }
}
const dailyStart = computed(() => ordinaryDay('start'))
const dailyEnd = computed(() => ordinaryDay('end'))
const returnLabel = computed(() => (card.value ? dayLabel(card.value.dates.end_date) : ''))
// 最后一天写明到哪儿（终点就是起点时也是这个地方）；中间几天只说几点结束。
function finishWords(dayIndex: number) {
  const end = card.value?.end_point?.label
  return dayIndex === tripDays.value - 1 && end ? `到${end}` : '结束'
}
const departure = computed(() => (dateAsk.value != null || card.value?.inputs.departure === 'specified' ? 'specified' : 'now'))
const party = computed(() => (card.value && partyKnown(card.value) ? partySize(card.value) : null))
const budgetChoice = computed(() => {
  const budget = card.value?.inputs.budget
  if (customBudget.value || (budget && budget !== 'unlimited')) return 'custom'
  if (budget === 'unlimited' || card.value?.known.budget?.state !== 'value') return 'none'
  return 'keep'
})
const echo = computed(() => (card.value ? echoRows(card.value).filter((row) => row.field !== 'budget') : []))
const userItems = computed(() => card.value?.basket.filter((item) => item.priority !== 'backup') ?? [])

function adopt(next: ArrangeCard) {
  card.value = next
  moreParty.value = (partySize(next) ?? 0) > PARTY_CHOICES.length
  arriveByOn.value = Boolean(next.inputs.arrive_by)
  if (next.inputs.arrive_by) draftArrive.value = next.inputs.arrive_by
  // 选了日期后要等按那天算好的新卡回来再撤掉“日期待选”，否则重算期间会闪出按“现在”算的旧时间。
  if (dateAsk.value != null && next.inputs.departure === 'specified' && next.inputs.date) dateAsk.value = null
  draftDate.value = dateAsk.value != null ? '' : next.dates.start_date
  draftReturn.value = next.dates.end_date
}

// 对话里只记下名字、还没定位的起终点：卡片不沿用它，展开选点并预填这个名字；
// 游客选定地点，或改选“从首个景点开始游玩”“回到出发地点”之前，不能生成
function unlocatedSaved(name: 'start_point' | 'end_point'): Endpoint | null {
  const field = travel.state.requirements?.fields[name]
  return field?.state === 'value' && !endpointLocated(field.value) ? field.value as Endpoint : null
}
const startPoint = computed(() => (typeof card.value?.inputs.start_point === 'object' ? card.value.inputs.start_point : null))
// 起点、终点不固定时的说法，和出行条件页一致。
const OPEN_START = '从首个景点开始游玩', OPEN_END = '在最后一个景点结束'
// 这次行程的起点不固定（没选具体地点，也没沿用之前填的具体地点）：终点“同上”就是在最后一个景点结束。
const startOpen = computed(() => !pickStart.value && !startPoint.value &&
  !(card.value?.known.start_point?.state === 'value' && !card.value.inputs.start_point))
const endPoint = computed(() => (typeof card.value?.inputs.end_point === 'object' ? card.value.inputs.end_point : null))
// 对话里只记下名字、或游客点了“自定义”还没选地点的起终点：选定之前不能生成，否则会按不固定保存
const unpicked = computed(() => (['start_point', 'end_point'] as const)
  .filter((name) => (unlocatedSaved(name) && !card.value?.inputs[name]) ||
    (name === 'start_point' ? pickStart.value && !startPoint.value : pickEnd.value && !endPoint.value && !arriveByOn.value)))

let retryPrefill: { inputs: ArrangeInputs; dateAsk: string | null } | null = null
async function load() {
  loadError.value = ''
  try {
    await travel.ensureTrip()
    // 对话预填只给这次打开用（离开页面就作废，不会带到别的行程）；打开成功了才算游客选过，没打开时“重试”还用它
    if (arrangePrefill.inputs && arrangePrefill.tripId === travel.state.trip?.trip_id)
      retryPrefill = { inputs: arrangePrefill.inputs, dateAsk: arrangePrefill.dateAsk }
    arrangePrefill.inputs = null
    arrangePrefill.dateAsk = null
    arrangePrefill.tripId = null
    const prefill = retryPrefill
    const seq = ++previewSeq
    const next = await (prefill && Object.keys(prefill.inputs).length ? api.value!.preview(prefill.inputs, {}) : api.value!.card())
    if (seq !== previewSeq) return
    retryPrefill = null
    dateAsk.value = prefill ? prefill.dateAsk : null
    touch(Object.keys(prefill?.inputs ?? {}), next)
    adopt(next)
    pickStart.value = Boolean(unlocatedSaved('start_point'))
    pickEnd.value = Boolean(unlocatedSaved('end_point'))
  } catch (problem) {
    loadError.value = problem instanceof Error ? problem.message : '暂时打不开，请稍后再试'
  }
}
void load()
// 已在本页时从对话打开卡片：当场换成预填的卡，之前在卡上选的作废
// 旧卡上在途的预览作废、没生效的修改和展开的输入都清掉，加载完之前不能生成或切换
watch(() => arrangePrefill.inputs, (inputs) => {
  if (!inputs || !card.value) return
  previewSeq++
  touched.clear()
  for (const name of Object.keys(bases)) delete bases[name]
  failed = null
  intended = null
  unchecked.value = false
  busy.value = false
  swapping.value = null
  error.value = ''
  notice.value = ''
  customDuration.value = customBudget.value = pickStart.value = pickEnd.value = startTouched.value = false
  card.value = null
  void load()
})
void travel.request<{ items: CatalogItem[] }>('/catalog?type=place&limit=5000')
  .then((data) => { places.value = data.items })
  .catch(() => undefined)

// 改一项就让后端按“上一张卡的输入 + 这次改动”重算；drop 撤掉上一张卡里的某个选择（如改回“从首个景点开始游玩”）。
// 预览返回前游客可能接着改（真实路程核对要一两秒）。后一次修改要叠在“游客最后想要的条件”上，
// 不能从还没刷新的旧卡片出发，否则刚选的时长、日期会被旧值冲掉；只采用最后一次请求的结果。
let intended: ArrangeInputs | null = null
let sent: ArrangeInputs | null = null
// 这次改动按还没刷新的卡片带上了单独定过时间的那几天；上一次改动（还在核对或没通过）已经把某一头改成每天一样了，
// 那一头就按上一次的算，不能把它盖掉的单独时间又带回来。
function carryOwnDays(previous: ArrangeInputs, change: ArrangeInputs) {
  if (!['start', 'end', 'duration'].some((key) => key in change)) return change
  const result = { ...change }
  for (const [edge, key] of [['start', 'day_starts'], ['end', 'day_ends']] as const) {
    const source = edge in change || !(edge in previous) ? change : previous
    if (source[key]) result[key] = source[key]
    else delete result[key]
  }
  return result
}
function hasPendingPeriod(date: string) {
  return travel.state.requirements?.pending_free_periods?.some((entry) => entry.date === date)
}
async function edit(change: ArrangeInputs, drop: (keyof ArrangeInputs)[] = []) {
  if (!card.value || !api.value || switching.value) return
  // 还在核对的几次改动叠起来记着，下一次按它们一起算。
  const pending = busy.value && !failed ? sent : null
  if (failed) {
    const kept = Object.fromEntries(Object.entries(failed.change).filter(([key]) => !drop.includes(key as keyof ArrangeInputs)))
    const carried = carryOwnDays(kept, change)
    const timed = carried !== change
    change = { ...kept, ...carried }
    // 这次改了时间：单独定过时间的那几天以这次算出来的为准，上一次没通过的不再带。
    if (timed) for (const key of ['day_starts', 'day_ends'] as const) if (!(key in carried)) delete change[key]
    drop = [...failed.drop.filter((key) => !(key in change)), ...drop]
  } else if (pending) {
    change = carryOwnDays(pending, change)
  }
  sent = pending ? { ...pending, ...change } : change
  touch([...Object.keys(change), ...drop])
  const base = { ...(busy.value && intended ? intended : card.value.inputs) }
  if (change.date && hasPendingPeriod(change.date) &&
      (change.date !== base.date || (change.departure === 'specified' && base.departure !== 'specified')))
    drop = [...drop, 'start', 'end', 'duration', 'arrive_by']
  for (const key of drop) delete base[key]
  // 与后端合并一致：改了每天的时间，只管某一天的那组时间和各天保留的时间都以这次为准；记在叠起来的条件里，连着改时下一次不再按旧的算。
  if (['start', 'end', 'duration'].some((key) => key in change) || change.departure === 'now') {
    if (base.time_date) for (const key of ['time_date', 'start', 'end', 'duration'] as const) delete base[key]
    delete base.day_starts
    delete base.day_ends
  }
  // 每天的推荐按日期合并：改了某一天，别的天保持原样
  intended = { ...base, ...change, ...(change.picks ? { picks: { ...base.picks, ...change.picks } } : {}) }
  error.value = ''
  notice.value = ''
  swapping.value = null
  busy.value = true
  const seq = ++previewSeq
  try {
    const next = await api.value.preview(base, change)
    if (seq === previewSeq) {
      adopt(next)
      unchecked.value = false
      failed = null
    }
  } catch (problem) {
    if (seq === previewSeq) {
      handleError(problem)
      const refreshed = problem instanceof ApiError && Boolean(problem.data?.card)
      unchecked.value = !refreshed
      failed = refreshed ? null : { change, drop }
    }
  } finally {
    if (seq === previewSeq) busy.value = false
  }
}
onBeforeUnmount(() => { previewSeq++ })

const ERRORS: Record<string, string> = {
  invalid_arrange_window: '结束时间要晚于开始时间',
  arrive_by_requires_endpoint: '先选一下要回到哪里',
  arrange_day_outside_trip: '这一天不在这趟行程的日期里',
  arrange_return_before_departure: '返程日期不能早于出发日期',
  arrange_trip_too_long: `最多连续玩 ${MAX_DAYS} 天`,
  arrange_inputs_incomplete: '还有条件没填好，请再核对一下',
  invalid_arrange_input: '这一项填得不对，请再看一下',
  not_in_arrange_recommendation: '推荐已经变了，请在新的推荐里再换',
}
function handleError(problem: unknown) {
  if (problem instanceof ApiError && problem.data?.card) {
    // 整张卡换成后端重算的：上面已不是游客选的，不再当作选过
    touched.clear()
    for (const name of Object.keys(bases)) delete bases[name]
    adopt(problem.data.card as unknown as ArrangeCard)
  }
  if (problem instanceof ApiError && problem.code === 'arrange_card_stale') {
    notice.value = '这趟行程刚有变化，卡片已刷新，请再核对一下'
    return
  }
  error.value = problem instanceof ApiError && ERRORS[problem.code]
    ? ERRORS[problem.code]
    : problem instanceof Error ? problem.message : '操作未完成，请稍后再试'
}

// 改出发日期（含改成现在出发）时保持玩几天不变，返程日跟着挪。
function returnFor(date: string) {
  return addDays(date, tripDays.value - 1)
}
function setDeparture(value: 'now' | 'specified') {
  if (value === 'now') {
    dateAsk.value = null
    void edit({ departure: 'now', return_date: returnFor(localDate()) })
  } else if (dateAsk.value == null) pickDate(draftDate.value || card.value!.dates.start_date)
}
function setReturn(date: string) {
  if (date && date !== card.value?.dates.end_date) void edit({ return_date: date })
}
// 时长以游客最后选的为准（预览在途时卡片还是旧的）。
function chosenDuration(): ArrangeDuration {
  if (customDuration.value) return 'custom'
  const pending = busy.value ? intended?.duration : undefined
  return pending === 'half_day' || pending === 'day' ? pending : duration.value
}
function setDuration(value: ArrangeDuration) {
  customDuration.value = value === 'custom'
  if (value !== 'custom') void edit({ duration: value, ...keepOwnDays('duration', false) })
}
function setParty(size: number | null) {
  moreParty.value = size === null
  if (size !== null) void edit({ party_size: size })
}
function setPartyCount(event: Event) {
  const count = Math.round(Number((event.target as HTMLInputElement).value))
  if (count >= 1) void edit({ party_size: Math.min(20, count) })
}
function setArriveBy(event: Event) {
  const on = (event.target as HTMLInputElement).checked
  arriveByOn.value = on
  if (!on && card.value?.inputs.arrive_by) void edit({}, ['arrive_by', 'end_point'])
  else if (on) setArriveTime()
}
// 已选了终点或“回到出发地点”，就连同最晚到达时间一起核对（“回到出发地点”由后端定为起点；从首个景点开始时没有出发地点可回，要另选终点）
function setArriveTime() {
  const back = card.value?.inputs.end_point === 'same' && !startOpen.value
  const end = endPoint.value ?? (back ? 'same' : null)
  if (end && draftArrive.value) void edit({ arrive_by: draftArrive.value, end_point: end })
}
function setArrivePoint(point: Endpoint) {
  void edit({ arrive_by: draftArrive.value || '18:00', end_point: point })
}
// 对话里只记下名字的起终点：“从首个景点开始游玩”“回到出发地点”要明说给后端；改回自己选点时撤掉这个选择
function setStartChoice(choice: 'first_stop' | 'point') {
  pickStart.value = choice === 'point'
  const current = card.value?.inputs.start_point
  if (choice === 'first_stop' && unlocatedSaved('start_point')) void edit({ start_point: 'first_stop' })
  else if (current && (choice === 'first_stop' || current === 'first_stop')) void edit({}, ['start_point'])
}
function setEnd(choice: 'same' | 'last' | 'point') {
  pickEnd.value = choice === 'point'
  const current = card.value?.inputs.end_point
  if (choice === 'last') void edit({ end_point: 'last_stop' })
  else if (choice === 'same' && unlocatedSaved('end_point')) void edit({ end_point: 'same' })
  else if (current && (choice === 'same' || typeof current === 'string')) void edit({}, ['end_point'])
}
// 起点是具体地点时，终点可以回到出发地点，也可以在最后一个景点结束
const endAtLast = computed(() => !startOpen.value && card.value?.inputs.end_point === 'last_stop')
function setBudget(choice: 'keep' | 'none' | 'custom') {
  customBudget.value = choice === 'custom'
  if (choice === 'none') void edit({ budget: 'unlimited' })
  if (choice === 'keep') void edit({}, ['budget'])
}
function saveBudget() {
  const yuan = Number(draftBudget.value)
  if (yuan > 0) void edit({ budget: { amount_minor: Math.round(yuan * 100), currency: 'CNY', per: 'person', period: 'trip', mode: 'total' } })
}
function setFocus(focus: 'none' | 'show' | 'food') {
  if ((card.value?.inputs.focus ?? 'none') !== focus) void edit({ focus })
}
// 换一组：把这天当前这组加进跳过列表，后端推荐下一组排得下的；都看过后可从头再看。
function nextSet(day: ArrangeDay) {
  if (!day.recommendation) return
  const seen = card.value?.inputs.picks?.[day.date]?.skip_sets ?? []
  void edit({ picks: { [day.date]: { skip_sets: [...seen, day.recommendation.set_id] } } })
}
function restartSets(day: ArrangeDay) {
  void edit({ picks: { [day.date]: { skip_sets: [] } } })
}
// “现在出发”的开始时间是按此刻算的（深夜会是 00:30）；游客没自己改过开始时间、也没有填过每日时间时，
// 换到别的日期就从上午 9 点开始。
const startTouched = ref(false)
function pickDate(date: string) {
  const c = card.value!
  const fresh = !hasPendingPeriod(date) && !startTouched.value &&
    (c.known.day_windows?.state ?? 'unset') === 'unset' && dayLabel(date) !== '今天'
  // 晚上“现在出发”的卡会被截到 23:00，看起来像“自选”时长；游客没自己选过自选时，换日期按全天算，不沿用截出来的结束时间。
  const chosen = chosenDuration()
  const length = chosen === 'custom' && !customDuration.value && c.inputs.duration !== 'custom' ? 'day' : chosen
  const dates = { departure: 'specified' as const, date, return_date: returnFor(date) }
  // 从上午 9 点开始时，对话里单说过时间的那几天两头都照旧（移出行程的后端会去掉）。
  void edit(fresh ? { ...dates, start: '09:00', ...(length === 'custom' ? {} : { duration: length }), ...keepOwnDays('duration', true) } : dates)
}
// 选了 2 小时 / 半天时，改开始时间要连同时长一起发，结束时间跟着重算；只有“自选”才保留原来的结束时间。
function setStart(start: string) {
  // 等预览时输入框会按旧卡片重绘，再触发一次 change 就是旧值；和卡上一样的值不再发。
  const current = busy.value && intended?.start ? intended.start : dailyStart.value
  if (!start || (start === current && !failed?.change.start)) return
  startTouched.value = true
  const length = chosenDuration()
  // 自选时连同结束时间一起发，免得后端按之前的半天、全天把结束往后推；各天结束本来就不同时不带，各自保留。
  // 上一次带了结束（刚改的结束，或上一次改开始时带上的结束）还在核对或没通过时，卡上的结束是旧的，
  // 照上一次的结束再带一遍：这次又带了时长，不带结束后端就会按时长把结束丢掉。
  const sameEnd = new Set(ordinaryDays('end').map((day) => day.window.end)).size === 1
  const earlier = failed?.change ?? (busy.value ? sent : null)
  const { day_ends: ownEnds, ...ownStarts } = keepOwnDays('start', true)
  void edit(length !== 'custom' ? { start, duration: length, ...keepOwnDays('start', false) }
    : earlier && 'end' in earlier
      ? { start, duration: 'custom', end: earlier.end, ...ownStarts, ...(earlier.day_ends ? { day_ends: earlier.day_ends } : {}) }
      : { start, duration: 'custom', ...(sameEnd ? { end: dailyEnd.value } : {}), ...ownStarts, ...(ownEnds ? { day_ends: ownEnds } : {}) })
}
// 多天时第一天单独定开始时间（到得晚），第 2 天起不变。
function setFirstStart(start: string) {
  const current = busy.value && intended?.depart_at ? intended.depart_at : card.value?.days[0]?.window.start
  // 刚填的没通过核对（卡片还是旧的）时，改回原来的时间也要发，撤掉那次没生效的修改。
  if (!start || (start === current && !failed?.change.depart_at)) return
  startTouched.value = true
  void edit({ depart_at: start })
}
function clockOf(event: Event) {
  return (event.target as HTMLInputElement).value
}

async function openSwap(day: ArrangeDay, item: ArrangeItem) {
  if (!card.value || !api.value) return
  if (swapping.value?.item_id === item.item_id) { swapping.value = null; return }
  swapping.value = { date: day.date, item_id: item.item_id, options: null }
  try {
    const { alternatives } = await api.value.alternatives(card.value.inputs, item.item_id, day.date)
    if (swapping.value?.item_id === item.item_id) swapping.value.options = alternatives
  } catch (problem) {
    swapping.value = null
    handleError(problem)
  }
}
function swap(option: ArrangeAlternative) {
  if (swapping.value) void edit({ picks: { [swapping.value.date]: { set_id: option.set_id, replacements: option.replacements } } })
}

// 切去「自己细选」：先把这张卡上定过的日期、时间、人数、起终点、预算存进出行条件，免得到那边重填。
// 刚改的没核对成功、日期还没选时，卡上的条件不作数，直接过去。
async function switchToBasket() {
  if (submitting.value || switching.value) return
  switching.value = true
  try {
    // 刚改的还在核对：等核对完，按游客最后选的带过去
    if (busy.value) await new Promise<void>((resolve) => { const stop = watch(busy, (now) => { if (!now) { stop(); resolve() } }) })
    const c = card.value
    const usable = Boolean(c) && !unchecked.value && dateAsk.value == null
    const suggested = usable ? c!.adoption_preview.conditions : {}
    const datesKnown = c?.known.dates?.state === 'value'
    const chosen = (name: string) => CARRIED[name].some((key) =>
      touched.has(key) && (name !== 'day_windows' || datesKnown || !WINDOW_KEYS.includes(key as keyof ArrangeInputs)))
    // 点了“另选地点”还没选定的起终点：卡上的还是旧的，不带
    const open = { start_point: pickStart.value && !startPoint.value, end_point: pickEnd.value && !endPoint.value }
    // 还没在地图上定位的地点（如点了“更换地点”还没选）也不带，免得盖掉已存的起终点
    const unlocated = (name: string) => suggested[name]?.state === 'value' && !endpointLocated(suggested[name].value)
    let names = Object.keys(CARRIED).filter((name) => suggested[name] && chosen(name) &&
      !open[name as keyof typeof open] && !((name === 'start_point' || name === 'end_point') && unlocated(name)))
    // 改短行程时卡片会去掉已存的某天单独时间：这类删除自动保存认不出，不带日期和时段，留给出行条件页核对
    const saved = c?.known.day_windows
    const kept = suggested.day_windows?.value?.overrides ?? {}
    const dropsSaved = Boolean(suggested.day_windows) && saved?.state === 'value' && Object.keys(saved.value?.overrides ?? {}).some((day) => !(day in kept))
    const skipped = names.some((name) => name === 'dates' || name === 'day_windows') && dropsSaved
    if (skipped) names = names.filter((name) => name !== 'dates' && name !== 'day_windows')
    const changes = names
      .map((name) => ({ field: name, state: suggested[name].state, value: suggested[name].state === 'value' ? suggested[name].value : null,
        strength: suggested[name].strength ?? null, provenance: { channel: 'text' }, base_revision: bases[name] }))
    // 刚改的没核对成功、日期还没选时卡上的条件不作数：选过的都没带过去，也要说一声
    let carried = !skipped && (usable || !touched.size)
    if (changes.length) {
      error.value = ''
      // 按自动保存存：会顺带删改分日安排等的修改、别处刚改过的条件，后端会退回，留给游客在出行条件页核对
      carried = await travel.saveRequirements(changes, [], { quiet: true, autosave: true })
        .then((result) => carried && !result.rejected.length, () => false)
    }
    if (!carried) travel.state.notice = '卡片上选的条件没有全部带过去，请到「出行条件」核对后保存。'
    await router.push('/basket')
  } finally {
    switching.value = false
  }
}

async function submit() {
  if (!card.value || !api.value || hint.value || busy.value || submitting.value || switching.value) return
  submitting.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.value.submit(card.value, submissionIdFor(card.value.card_id))
    await travel.refresh({ includeCandidate: false }).catch(() => undefined)
    if (result.free_period_notices?.length) travel.state.notice = result.free_period_notices.join(' ')
    await router.push(`/trip/jobs/${result.job.job_id}`)
  } catch (problem) {
    handleError(problem)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="page v2-page v2-req v2-arrange">
    <header class="v2-req-head">
      <small>汴梁智游 · 帮我安排</small>
      <h1>帮我安排</h1>
      <p class="v2-arrange-lead">说清时间和人数，小汴梁先给一组排得下的地点。满意就生成行程，生成后还能接着改。</p>
      <a class="text-link v2-arrange-switch" href="/basket" :aria-disabled="switching || undefined"
        @click.prevent="switchToBasket">想自己挑地点、调预算？自己细选<ArrowRight :size="14" aria-hidden="true" /></a>
    </header>

    <p v-if="loadError" class="v2-error" role="alert">{{ loadError }} <button class="text-link" type="button" @click="load">重试</button></p>
    <p v-else-if="!card" class="v2-muted">正在准备卡片……</p>

    <template v-else-if="card.state === 'ready'">
      <section class="v2-req-section" aria-labelledby="v2-arrange-ready">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">齐</span>
          <div><h2 id="v2-arrange-ready">条件都齐了</h2><p>这趟行程想玩想吃的和出行条件都已确认，可以直接生成。</p></div>
        </div>
        <div class="v2-req-card v2-arrange-echo">
          <dl>
            <dt>时间</dt><dd>{{ windowLabel(card) }}</dd>
            <template v-if="party"><dt>人数</dt><dd>{{ party }} 人</dd></template>
            <template v-if="card.start_point || card.start_label"><dt>起点</dt><dd>{{ card.start_point?.label || card.start_label }}</dd></template>
            <template v-if="card.end_point || card.end_label"><dt>终点</dt><dd>{{ card.end_point?.label || card.end_label }}</dd></template>
            <template v-if="userItems.length"><dt>想去想吃</dt><dd>{{ userItems.map((item) => item.title).join('、') }}</dd></template>
            <template v-for="row in echo" :key="row.field"><dt>{{ row.label }}</dt><dd>{{ row.text }}</dd></template>
          </dl>
        </div>
      </section>
    </template>

    <template v-else>
      <p v-if="notice" class="v2-arrange-notice" role="status">{{ notice }}</p>

      <!-- 一、时间 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-time">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">一</span>
          <div><h2 id="v2-arrange-time">什么时候</h2><p data-testid="arrange-window">{{ dateAsk != null ? '日期待选' : windowLabel(card) }}</p></div>
        </div>
        <div class="v2-req-card">
          <p v-if="dateAsk != null" class="v2-arrange-notice" role="status" data-testid="arrange-date-ask">{{ dateAskText }}</p>
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>出发</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="什么时候出发">
              <label><input type="radio" name="arrange-departure" :checked="departure === 'now'" :disabled="busy" @change="setDeparture('now')" />现在出发</label>
              <label><input type="radio" name="arrange-departure" :checked="departure === 'specified'" :disabled="busy" @change="setDeparture('specified')" />指定日期</label>
            </div>
            <label v-if="departure === 'specified'" class="v2-arrange-inline">出发日期
              <input v-model="draftDate" type="date" aria-label="出发日期" @change="draftDate && pickDate(draftDate)" /></label>
          </div>
          <div v-if="dateAsk == null" class="v2-field-row">
            <div class="v2-field-heading"><h2>返程</h2></div>
            <label class="v2-arrange-inline">返程日期
              <input v-model="draftReturn" type="date" aria-label="返程日期" :min="card.dates.start_date"
                :max="addDays(card.dates.start_date, MAX_DAYS - 1)" :disabled="busy" @change="setReturn(draftReturn)" /></label>
            <p class="v2-muted">{{ multiDay ? '每天各推荐一组地点。' : `只玩 1 天；玩多天就改返程日期，最多 ${MAX_DAYS} 天。` }}</p>
          </div>
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>每天玩多久</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="每天玩多久">
              <label v-for="(label, value) in DURATION_LABELS" :key="value">
                <input type="radio" name="arrange-duration" :checked="duration === value" :disabled="busy" @change="setDuration(value)" />{{ label }}</label>
            </div>
            <!-- 日期待选时卡片是按“现在”算的，开始时间和推荐都不作数，先不显示，选好日期再按那天重算。 -->
            <p v-if="dateAsk != null" class="v2-muted" data-testid="arrange-wait-date">选好日期后再定开始时间。</p>
            <template v-else>
              <div class="v2-arrange-times">
                <label>{{ !multiDay ? '开始' : card.inputs.depart_at ? '第 2 天起几点开始' : '每天几点开始' }}<input type="time" :value="dailyStart" aria-label="开始时间" @change="setStart(clockOf($event))" /></label>
                <label v-if="duration === 'custom' && !(arriveByOn && !multiDay) && (!multiDay || editableDays('end').length)">{{ !multiDay ? '结束' : card.inputs.depart_at ? '第 2 天起几点结束' : '每天几点结束' }}<input type="time" :value="dailyEnd" aria-label="结束时间" @change="edit({ end: clockOf($event), duration: 'custom', ...keepOwnDays('end', true) })" /></label>
              </div>
              <ul v-if="multiDay" class="v2-arrange-day-windows" data-testid="arrange-day-windows">
                <li v-for="day in card.days" :key="day.date">{{ dayWindowLabel(day) }}</li>
              </ul>
            </template>
          </div>
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>赶时间回去</h2></div>
            <label class="v2-check"><input type="checkbox" :checked="arriveByOn" @change="setArriveBy" />{{ multiDay ? '返程那天' : '' }}要按时到车站或别处（比如赶火车）</label>
            <template v-if="arriveByOn">
              <label class="v2-arrange-inline">{{ returnLabel }}最晚几点到<input v-model="draftArrive" type="time" aria-label="最晚到达时间" @change="setArriveTime" /></label>
              <p class="v2-muted">坐火车的话，填你最晚要几点到车站，不是开车时间。</p>
              <EndpointInput name="end_point" :model-value="card.inputs.arrive_by ? card.end_point : null" :places="places" shortcuts
                :start-point="card.start_point" @update:model-value="setArrivePoint" />
            </template>
          </div>
        </div>
      </section>

      <!-- 二、几个人 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-party">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">二</span>
          <div><h2 id="v2-arrange-party">几个人去</h2><p>门票按成人价估算；有学生、老人、儿童可以在自己细选里补。</p></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>人数</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="几个人去">
              <label v-for="size in PARTY_CHOICES" :key="size">
                <input type="radio" name="arrange-party" :checked="!moreParty && party === size" :disabled="busy" @change="setParty(size)" />{{ size }} 人</label>
              <label><input type="radio" name="arrange-party" :checked="moreParty" :disabled="busy" @change="setParty(null)" />更多</label>
            </div>
            <label v-if="moreParty" class="v2-arrange-inline">实际人数
              <input type="number" min="4" max="20" :value="party && party > 3 ? party : ''" aria-label="实际人数" @change="setPartyCount" /></label>
          </div>
        </div>
      </section>

      <!-- 三、去哪儿 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-where">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">三</span>
          <div><h2 id="v2-arrange-where">去哪儿</h2><p>按你的时间核对过营业和路程，排得下才推荐。不喜欢哪一个可以单独换。</p></div>
        </div>
        <div class="v2-req-card v2-arrange-where">
          <div class="v2-arrange-focus" role="radiogroup" aria-label="推荐方向">
            <button v-for="(label, value) in FOCUS_LABELS" :key="value" type="button" role="radio" :disabled="busy"
              :aria-checked="(card.inputs.focus ?? 'none') === value" @click="setFocus(value)">{{ label }}</button>
          </div>

          <div v-if="userItems.length" class="v2-arrange-group">
            <h3>你选的</h3>
            <ul class="v2-arrange-items">
              <li v-for="item in userItems" :key="item.item_id" data-testid="arrange-manual">
                <div class="v2-arrange-thumb"><Cover :media="null" :title="item.title" :type="itemKind(item)" /></div>
                <div><strong>{{ item.title }}</strong><small>{{ item.priority === 'must' ? (item.group === 'eat' ? '必吃' : '必去') : item.group === 'eat' ? '想吃' : '想去' }}</small></div>
              </li>
            </ul>
          </div>
          <ul v-if="card.pending_changes.length" class="v2-arrange-pending" aria-label="提交时一并确认">
            <li v-for="change in card.pending_changes" :key="(change.after ?? change.before)?.item_id">{{ changeText(change) }}</li>
          </ul>

          <p v-if="dateAsk != null" class="v2-arrange-empty">选好日期后，小汴梁再按那天的时间推荐。</p>
          <template v-else>
            <p v-if="focusMissedHint(card)" class="v2-arrange-focus-miss" role="note">{{ focusMissedHint(card) }}</p>
            <div v-for="(day, dayIndex) in card.days" :key="day.date" class="v2-arrange-group" :aria-busy="busy" data-testid="arrange-day">
              <div class="v2-arrange-rec-head">
                <h3><Sparkles :size="15" aria-hidden="true" />{{ multiDay ? `第 ${dayIndex + 1} 天 · ${dayLabel(day.date)}` : day.recommendation?.title || '小汴梁推荐' }}</h3>
                <button v-if="day.recommendation" type="button" class="v2-arrange-next" :disabled="busy"
                  :aria-label="multiDay ? `第 ${dayIndex + 1} 天换一组` : undefined" @click="nextSet(day)">
                  <RefreshCw :size="14" aria-hidden="true" />换一组</button>
                <button v-else-if="card.inputs.picks?.[day.date]?.skip_sets?.length" type="button" class="v2-arrange-next" :disabled="busy" @click="restartSets(day)">
                  <RefreshCw :size="14" aria-hidden="true" />从头再看</button>
              </div>
              <p v-if="day.recommendation?.reason" class="v2-muted">{{ day.recommendation.reason }}</p>
              <p v-if="!day.recommendation" class="v2-arrange-empty">{{ day.note || '这个时段没有排得下的推荐，换个时间或延长一点试试。' }}</p>
              <template v-else>
                <ol class="v2-arrange-items">
                  <li v-for="(item, index) in day.recommendation.items" :key="item.item_id" data-testid="arrange-recommended">
                    <div class="v2-arrange-thumb"><Cover :media="null" :title="item.title" :type="itemKind(item)" /></div>
                    <div>
                      <strong>{{ item.title }}</strong>
                      <small>{{ dayIndex === 0 && index === 0 && card.start_label === OPEN_START ? '第一站' : item.group === 'eat' ? '必吃' : '必去' }}</small>
                      <p v-if="item.reason && item.reason !== day.recommendation.reason">{{ item.reason }}</p>
                    </div>
                    <button type="button" class="button v2-arrange-swap" :aria-expanded="swapping?.item_id === item.item_id"
                      :aria-label="`换掉${item.title}`" :disabled="busy" @click="openSwap(day, item)"><Shuffle :size="14" aria-hidden="true" />换一个</button>
                    <div v-if="swapping?.item_id === item.item_id" class="v2-arrange-options">
                      <p v-if="swapping.options === null" class="v2-muted">正在找排得下的替换……</p>
                      <p v-else-if="!swapping.options.length" class="v2-muted">这个时段没有能替换它、又排得下的地方。</p>
                      <button v-for="option in swapping.options ?? []" :key="option.item_id" type="button" class="v2-arrange-option"
                        @click="swap(option)"><strong>{{ option.title }}</strong><small v-if="option.finish_by">约 {{ option.finish_by }} {{ finishWords(dayIndex) }}</small></button>
                    </div>
                  </li>
                </ol>
                <p v-if="day.recommendation.finish_by" class="v2-muted v2-arrange-finish">
                  按这组走，约 {{ day.recommendation.finish_by }} {{ finishWords(dayIndex) }}。</p>
              </template>
            </div>
          </template>
        </div>
      </section>

      <!-- 四、起终点 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-ends">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">四</span>
          <div><h2 id="v2-arrange-ends">从哪出发</h2></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>起点</h2></div>
            <p v-if="card.known.start_point && !card.inputs.start_point" class="v2-muted">沿用你之前填的：{{ card.start_point?.label || OPEN_START }}</p>
            <template v-else>
              <div class="v2-segment" role="radiogroup" aria-label="起点">
                <label><input type="radio" name="arrange-start" :checked="!pickStart && !startPoint" :disabled="busy" @change="setStartChoice('first_stop')" />{{ OPEN_START }}</label>
                <label><input type="radio" name="arrange-start" :checked="pickStart || Boolean(startPoint)" :disabled="busy" @change="setStartChoice('point')" />自定义出发地点</label>
              </div>
              <p v-if="!pickStart && !startPoint" class="v2-muted">当天从第一站开始算，不算去第一站的路程和车费；行程里会附上去第一站的导航。</p>
              <EndpointInput v-else name="start_point" :model-value="startPoint ?? unlocatedSaved('start_point')" :places="places" shortcuts
                @update:model-value="edit({ start_point: $event })" />
            </template>
            <template v-if="multiDay && dateAsk == null">
              <label class="v2-arrange-inline">第一天几点开始玩<input type="time" :value="card.days[0].window.start" aria-label="第一天开始时间"
                :disabled="busy" @change="setFirstStart(clockOf($event))" /></label>
              <p class="v2-muted">第一天到得晚就填到达的时间，第 2 天起照每天的时间。</p>
            </template>
          </div>
          <div v-if="!arriveByOn" class="v2-field-row">
            <div class="v2-field-heading"><h2>终点</h2></div>
            <p v-if="card.known.end_point && !card.inputs.end_point" class="v2-muted">沿用你之前填的：{{ card.end_point?.label || OPEN_END }}</p>
            <template v-else>
              <div class="v2-segment" role="radiogroup" aria-label="终点">
                <label><input type="radio" name="arrange-end" :checked="!pickEnd && !endPoint && !endAtLast" :disabled="busy" @change="setEnd(startOpen ? 'last' : 'same')" />{{ startOpen ? OPEN_END : '回到出发地点' }}</label>
                <label v-if="!startOpen"><input type="radio" name="arrange-end" :checked="endAtLast" :disabled="busy" @change="setEnd('last')" />{{ OPEN_END }}</label>
                <label><input type="radio" name="arrange-end" :checked="pickEnd || Boolean(endPoint)" :disabled="busy" @change="setEnd('point')" />另选终点</label>
              </div>
              <EndpointInput v-if="pickEnd || endPoint" name="end_point" :model-value="endPoint ?? unlocatedSaved('end_point')" :places="places" shortcuts
                :start-point="card.start_point" @update:model-value="edit({ end_point: $event })" />
            </template>
          </div>
        </div>
      </section>

      <!-- 五、预算 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-budget">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">五</span>
          <div><h2 id="v2-arrange-budget">预算</h2></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>上限</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="预算">
              <label v-if="card.known.budget?.state === 'value'"><input type="radio" name="arrange-budget" :checked="budgetChoice === 'keep'" :disabled="busy" @change="setBudget('keep')" />沿用已设的</label>
              <label><input type="radio" name="arrange-budget" :checked="budgetChoice === 'none'" :disabled="busy" @change="setBudget('none')" />暂不设上限</label>
              <label><input type="radio" name="arrange-budget" :checked="budgetChoice === 'custom'" :disabled="busy" @change="setBudget('custom')" />设一个上限</label>
            </div>
            <p v-if="budgetChoice === 'none'" class="v2-muted">行程里照样会显示费用估算。</p>
            <p v-else-if="budgetChoice === 'keep'" class="v2-muted">{{ echoRows(card).find((row) => row.field === 'budget')?.text }}</p>
            <label v-else class="v2-arrange-inline">每人全程（元）
              <input v-model.number="draftBudget" type="number" min="1" step="1" aria-label="每人预算" @change="saveBudget" /></label>
          </div>
        </div>
      </section>

      <section v-if="echo.length || card.notes.length" class="v2-arrange-known" aria-label="沿用与说明">
        <template v-if="echo.length">
          <h3>沿用你之前填的</h3>
          <dl><template v-for="row in echo" :key="row.field"><dt>{{ row.label }}</dt><dd>{{ row.text }}</dd></template></dl>
        </template>
        <ul v-if="card.notes.length" class="v2-arrange-notes">
          <li v-for="note in card.notes" :key="note">{{ note }}</li>
        </ul>
      </section>
    </template>

    <div v-if="card" class="v2-req-bar" role="region" aria-label="生成行程">
      <div class="v2-req-bar-inner">
        <p class="v2-req-bar-status" :class="{ 'is-pending': hint || busy }" aria-live="polite">
          <span>{{ busy ? '正在按新条件核对推荐……' : hint || summary }}</span>
          <span v-if="error" class="v2-error" role="alert">{{ error }}</span>
        </p>
        <div class="v2-req-bar-actions">
          <button class="button primary" type="button" :disabled="Boolean(hint) || busy || submitting" @click="submit">
            <RefreshCw v-if="submitting" :size="15" class="spin" aria-hidden="true" />
            {{ card.state === 'ready' ? '直接生成行程' : '用这些生成行程' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
