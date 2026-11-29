<script setup lang="ts">
import { uuid } from '../uuid'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { travel } from '../store'
import type { Json } from '../types'

const props = defineProps<{
  offers: Json[]
  tripId: string
  jobId: string
  current: boolean
}>()
const router = useRouter()
const accepted = ref<string[]>([])
const snapshotId = computed(() => {
  const trip = travel.state.trip
  return trip?.trip_id === props.tripId ? trip.current_interest_snapshot?.snapshot_id || null : null
})
const keys = new Map<string, string>()
async function accept(offer: Json) {
  const currentSnapshotId = snapshotId.value
  if (!currentSnapshotId || !props.current) return
  if (!keys.has(offer.group)) keys.set(offer.group, uuid())
  await travel.request(`/trips/${props.tripId}/coverage-exceptions`, 'POST', {
    group: offer.group,
    interest_snapshot_id: currentSnapshotId,
    source_job_id: props.jobId,
    idempotency_key: keys.get(offer.group),
    provenance: { channel: 'card' },
  })
  accepted.value.push(offer.group)
}
async function regenerate() {
  const job = await travel.startJob()
  await router.push(`/trip/jobs/${job.job_id}`)
}
</script>
<template>
  <section v-if="offers.length" class="v2-panel">
    <template v-for="offer in offers" :key="offer.group">
      <h2>{{ offer.group === 'play' ? '想玩的项目排不进去' : '想吃的项目排不进去' }}</h2>
      <template v-if="accepted.includes(offer.group)">
        <p role="status">已记录，可重新生成</p>
        <button class="button primary" :disabled="travel.state.busy" @click="travel.run(regenerate)">重新生成</button>
      </template>
      <template v-else-if="offer.allowed">
        <button class="button" :disabled="travel.state.busy || !current || !snapshotId" @click="travel.run(() => accept(offer))">
          本次只安排{{ offer.group === 'play' ? '吃' : '玩' }}
        </button>
        <p v-if="!snapshotId" class="v2-error" role="status">请刷新后再试</p>
      </template>
      <template v-else>
        <p>请先在素材篮调整这些必去或必吃的项目。</p>
        <ul><li v-for="item in offer.blocking_must_items" :key="item.item_id">{{ item.title || '所选项目' }}</li></ul>
        <RouterLink class="text-link" to="/trip/basket">调整素材篮</RouterLink>
      </template>
    </template>
  </section>
</template>
