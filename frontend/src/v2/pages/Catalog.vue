<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { Search, ArrowUpRight, CalendarDays, ChevronLeft, ChevronRight } from 'lucide-vue-next'
import CatalogCard from '../components/CatalogCard.vue'
import { selectRailItems } from '../coverFallback'
import { cachedResult, cacheResult, catalogMemory } from '../catalogMemory'
import { travel } from '../store'
import { TYPE_LABELS } from '../utils'
import type { CatalogItem, ItemType } from '../types'
const route = useRoute(),
  router = useRouter()
const pageSize = 12
const railRequestLimit = 48
// 分类、搜索词和页码记在地址里：后退、刷新或从详情页回来，都还是同一屏。
const type = computed(() => ['place', 'food'].includes(String(route.query.type)) ? String(route.query.type) : '')
const submittedQuery = computed(() => String(route.query.q || '').trim())
const page = computed(() => Math.max(1, Number.parseInt(String(route.query.page || '1'), 10) || 1))
const offset = computed(() => (page.value - 1) * pageSize)
const query = ref(submittedQuery.value),
  items = ref<CatalogItem[]>([]),
  total = ref(0),
  busy = ref(false),
  error = ref('')
watch(submittedQuery, (value) => { query.value = value })
const isHome = computed(() => route.path === '/')
const showRails = computed(() => isHome.value && !type.value && !submittedQuery.value)
const sections = [
  { type: 'place', label: '游览景点' },
  { type: 'food', label: '美食' },
] as const
const tabs = [['', '全部'], ...sections.map(({ type }) => [type, TYPE_LABELS[type]])]
const railItems = ref<Partial<Record<ItemType, CatalogItem[]>>>({})
const grouped = computed(() => sections.map((section) => ({
  ...section,
  items: railItems.value[section.type],
})))
function scrollRail(event: MouseEvent, direction: number) {
  const button = event.currentTarget as HTMLButtonElement
  const rail = button.closest('section')?.querySelector<HTMLElement>('.v2-catalog-rail')
  if (rail) rail.scrollBy({ left: direction * rail.clientWidth, behavior: 'smooth' })
}
function railElements() {
  return sections.map(({ type }) => [type, document.getElementById(`v2-rail-${type}`)
    ?.closest('section')?.querySelector<HTMLElement>('.v2-catalog-rail')] as const)
}
// 回到刚才那一屏时，横排也翻回离开时的位置。
const returning = route.fullPath === catalogMemory.url
async function restoreRails() {
  if (!returning) return
  await nextTick()
  for (const [type, rail] of railElements()) if (rail && catalogMemory.rails[type]) rail.scrollLeft = catalogMemory.rails[type]
}
onBeforeRouteLeave(() => {
  catalogMemory.url = route.fullPath
  catalogMemory.scroll = window.scrollY
  catalogMemory.rails = Object.fromEntries(railElements().map(([type, rail]) => [type, rail?.scrollLeft || 0]))
})
let generation = 0
function pagePath(type: string, query = '', offset = 0, limit = pageSize) {
  const params = new URLSearchParams({ q: query, type, offset: String(offset), limit: String(limit) })
  if (type === 'food' || (!type && !query)) params.set('has_vendor', 'true')
  if (!type && !query) {
    params.set('include_vendors', 'false')
    params.set('include_programs', 'false')
  }
  return `/catalog?${params}`
}
type CatalogPage = { items: CatalogItem[]; total: number }
// 只有当前这次加载的结果写进缓存，迟到的旧响应不覆盖。
function requestPage(id: number, ...args: Parameters<typeof pagePath>) {
  const path = pagePath(...args)
  return travel.request<CatalogPage>(path).then((result) => {
    if (id === generation) cacheResult(path, result)
    return result
  })
}
function cachedPage(...args: Parameters<typeof pagePath>) {
  return cachedResult<CatalogPage>(pagePath(...args))
}
// 刚看过的内容先显示出来（不闪白、滚动位置对得上），同时照常向服务器取最新的替换。
function showCached() {
  if (showRails.value) {
    const cached = sections.map((section) => cachedPage(section.type, '', 0, railRequestLimit))
    if (cached.some((result) => !result)) return false
    cached.forEach((result, index) => { railItems.value[sections[index].type] = selectRailItems(result!.items, pageSize) })
    void restoreRails()
    return true
  }
  const cached = cachedPage(type.value, submittedQuery.value, offset.value)
  if (!cached) return false
  items.value = cached.items
  total.value = cached.total
  return true
}
async function load() {
  const id = ++generation
  const shown = showCached()
  busy.value = !shown
  error.value = ''
  try {
    if (showRails.value) {
      const results = await Promise.allSettled(sections.map((section) => requestPage(id, section.type, '', 0, railRequestLimit)))
      if (id !== generation) return
      for (const [index, result] of results.entries()) {
        if (result.status === 'fulfilled') railItems.value[sections[index].type] = selectRailItems(result.value.items, pageSize)
        else if (!shown) error.value ||= (result.reason as Error).message
      }
      if (!shown) void restoreRails()
      return
    }
    const result = await requestPage(id, type.value, submittedQuery.value, offset.value)
    if (id === generation) {
      items.value = result.items
      total.value = result.total
    }
  } catch (e) {
    if (id === generation && !shown) error.value = (e as Error).message
  } finally {
    if (id === generation) busy.value = false
  }
}
function navigate(next: { type?: string; q?: string; page?: number }) {
  const merged = { type: type.value, q: submittedQuery.value, page: page.value, ...next }
  const query = {
    ...(merged.type ? { type: merged.type } : {}),
    ...(merged.q ? { q: merged.q } : {}),
    ...(merged.page > 1 ? { page: String(merged.page) } : {}),
  }
  // 同样的条件再点一次搜索：地址不变，直接重新取一遍（例如刚才取最新内容没成功）。
  if (JSON.stringify(query) === JSON.stringify(route.query)) void load()
  else void router.replace({ query })
}
function chooseType(value: string) {
  navigate({ type: value, q: query.value.trim(), page: 1 })
}
function submitSearch() {
  if (type.value && query.value.trim()) navigate({ type: '', q: query.value.trim(), page: 1 })
  else navigate({ q: query.value.trim(), page: 1 })
}
function paginate(delta: number) {
  navigate({ page: page.value + delta / pageSize })
}
watch([type, submittedQuery, page, isHome], () => {
  items.value = []
  total.value = 0
  railItems.value = {}
  void load()
})
void load()
</script>
<template>
  <div class="page home-page discovery-page v2-page">
    <section v-if="isHome" class="home-banner">
      <img src="/images/scenics/bianliang.jpg" alt="汴梁城市主题画" />
      <div class="home-banner-action">
        <RouterLink class="button primary" to="/trip/arrange"
          ><CalendarDays :size="17" aria-hidden="true" />帮我安排 <ArrowUpRight :size="17"
        /></RouterLink>
        <RouterLink class="button home-banner-secondary" to="/basket">自己细选</RouterLink>
      </div>
    </section>
    <div class="v2-heading" :class="{ 'v2-home-heading': isHome }">
      <div :class="{ 'v2-sr-only': isHome }">
        <small>汴梁智游 · 发现</small>
        <h1>{{ isHome ? '一城风物，随心入行' : '开封旅游目录' }}</h1>
      </div>
      <RouterLink
        v-if="travel.state.trip?.latest_job"
        :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
        class="text-link"
        >继续查看方案任务</RouterLink
      >
    </div>
    <form class="explore-toolbar" @submit.prevent="submitSearch">
      <div class="discovery-tabs" aria-label="类型筛选">
        <button
          v-for="[value, label] in tabs"
          :key="value"
          type="button"
          :class="{ active: type === value }"
          :aria-pressed="type === value"
          @click="chooseType(value)"
        >
          {{ label }}
        </button>
      </div>
      <label class="explore-search"
        ><Search :size="17" /><input
          v-model="query"
          aria-label="搜索目录"
          placeholder="搜索景区、节目或美食"
        /><button type="submit">搜索</button></label
      >
    </form>
    <p v-if="error" role="alert" class="v2-error">
      {{ error }} <button @click="load">重试</button>
    </p>
    <p v-if="busy" role="status">正在翻阅目录…</p>
    <div v-if="showRails" class="v2-catalog-grid v2-catalog-groups" :aria-busy="busy">
      <section v-for="section in grouped" :key="section.type" :aria-labelledby="`v2-rail-${section.type}`">
        <div class="v2-rail-heading">
          <h2 :id="`v2-rail-${section.type}`">{{ section.label }}</h2>
          <button type="button" class="text-link" :aria-label="`查看全部${section.label}`" @click="chooseType(section.type)">查看全部</button>
          <div v-if="section.items?.length" class="v2-rail-arrows">
            <button type="button" class="button" :aria-label="`向左浏览${section.label}`" @click="scrollRail($event, -1)"><ChevronLeft :size="16" /></button>
            <button type="button" class="button" :aria-label="`向右浏览${section.label}`" @click="scrollRail($event, 1)"><ChevronRight :size="16" /></button>
          </div>
        </div>
        <div v-if="section.items?.length" class="v2-catalog-rail">
          <CatalogCard v-for="item in section.items" :key="item.item_id" :item="item" eager />
        </div>
        <p v-else-if="section.items && !busy" class="v2-muted">暂无资料</p>
      </section>
    </div>
    <div v-else class="v2-catalog-grid" :aria-busy="busy">
      <CatalogCard v-for="item in items" :key="item.item_id" :item="item" />
    </div>
    <div v-if="!showRails && !busy && !error && !items.length" class="v2-empty">
      <Search :size="28" aria-hidden="true" />
      <h2>没有找到相符的资料</h2>
      <p>可以换个关键词，或试试其他分类。</p>
    </div>
    <div v-if="!showRails" class="v2-pagination">
      <button class="button" :disabled="busy || offset === 0" @click="paginate(-pageSize)">上一页</button
      ><span>第 {{ Math.floor(offset / pageSize) + 1 }} 页 · 共 {{ total }} 项</span
      ><button class="button" :disabled="busy || offset + pageSize >= total" @click="paginate(pageSize)">
        下一页
      </button>
    </div>
  </div>
</template>
