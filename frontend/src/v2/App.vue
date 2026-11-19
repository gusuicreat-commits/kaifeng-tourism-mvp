<script setup lang="ts">
import { defineAsyncComponent } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()
const VisitorApp = defineAsyncComponent(() => import('./VisitorApp.vue'))
</script>

<template>
  <RouterView v-if="route.meta.maintenance" />
  <VisitorApp v-else-if="route.matched.length" />
</template>
