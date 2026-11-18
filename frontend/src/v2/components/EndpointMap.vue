<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { loadAmap } from '../amap'
import { gcjPoint, type MapPoint } from '../endpoint'

const props = defineProps<{ point: MapPoint }>()
const emit = defineEmits<{ pick: [point: MapPoint]; failed: [] }>()
const frame = ref<HTMLElement>()
const container = ref<HTMLElement>(), ready = ref(false), picking = ref(false)
type Sdk = Awaited<ReturnType<typeof loadAmap>>
let map: InstanceType<Sdk['Map']> | undefined, marker: InstanceType<Sdk['Marker']> | undefined
let resizeObserver: ResizeObserver | undefined
let active = true
let timeout: ReturnType<typeof setTimeout> | undefined

function pick(lon: number, lat: number) {
  if (!active) return
  const point = gcjPoint({ lon, lat, coordinate_system: 'gcj02' })
  if (!point) return
  picking.value = false
  emit('pick', point)
}
function fail() {
  if (active) emit('failed')
}
onMounted(async () => {
  try {
    const sdk = await loadAmap()
    if (!active || !container.value || !frame.value) return
    map = new sdk.Map(container.value, { center: props.point, zoom: 16 })
    timeout = setTimeout(fail, 12000)
    map.on('complete', () => {
      clearTimeout(timeout)
      ready.value = true
    })
    map.on('error', fail)
    marker = new sdk.Marker({ position: props.point, draggable: true })
    marker.on('dragend', () => {
      const position = marker?.getPosition()
      if (position) pick(position.getLng(), position.getLat())
    })
    map.add(marker)
    map.on('click', ({ lnglat }) => {
      if (picking.value) pick(lnglat.getLng(), lnglat.getLat())
    })
    resizeObserver = new ResizeObserver(() => map?.resize?.())
    resizeObserver.observe(frame.value)
    if (frame.value.parentElement) resizeObserver.observe(frame.value.parentElement)
  } catch {
    fail()
  }
})
watch(() => props.point.join(','), () => {
  marker?.setPosition(props.point)
  map?.setCenter(props.point)
})
onBeforeUnmount(() => {
  active = false
  clearTimeout(timeout)
  resizeObserver?.disconnect()
  map?.destroy()
})
</script>

<template>
  <div ref="frame" class="v2-endpoint-map" :class="{ 'is-picking': picking }" style="isolation: isolate" aria-label="地点地图">
    <div ref="container" />
  </div>
  <p v-if="!ready" class="v2-muted" role="status">地图加载中…</p>
  <button v-else type="button" class="button v2-endpoint-action" :aria-pressed="picking" @click="picking = !picking">
    {{ picking ? '取消点选' : '在地图上点选' }}
  </button>
  <small v-if="picking" class="v2-muted">点击地图上的位置</small>
</template>
