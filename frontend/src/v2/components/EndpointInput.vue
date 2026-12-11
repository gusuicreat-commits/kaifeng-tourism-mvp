<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import EndpointMap from './EndpointMap.vue'
import { locateAmap } from '../amap'
import { LOCATION_FAILED, LOCATION_ROUGH, locationUsable } from '../mapLocation'
import { travel } from '../store'
import { amapMarkerLink, emptyEndpoint, endpointFromMap, endpointFromResult, endpointLocated, gcjPoint, searchResults } from '../endpoint'
import type { AmapPoi, MapPoint, SearchResult } from '../endpoint'
import type { CatalogItem, CatalogLocation, Endpoint } from '../types'

const props = defineProps<{
  name: string; modelValue?: Endpoint | null; places: CatalogItem[]; startPoint?: Endpoint | null; allowNameOnly?: boolean
  allowLocation?: boolean; shortcuts?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: Endpoint] }>()
const prefix = computed(() => props.name === 'start_point' ? '起点' : props.name === 'end_point' ? '终点' : '住宿')
const input = ref<HTMLInputElement>(), listId = useId()
const query = ref(''), pois = ref<AmapPoi[]>([]), activeIndex = ref(-1), showResults = ref(true)
const searchStatus = ref<'idle' | 'loading' | 'ready' | 'unavailable'>('idle')
const results = computed(() => searchResults(query.value, props.places, pois.value))
const legacyCoordinates = computed(() => !props.modelValue?.source && props.modelValue?.lon != null && props.modelValue?.lat != null)
// 对话里只记下名字、还没有位置的起终点：把名字填进搜索框、先列目录里的地点，让用户选定具体地点；
// 查高德要等用户自己改搜索词或点“搜索高德地点”，不替他把对话里的地址发出去
const unlocated = computed(() => !props.allowNameOnly && !!props.modelValue?.label?.trim() && !endpointLocated(props.modelValue))
// 暂不拿去查高德的那个名字。输入法组词时搜索词还没变，不算改了搜索词
const held = ref<string | null>(null)
const searching = computed(() => (!props.modelValue?.label?.trim() && !legacyCoordinates.value) || unlocated.value)
const listVisible = computed(() => searching.value && showResults.value && results.value.length > 0)
const catalogLocation = ref<CatalogLocation | null>(null)
const mapFailed = ref(false), regeoPending = ref(false), regeoMissing = ref(false)
const draftLabel = ref('')
const locating = ref(false), locationStatus = ref('')
let pickRevision = 0
let editingName = false

// 常用的出发 / 结束地点：开封的火车站，以及这趟行程里已填的住处（有位置的才列）。起点另可用当前定位。
const STATIONS = ['开封站', '开封北站']
const showLocation = computed(() => props.allowLocation || (props.shortcuts && props.name === 'start_point'))
const lodgings = computed(() => {
  if (!props.shortcuts) return []
  const seen = new Set<string>()
  return (travel.state.trip?.overnights ?? []).map((night) => night.place)
    .filter((place) => endpointLocated(place) && !seen.has(place.label) && seen.add(place.label))
})
function searchFor(text: string) {
  pickRevision++ // 还没返回的定位不再改这次搜索
  locating.value = false
  held.value = null
  query.value = text
  showResults.value = true
  void nextTick(() => input.value?.focus())
}
// 规划只覆盖开封：离开封市区太远时不拿当前定位当出发地点。
const KAIFENG: MapPoint = [114.3076, 34.7972]
function nearKaifeng([lon, lat]: MapPoint) {
  const rad = Math.PI / 180
  const dLat = (lat - KAIFENG[1]) * rad, dLon = (lon - KAIFENG[0]) * rad
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat * rad) * Math.cos(KAIFENG[1] * rad) * Math.sin(dLon / 2) ** 2
  return 2 * 6371 * Math.asin(Math.sqrt(a)) <= 60
}

watch(() => props.modelValue?.label, (label) => { draftLabel.value = label ?? '' }, { immediate: true })

watch([query, searching, held], ([text, isSearching, waiting], _, onCleanup) => {
  activeIndex.value = -1
  pois.value = []
  searchStatus.value = 'idle'
  if (!isSearching || text.trim() === waiting || text.trim().length < 2) return
  let current = true
  searchStatus.value = 'loading'
  const timer = setTimeout(async () => {
    try {
      const response = await travel.request<{ status: string; data: AmapPoi[] | null }>(
        `${providerBase()}/poi?${new URLSearchParams({ keywords: text.trim() })}`,
      )
      if (!current) return
      pois.value = response.status === 'ok' ? response.data ?? [] : []
      searchStatus.value = ['ok', 'empty'].includes(response.status) ? 'ready' : 'unavailable'
    } catch {
      if (current) searchStatus.value = 'unavailable'
    }
  }, 400)
  onCleanup(() => { current = false; clearTimeout(timer) })
}, { flush: 'sync' })

watch(() => unlocated.value ? props.modelValue?.label?.trim() ?? '' : '', (label) => {
  if (!label) return
  held.value = label
  query.value = label
  showResults.value = true
}, { immediate: true })

