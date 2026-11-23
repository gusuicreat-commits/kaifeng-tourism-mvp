<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import EndpointInput from './EndpointInput.vue'
import { emptyEndpoint } from '../endpoint'
import { travel } from '../store'
import { localDate } from '../utils'
import { hotelQuote, hotelValues, lodgingPriceText, lodgingValues, moneyToMinor, providerReason, validateLodging } from '../tripDetails'
import type { LodgingDraft } from '../tripDetails'
import type { CatalogItem, HotelOption, HotelOptions, Overnight } from '../types'

const props = defineProps<{
  night: string; choice?: Overnight; places: CatalogItem[]; datesSaved: boolean; adultCount?: number | null
}>()
const draft = reactive<LodgingDraft>({
  kind: 'hotel_candidate', place: emptyEndpoint(), price: '',
})
const adults = ref<string | number>(props.adultCount ?? ''), maxPrice = ref<string | number>('')
const errors = ref<string[]>([]), result = ref<HotelOptions | null>(null), searched = ref(false)
const pricedHotels = computed(() => (result.value?.data?.hotels || []).flatMap(hotel => {
  const quote = hotelQuote(hotel, result.value?.data?.price_basis)
  return quote.known ? [{ hotel, quote }] : []
}))
const past = computed(() => props.night < localDate())
const pastMessage = '该晚已过，无法查询在售酒店，可选择“我已订好”'
watch(() => props.choice, (choice) => {
  if (!choice) return
  Object.assign(draft, {
    kind: choice.kind, place: { ...choice.place },
    price: choice.quote.known && choice.quote.price_basis !== 'display_reference' ? choice.quote.amount_minor! / 100 : '',
  })
}, { immediate: true })
function changeKind() {
  errors.value = []
  draft.place = props.choice?.kind === draft.kind ? { ...props.choice.place } : emptyEndpoint()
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
  const values = hotelValues(hotel, result.value.snapshot_id, result.value.data?.price_basis)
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
      <p>{{ lodgingPriceText(choice.quote, '价格未知，不视为免费') }}</p>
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
      <p v-if="searched && !pricedHotels.length" class="v2-notice">
        {{ providerReason(result?.status === 'ok' ? 'hotel_no_quote' : result?.reason || result?.error?.code || result?.status) }}
      </p>
      <ul v-if="!past && pricedHotels.length" class="v2-hotel-options">
        <li v-for="{ hotel, quote } in pricedHotels" :key="hotel.hotel_id">
          <strong>{{ hotel.name }}</strong><p>{{ hotel.address || '暂无地址' }}</p>
          <p>{{ lodgingPriceText(quote) }}</p>
          <p v-if="!hotel.location || hotel.location.coordinate_system === 'unknown'" class="v2-muted">还缺酒店位置，可能需要你选好地点才能安排行程。</p>
          <button class="button" :disabled="travel.state.busy || !datesSaved"
            @click="chooseHotel(hotel)">选择此酒店</button>
        </li>
      </ul>
    </template>
    <form v-else novalidate @submit.prevent="travel.run(save)">
      <EndpointInput v-model="draft.place" name="lodging" :places="places" :allow-name-only="draft.kind === 'user_booked'" />
      <label>每晚价格（元 / 每间夜，可不填）<input v-model="draft.price" type="number" min="0" step="0.01" aria-label="住宿每晚价格" /></label>
      <small>填写价格不会自动记录为已支付。</small>
      <button class="button primary" :disabled="travel.state.busy || !datesSaved">保存该晚住宿</button>
    </form>
    <p v-for="error in errors" :key="error" class="v2-error" role="alert">{{ error }}</p>
  </article>
</template>
