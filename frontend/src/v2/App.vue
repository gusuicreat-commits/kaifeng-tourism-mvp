<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { Compass, Map, CalendarDays, MapPinned, UserRound, ShoppingBasket } from 'lucide-vue-next'
import { travel } from './store'
const route = useRoute()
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
  <div class="app-shell v2-shell">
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
          <RouterLink to="/basket" class="v2-basket-link" aria-label="旅行素材篮"
            ><ShoppingBasket :size="19" />素材篮 <span>{{ count }}</span></RouterLink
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
    <main><RouterView :key="route.path" /></main>
    <RouterLink to="/assistant" class="xiaobianliang-launcher"
      ><span class="xiaobianliang-seal" aria-hidden="true">汴</span>对话功能升级中</RouterLink
    >
  </div>
</template>