watch(() => props.modelValue?.place_id, async (id, _, onCleanup) => {
  catalogLocation.value = null
  if (!id) return
  let current = true
  onCleanup(() => { current = false })
  try {
    const detail = await travel.request<CatalogLocation>(`/catalog/${encodeURIComponent(`place:${id}`)}`)
    if (current) catalogLocation.value = detail
  } catch {
    if (current) catalogLocation.value = null
  }
}, { immediate: true })

const point = computed(() => {
  const detail = catalogLocation.value
  if (props.modelValue?.place_id && detail && !legacyCoordinates.value) {
    return gcjPoint({ lon: detail.longitude, lat: detail.latitude, coordinate_system: detail.coordinate_system })
  }
  return gcjPoint(props.modelValue ?? null)
})
const address = computed(() => props.modelValue?.address || catalogLocation.value?.address)
const sourceLabel = computed(() => {
  const source = props.modelValue?.source
  if (source) return { catalog: '目录地点', amap_poi: '高德地点', map_pick: '地图选点' }[source]
  return props.modelValue?.place_id && !legacyCoordinates.value ? '目录地点' : '已保存的位置'
})

function replace(value: Endpoint) {
  pickRevision++
  held.value = null
  regeoPending.value = regeoMissing.value = mapFailed.value = false
  emit('update:modelValue', value)
  query.value = ''
}
async function changePlace() {
  replace(emptyEndpoint())
  showResults.value = true
  await nextTick()
  input.value?.focus()
}
function choose(result: SearchResult) {
  replace(endpointFromResult(result))
}
function copyStart() {
  if (props.startPoint?.label.trim()) replace({ ...props.startPoint })
}
function moveSelection(event: KeyboardEvent, direction: number) {
  if (event.isComposing || !results.value.length) return
  event.preventDefault()
  showResults.value = true
  const count = results.value.length
  activeIndex.value = activeIndex.value === -1 ? (direction === 1 ? 0 : count - 1)
    : (activeIndex.value + direction + count) % count
  void nextTick(() => document.getElementById(`${listId}-${activeIndex.value}`)?.scrollIntoView({ block: 'nearest' }))
}
function confirmSelection(event: KeyboardEvent) {
  if (event.isComposing) return
  event.preventDefault()
  if (!listVisible.value) return
  const selected = results.value[activeIndex.value < 0 ? 0 : activeIndex.value]
  if (selected) choose(selected)
}
/** 起终点是这趟行程的个人选点：查询记在行程名下，删除行程时一起删；还没有行程时走不留存的即时查询。 */
function providerBase() {
  return travel.state.trip ? `/trips/${travel.state.trip.trip_id}/providers` : '/providers'
}
function reverseGeocode(position: MapPoint) {
  return travel.request<{ status: string; data: {
    formatted_address: string; nearest_poi?: { name: string; poi_id: string }
  } | null }>(`${providerBase()}/regeo?${new URLSearchParams({ lon: String(position[0]), lat: String(position[1]) })}`)
}
async function useLocation() {
  const revision = ++pickRevision
  locating.value = true
  locationStatus.value = ''
  try {
    const location = await locateAmap()
    if (revision !== pickRevision) return
    travel.setMapLocation(location)
    if (!locationUsable(location)) {
      locationStatus.value = LOCATION_ROUGH
      return
    }
    const point: MapPoint = [location.lon, location.lat]
    if (props.shortcuts && !nearKaifeng(point)) {
      locationStatus.value = '你现在不在开封，出发地点请选开封的车站、住处或景点'
      return
    }
    const response = await reverseGeocode(point)
    if (revision !== pickRevision) return
    const name = response.data?.nearest_poi?.name || response.data?.formatted_address
    if (response.status === 'ok' && name) {
      replace(endpointFromMap(point, name, response.data?.formatted_address))
    } else locationStatus.value = '暂未查到附近地点，请手动选择当前位置'
  } catch {
    if (revision === pickRevision) locationStatus.value = LOCATION_FAILED
  } finally {
    locating.value = false
  }
}
async function pick(position: MapPoint) {
  const revision = ++pickRevision
  editingName = false
  const previous = props.modelValue?.label.trim() || '所选位置'
  const label = previous.endsWith('附近') ? previous : `${previous}附近`
  emit('update:modelValue', endpointFromMap(position, label))
  regeoPending.value = true
  regeoMissing.value = false
  try {
    const response = await reverseGeocode(position)
    if (revision !== pickRevision) return
    const selected = props.modelValue
    if (selected?.source !== 'map_pick' || selected.lon !== position[0] || selected.lat !== position[1]) return
    if (response.status === 'ok' && response.data) {
      emit('update:modelValue', endpointFromMap(position,
        !editingName && selected.label === label ? response.data.nearest_poi?.name || label : selected.label,
        response.data.formatted_address))
    } else regeoMissing.value = true
  } catch {
    if (revision === pickRevision) regeoMissing.value = true
  } finally {
    if (revision === pickRevision) regeoPending.value = false
  }
}
function rename() {
  const label = draftLabel.value.trim()
  if (label && props.modelValue) emit('update:modelValue', { ...props.modelValue, label })
  draftLabel.value = label || props.modelValue?.label || ''
}
function confirmName(event: KeyboardEvent) {
  if (event.isComposing) return
  event.preventDefault()
  rename()
}
onBeforeUnmount(() => { pickRevision++ })
</script>

