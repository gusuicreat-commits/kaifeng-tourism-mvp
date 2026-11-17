<script setup lang="ts">
import { useRouter } from 'vue-router'
import AssistantChat from '../components/AssistantChat.vue'
import { travel } from '../store'
const router = useRouter()
function close() {
  const context = travel.state.pageContext
  void router.push(
    context.route === '/assistant'
      ? '/'
      : {
          path: context.route,
          query: context.date ? { date: context.date } : {},
        },
  )
}
</script>
<template>
  <div class="v2-assistant-page"><AssistantChat full-page @close="close" /></div>
</template>
