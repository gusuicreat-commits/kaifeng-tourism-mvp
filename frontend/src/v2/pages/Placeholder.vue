<script setup lang="ts">
import { useRoute } from 'vue-router'
const route = useRoute()
</script>
<template>
  <div class="page v2-page v2-narrow">
    <section class="v2-panel journey-empty">
      <img
        v-if="route.path === '/assistant'"
        class="v2-assistant-portrait"
        src="/images/assistant/xiaobianliang-character.png"
        alt="小汴梁"
      />
      <h1>{{ route.path === '/assistant' ? '对话功能升级中' : '地图将在后续版本接入' }}</h1>
      <RouterLink
        class="button primary"
        :to="route.path === '/assistant' ? '/basket' : '/trip/itinerary'"
        >{{ route.path === '/assistant' ? '先到素材篮规划' : '查看行程时间轴' }}</RouterLink
      >
      <RouterLink
        v-if="route.path === '/guide'"
        class="text-link v2-mobile-assistant-entry"
        to="/assistant"
        >对话功能升级中</RouterLink
      >
    </section>
  </div>
</template>
