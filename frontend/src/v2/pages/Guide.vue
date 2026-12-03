<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import NoItinerary from '../components/NoItinerary.vue'
import ParkAtlasLink from '../components/ParkAtlasLink.vue'
import TripMap from '../components/TripMap.vue'
import { travel } from '../store'
import { planDays } from '../tripDetails'
import { tripHasWansui } from '../parkAtlas'

const ready = ref(false)
const itinerary = computed(() => travel.state.itinerary)
const days = computed(() => itinerary.value ? planDays(itinerary.value) : [])
const showParkAtlas = computed(() => tripHasWansui(days.value, travel.state.trip))
async function load() {
  await travel.loadItineraryView()
  ready.value = true
}
onMounted(() => { void load().catch((error) => { travel.state.error = error.message }) })
</script>
<template>
  <div class="page v2-page v2-narrow">
    <h1>此行地图</h1>
    <template v-if="ready && itinerary">
      <TripMap :days="days" />
      <RouterLink class="button" to="/trip/itinerary">查看行程时间轴</RouterLink>
    </template>
    <NoItinerary v-else-if="ready" />
    <ParkAtlasLink v-if="ready && showParkAtlas" from="guide" />
  </div>
</template>
