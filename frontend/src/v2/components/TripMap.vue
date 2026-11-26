<script lang="ts">
export function defaultMapExpanded(viewportWidth: number) {
  return viewportWidth > 768
}
</script>

<script setup lang="ts">
import { computed, defineComponent, h, nextTick, onBeforeUnmount, ref, shallowRef, useId, watch } from 'vue'
import { ChevronDown, LocateFixed, Map as MapIcon } from 'lucide-vue-next'
import { gcjPosition, locateAmap, type AmapSdk } from '../amap'
import { prefersReducedMotion } from '../effects'
import { useMap } from '../mapView'
import { LOCATION_FAILED, LOCATION_ROUGH, locationUsable } from '../mapLocation'
import { BOUNDARY_LABELS, groupMapMarkers, tripMapStops, STATION_LABELS, type MapMarkerGroup, type MapStop } from '../tripMap'
import { localDate } from '../utils'
import { travel } from '../store'
import NavigationLink from './NavigationLink.vue'
import { hasMapCoordinates, type MapPoint } from '../endpoint'
import type { PlanDay } from '../types'

const props = defineProps<{ days: PlanDay[]; jumpToTimeline?: boolean; collapsible?: boolean }>()
const emit = defineEmits<{ station: [date: string, activityId: string] }>()
const MapCanvas = defineComponent({
  setup: useMap,
  render() {
    return h('div', { ref: 'container', class: 'v2-map-canvas', 'aria-label': '行程站点', hidden: !!this.error })
  },
})
const canvas = ref<InstanceType<typeof MapCanvas>>()
const map = computed(() => canvas.value?.map)
const sdk = computed(() => canvas.value?.sdk)
const error = computed(() => canvas.value?.error)
const expanded = ref(!props.collapsible || typeof window === 'undefined' || defaultMapExpanded(window.innerWidth))
const opened = ref(expanded.value)
const bodyId = useId()
const date = ref('')
watch(() => props.days, (days) => {
  if (!days.some((day) => day.date === date.value))
    date.value = days.find((day) => day.date === localDate())?.date || days[0]?.date || ''
}, { immediate: true })
const day = computed(() => props.days.find((day) => day.date === date.value))
const stops = computed(() => day.value ? tripMapStops(day.value) : [])
const userLocationId = Symbol()
const selectedId = ref<string | symbol>()
const popup = ref<HTMLElement>()
const positions = shallowRef<Partial<Record<string, MapPoint | null>>>({})
const missing = computed(() => stops.value.filter((stop) => !hasMapCoordinates(stop.place)))
const failedConversion = computed(() => stops.value.filter((stop) => hasMapCoordinates(stop.place) && positions.value[stop.id] === null))
const markerGroups = computed(() => groupMapMarkers(stops.value, stops.value.map((stop) => positions.value[stop.id] ?? null)))
const selected = computed(() => markerGroups.value.find(([first]) => first.stop.id === selectedId.value))
const selectedStop = computed(() => selected.value?.[0])
const usableLocation = computed(() => {
  const location = travel.state.mapLocation
  return locationUsable(location) ? location : null
})
const initialLocation = usableLocation.value
const locationHovered = ref(false)
const locating = ref(false)
const locationStatus = ref('')
let overlays: object[] = []
let routeFrame: { rows: MapStop[]; points: (MapPoint | null)[]; markers: object[] } | undefined
let userOverlay: { marker: object; circle: object; point: MapPoint } | undefined
let fitted = ''
let active = true

function toggleMap() {
  expanded.value = !expanded.value
  if (expanded.value) {
    opened.value = true
    fitted = ''
  }
}

function openPopup(id: string | symbol) {
  selectedId.value = id
  void nextTick(() => popup.value?.scrollIntoView({ block: 'nearest' }))
}

