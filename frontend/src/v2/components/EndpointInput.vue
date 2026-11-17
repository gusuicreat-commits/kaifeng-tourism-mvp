<script setup lang="ts">
import { computed, ref } from 'vue'
import type { CatalogItem, Json } from '../types'
const props = defineProps<{ name: string; modelValue: Json; places: CatalogItem[] }>()
const emit = defineEmits<{ 'update:modelValue': [value: Json] }>()
const mode = ref(
  props.modelValue.lon !== undefined && props.modelValue.lon !== null ? 'coordinates' : 'place',
)
const prefix = computed(() => (props.name === 'start_point' ? '起点' : '终点'))
function update(values: Json) {
  emit('update:modelValue', { ...props.modelValue, ...values })
}
function selectPlace(id: string) {
  const place = props.places.find((item) => item.item_id === `place:${id}`)
  emit('update:modelValue', {
    place_id: id || null,
    label: place?.title || '',
    coordinate_system: 'unknown',
  })
}
</script>
<template>
  <label
    >选择方式<select
      v-model="mode"
      :aria-label="`${prefix}选择方式`"
      @change="emit('update:modelValue', { label: '', coordinate_system: 'unknown' })"
    >
      <option value="place">目录地点</option>
      <option value="coordinates">输入坐标</option>
    </select></label
  >
  <label v-if="mode === 'place'"
    >{{ prefix }}地点<select
      :value="modelValue.place_id || ''"
      :aria-label="`${prefix}地点`"
      @change="selectPlace(($event.target as HTMLSelectElement).value)"
    >
      <option value="">请选择</option>
      <option v-for="place in places" :key="place.item_id" :value="place.item_id.slice(6)">
        {{ place.title }}
      </option>
    </select></label
  >
  <template v-else
    ><label
      >位置名称<input
        :value="modelValue.label"
        :aria-label="`${prefix}名称`"
        @input="update({ label: ($event.target as HTMLInputElement).value })"
    /></label>
    <div class="v2-form-grid">
      <label
        >经度<input
          type="number"
          step="any"
          :value="modelValue.lon"
          :aria-label="`${prefix}经度`"
          @input="
            update({
              lon:
                ($event.target as HTMLInputElement).value === ''
                  ? null
                  : Number(($event.target as HTMLInputElement).value),
            })
          " /></label
      ><label
        >纬度<input
          type="number"
          step="any"
          :value="modelValue.lat"
          :aria-label="`${prefix}纬度`"
          @input="
            update({
              lat:
                ($event.target as HTMLInputElement).value === ''
                  ? null
                  : Number(($event.target as HTMLInputElement).value),
            })
          "
      /></label>
    </div>
    <label
      >坐标系<select
        :value="modelValue.coordinate_system"
        :aria-label="`${prefix}坐标系`"
        @change="update({ coordinate_system: ($event.target as HTMLSelectElement).value })"
      >
        <option value="unknown">未知</option>
        <option value="gcj02">GCJ-02</option>
        <option value="wgs84">WGS-84</option>
      </select></label
    ></template
  >
</template>
