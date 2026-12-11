<script setup lang="ts">
import { computed, ref } from 'vue'
import EndpointInput from './EndpointInput.vue'
import MealWindowInputs from './MealWindowInputs.vue'
import RequirementInputs from './RequirementInputs.vue'
import { travel } from '../store'
import { MEAL_LABELS as mealNames, MEAL_SUGGESTIONS } from '../requirements'
import type { CatalogItem, Endpoint, FieldValue, Json } from '../types'
const props = defineProps<{ name: string; field: FieldValue; days: string[]; startPoint?: Endpoint | null; allowLocation?: boolean }>()
const emit = defineEmits<{ edit: [] }>()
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
    <RequirementInputs v-if="['dates', 'day_windows', 'party', 'transport_modes', 'pace', 'walking_limit', 'budget', 'rest'].includes(name)"
      :name="name" :field="field" question @edit="emit('edit')" />
    <template v-else-if="name === 'start_point' || name === 'end_point'">
      <p v-if="loadError" class="v2-error">{{ loadError }}</p>
      <EndpointInput :model-value="field.value" :name="name" :places="places"
        :allow-location="allowLocation" :shortcuts="!allowLocation"
        :start-point="startPoint === undefined ? travel.state.requirements?.fields.start_point?.value : startPoint"
        @input="$event.stopPropagation()" @update:model-value="field.value = $event; emit('edit')" />
    </template>
    <label v-else-if="name === 'play_eat_focus'"
      >侧重<select v-model="field.value">
        <option value="balanced">两者兼顾</option>
        <option value="play">游玩为主</option>
        <option value="eat">美食为主</option>
      </select></label
    >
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
      <div v-for="day in days" :key="day" class="v2-inline">
        <small>{{ day }}</small>
        <label v-for="(label, meal) in mealNames" :key="meal" class="v2-check">
          <input type="checkbox" :aria-label="`${day} ${label}`"
            :checked="field.value.meals.some((row: Json) => row.date === day && row.meal === meal)"
            @change="toggleMeal(day, meal, ($event.target as HTMLInputElement).checked)" />{{ label }}
        </label>
      </div>
      <div
        v-for="meal in field.value.meals"
        :key="`${meal.date}:${meal.meal}`"
        class="v2-form-grid"
      >
        <strong>{{ meal.date }} {{ mealNames[meal.meal] }}</strong>
        <MealWindowInputs :meal="meal" :label="`${meal.date}${mealNames[meal.meal]}`" question />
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
        />{{ gap.date }} {{ gap.reason === 'backup_vendor_requires_choice' ? '同意去候补门店吃这道菜' : '同意只为看这场节目入园' }}
      </label>
    </template>
    <RouterLink v-else class="text-link" to="/trip/requirements">到出行条件页补充 →</RouterLink>
  </div>
</template>
