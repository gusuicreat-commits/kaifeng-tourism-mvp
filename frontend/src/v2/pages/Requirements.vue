<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ShoppingBasket } from 'lucide-vue-next'
import FieldCard from '../components/FieldCard.vue'
import EndpointInput from '../components/EndpointInput.vue'
import LodgingCard from '../components/LodgingCard.vue'
import ExpenseEntry from '../components/ExpenseEntry.vue'
import BudgetSummary from '../components/BudgetSummary.vue'
import { ApiError, errorMessage } from '../client'
import {
  defaultFields,
  dateRange,
  fieldChange,
  MEAL_SUGGESTIONS,
  REQUIRED_FIELDS,
  VARIABLE_STRENGTH,
} from '../requirements'
import { travel } from '../store'
import { fieldLabel, requirementLink } from '../utils'
import { CATEGORY_LABELS, needsPartyBreakdown } from '../tripDetails'
import type { CatalogItem, FieldState, FieldValue, Gap, Json } from '../types'
const router = useRouter(),
  route = useRoute()
const fields = reactive(defaultFields()),
  dirty = reactive(new Set<string>()),
  errors = ref<Record<string, string[]>>({})
const places = ref<CatalogItem[]>([]),
  reasons = ref<Json[]>([]),
  saving = ref(false)
const taste = ref(''),
  exclusions = ref(''),
  budgetAmount = ref<string | number>(100),
  breakdown = ref(false)
const breakdownValues = reactive<Json>({ adult: 0, child: 0, senior: 0, student: 0 })
const mealDrafts = reactive<Record<string, Json>>({})
const days = computed(() => dateRange(fields.dates.value.start_date, fields.dates.value.end_date))
const datesSaved = computed(() => fields.dates.state === 'value' && !dirty.has('dates') &&
  travel.state.requirements?.fields.dates?.state === 'value' &&
  travel.state.requirements.fields.dates.value.start_date === fields.dates.value.start_date &&
  travel.state.requirements.fields.dates.value.end_date === fields.dates.value.end_date)
const partyNeeded = computed(() => !travel.state.requirements?.fields.party?.value?.breakdown &&
  needsPartyBreakdown(travel.state.candidate, travel.state.job, travel.state.itinerary))
