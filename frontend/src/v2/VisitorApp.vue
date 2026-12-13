<script setup lang="ts">
import { scatterPetals } from './effects'
import { festivalOn } from './festival'
import { nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Map,
  CalendarDays,
  MapPinned,
  UserRound,
  X,
} from 'lucide-vue-next'
import AssistantChat from './components/AssistantChat.vue'
import BrandSeal from './components/BrandSeal.vue'
import BasketAccess from './components/BasketAccess.vue'
import Onboarding from './components/Onboarding.vue'
import { onboardingDone, onboardingOpen } from './onboarding'
import { pendingBasketItem } from './basketFeedback'
import { travel } from './store'
const festival = festivalOn(new Date())
const route = useRoute()
const router = useRouter()
const assistantOpen = ref(false),
  launcher = ref<HTMLButtonElement | null>(null)
const hintKey = 'bl-v2-assistant-hint-dismissed'
const hintDismissed = ref(false)
try {
  hintDismissed.value = sessionStorage.getItem(hintKey) === '1'
} catch {
  // 浏览器禁用存储时，只在当前页面内记住关闭状态。
}
function dismissHint() {
  hintDismissed.value = true
  try {
    sessionStorage.setItem(hintKey, '1')
  } catch {
    // 仍可正常打开对话。
  }
}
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
    // 第一次来到首页时自动讲一遍；看完或跳过后不再出现，可以在“我的”里重看。
    if (['/', '/catalog'].includes(route.path) && !onboardingDone()) onboardingOpen.value = true
  },
  { immediate: true },
)
function closeAssistant() {
  assistantOpen.value = false
  void nextTick(() => launcher.value?.focus())
}
function openAssistant() {
  if (route.path === '/' && !hintDismissed.value) dismissHint()
  if (window.matchMedia('(max-width: 768px)').matches) void router.push('/assistant')
  else assistantOpen.value = true
}
onMounted(() => {
  void travel.run(() => travel.boot())
})
function reconnect() {
  void travel.run(() => travel.boot())
}
</script>
<template>
  <div class="app-shell v2-shell" :class="{ 'v2-assistant-route': route.path === '/assistant' }">
    <header class="site-header">
      <div class="header-inner">
        <RouterLink to="/" class="brand" aria-label="汴梁智游首页" @pointerenter="scatterPetals($event.currentTarget as Element)"
          ><span class="brand-icon"><BrandSeal /><span v-if="festival" class="v2-festival-mark"
              :title="festival.greeting">{{ festival.mark }}</span></span
          ><strong>汴梁智游<span>BIANLIANG SMART TRAVEL</span></strong></RouterLink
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
        </div>
      </div>
    </header>
    <BasketAccess v-if="route.path !== '/assistant' && !assistantOpen" />
    <div class="v2-feedback" aria-live="polite">
      <p v-if="travel.state.notice && !pendingBasketItem" class="v2-notice" role="status">{{ travel.state.notice }}</p>
      <p v-if="travel.state.error && !pendingBasketItem" class="v2-error" role="alert">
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
    <div
      v-if="route.path === '/' && !assistantOpen && !onboardingOpen && !hintDismissed"
      class="v2-assistant-hint"
    >
      <button type="button" @click="openAssistant">排行程、查门票和演出，点我问问</button>
      <button type="button" aria-label="关闭小汴梁提示" @click="dismissHint">
        <X :size="16" aria-hidden="true" />
      </button>
    </div>
    <button
      v-if="route.path !== '/assistant' && !assistantOpen"
      ref="launcher"
      class="xiaobianliang-launcher"
      :class="{ 'is-home': route.path === '/' && !onboardingOpen }"
      aria-label="问小汴梁"
      aria-controls="v2-assistant-panel"
      :aria-expanded="assistantOpen"
      @click="openAssistant"
    >
      <img src="/images/assistant/xiaobianliang-character-small.webp" alt="" />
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
    <Onboarding v-if="onboardingOpen && ['/', '/catalog'].includes(route.path)" />
  </div>
</template>
