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
  night: string
  choice?: Overnight
  places: CatalogItem[]
  datesSaved: boolean
  datesActionable?: boolean
  ensureDatesSaved?: () => Promise<boolean>
  adultCount?: number | null
}>()
const actionable = computed(() => props.datesActionable ?? props.datesSaved)
const draft = reactive<LodgingDraft>({
  kind: 'hotel_candidate', place: emptyEndpoint(), price: '',
})
const adults = ref<string | number>(props.adultCount ?? ''), maxPrice = ref<string | number>('')
const errors = ref<string[]>([]), result = ref<HotelOptions | null>(null), searched = ref(false)
const pricedHotels = computed(() => (result.value?.data?.hotels || []).flatMap(hotel => {
  const quote = hotelQuote(hotel, result.value?.data?.price_basis)
  if (!quote.known) return []
  const [price, source] = lodgingPriceText(quote).split('（')
  const saved = props.choice
  const alreadySaved = saved?.kind === 'hotel_candidate' && saved.provider_snapshot_id === result.value?.snapshot_id &&
    saved.place.label === hotel.name && saved.quote.amount_minor === quote.amount_minor &&
    (saved.place.lon ?? null) === (hotel.location?.lon ?? null) && (saved.place.lat ?? null) === (hotel.location?.lat ?? null)
  return [{ hotel, price, source: source ? `（${source}` : '', alreadySaved }]
}))
const availableHotels = computed(() => pricedHotels.value.filter(({ alreadySaved }) => !alreadySaved))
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
async function readyForDates() {
  if (props.datesSaved) return true
  if (!actionable.value || !props.ensureDatesSaved) return false
  return props.ensureDatesSaved()
}
async function search() {
  errors.value = []
  if (props.night < localDate()) { errors.value = [pastMessage]; return }
  if (!actionable.value) return
  if (!Number.isInteger(Number(adults.value)) || Number(adults.value) < 1 || Number(adults.value) > 20) {
    errors.value = ['请填写入住成人数（1–20），不默认将同行人数视为成人']; return
  }
  if (String(maxPrice.value).trim() && (moneyToMinor(maxPrice.value) === null || Number(maxPrice.value) <= 0)) {
    errors.value = ['酒店最高展示价须为正金额，最多两位小数']; return
  }
  if (!(await readyForDates())) return
  result.value = null
  searched.value = false
  result.value = await travel.hotelOptions(props.night, Number(adults.value), maxPrice.value)
  searched.value = true
}
// 住宿操作按点击时看到的内容和住宿版本发出：中途先保存日期会刷新页面，
// 不能再读刷新后的表单或版本，否则可能改掉、删掉别处刚换的住宿。
function lodgingRevision() {
  return travel.state.trip!.lodging_revision
}
async function save() {
  errors.value = validateLodging(draft)
  if (errors.value.length || !actionable.value) return
  const values = lodgingValues(draft), revision = lodgingRevision()
  if (!(await readyForDates())) return
  await travel.saveOvernight(props.night, values, revision)
}
function remove() {
  const revision = lodgingRevision()
  void travel.run(async () => {
    if (!(await readyForDates())) return
    await travel.saveOvernight(props.night, null, revision)
  })
}
function chooseHotel(hotel: HotelOption) {
  if (!result.value) return
  const values = hotelValues(hotel, result.value.snapshot_id, result.value.data?.price_basis), revision = lodgingRevision()
  void travel.run(async () => {
    if (!(await readyForDates())) return
    await travel.saveOvernight(props.night, values, revision)
  })
}
</script>
<template>
  <article class="v2-overnight" :aria-label="`${night}住宿`" data-testid="overnight-row">
    <h3>{{ night }} 入住</h3>
    <template v-if="choice">
      <div class="v2-lodging-saved" data-testid="lodging-choice">
        <strong>{{ choice.place.label }}</strong>
        <span class="v2-lodging-state">{{ choice.kind === 'hotel_candidate' ? '已选择，未预订' : choice.kind === 'user_booked' ? '我已订好' : '其他落脚点' }}</span>
        <p>{{ lodgingPriceText(choice.quote, '价格未知，不视为免费') }}</p>
      </div>
      <div class="v2-lodging-saved-actions">
        <button class="v2-lodging-remove v2-form-action" type="button" :disabled="travel.state.busy || !actionable"
          @click="remove">删除该晚住宿</button>
      </div>
    </template>
    <div class="v2-lodging-edit">
      <label class="v2-polished-field">住宿方式<select v-model="draft.kind" aria-label="住宿方式" @change="changeKind">
        <option value="hotel_candidate">查酒店</option>
        <option value="user_booked">我已订好</option>
        <option value="custom_location">其他落脚点</option>
      </select></label>
      <template v-if="draft.kind === 'hotel_candidate'">
        <p v-if="past" class="v2-form-hint">{{ pastMessage }}</p>
        <template v-else>
          <form class="v2-lodging-form" novalidate @submit.prevent="travel.run(search)">
            <div class="v2-form-grid">
              <label class="v2-polished-field">成人数<input v-model="adults" type="number" min="1" max="20" inputmode="numeric" aria-label="入住成人数" /></label>
              <label class="v2-polished-field"><span>最高价（元）<small>选填</small></span><input v-model="maxPrice" type="number" min="0.01" step="0.01" inputmode="decimal" aria-label="酒店最高展示价" /></label>
            </div>
            <button class="button secondary v2-form-action" type="submit" :disabled="travel.state.busy || !actionable">查询酒店</button>
          </form>
          <p v-if="searched && !pricedHotels.length" class="v2-notice" role="status">
            {{ providerReason(result?.status === 'ok' ? 'hotel_no_quote' : result?.reason || result?.error?.code || result?.status) }}
          </p>
          <section v-if="availableHotels.length" class="v2-lodging-results">
            <h4>可选酒店</h4>
            <ul class="v2-hotel-options">
              <li v-for="{ hotel, price, source } in availableHotels" :key="hotel.hotel_id">
                <strong>{{ hotel.name }}</strong>
                <p class="v2-form-hint">{{ hotel.address || '暂无地址' }}</p>
                <p v-if="!hotel.location || hotel.location.coordinate_system === 'unknown'" class="v2-form-hint">位置待补，可能需要手动选点。</p>
                <div class="v2-lodging-result-footer">
                  <p class="v2-lodging-quote"><span>{{ price }}</span><small v-if="source">{{ source }}</small></p>
                  <button class="button secondary v2-form-action" type="button" :disabled="travel.state.busy || !actionable"
                    @click="chooseHotel(hotel)">选择此酒店</button>
                </div>
              </li>
            </ul>
          </section>
        </template>
      </template>
      <form v-else class="v2-lodging-form" novalidate @submit.prevent="travel.run(save)">
        <EndpointInput v-model="draft.place" name="lodging" :places="places" :allow-name-only="draft.kind === 'user_booked'" />
        <div class="v2-lodging-price">
          <label class="v2-polished-field"><span>每间每晚（元）<small>选填</small></span><input v-model="draft.price" type="number" min="0" step="0.01" inputmode="decimal" aria-label="住宿每晚价格" /></label>
          <small class="v2-form-hint">填写房价不会记为已付。</small>
        </div>
        <button class="button primary v2-form-action" type="submit" :disabled="travel.state.busy || !actionable">保存该晚住宿</button>
      </form>
    </div>
    <p v-for="error in errors" :key="error" class="v2-error" role="alert">{{ error }}</p>
  </article>
</template>