const outdatedWindows = computed(() =>
  Object.keys(fields.day_windows.value.overrides).filter((day) => !days.value.includes(day)),
)
const outdatedMeals = computed(() =>
  Object.values(mealDrafts).filter((meal) => meal.enabled && !days.value.includes(meal.date)),
)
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
      name !== 'entry_authorizations' || entryGaps.value.length || fields[name].state === 'value',
  ),
)
const fieldGroups = [
  { id: 'departure', title: '出发与返回', fields: ['dates', 'day_windows', 'start_point', 'end_point'] },
  { id: 'transport', title: '同行与交通', fields: ['party', 'transport_modes', 'walking_limit'] },
  { id: 'food', title: '吃什么', fields: ['meal_authorizations', 'spiciness', 'taste_preferences', 'dietary_exclusions'] },
  { id: 'pace', title: '预算与节奏', fields: ['budget', 'pace', 'rest', 'play_eat_focus', 'visit_durations', 'crowd_preferences', 'entry_authorizations'] },
]
const mealNames: Record<string, string> = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐' }
const categoryNames = CATEGORY_LABELS
function hydrate() {
  const defaults = defaultFields()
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
  }
  taste.value = fields.taste_preferences.value.join('、')
  exclusions.value = fields.dietary_exclusions.value.map((v: Json) => v.text).join('、')
  budgetAmount.value = fields.budget.value.amount_minor / 100
  breakdown.value = !!fields.party.value.breakdown
  Object.assign(
    breakdownValues,
    { adult: 0, child: 0, senior: 0, student: 0 },
    fields.party.value.breakdown || {},
  )
  for (const key of Object.keys(mealDrafts)) delete mealDrafts[key]
  for (const meal of fields.meal_authorizations.value.meals) {
    const suggestion = MEAL_SUGGESTIONS[meal.meal as keyof typeof MEAL_SUGGESTIONS]
    const substitution = fields.meal_authorizations.value.snack_substitutions?.find(
      (row: Json) => row.date === meal.date && row.meal === meal.meal,
    )
    mealDrafts[`${meal.date}:${meal.meal}`] = {
      ...structuredClone(suggestion),
      ...meal,
      snack_item: substitution?.item_id || '',
      enabled: true,
      confirmed: !!meal.window && !!meal.stay_min,
    }
  }
  dirty.clear()
}
function ensureMeals() {
  for (const day of days.value)
    for (const [meal, suggestion] of Object.entries(MEAL_SUGGESTIONS)) {
      const key = `${day}:${meal}`
      mealDrafts[key] ??= {
        date: day,
        meal,
        ...structuredClone(suggestion),
        snack_item: '',
        enabled: false,
        confirmed: false,
      }
    }
}
watch(
  () => `${travel.state.trip?.trip_id}:${travel.state.requirements?.revision}`,
  async () => {
    if (!saving.value) hydrate()
    ensureMeals()
    await nextTick()
    if (route.hash)
      document.getElementById(decodeURIComponent(route.hash.slice(1)))?.scrollIntoView()
  },
  { immediate: true },
)
watch(days, ensureMeals)
function edit(name: string) {
  fields[name].state = 'value'
  dirty.add(name)
}
function confirmMeal(key: string) {
  mealDrafts[key].confirmed = true
  edit('meal_authorizations')
}
function removeOutdatedMeals() {
  for (const meal of outdatedMeals.value) meal.enabled = false
  edit('meal_authorizations')
}
function removeOutdatedWindows() {
  for (const day of outdatedWindows.value) delete fields.day_windows.value.overrides[day]
  edit('day_windows')
}
function removeRest(index: string | number) {
  fields.rest.value.windows.splice(Number(index), 1)
  edit('rest')
}
function setState(name: string, state: string) {
  fields[name].state = state as FieldState
  dirty.add(name)
}
function setStrength(name: string, strength: string) {
  fields[name].strength = strength as 'hard' | 'soft'
  edit(name)
}
function changeStart() {
  if (fields.dates.value.end_date < fields.dates.value.start_date)
    fields.dates.value.end_date = fields.dates.value.start_date
}
function changeRest() {
  if (!fields.rest.value.needed) fields.rest.value.windows = []
}
function addRest() {
  fields.rest.value.needed = true
  fields.rest.value.windows.push({ start: '14:00', end: '16:00', duration_min: 20 })
  edit('rest')
}
async function save() {
  reasons.value = []
  errors.value = {}
  const changes: Json[] = []
  if (dirty.has('dates') && fields.dates.state === 'value' && !days.value.length)
    errors.value.dates = ['请选择连续 1–3 天']
  for (const name of dirty) {
    if (name === 'dates' && errors.value.dates) continue
    let field: FieldValue = JSON.parse(JSON.stringify(fields[name]))
    if (field.state === 'value') {
      if ((name === 'start_point' || name === 'end_point') && !field.value.label?.trim()) {
        errors.value[name] = ['请先选择地点']
        continue
      }
      if (name === 'party') field.value.breakdown = breakdown.value ? { ...breakdownValues } : null
      if (name === 'taste_preferences')
        field.value = taste.value
          .split(/[、,，]/)
          .map((s) => s.trim())
          .filter(Boolean)
      if (name === 'dietary_exclusions')
        field.value = exclusions.value
          .split(/[、,，]/)
          .map((s) => s.trim())
          .filter(Boolean)
          .map((text) => ({ text }))
      if (name === 'budget') field.value.amount_minor = Math.round(Number(budgetAmount.value) * 100)
      if (name === 'visit_durations')
        field.value = Object.fromEntries(
          Object.entries(field.value).filter(
            ([, value]) => (value as Json).minutes !== '' && (value as Json).minutes !== null,
          ),
        )
      if (name === 'meal_authorizations') {
        const chosen = Object.values(mealDrafts).filter((meal) => meal.enabled)
        if (chosen.some((meal) => !meal.confirmed)) {
          errors.value[name] = ['请逐餐确认建议窗口与停留时长后再保存']
          continue
        }
        field.value.meals = chosen.map(({ date, meal, window, stay_min }) => ({
          date,
          meal,
          window,
          stay_min,
        }))
        field.value.snack_substitutions = chosen
          .filter((meal) => meal.snack_item)
          .map(({ date, meal, snack_item }) => ({ date, meal, item_id: snack_item }))
      }
    }
    changes.push(fieldChange(name, field))
  }
  if (!changes.length) {
    if (!dirty.size) travel.state.notice = '没有未保存的条件'
    return
  }
  saving.value = true
  try {
    const result = await travel.saveRequirements(changes)
    for (const applied of result.applied as Json[]) dirty.delete(applied.field)
    for (const rejected of result.rejected)
      errors.value[rejected.field] = [errorMessage(rejected.reason)]
  } catch (error) {
    if (error instanceof ApiError) {
      for (const rejected of error.data.rejected || [])
        errors.value[rejected.field] = [errorMessage(rejected.reason)]
      if (error.status === 409) hydrate()
    }
    throw error
  } finally {
    saving.value = false
  }
}
async function generate() {
  reasons.value = []
  try {
    const job = await travel.startJob()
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
  <div class="page v2-page">
    <div class="v2-heading">
      <div>
        <small>安排这趟旅行的时间与落脚点</small>
        <h1>出行条件</h1>
      </div>
      <RouterLink class="v2-round-action" to="/basket" aria-label="查看兴趣快照" title="查看兴趣快照">
        <ShoppingBasket :size="19" aria-hidden="true" />
      </RouterLink>
    </div>
    <div class="v2-panel v2-missing">
      <strong
        >还缺：{{
          travel.state.requirements?.missing_key_requirements.map(fieldLabel).join('、') ||
          '关键条件已齐'
        }}</strong
      >
      <div class="v2-inline">
        <RouterLink
          v-for="name in travel.state.requirements?.missing_key_requirements"
          :key="name"
          :to="requirementLink(name)"
          class="text-link"
          >填写{{ fieldLabel(name) }} →</RouterLink
        >
      </div>
      <p v-if="dirty.size" class="v2-muted">有 {{ dirty.size }} 组未保存修改</p>
      <p
        v-for="entry in travel.state.requirements?.needs_recheck"
        :key="entry.field"
        class="v2-error"
      >
        {{ fieldLabel(entry.field) }}需要按旅行日期重新确认
      </p>
    </div>
    <div class="v2-requirement-grid">
      <fieldset v-for="group in fieldGroups" :key="group.id" class="v2-form-group">
        <legend>{{ group.title }}</legend>
        <form :id="`v2-requirements-${group.id}`" novalidate @submit.prevent="travel.run(save)">
        <FieldCard
          v-for="name in group.fields.filter((field) => names.includes(field))"
          :key="name"
          :name="name"
          :class="{ 'v2-needs-attention': name === 'party' && partyNeeded }"
          :field="fields[name]"
          :required="REQUIRED_FIELDS.has(name)"
          :strength="VARIABLE_STRENGTH.has(name)"
          :errors="errors[name]"
          :unlimited-label="name === 'meal_authorizations' ? '不用安排 / 不限' : undefined"
          @edit="edit(name)"
          @state="setState(name, $event)"
          @strength="setStrength(name, $event)"
        >
          <template v-if="name === 'dates'"
            ><div class="v2-form-grid">
              <label
                >开始日期<input
                  v-model="fields.dates.value.start_date"
                  type="date"
                  aria-label="开始日期"
                  @change="changeStart()" /></label
              ><label
                >结束日期<input
                  v-model="fields.dates.value.end_date"
                  type="date"
                  aria-label="结束日期"
              /></label>
            </div>
            <p v-if="!days.length" class="v2-error">请选择连续 1–3 天</p>
            <small v-else>连续 {{ days.length }} 天；多日行程需要填写每晚住宿。</small></template
          >
          <template v-else-if="name === 'day_windows'"
            ><div class="v2-form-grid">
              <label
                >每日开始<input
                  v-model="fields.day_windows.value.default.start"
                  type="time"
                  aria-label="每日开始" /></label
              ><label
                >每日结束<input
                  v-model="fields.day_windows.value.default.end"
                  type="time"
                  aria-label="每日结束"
              /></label>
            </div>
            <details>
              <summary>逐日调整时间窗</summary>
              <div v-if="outdatedWindows.length" class="v2-notice">
                旧日期时间窗：{{ outdatedWindows.join('、') }}，已超出当前旅行日期。
                <button type="button" class="button" @click="removeOutdatedWindows">
                  移除旧日期时间窗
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
          <EndpointInput
            v-else-if="(name === 'start_point' || name === 'end_point') && fields[name].state === 'value'"
            :model-value="fields[name].value"
            :name="name"
            :places="places"
            :start-point="fields.start_point.state === 'value' ? fields.start_point.value : null"
            @update:model-value="fields[name].value = $event; edit(name)"
          />
          <template v-else-if="name === 'party'"
            ><p v-if="partyNeeded" class="v2-error">请填写人群构成（成人 / 儿童 / 老人…）</p><label
              >人数<input
                v-model.number="fields.party.value.size"
                type="number"
                min="1"
                max="20"
                aria-label="人数" /></label
            ><label class="v2-check"
              ><input v-model="breakdown" type="checkbox" />填写人群构成（可不填）</label
            >
            <div v-if="breakdown" class="v2-form-grid">
              <label
                v-for="[key, label] in Object.entries({
                  adult: '成人',
                  child: '儿童',
                  senior: '老人',
                  student: '学生',
                })"
                :key="key"
                >{{ label
                }}<input
                  v-model.number="breakdownValues[key]"
                  type="number"
                  min="0"
                  :aria-label="label + '人数'"
              /></label></div
          ></template>
          <template v-else-if="name === 'transport_modes'"
            ><div class="v2-inline">
              <label
                v-for="[value, label] in Object.entries({
                  walk: '步行',
                  transit: '公交',
                  taxi: '出租车',
                  drive: '自驾',
                  bike: '骑行',
                })"
                :key="value"
                class="v2-check"
                ><input v-model="fields[name].value" type="checkbox" :value="value" />{{
                  label
                }}</label
              >
            </div></template
          >
          <label v-else-if="name === 'pace'"
            >节奏<select v-model="fields[name].value" aria-label="节奏">
              <option value="more">多逛一些</option>
              <option value="balanced">均衡安排</option>
              <option value="relaxed">轻松为主</option>
            </select></label
          >
          <label v-else-if="name === 'play_eat_focus'"
            >侧重<select v-model="fields[name].value" aria-label="游玩美食侧重">
              <option value="balanced">两者兼顾</option>
              <option value="play">游玩为主</option>
              <option value="eat">美食为主</option>
            </select></label
          >
          <label v-else-if="name === 'walking_limit'"
            >最多步行（公里）<input
              v-model.number="fields[name].value.max_km"
              type="number"
              min="0.1"
              step="0.1"
              aria-label="最多步行公里"
          /></label>
          <label v-else-if="name === 'spiciness'"
            >辣度上限<select v-model="fields[name].value.max" aria-label="辣度">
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
          <template v-else-if="name === 'meal_authorizations'"
            ><p class="v2-muted">选择交给系统安排的餐次，再确认时间与时长。</p>
            <div v-if="outdatedMeals.length" class="v2-notice">
              旧补餐授权已超出当前旅行日期：{{
                outdatedMeals.map((meal) => `${meal.date} ${mealNames[meal.meal]}`).join('、')
              }}。
              <button type="button" class="button" @click="removeOutdatedMeals">
                移除旧日期补餐授权
              </button>
            </div>
            <div v-for="day in days" :key="day">
              <h3>{{ day }}</h3>
              <div v-for="meal in Object.keys(mealNames)" :key="meal" class="v2-meal">
                <label class="v2-check"
                  ><input v-model="mealDrafts[`${day}:${meal}`].enabled" type="checkbox" />{{
                    mealNames[meal]
                  }}</label
                ><template v-if="mealDrafts[`${day}:${meal}`].enabled"
                  ><div
                    class="v2-form-grid"
                    @change="mealDrafts[`${day}:${meal}`].confirmed = false"
                  >
                    <label
                      >窗口开始<input
                        v-model="mealDrafts[`${day}:${meal}`].window.start"
                        type="time"
                        :aria-label="`${day}${mealNames[meal]}开始`" /></label
                    ><label
                      >窗口结束<input
                        v-model="mealDrafts[`${day}:${meal}`].window.end"
                        type="time"
                        :aria-label="`${day}${mealNames[meal]}结束`" /></label
                    ><label
                      >停留分钟<input
                        v-model.number="mealDrafts[`${day}:${meal}`].stay_min"
                        type="number"
                        min="1"
                        :aria-label="`${day}${mealNames[meal]}停留分钟`" /></label
                    ><label v-if="snackTargets.length"
                      >用素材中的美食代餐<select
                        v-model="mealDrafts[`${day}:${meal}`].snack_item"
                        :aria-label="`${day}${mealNames[meal]}代餐`"
                      >
                        <option value="">不以美食素材代餐</option>
                        <option
                          v-for="target in snackTargets"
                          :key="target.item_id"
                          :value="target.item_id"
                        >
                          {{ target.title }}
                        </option>
                      </select></label
                    >
                  </div>
                  <button type="button" class="button" @click="confirmMeal(`${day}:${meal}`)">
                    {{
                      mealDrafts[`${day}:${meal}`].confirmed
                        ? '已确认此餐参数'
                        : '确认此餐时间与时长'
                    }}
                  </button></template
                >
              </div>
            </div></template
          >
          <template v-else-if="name === 'rest'"
            ><label class="v2-check"
              ><input
                v-model="fields[name].value.needed"
                type="checkbox"
                @change="changeRest()"
              />需要固定休息</label
            ><template v-if="fields[name].value.needed"
              ><div
                v-for="(window, index) in fields[name].value.windows"
                :key="index"
                class="v2-form-grid"
              >
                <label>开始<input v-model="window.start" type="time" /></label
                ><label>结束<input v-model="window.end" type="time" /></label
                ><label
                  >分钟<input v-model.number="window.duration_min" type="number" min="1" /></label
                ><button type="button" @click="removeRest(index)">删除时段</button>
              </div>
              <button type="button" class="button" @click="addRest">添加休息时段</button></template
            ></template
          >
          <template v-else-if="name === 'budget'"
            ><label
              >金额（元）<input
                v-model="budgetAmount"
                type="number"
                min="0.01"
                step="0.01"
                aria-label="预算金额"
            /></label>
            <div class="v2-form-grid">
              <label
                >人数口径<select v-model="fields[name].value.per" aria-label="预算人数口径">
                  <option value="group">全体</option>
                  <option value="person">人均</option>
                </select></label
              ><label
                >日期口径<select v-model="fields[name].value.period" aria-label="预算日期口径">
                  <option value="trip">全程</option>
                  <option value="day">每日</option>
                </select></label
              ><label
                >额度口径<select v-model="fields[name].value.mode" aria-label="预算额度口径">
                  <option value="total">总额</option>
                  <option value="remaining">剩余额</option>
                </select></label
              >
            </div>
            <div class="v2-inline">
              <label
                v-for="[value, label] in Object.entries(categoryNames)"
                :key="value"
                class="v2-check"
                ><input v-model="fields[name].value.categories" type="checkbox" :value="value" />{{
                  label
                }}</label
              >
            </div></template
          >
          <template v-else-if="name === 'visit_durations'"
            ><p v-if="!durationTargets.length">请先确认素材篮中的景区或美食目标。</p>
            <label v-for="target in durationTargets" :key="target.item_id"
              >{{ target.title }} · 分钟<input
                type="number"
                min="10"
                max="600"
                :value="fields[name].value[target.item_id]?.minutes ?? ''"
                :aria-label="`${target.title}停留分钟`"
                @input="
                  fields[name].value[target.item_id] = {
                    minutes:
                      ($event.target as HTMLInputElement).value === ''
                        ? ''
                        : Number(($event.target as HTMLInputElement).value),
                  }
                " /></label
            ><small>这是你确认的规划参数，不代表景区官方建议。</small></template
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
              <p>{{ gap.date }} · {{ gap.place_id }} · 为 {{ gap.for_item_id }} 必要进入</p>
              <label class="v2-check"
                ><input
                  type="checkbox"
                  :checked="
                    fields[name].value.some(
                      (v: Json) =>
                        v.place_id === gap.place_id &&
                        v.for_item_id === gap.for_item_id &&
                        v.date === gap.date,
                    )
                  "
                  @change="
                    ($event.target as HTMLInputElement).checked
                      ? fields[name].value.push({
                          place_id: gap.place_id,
                          date: gap.date,
                          for_item_id: gap.for_item_id,
                        })
                      : (fields[name].value = fields[name].value.filter(
                          (v: Json) =>
                            !(
                              v.place_id === gap.place_id &&
                              v.for_item_id === gap.for_item_id &&
                              v.date === gap.date
                            ),
                        ))
                  "
                />允许必要进入（不增加完整游览目标）</label
              >
            </div></template
          >
        </FieldCard>
        <button v-if="group.id !== 'departure'" type="submit" hidden :disabled="travel.state.busy"></button>
        </form>
        <LodgingCard v-if="group.id === 'departure'" :days="days" :places="places" :dates-saved="datesSaved" :adult-count="fields.party.value.breakdown?.adult" />
      </fieldset>
    </div>
      <section class="v2-panel">
        <button class="button primary" type="submit" form="v2-requirements-departure" :disabled="travel.state.busy">
          保存出行条件
        </button>
        <p class="v2-muted">各项独立保存，被拒项目的原因显示在对应卡片下。</p>
      </section>
    <ExpenseEntry />
    <BudgetSummary :candidate-id="travel.state.candidate?.is_current_input ? travel.state.candidate.candidate_id : undefined" />
    <section class="v2-panel">
      <h2>生成此行方案</h2>
      <p v-if="dirty.size" class="v2-notice">请先保存当前修改</p>
      <div v-for="reason in reasons" :key="reason.code" class="v2-error">
        <p>{{ errorMessage(reason.code) }}</p>
        <RouterLink v-if="reason.code === 'interests_not_confirmed'" to="/basket" class="text-link"
          >去确认兴趣 →</RouterLink
        ><RouterLink
          v-for="field in reason.fields || []"
          :key="field"
          :to="requirementLink(field)"
          class="text-link v2-block"
          >去填{{ fieldLabel(field) }} →</RouterLink
        >
      </div>
      <button
        class="button primary"
        :disabled="travel.state.busy || !!dirty.size"
        @click="travel.run(generate)"
      >
        生成方案</button
      ><RouterLink
        v-if="travel.state.trip?.latest_job"
        :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
        class="text-link"
        >查看上次任务 →</RouterLink
      >
    </section>
  </div>
</template>
