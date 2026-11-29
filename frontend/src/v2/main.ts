import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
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
  scrollBehavior: (to) => (to.hash ? { el: to.hash, top: 20 } : { top: 0 }),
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
createApp(App).use(router).mount('#app')