function marker(amap: AmapSdk, group: MapMarkerGroup) {
  const [{ stop, point }] = group
  const badge = group.map((member) => member.stop.badge).join(' / ')
  const description = group.length > 1
    ? group.map((member) => `${BOUNDARY_LABELS[member.stop.id]} ${member.stop.name}`).join('；')
    : `${stop.name}${stop.state === 'boundary' ? '' : ` · ${STATION_LABELS[stop.state]}`}`
  const button = document.createElement('button')
  button.type = 'button'
  button.className = `v2-map-marker is-${stop.state}`
  button.textContent = badge
  button.setAttribute('aria-label', `${badge} ${description}`)
  button.addEventListener('click', (event) => {
    event.stopPropagation()
    openPopup(stop.id)
  })
  // Markers pop in one after another (Design Spells #13, Waze-style smooth route changes).
  button.style.setProperty('--i', String(markerOrder++))
  button.classList.add('v2-map-marker-in')
  return new amap.Marker({ position: point, content: button, anchor: 'center' })
}
let markerOrder = 0
let drawFrame = 0
// Draw the dashed route segment by segment instead of dropping it in all at once.
function drawRoute(lines: Array<{ setPath?: (path: MapPoint[]) => void }>, segments: Array<[MapPoint, MapPoint]>) {
  cancelAnimationFrame(drawFrame)
  if (prefersReducedMotion() || !lines.every((line) => typeof line.setPath === 'function')) return
  const total = Math.min(900, 220 + segments.length * 110)
  const started = performance.now()
  lines.forEach((line, index) => line.setPath!([segments[index][0], segments[index][0]]))
  const tick = (now: number) => {
    const progress = Math.min(1, (now - started) / total) * segments.length
    lines.forEach((line, index) => {
      const t = Math.max(0, Math.min(1, progress - index))
      const [[x1, y1], [x2, y2]] = segments[index]
      line.setPath!([[x1, y1], [x1 + (x2 - x1) * t, y1 + (y2 - y1) * t]])
    })
    if (progress < segments.length) drawFrame = requestAnimationFrame(tick)
  }
  drawFrame = requestAnimationFrame(tick)
}

function fitMap(view: InstanceType<AmapSdk['Map']>) {
  if (!expanded.value || routeFrame?.rows !== stops.value) return
  const location = props.collapsible || usableLocation.value !== initialLocation ? userOverlay : undefined
  const key = JSON.stringify([date.value, routeFrame.points, location?.point, location && usableLocation.value?.obtained_at])
  if (fitted === key) return
  const container = canvas.value?.container
  if (!container || container.getBoundingClientRect().width <= 0) return
  const markers = location ? [...routeFrame.markers, location.marker] : routeFrame.markers
  if (markers.length) {
    if (props.collapsible) view.resize?.()
    // First framing is instant; later changes (another day, a new plan) glide to the new bounds.
    view.setFitView(markers, !fitted || prefersReducedMotion(), [32, 32, 32, 32], 16)
  }
  fitted = key
}

watch([expanded, map], ([visible, view], _, onCleanup) => {
  const container = canvas.value?.container
  if (!visible || !view || !container) return
  if (container.getBoundingClientRect().width > 0) {
    fitMap(view)
    return
  }
  const observer = new ResizeObserver(() => {
    if (container.getBoundingClientRect().width <= 0) return
    observer.disconnect()
    fitMap(view)
  })
  observer.observe(container, { box: 'border-box' })
  onCleanup(() => observer.disconnect())
}, { flush: 'post' })

watch(date, () => { selectedId.value = undefined; positions.value = {} })
watch([map, sdk, stops], async ([view, amap, rows], _, onCleanup) => {
  if (!view || !amap) return
  let current = true
  onCleanup(() => { current = false })
  const points = await Promise.all(rows.map((stop) => gcjPosition(stop.place, amap)))
  if (!current) return
  positions.value = Object.fromEntries(rows.map((stop, index) => [stop.id, points[index]]))
  const segments: Array<[MapPoint, MapPoint]> = []
  const lines = points.slice(1).flatMap((point, index) => {
    const previous = points[index]
    if (!point || !previous) return []
    segments.push([previous, point])
    return [new amap.Polyline({ path: [previous, point], strokeColor: '#94643a',
      strokeWeight: 3, strokeStyle: 'dashed' })]
  })
  markerOrder = 0
  const markers = markerGroups.value.map((group) => marker(amap, group))
  const mergedPositions = markerGroups.value.flatMap(([first, ...others]) => others
    .filter(({ point }) => point[0] !== first.point[0] || point[1] !== first.point[1])
    .map(({ point }) => new amap.Marker({ position: point })))
  if (overlays.length) view.remove(overlays)
  overlays = [...lines, ...markers]
  if (overlays.length) view.add(overlays)
  drawRoute(lines as Array<{ setPath?: (path: MapPoint[]) => void }>, segments)
  routeFrame = { rows, points, markers: [...markers, ...mergedPositions] }
  fitMap(view)
}, { immediate: true })

watch([map, sdk, usableLocation], ([view, amap, location]) => {
  if (!view || !amap) return
  if (userOverlay) view.remove([userOverlay.circle, userOverlay.marker])
  userOverlay = undefined
  locationHovered.value = false
  if (location) {
    const point: MapPoint = [location.lon, location.lat]
    const dot = document.createElement('button')
    dot.type = 'button'
    dot.className = 'v2-map-marker is-user'
    dot.setAttribute('aria-label', location.label)
    dot.addEventListener('mouseenter', () => { locationHovered.value = true })
    dot.addEventListener('mouseleave', () => { locationHovered.value = false })
    dot.addEventListener('click', (event) => {
      event.stopPropagation()
      openPopup(userLocationId)
    })
    userOverlay = {
      point,
      circle: new amap.Circle({ center: point, radius: location.accuracy_m!,
        strokeColor: '#2566aa', fillColor: '#75a9de', fillOpacity: 0.22 }),
      marker: new amap.Marker({ position: point, content: dot, anchor: 'center', zIndex: 110 }),
    }
    view.add([userOverlay.circle, userOverlay.marker])
  }
  fitMap(view)
})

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
onBeforeUnmount(() => { active = false; cancelAnimationFrame(drawFrame) })
</script>

