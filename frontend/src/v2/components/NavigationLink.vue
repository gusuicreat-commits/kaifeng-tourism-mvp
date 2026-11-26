<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { gcjPosition } from '../amap'
import { gcjPoint, type MapPoint, type PlaceLocation } from '../endpoint'
import { navigationUrl } from '../mapLocation'
import { travel } from '../store'

const props = defineProps<{ place?: PlaceLocation | null; point?: MapPoint; name: string;
  mode?: string | null; fallback?: string; label?: string }>()
const converted = shallowRef<MapPoint | null>(null)
watch(() => props.place, async (place, _, onCleanup) => {
  converted.value = null
  if (place?.coordinate_system !== 'wgs84') return
  let current = true
  onCleanup(() => { current = false })
  const point = await gcjPosition(place)
  if (current) converted.value = point
}, { immediate: true })
const href = computed(() => {
  const point = props.point || gcjPoint(props.place ?? null) || converted.value
  return point ? navigationUrl(point, props.name, props.mode, travel.state.mapLocation) : props.fallback
})
</script>

<template>
  <a v-if="href" class="text-link" :href="href" target="_blank" rel="noopener noreferrer">{{ label || '导航' }}<slot /></a>
</template>
