<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { gcjPosition } from '../amap'
import { useMap } from '../mapView'
import { gcjPoint, hasMapCoordinates, type AmapPoi, type CatalogLocation, type MapPoint } from '../endpoint'
import { amapSearchUrl, markerUrl } from '../mapLocation'
import { travel } from '../store'
import NavigationLink from './NavigationLink.vue'

const props = defineProps<{ name: string; coordinates?: CatalogLocation | null; placeId?: string | null }>()
const { container, map, sdk, error } = useMap()
const point = shallowRef<MapPoint>()
const lookup = shallowRef<CatalogLocation | null>()
const result = computed(() => props.coordinates ?? lookup.value)
const coordinate = computed(() => result.value ? {
  lon: result.value.longitude, lat: result.value.latitude, coordinate_system: result.value.coordinate_system,
} : null)
const fallback = computed(() => result.value !== undefined && !hasMapCoordinates(coordinate.value)
  ? amapSearchUrl(props.name) : undefined)
const positionLink = computed(() => point.value ? markerUrl(point.value, props.name) : fallback.value)
const searchNotice = shallowRef('')
let marker: object | undefined

watch(() => props.placeId, async (id, _, onCleanup) => {
  lookup.value = id ? undefined : null
  if (!id) return
  let current = true
  onCleanup(() => { current = false })
  try {
    const place = await travel.request<CatalogLocation>(`/catalog/${encodeURIComponent(`place:${id}`)}`)
    if (current) lookup.value = place
  } catch {
    if (current) lookup.value = null
  }
}, { immediate: true })

watch([map, sdk, coordinate, fallback, () => props.name], async ([view, amap, location, search], _, onCleanup) => {
  point.value = undefined
  searchNotice.value = ''
  let current = true
  onCleanup(() => { current = false })
  if (view && marker) view.remove(marker)
  marker = undefined
  let position = await gcjPosition(location, amap)
  if (!current) return
  if (!position && search && view) {
    try {
      const response = await travel.request<{ status: string; data: AmapPoi[] | null }>(
        `/providers/poi?${new URLSearchParams({ keywords: props.name })}`,
      )
      if (!current) return
      const matching = response.data?.find((poi) => poi.name === props.name) ??
        response.data?.find((poi) => poi.name.includes(props.name))
      position = response.status === 'ok' ? gcjPoint(matching?.location ?? null) : null
      if (!position) searchNotice.value = '暂未找到匹配地点'
    } catch {
      if (current) searchNotice.value = '暂无法查询高德地点'
      return
    }
  }
  if (!position) {
    if (hasMapCoordinates(location)) searchNotice.value = '坐标转换失败'
    return
  }
  if (!search) point.value = position
  if (!view || !amap) return
  marker = new amap.Marker({ position, title: props.name })
  view.add(marker)
  view.setCenter(position)
  view.setZoom(16)
}, { immediate: true })
</script>

<template>
  <section class="v2-panel v2-detail-map" aria-label="地点地图">
    <h2>地点地图</h2>
    <div v-show="!error" ref="container" class="v2-map-canvas" />
    <p v-if="error || !map" role="status">{{ error || '地图加载中…' }}</p>
    <p v-if="fallback" class="v2-muted">位置与入口以高德搜索结果为准</p>
    <p v-if="searchNotice" role="status">{{ searchNotice }}</p>
    <div class="v2-inline v2-map-actions">
      <a v-if="positionLink" class="text-link" :href="positionLink" target="_blank" rel="noopener noreferrer">高德位置</a>
      <NavigationLink :point="point" :name="name" :fallback="fallback" :label="fallback ? '在高德搜索路线' : '前往路线'" />
    </div>
  </section>
</template>