<template>
  <div class="v2-endpoint" @change.stop>
    <button v-if="allowLocation" type="button" class="button v2-endpoint-action" :disabled="locating" @click="useLocation">
      {{ locating ? '正在定位…' : '使用当前定位' }}
    </button>
    <div v-if="shortcuts && searching" class="v2-endpoint-shortcuts" role="group" :aria-label="`常用${prefix}`">
      <button v-if="showLocation && !allowLocation" type="button" :disabled="locating" @click="useLocation">
        {{ locating ? '正在定位…' : '当前位置' }}</button>
      <button v-for="place in lodgings" :key="place.label" type="button" @click="replace({ ...place })">住处 · {{ place.label }}</button>
      <button v-for="station in STATIONS" :key="station" type="button" @click="searchFor(station)">{{ station }}</button>
    </div>
    <p v-if="locationStatus" role="status">{{ locationStatus }}</p>
    <div v-if="searching" class="v2-endpoint-search">
      <label>
        搜索{{ prefix === '住宿' ? '住宿地点' : prefix }}
        <input ref="input" v-model="query" role="combobox" type="search" autocomplete="off" maxlength="200"
          :aria-label="`搜索${prefix}`" :aria-expanded="listVisible" :aria-controls="listVisible ? listId : undefined"
          aria-autocomplete="list" :aria-activedescendant="listVisible && activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined"
          placeholder="搜索地点，例如：开封北站、鼓楼、如家酒店"
          @input="showResults = true" @keydown.down="moveSelection($event, 1)" @keydown.up="moveSelection($event, -1)"
          @keydown.enter="confirmSelection" @keydown.esc.stop="showResults = false" />
      </label>
      <ul v-if="listVisible" :id="listId" class="v2-endpoint-results" role="listbox" :aria-label="`${prefix}搜索结果`">
        <li v-for="(result, index) in results" :id="`${listId}-${index}`" :key="`${result.source}:${result.id}`"
          role="option" :aria-selected="index === activeIndex" @click="choose(result)">
          <strong>{{ result.label }}</strong><small>{{ result.source === 'catalog' ? '目录地点' : '高德地点' }}</small>
          <span v-if="result.source === 'amap_poi' && (result.address || result.type)">
            {{ [result.address, result.type].filter(Boolean).join(' · ') }}
          </span>
        </li>
      </ul>
      <button v-if="held && held.length >= 2 && query.trim() === held" type="button" class="button v2-endpoint-action" @click="held = null">搜索高德地点</button>
      <p v-if="searchStatus === 'loading'" class="v2-muted" role="status">正在搜索高德地点…</p>
      <p v-else-if="searchStatus === 'unavailable'" class="v2-muted" role="status">高德搜索暂时不可用</p>
      <p v-else-if="searchStatus === 'ready' && !results.length" class="v2-muted" role="status">没有找到地点，试试其他名称</p>
      <template v-if="allowNameOnly && query.trim()">
        <button type="button" class="button v2-endpoint-action"
          @click="replace({ ...emptyEndpoint(), label: query.trim() })">仅保存酒店名称</button>
        <small class="v2-muted">规划衔接仍需明确住宿位置</small>
      </template>
    </div>
    <div v-else-if="modelValue" class="v2-endpoint-confirmation" :aria-label="`${prefix}位置确认`">
      <small>{{ sourceLabel }}</small>
      <strong v-if="modelValue.label">{{ modelValue.label }}</strong>
      <p v-if="address">{{ address }}</p>
      <p v-else-if="regeoPending" class="v2-muted" role="status">正在查询地址…</p>
      <p v-else-if="regeoMissing" class="v2-muted" role="status">暂未查到地址，已保留选点位置</p>
      <label v-if="modelValue.source === 'map_pick'">位置名称
        <input v-model="draftLabel" :aria-label="`${prefix}位置名称`"
          @input="editingName = true" @change="rename" @keydown.enter="confirmName" />
      </label>
      <EndpointMap v-if="point && !mapFailed" :point="point" @pick="pick" @failed="mapFailed = true" />
      <template v-else-if="point">
        <p class="v2-muted">地图未加载，可打开高德确认位置</p>
        <a class="text-link" :href="amapMarkerLink(point, modelValue.label)" target="_blank" rel="noopener noreferrer">在高德地图中查看</a>
      </template>
      <button type="button" class="button v2-endpoint-action" @click="changePlace">更换地点</button>
    </div>
    <button v-if="name === 'end_point'" type="button" class="button v2-endpoint-action"
      :disabled="!startPoint?.label?.trim()" @click="copyStart">与起点相同</button>
  </div>
</template>
