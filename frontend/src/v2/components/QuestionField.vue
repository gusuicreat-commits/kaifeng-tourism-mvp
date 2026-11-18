<script setup lang="ts">
import { computed, ref } from 'vue'
import EndpointInput from './EndpointInput.vue'
import { travel } from '../store'
import { dateRange, MEAL_SUGGESTIONS } from '../requirements'
import type { CatalogItem, Endpoint, FieldValue, Json } from '../types'
const props = defineProps<{ name: string; field: FieldValue; startPoint?: Endpoint | null }>()
const places = ref<CatalogItem[]>([]),
  loadError = ref('')
if (['start_point', 'end_point'].includes(props.name)) {
  void travel
    .request<{ items: CatalogItem[] }>('/catalog?type=place&limit=5000')
    .then((result) => {
      places.value = result.items
    })
    .catch((error) => {
      loadError.value = error.message
    })
}
const targets = computed(() => travel.state.snapshot?.entries || [])
const days = computed(() => {
  const dates = travel.state.requirements?.fields.dates
  return dates?.state === 'value' ? dateRange(dates.value.start_date, dates.value.end_date) : []
})
const textValue = computed({
  get: () =>
    props.field.value
      .map((value: string | Json) => (typeof value === 'string' ? value : value.text))
      .join('、'),
  set: (text: string) => {
    const values = text
      .split(/[、,，]/)
      .map((value) => value.trim())
      .filter(Boolean)
    props.field.value =
      props.name === 'dietary_exclusions' ? values.map((text) => ({ text })) : values
  },
})
const amount = computed({
  get: () => props.field.value.amount_minor / 100,
  set: (value: number) => {
    props.field.value.amount_minor = Math.round(value * 100)
  },
})
const mealNames: Record<string, string> = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐' }
const categories = {
  tickets: '门票',
  food: '餐饮',
  local_transport: '市内交通',
  lodging: '住宿',
  intercity_transport: '往返大交通',
  shopping: '购物',
  other: '其他',
}
function toggleMeal(date: string, meal: string, enabled: boolean) {
  props.field.value.meals = props.field.value.meals.filter(
    (row: Json) => row.date !== date || row.meal !== meal,
  )
  if (enabled)
    props.field.value.meals.push({
      date,
      meal,
      ...structuredClone(MEAL_SUGGESTIONS[meal as keyof typeof MEAL_SUGGESTIONS]),
    })
}
</script>
<template>
  <div class="v2-question-input">
    <div v-if="name === 'dates'" class="v2-form-grid">
      <label>开始日期<input v-model="field.value.start_date" type="date" required /></label>
      <label>结束日期<input v-model="field.value.end_date" type="date" required /></label>
    </div>
    <div v-else-if="name === 'day_windows'" class="v2-form-grid">
      <label>每日开始<input v-model="field.value.default.start" type="time" required /></label>
      <label>每日结束<input v-model="field.value.default.end" type="time" required /></label>
    </div>
    <template v-else-if="name === 'start_point' || name === 'end_point'">
      <p v-if="loadError" class="v2-error">{{ loadError }}</p>
      <EndpointInput v-model="field.value" :name="name" :places="places"
        :start-point="startPoint ?? travel.state.requirements?.fields.start_point?.value" />
    </template>
    <label v-else-if="name === 'party'"
      >人数<input v-model.number="field.value.size" type="number" min="1" max="20" required
    /></label>
    <div v-else-if="name === 'transport_modes'" class="v2-inline">
      <label
        v-for="(label, value) in {
          walk: '步行',
          transit: '公交',
          taxi: '出租车',
          drive: '自驾',
          bike: '骑行',
        }"
        :key="value"
        class="v2-check"
      >
        <input v-model="field.value" type="checkbox" :value="value" />{{ label }}
      </label>
    </div>
    <label v-else-if="name === 'pace'"
      >节奏<select v-model="field.value">
        <option value="more">多逛一些</option>
        <option value="balanced">均衡安排</option>
        <option value="relaxed">轻松为主</option>
      </select></label
    >
    <label v-else-if="name === 'play_eat_focus'"
      >侧重<select v-model="field.value">
        <option value="balanced">两者兼顾</option>
        <option value="play">游玩为主</option>
        <option value="eat">美食为主</option>
      </select></label
    >
    <label v-else-if="name === 'walking_limit'"
      >最多步行（公里）<input
        v-model.number="field.value.max_km"
        type="number"
        min="0.1"
        step="0.1"
        required
    /></label>
    <label v-else-if="name === 'spiciness'"
      >辣度上限<select v-model="field.value.max">
        <option value="none">不辣</option>
        <option value="mild">微辣</option>
        <option value="hot">可接受辣</option>
      </select></label
    >
    <label v-else-if="name === 'taste_preferences' || name === 'dietary_exclusions'"
      >逐项填写（顿号分隔）<input v-model="textValue"
    /></label>
    <template v-else-if="name === 'budget'">
      <label
        >预算金额（元）<input v-model.number="amount" type="number" min="0.01" step="0.01" required
      /></label>
      <div class="v2-form-grid">
        <label
          >人数口径<select v-model="field.value.per" required>
            <option disabled value="">请选择</option>
            <option value="person">人均</option>
            <option value="group">全体</option>
          </select></label
        >
        <label
          >日期口径<select v-model="field.value.period" required>
            <option disabled value="">请选择</option>
            <option value="day">每日</option>
            <option value="trip">全程</option>
          </select></label
        >
        <label
          >金额口径<select v-model="field.value.mode" required>
            <option disabled value="">请选择</option>
            <option value="total">总预算</option>
            <option value="remaining">剩余额度</option>
          </select></label
        >
      </div>
      <div class="v2-inline">
        <label v-for="(label, value) in categories" :key="value" class="v2-check"
          ><input v-model="field.value.categories" type="checkbox" :value="value" />{{
            label
          }}</label
        >
      </div>
    </template>
    <template v-else-if="name === 'rest'">
      <label class="v2-check"
        ><input
          v-model="field.value.needed"
          type="checkbox"
          @change="!field.value.needed && (field.value.windows = [])"
        />需要固定休息</label
      >
      <template v-if="field.value.needed">
        <div v-for="(window, index) in field.value.windows" :key="index" class="v2-form-grid">
          <label>休息窗口开始<input v-model="window.start" type="time" required /></label
          ><label>休息窗口结束<input v-model="window.end" type="time" required /></label
          ><label
            >休息分钟<input v-model.number="window.duration_min" type="number" min="1" required
          /></label>
          <button
            type="button"
            class="text-link"
            @click="field.value.windows.splice(Number(index), 1)"
          >
            移除此休息
          </button>
        </div>
        <button
          type="button"
          class="button"
          @click="field.value.windows.push({ start: '14:00', end: '16:00', duration_min: 20 })"
        >
          添加休息时段
        </button>
      </template>
    </template>
    <template v-else-if="name === 'crowd_preferences'">
      <label class="v2-check"
        ><input v-model="field.value.avoid_crowds" type="checkbox" />尽量避开人多</label
      ><label class="v2-check"
        ><input v-model="field.value.avoid_queues" type="checkbox" />尽量减少排队</label
      >
    </template>
    <template v-else-if="name === 'visit_durations'">
      <label
        v-for="target in targets.filter((item) => item.item_type !== 'program')"
        :key="target.item_id"
        >{{ target.title }}停留分钟
        <input
          type="number"
          min="1"
          :value="field.value[target.item_id]?.minutes"
          @input="
            field.value[target.item_id] = {
              minutes: Number(($event.target as HTMLInputElement).value),
            }
          "
        />
      </label>
    </template>
    <template v-else-if="name === 'session_preferences'">
      <div
        v-for="target in targets.filter((item) => item.item_type === 'program')"
        :key="target.item_id"
      >
        <label class="v2-check"
          ><input
            type="checkbox"
            :checked="!!field.value[target.item_id]"
            @change="
              ($event.target as HTMLInputElement).checked
                ? (field.value[target.item_id] = {
                    date: null,
                    window: { start: '12:00', end: '18:00' },
                  })
                : delete field.value[target.item_id]
            "
          />{{ target.title }}</label
        >
        <div v-if="field.value[target.item_id]" class="v2-form-grid">
          <label>场次日期<input v-model="field.value[target.item_id].date" type="date" /></label
          ><label
            >开始不早于<input
              v-model="field.value[target.item_id].window.start"
              type="time"
              required /></label
          ><label
            >开始早于<input v-model="field.value[target.item_id].window.end" type="time" required
          /></label>
        </div>
      </div>
    </template>
    <template v-else-if="name === 'meal_authorizations'">
      <p v-if="!days.length">请先在条件页明确旅行日期。</p>
      <div v-for="day in days" :key="day">
        <label v-for="(label, meal) in mealNames" :key="meal" class="v2-check"
          ><input
            type="checkbox"
            :checked="field.value.meals.some((row: Json) => row.date === day && row.meal === meal)"
            @change="toggleMeal(day, meal, ($event.target as HTMLInputElement).checked)"
          />{{ day }} {{ label }}</label
        >
      </div>
      <div
        v-for="meal in field.value.meals"
        :key="`${meal.date}:${meal.meal}`"
        class="v2-form-grid"
      >
        <strong>{{ meal.date }} {{ mealNames[meal.meal] }}</strong>
        <label>用餐窗口开始<input v-model="meal.window.start" type="time" required /></label
        ><label>用餐窗口结束<input v-model="meal.window.end" type="time" required /></label
        ><label
          >用餐分钟<input v-model.number="meal.stay_min" type="number" min="1" required
        /></label>
      </div>
    </template>
    <template v-else-if="name === 'entry_authorizations'">
      <label
        v-for="gap in travel.state.job?.result_ref?.needs?.filter(
          (row) => row.field === 'entry_authorizations',
        ) || []"
        :key="`${gap.place_id}:${gap.date}:${gap.for_item_id}`"
        class="v2-check"
      >
        <input
          type="checkbox"
          :checked="
            field.value.some(
              (row: Json) =>
                row.place_id === gap.place_id &&
                row.date === gap.date &&
                row.for_item_id === gap.for_item_id,
            )
          "
          @change="
            ($event.target as HTMLInputElement).checked
              ? field.value.push({
                  place_id: gap.place_id,
                  date: gap.date,
                  for_item_id: gap.for_item_id,
                })
              : (field.value = field.value.filter(
                  (row: Json) =>
                    row.place_id !== gap.place_id ||
                    row.date !== gap.date ||
                    row.for_item_id !== gap.for_item_id,
                ))
          "
        />{{ gap.date }} 允许为节目必要进入景区（不增加完整游览目标）
      </label>
    </template>
    <RouterLink v-else class="text-link" to="/trip/requirements">到出行条件页补充 →</RouterLink>
  </div>
</template>
