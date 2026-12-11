import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import { isCatalogPath, rememberedScroll, whenScrollable } from './catalogMemory'
import './styles/style.css'
import './styles/journey.css'
import './styles/details.css'
import './v2.css'
import './styles/itinerary.css'
import './styles/requirements.css'
import './styles/arrange.css'
import './styles/effects.css'
import './styles/account.css'

const catalog = () => import('./pages/Catalog.vue')
const router = createRouter({
  history: createWebHistory(),
  // 后退回到原来的位置；回到刚离开的目录那一屏也回到原位（等内容出来再滚）；同一页只改地址参数时不动。
  scrollBehavior: (to, from, saved) => {
    if (to.hash) return { el: to.hash, top: 20 }
    if (!saved && to.path === from.path) return false
    const top = saved?.top ?? (isCatalogPath(to.path) ? rememberedScroll(to.fullPath) : 0)
    // 等内容的这段时间里又去了别的页面，就不再把这个位置用到新页面上。
    return top ? whenScrollable(top).then(() => (router.currentRoute.value.fullPath === to.fullPath ? { top } : false)) : { top: 0 }
  },
  routes: [
    { path: '/', component: catalog },
    { path: '/catalog', component: catalog },
    { path: '/item/:item_id', component: () => import('./pages/Detail.vue') },
    ...['scenic', 'place', 'food', 'vendor', 'food-vendor', 'program'].map((kind) => ({
      path: `/${kind}/:id`,
      component: () => import('./pages/LegacyRedirect.vue'),
    })),
    { path: '/basket', component: () => import('./pages/Basket.vue') },
    { path: '/trip/arrange', component: () => import('./pages/Arrange.vue') },
    { path: '/trip/requirements', component: () => import('./pages/Requirements.vue') },
    { path: '/trip/jobs/:job_id', component: () => import('./pages/Job.vue') },
    { path: '/trip/candidates/:id', component: () => import('./pages/Candidate.vue') },
    { path: '/trip/itinerary', component: () => import('./pages/Itinerary.vue') },
    { path: '/trip', redirect: '/trip/itinerary' },
    { path: '/city-trip/:id?', redirect: '/trip/itinerary' },
    { path: '/me', component: () => import('./pages/MyPage.vue') },
    { path: '/login', component: () => import('./pages/Login.vue') },
    { path: '/auth/verify-email', component: () => import('./pages/AuthLink.vue') },
    { path: '/auth/reset-password', component: () => import('./pages/AuthLink.vue') },
    { path: '/legal/:doc(terms|privacy)', component: () => import('./pages/Legal.vue') },
    { path: '/assistant', component: () => import('./pages/Assistant.vue') },
    { path: '/guide', component: () => import('./pages/Guide.vue') },
    { path: '/admin/catalog', component: () => import('./pages/CatalogMaintenance.vue'), meta: { maintenance: true } },
    { path: '/pitch', component: () => import('./pages/Pitch.vue') },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
// 演示环境每次重启会重新打包、文件名会变：之前打开的页面再点链接时，旧的页面文件已不存在，跳转会静默失败。
// 这种情况直接整页打开目标地址（拿到新版本）；30 秒内只做一次，避免真的加载不了时反复刷新。
router.onError((error, to) => {
  if (!/dynamically imported module|Importing a module script failed|Failed to load module script/i.test(String(error?.message))) return
  try {
    const last = Number(sessionStorage.getItem('bl-v2-chunk-reload') || 0)
    if (Date.now() - last < 30000) return
    sessionStorage.setItem('bl-v2-chunk-reload', String(Date.now()))
  } catch { /* 存储不可用时照样刷新一次 */ }
  window.location.assign(to.fullPath)
})
createApp(App).use(router).mount('#app')
