<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { gcjPosition, locateAmap, type AmapSdk } from '../amap'
import { useMap } from '../mapView'
import { LOCATION_FAILED, LOCATION_ROUGH, locationUsable } from '../mapLocation'
import { tripMapStops, STATION_LABELS, type MapStop } from '../tripMap'
import { localDate } from '../utils'
import { travel } from '../store'
import NavigationLink from './NavigationLink.vue'
import { hasMapCoordinates, type MapPoint } from '../endpoint'
import type { PlanDay } from '../types'

const props = defineProps<{ days: PlanDay[]; jumpToTimeline?: boolean }>()
const emit = defineEmits<{ station: [date: string, activityId: string] }>()
const { container, map, sdk, error } = useMap()
const date = ref('')
watch(() => props.days, (days) => {
  if (!days.some((day) => day.date === date.value))
    date.value = days.find((day) => day.date === localDate())?.date || days[0]?.date || ''
}, { immediate: true })
const stops = computed(() => {
  const day = props.days.find((day) => day.date === date.value)
  return day ? tripMapStops(day) : []
})
const selectedId = ref<string>()
const popup = ref<HTMLElement>()
const positions = ref<Record<string, MapPoint | null>>({})
const missing = computed(() => stops.value.filter((stop) => !hasMapCoordinates(stop.place)))
const failedConversion = computed(() => stops.value.filter((stop) => hasMapCoordinates(stop.place) && positions.value[stop.id] === null))
const selected = computed(() => stops.value.find((stop) => stop.id === selectedId.value))
const selectedPoint = computed(() => selected.value && positions.value[selected.value.id])
const locating = ref(false)
const locationStatus = ref('')
let overlays: object[] = []
let userOverlays: object[] = []
let fitted = ''
let active = true

function marker(amap: AmapSdk, stop: MapStop, position: MapPoint) {
  const button = document.createElement('button')
  button.type = 'button'
  button.className = `v2-map-marker is-${stop.state}`
  button.textContent = stop.badge
  button.setAttribute('aria-label', `${stop.badge} ${stop.name}${stop.state === 'boundary' ? '' : ` · ${STATION_LABELS[stop.state]}`}`)
  button.addEventListener('click', (event) => {
    event.stopPropagation()
    selectedId.value = stop.id
    void nextTick(() => popup.value?.scrollIntoView({ block: 'nearest' }))
  })
  return new amap.Marker({ position, content: button, anchor: 'center' })
}

watch(date, () => { selectedId.value = undefined; positions.value = {} })
watch([map, sdk, stops], async ([view, amap, rows], _, onCleanup) => {
  if (!view || !amap) return
  let current = true
  onCleanup(() => { current = false })
  const points = await Promise.all(rows.map((stop) => gcjPosition(stop.place, amap)))
  if (!current) return
  positions.value = Object.fromEntries(rows.map((stop, index) => [stop.id, points[index]]))
  const lines = points.slice(1).flatMap((point, index) => {
    const previous = points[index]
    return point && previous ? [new amap.Polyline({ path: [previous, point], strokeColor: '#94643a',
      strokeWeight: 3, strokeStyle: 'dashed' })] : []
  })
  const markers = rows.flatMap((row, index) => points[index] ? [marker(amap, row, points[index])] : [])
  if (overlays.length) view.remove(overlays)
  overlays = [...lines, ...markers]
  if (overlays.length) view.add(overlays)
  const key = JSON.stringify([date.value, points])
  if (markers.length && fitted !== key) view.setFitView(markers, true, [32, 32, 32, 32], 16)
  fitted = key
}, { immediate: true })

watch([map, sdk, () => travel.state.mapLocation], ([view, amap, location]) => {
  if (!view || !amap) return
  if (userOverlays.length) view.remove(userOverlays)
  userOverlays = []
  if (!locationUsable(location)) return
  const point: MapPoint = [location.lon, location.lat]
  const label = document.createElement('span')
  label.className = 'v2-map-marker is-user'
  label.textContent = location.label
  userOverlays = [new amap.Circle({ center: point, radius: location.accuracy_m!,
    strokeColor: '#2566aa', fillColor: '#75a9de', fillOpacity: 0.22 }),
    new amap.Marker({ position: point, content: label, anchor: 'center' })]
  view.add(userOverlays)
  view.setCenter(point)
}, { flush: 'post' })

async function locate() {
  locating.value = true
  locationStatus.value = ''
  try {
    const location = await locateAmap()
    if (!active) return
    travel.setMapLocation(location)
    locationStatus.value = locationUsable(location) ? '已获取位置，仅用于当前页面' : LOCATION_ROUGH
  } catch {
    if (active) locationStatus.value = LOCATION_FAILED
  } finally {
    locating.value = false
  }
}
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section class="v2-panel v2-trip-map" aria-label="行程地图">
    <div class="v2-inline v2-map-actions">
      <h2>行程地图</h2>
      <button type="button" class="button" :disabled="locating || !!error" @click="locate">
        {{ locating ? '正在定位…' : '定位我的位置' }}
      </button>
    </div>
    <label v-if="days.length > 1">地图日期
      <select v-model="date"><option v-for="day in days" :key="day.date" :value="day.date">{{ day.date }}</option></select>
    </label>
    <div v-show="!error" ref="container" class="v2-map-canvas" aria-label="行程站点" />
    <p v-if="error" role="status">{{ error }}</p>
    <p v-else-if="!map" role="status">地图加载中…</p>
    <div v-if="map && selected && selectedPoint" ref="popup" class="v2-map-popup" role="group" aria-label="站点详情">
      <strong>{{ selected.name }}</strong>
      <span v-if="selected.time">{{ selected.time }}</span>
      <NavigationLink :point="selectedPoint" :name="selected.name" :mode="selected.mode" label="导航到这里" />
      <button v-if="jumpToTimeline && selected.activityId" type="button" class="button"
        @click="emit('station', date, selected.activityId)">查看时间轴</button>
    </div>
    <template v-if="map">
      <ul class="v2-map-legend" aria-label="地图图例">
        <li v-for="(label, state) in STATION_LABELS" :key="state">
          <span class="v2-map-marker" :class="`is-${state}`" aria-hidden="true" />{{ label }}
        </li>
        <li><span class="v2-map-marker is-boundary" aria-hidden="true" />起点 / 终点 / 住宿</li>
      </ul>
      <p class="v2-muted">连线为示意，实际路线以导航为准</p>
    </template>
    <p v-if="missing.length" class="v2-muted">未显示在地图上：{{ missing.map((stop) => `${stop.name}（缺坐标）`).join('、') }}</p>
    <p v-if="failedConversion.length" class="v2-muted">坐标转换失败：{{ failedConversion.map((stop) => stop.name).join('、') }}</p>
    <p v-if="locationStatus" role="status">{{ locationStatus }}</p>
    <small class="v2-muted">定位仅用于本次查看和调整行程</small>
  </section>
</template>
