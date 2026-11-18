<script setup lang="ts">
import { MapPinned } from 'lucide-vue-next'
</script>
<template>
  <div class="page v2-page v2-narrow">
    <section class="v2-empty">
      <MapPinned :size="32" aria-hidden="true" />
      <small class="v2-eyebrow">此行地图</small>
      <h1>地图将在后续版本接入</h1>
      <RouterLink class="button" to="/trip/itinerary">查看行程时间轴</RouterLink>
    </section>
  </div>
</template>
