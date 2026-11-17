<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { travel } from '../store'
import { localDate } from '../utils'
import { formatMoney, hotelValues, lodgingValues, moneyToMinor, providerReason, validateLodging } from '../tripDetails'
import type { LodgingDraft } from '../tripDetails'
import type { CatalogItem, HotelOption, HotelOptions, Overnight } from '../types'

const props = defineProps<{
  night: string; choice?: Overnight; places: CatalogItem[]; datesSaved: boolean; adultCount?: number | null
}>()
const draft = reactive<LodgingDraft>({
  kind: 'hotel_candidate', label: '', mode: 'name', placeId: '', lon: '', lat: '',
  coordinateSystem: 'unknown', price: '',
})
const adults = ref<string | number>(props.adultCount ?? ''), maxPrice = ref<string | number>('')
const errors = ref<string[]>([]), result = ref<HotelOptions | null>(null), searched = ref(false)
const past = computed(() => props.night < localDate())
const pastMessage = '该晚已过，无法查询在售酒店，可选择“我已订好”'
watch(() => props.choice, (choice) => {
  if (!choice) return
  Object.assign(draft, {
    kind: choice.kind, label: choice.place.label, placeId: choice.place.place_id || '',
    mode: choice.place.place_id ? 'place' : choice.place.lon != null ? 'coordinates' : 'name',
    lon: choice.place.lon ?? '', lat: choice.place.lat ?? '',
    coordinateSystem: choice.place.coordinate_system, price: choice.quote.known ? choice.quote.amount_minor! / 100 : '',
  })
}, { immediate: true })
function changeKind() {
  errors.value = []
  if (draft.kind === 'custom_location') draft.mode = 'coordinates'
  else if (draft.kind === 'user_booked') draft.mode = 'name'
}
function selectPlace() {
  if (!draft.label.trim())
    draft.label = props.places.find((place) => place.item_id === `place:${draft.placeId}`)?.title || ''
}
async function search() {
  errors.value = []
  if (props.night < localDate()) { errors.value = [pastMessage]; return }
  if (!props.datesSaved) return
  if (!Number.isInteger(Number(adults.value)) || Number(adults.value) < 1 || Number(adults.value) > 20) {
    errors.value = ['请填写入住成人数（1–20），不默认将同行人数视为成人']; return
  }
  if (String(maxPrice.value).trim() && (moneyToMinor(maxPrice.value) === null || Number(maxPrice.value) <= 0)) {
    errors.value = ['酒店最高展示价须为正金额，最多两位小数']; return
  }
  result.value = null
  searched.value = false
  result.value = await travel.hotelOptions(props.night, Number(adults.value), maxPrice.value)
  searched.value = true
}
async function save() {
  errors.value = validateLodging(draft)
  if (errors.value.length || !props.datesSaved) return
  await travel.saveOvernight(props.night, lodgingValues(draft))
}
function remove() {
  void travel.run(() => travel.saveOvernight(props.night, null))
}
function chooseHotel(hotel: HotelOption) {
  if (!result.value) return
  const values = hotelValues(hotel, result.value.snapshot_id)
  void travel.run(() => travel.saveOvernight(props.night, values))
}
</script>
<template>
  <article class="v2-overnight" :aria-label="`${night}住宿`" data-testid="overnight-row">
    <h3>{{ night }} 入住</h3>
    <p v-if="past" class="v2-muted">{{ pastMessage }}</p>
    <div v-if="choice" class="v2-notice" data-testid="lodging-choice">
      <strong>{{ choice.place.label }}</strong>
      <p>{{ choice.kind === 'hotel_candidate' ? '已选择，未预订' : choice.kind === 'user_booked' ? '我已订好' : '其他落脚点' }}</p>
      <p>每间夜：{{ choice.quote.known ? formatMoney(choice.quote.amount_minor) : '价格未知，不视为免费' }}</p>
      <button class="button" :disabled="travel.state.busy || !datesSaved"
        @click="remove">删除该晚住宿</button>
    </div>
    <label>住宿方式<select v-model="draft.kind" aria-label="住宿方式" @change="changeKind">
      <option value="hotel_candidate">查酒店</option>
      <option value="user_booked">我已订好</option>
      <option value="custom_location">其他落脚点</option>
    </select></label>
    <template v-if="draft.kind === 'hotel_candidate'">
      <form v-if="!past" novalidate @submit.prevent="travel.run(search)">
        <div class="v2-form-grid">
          <label>入住成人数<input v-model="adults" type="number" min="1" max="20" aria-label="入住成人数" /></label>
          <label>最高展示价（元，可不填）<input v-model="maxPrice" type="number" min="0.01" step="0.01" aria-label="酒店最高展示价" /></label>
        </div>
        <button class="button" :disabled="travel.state.busy || !datesSaved">查询酒店</button>
      </form>
      <p v-if="searched && !result?.data?.hotels.length" class="v2-notice">
        {{ result?.status === 'ok' ? '暂无酒店候选' : providerReason(result?.reason || result?.error?.code || result?.status) }}
      </p>
      <ul v-if="!past && result?.data?.hotels.length" class="v2-hotel-options">
        <li v-for="hotel in result.data.hotels" :key="hotel.hotel_id">
          <strong>{{ hotel.name }}</strong><p>{{ hotel.address || '地址资料待补' }}</p>
          <p>{{ hotel.price_display || (hotel.price_minor != null ? formatMoney(hotel.price_minor) : '展示价未知') }}</p>
          <small v-if="(hotel.price_basis || result.data.price_basis || result.price_basis || 'display_only') === 'display_only'">展示价，以平台为准</small>
          <p v-if="!hotel.location || hotel.location.coordinate_system === 'unknown'" class="v2-muted">位置资料待补，可能需要补充坐标后才能规划。</p>
          <button class="button" :disabled="travel.state.busy || !datesSaved"
            @click="chooseHotel(hotel)">选择此酒店</button>
        </li>
      </ul>
    </template>
    <form v-else novalidate @submit.prevent="travel.run(save)">
      <label>{{ draft.kind === 'user_booked' ? '酒店名称' : '落脚点名称' }}<input v-model="draft.label" aria-label="住宿名称" /></label>
      <label v-if="draft.kind === 'user_booked'">位置（可补充）<select v-model="draft.mode" aria-label="住宿位置方式">
        <option value="name">暂只填名称</option><option value="place">目录地点</option><option value="coordinates">输入坐标</option>
      </select></label>
      <label v-if="draft.mode === 'place'">目录地点<select v-model="draft.placeId" aria-label="住宿目录地点" @change="selectPlace">
        <option value="">请选择</option><option v-for="place in places" :key="place.item_id" :value="place.item_id.slice(6)">{{ place.title }}</option>
      </select></label>
      <template v-if="draft.mode === 'coordinates' || draft.kind === 'custom_location'">
        <div class="v2-form-grid">
          <label>经度<input v-model="draft.lon" type="number" step="any" aria-label="住宿经度" /></label>
          <label>纬度<input v-model="draft.lat" type="number" step="any" aria-label="住宿纬度" /></label>
        </div>
        <label>坐标系<select v-model="draft.coordinateSystem" aria-label="住宿坐标系">
          <option value="unknown">请选择</option><option value="gcj02">GCJ-02</option><option value="wgs84">WGS-84</option>
        </select></label>
      </template>
      <p v-if="draft.mode === 'name'" class="v2-muted">只填名称可以保存；规划衔接还需要明确地点或坐标。</p>
      <label>每晚价格（元 / 每间夜，可不填）<input v-model="draft.price" type="number" min="0" step="0.01" aria-label="住宿每晚价格" /></label>
      <small>填写价格不会自动记录为已支付。</small>
      <button class="button primary" :disabled="travel.state.busy || !datesSaved">保存该晚住宿</button>
    </form>
    <p v-for="error in errors" :key="error" class="v2-error" role="alert">{{ error }}</p>
  </article>
</template>