<template>
  <section class="v2-trip-map" :class="collapsible ? 'v2-day-map' : 'v2-panel'" aria-label="行程地图">
    <div v-if="collapsible" class="v2-day-toolbar">
      <slot name="summary" />
      <button type="button" class="v2-day-map-toggle" :aria-label="expanded ? '收起地图' : '展开地图'"
        :aria-expanded="expanded" :aria-controls="bodyId" @click="toggleMap">
        <MapIcon :size="16" aria-hidden="true" /> 地图 <small>{{ day?.activities.length ?? 0 }} 站</small>
        <ChevronDown :size="14" aria-hidden="true" />
      </button>
    </div>
    <div v-else class="v2-inline v2-map-actions">
      <h2>行程地图</h2>
      <button type="button" class="button" :disabled="locating || !!error" @click="locate">
        {{ locating ? '正在定位…' : '定位我的位置' }}
      </button>
    </div>
    <div v-show="expanded" :id="bodyId">
      <template v-if="opened">
        <label v-if="days.length > 1">地图日期
          <select v-model="date"><option v-for="option in days" :key="option.date" :value="option.date">{{ option.date }}</option></select>
        </label>
        <MapCanvas ref="canvas" />
        <p v-if="error" role="status">{{ error }}</p>
        <p v-else-if="!map" role="status">地图加载中…</p>
        <div v-if="map && usableLocation && (locationHovered || selectedId === userLocationId)" ref="popup"
          class="v2-map-popup" role="group" aria-label="定位详情">
          <strong>{{ usableLocation.label }}</strong>
        </div>
        <div v-else-if="map && selected && selectedStop" ref="popup" class="v2-map-popup" role="group" aria-label="站点详情">
          <ul v-if="selected.length > 1" class="v2-map-boundaries">
            <li v-for="{ stop, point } in selected" :key="stop.id">
              <strong>{{ BOUNDARY_LABELS[stop.id] }}</strong> {{ stop.name }}
              <NavigationLink :point="point" :name="stop.name" :mode="stop.mode" :label="`导航到${BOUNDARY_LABELS[stop.id]}`" />
            </li>
          </ul>
          <template v-else>
            <strong>{{ selectedStop.stop.name }}</strong>
            <span v-if="selectedStop.stop.time">{{ selectedStop.stop.time }}</span>
            <NavigationLink :point="selectedStop.point" :name="selectedStop.stop.name" :mode="selectedStop.stop.mode" label="导航到这里" />
            <button v-if="jumpToTimeline && selectedStop.stop.activityId" type="button" class="button"
              @click="emit('station', date, selectedStop.stop.activityId)">查看时间轴</button>
          </template>
        </div>
        <div :class="{ 'v2-day-map-tools': collapsible }">
          <component :is="collapsible ? 'details' : 'div'" v-if="map" class="v2-map-key">
            <summary v-if="collapsible">地图图例 <ChevronDown :size="14" aria-hidden="true" /></summary>
            <ul class="v2-map-legend" aria-label="地图图例">
              <li v-for="(label, state) in STATION_LABELS" :key="state">
                <span class="v2-map-marker" :class="`is-${state}`" aria-hidden="true" />{{ label }}
              </li>
              <li><span class="v2-map-marker is-boundary" aria-hidden="true" />起点 / 终点 / 住宿</li>
              <li><span class="v2-map-marker is-user" aria-hidden="true" />我的位置</li>
            </ul>
          </component>
          <button v-if="collapsible" type="button" class="v2-map-location" :disabled="locating || !!error" @click="locate">
            <LocateFixed :size="15" aria-hidden="true" /> {{ locating ? '正在定位…' : '定位我的位置' }}
          </button>
        </div>
        <p v-if="map" class="v2-muted v2-map-caption">连线为示意，实际路线以导航为准</p>
        <p v-if="missing.length" class="v2-muted">未显示在地图上：{{ missing.map((stop) => `${stop.name}（缺坐标）`).join('、') }}</p>
        <p v-if="failedConversion.length" class="v2-muted">坐标转换失败：{{ failedConversion.map((stop) => stop.name).join('、') }}</p>
        <p v-if="locationStatus" role="status">{{ locationStatus }}</p>
        <small class="v2-muted">定位仅用于本次查看和调整行程</small>
      </template>
    </div>
  </section>
</template>
