<script setup lang="ts">
import { MapPinned } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import TripMap from '../components/TripMap.vue'
import { travel } from '../store'
import { planDays } from '../tripDetails'

const ready = ref(false)
const plan = computed(() => travel.state.itinerary ??
  (travel.state.candidate?.trip_id === travel.state.trip?.trip_id ? travel.state.candidate : null))
const days = computed(() => plan.value ? planDays(plan.value) : [])
async function load() {
  if (travel.state.trip) await travel.refresh()
  else await travel.ensureTrip()
  const candidateId = travel.state.job?.result_ref?.candidate_id
  if (!travel.state.itinerary && candidateId && candidateId !== travel.state.candidate?.candidate_id)
    await travel.loadCandidate(candidateId)
  ready.value = true
}
onMounted(() => { void load().catch((error) => { travel.state.error = error.message }) })
</script>
<template>
  <div class="page v2-page v2-narrow">
    <h1>此行地图</h1>
    <template v-if="ready && plan">
      <TripMap :days="days" />
      <RouterLink v-if="travel.state.itinerary" class="button" to="/trip/itinerary">查看行程时间轴</RouterLink>
      <RouterLink v-else class="button" :to="`/trip/candidates/${travel.state.candidate!.candidate_id}`">查看方案预览</RouterLink>
    </template>
    <section v-else-if="ready" class="v2-empty">
      <MapPinned :size="32" aria-hidden="true" />
      <h2>还没有行程，先去生成方案</h2>
      <RouterLink class="button" to="/trip/requirements">填写出行条件</RouterLink>
    </section>
  </div>
</template>
