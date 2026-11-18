<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { travel } from '../store'
import { hotelQuote, lodgingPriceText, providerReason } from '../tripDetails'
import type { HotelOptions, PlannedStay } from '../types'
import { localDate } from '../utils'

const props = defineProps<{ stay: PlannedStay; lodgingRevision?: number }>()
const router = useRouter()
const expanded = ref(false)
const result = ref<HotelOptions | null>(null)
const party = computed(() => travel.state.requirements?.fields.party?.value)
const label = computed(() => props.stay.booked ? '我已订好' : props.stay.selection === 'system_recommended'
  ? '系统推荐 · 未预订' : '已选 · 未预订')
const pricedHotels = computed(() => (result.value?.data?.hotels || []).flatMap(hotel => {
  const quote = hotelQuote(hotel, result.value?.data?.price_basis)
  return quote.known ? [{ hotel, quote }] : []
}))
const queriedOptions = computed<PlannedStay[]>(() => pricedHotels.value.flatMap(({ hotel, quote }) => {
  const response = result.value!
  if (!hotel.location || hotel.location.lat == null || hotel.location.lon == null ||
      !['gcj02', 'wgs84'].includes(hotel.location.coordinate_system) || hotel.hotel_id === props.stay.hotel_id) return []
  return [{
    night_date: props.stay.night_date, hotel_id: hotel.hotel_id, kind: 'hotel_candidate',
    place: { label: hotel.name, address: hotel.address, ...hotel.location },
    quote,
    booking: 'not_booked', booked: false, provider_snapshot_id: response.snapshot_id,
    quoted_at: response.fetched_at, booking_url: hotel.booking_url,
  }]
}))
const alternatives = computed(() => result.value ? queriedOptions.value : props.stay.alternatives || [])
const queryReason = computed(() => result.value?.status === 'ok'
  ? (pricedHotels.value.length ? 'hotel_no_usable_location' : 'hotel_no_quote')
  : result.value?.reason || result.value?.status)
const bookingLink = computed(() => props.stay.booking_url?.startsWith('https://') ? props.stay.booking_url : null)
const quoteTime = computed(() => props.stay.quote.known && props.stay.quoted_at ? new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short',
}).format(new Date(props.stay.quoted_at)) : null)

async function search() {
  const adults = party.value?.breakdown?.adult || party.value?.size
  if (!adults || props.stay.night_date < localDate()) return
  result.value = await travel.hotelOptions(props.stay.night_date, adults)
}
async function replace(option: PlannedStay) {
  if (props.lodgingRevision === undefined) return
  await travel.saveOvernight(option.night_date, {
    kind: 'hotel_candidate', place: option.place, quote: option.quote, provider_snapshot_id: option.provider_snapshot_id,
    provenance: { channel: 'plan_preview', hotel_id: option.hotel_id,
      quoted_at: option.quoted_at, booking_url: option.booking_url },
  }, props.lodgingRevision)
  const job = await travel.startJob()
  await router.push(`/trip/jobs/${job.job_id}`)
}
</script>

<template>
  <section class="v2-panel v2-overnight v2-planned-stay" data-testid="planned-stay">
    <h3>{{ stay.place.label }}</h3>
    <p>{{ label }}</p>
    <p v-if="stay.place.address">{{ stay.place.address }}</p>
    <p>{{ lodgingPriceText(stay.quote) }}
      <small v-if="quoteTime">· {{ quoteTime }} {{ stay.quote.price_basis === 'display_reference' ? '查询' : '报价' }}</small></p>
    <div class="v2-inline">
      <button v-if="lodgingRevision !== undefined && !stay.booked" type="button" class="button"
        :aria-expanded="expanded" :disabled="travel.state.busy" @click="expanded = !expanded">更换酒店</button>
      <a v-if="bookingLink" :href="bookingLink" target="_blank" rel="noopener noreferrer" class="button">去飞猪预订</a>
    </div>
    <div v-if="expanded && lodgingRevision !== undefined">
      <button type="button" class="button" :disabled="travel.state.busy || !party || stay.night_date < localDate()"
        @click="travel.run(search)">重新查询酒店</button>
      <p v-if="result && !alternatives.length">{{ providerReason(queryReason) }}</p>
      <ul v-if="alternatives.length" class="v2-hotel-options" aria-label="备选酒店">
        <li v-for="option in alternatives" :key="option.hotel_id">
          <strong>{{ option.place.label }}</strong>
          <small v-if="option.place.address">{{ option.place.address }}</small>
          <small>{{ lodgingPriceText(option.quote) }}</small>
          <button type="button" class="button" :disabled="travel.state.busy"
            @click="travel.run(() => replace(option))">改选 {{ option.place.label }}</button>
        </li>
      </ul>
    </div>
  </section>
</template>
