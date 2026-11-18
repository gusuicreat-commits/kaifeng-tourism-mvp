<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Compass,
  Map,
  CalendarDays,
  MapPinned,
  UserRound,
  ShoppingBasket,
} from 'lucide-vue-next'
import AssistantChat from './components/AssistantChat.vue'
import { travel } from './store'
const route = useRoute()
const router = useRouter()
const assistantOpen = ref(false),
  launcher = ref<HTMLButtonElement | null>(null)
watch(
  () => route.fullPath,
  () => {
    if (route.path !== '/assistant')
      travel.state.pageContext = {
        route: route.path,
        ...(route.params.item_id ? { item_id: String(route.params.item_id) } : {}),
        ...(route.query.date ? { date: String(route.query.date) } : {}),
      }
    else assistantOpen.value = false
  },
  { immediate: true },
)
function closeAssistant() {
  assistantOpen.value = false
  void nextTick(() => launcher.value?.focus())
}
function openAssistant() {
  if (window.matchMedia('(max-width: 768px)').matches) void router.push('/assistant')
  else assistantOpen.value = true
}
const count = computed(() =>
  travel.state.trip
    ? Object.values(travel.state.trip.basket).reduce(
        (n, group) => n + Object.values(group).flat().length,
        0,
      )
    : 0,
)
onMounted(() => {
  void travel.run(() => travel.ensureTrip())
})
function reconnect() {
  void travel.run(() => travel.ensureTrip())
}
</script>
<template>
  <div class="app-shell v2-shell" :class="{ 'v2-assistant-route': route.path === '/assistant' }">
    <header class="site-header">
      <div class="header-inner">
        <RouterLink to="/" class="brand" aria-label="汴梁游记首页"
          ><span class="brand-icon"><Compass :size="24" /></span
          ><strong>汴梁游记<span>BIAN LIANG JOURNAL</span></strong></RouterLink
        >
        <div class="header-actions">
          <nav aria-label="主导航">
            <RouterLink
              to="/"
              :class="{
                active: ['/', '/catalog'].includes(route.path) || route.path.startsWith('/item/'),
              }"
              ><Map :size="17" />发现</RouterLink
            >
            <RouterLink to="/trip/itinerary" :class="{ active: route.path.startsWith('/trip') }"
              ><CalendarDays :size="17" />行程</RouterLink
            >
            <RouterLink to="/guide" active-class="active"><MapPinned :size="17" />地图</RouterLink>
            <RouterLink to="/me" active-class="active"><UserRound :size="17" />我的</RouterLink>
          </nav>
          <RouterLink to="/basket" class="v2-basket-link" :aria-label="`旅行素材篮（${count} 项）`"
            ><ShoppingBasket :size="18" aria-hidden="true" /><span aria-hidden="true">{{ count }}</span></RouterLink
          >
        </div>
      </div>
    </header>
    <div class="v2-feedback" aria-live="polite">
      <p v-if="travel.state.notice" class="v2-notice" role="status">{{ travel.state.notice }}</p>
      <p v-if="travel.state.error" class="v2-error" role="alert">
        {{ travel.state.error }}
        <button v-if="!travel.state.trip" :disabled="travel.state.busy" @click="reconnect()">
          重新连接
        </button>
      </p>
    </div>
    <main>
      <RouterView v-slot="{ Component }">
        <component :is="Component" :key="route.path" @open-assistant="openAssistant" />
      </RouterView>
    </main>
    <button
      v-if="route.path !== '/assistant' && !assistantOpen"
      ref="launcher"
      class="xiaobianliang-launcher"
      aria-label="问小汴梁"
      aria-controls="v2-assistant-panel"
      :aria-expanded="assistantOpen"
      @click="openAssistant"
    >
      <img src="/images/assistant/xiaobianliang-character.png" alt="" />
      <span aria-hidden="true">小汴梁</span>
    </button>
    <aside
      v-if="assistantOpen"
      id="v2-assistant-panel"
      class="v2-assistant-panel"
      role="dialog"
      aria-label="小汴梁对话面板"
    >
      <AssistantChat @close="closeAssistant" />
    </aside>
  </div>
</template>
