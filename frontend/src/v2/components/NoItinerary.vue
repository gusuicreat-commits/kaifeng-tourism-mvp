<script setup lang="ts">
import { MapPin } from 'lucide-vue-next'
import { computed } from 'vue'
import { travel } from '../store'

const state = computed(travel.noItineraryState)
</script>

<template>
  <section class="v2-empty">
    <MapPin :size="30" aria-hidden="true" />
    <template v-if="state.kind === 'pending_candidate'">
      <h2>你有一份方案还没确认</h2>
      <p>确认后，行程和地图会显示这份安排</p>
      <RouterLink class="button primary" :to="`/trip/candidates/${state.candidateId}`">查看方案并确认</RouterLink>
    </template>
    <template v-else>
      <h2>还没有正式行程</h2>
      <RouterLink v-if="state.kind === 'job_in_progress_or_other'" class="button" :to="`/trip/jobs/${state.jobId}`">
        继续查看方案任务
      </RouterLink>
      <template v-else>
        <p>先选兴趣点，再生成并确认一份方案</p>
        <RouterLink class="button" to="/basket">去素材篮</RouterLink>
      </template>
    </template>
  </section>
</template>
