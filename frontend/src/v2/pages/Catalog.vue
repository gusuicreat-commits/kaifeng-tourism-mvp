<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Search, ArrowUpRight } from 'lucide-vue-next'
import Cover from '../components/Cover.vue'
import { travel } from '../store'
import { TYPE_LABELS } from '../utils'
import type { CatalogItem } from '../types'
const route = useRoute()
const query = ref(String(route.query.q || '')),
  type = ref(String(route.query.type || '')),
  offset = ref(0),
  items = ref<CatalogItem[]>([]),
  total = ref(0),
  busy = ref(false),
  error = ref('')
const isHome = computed(() => route.path === '/')
let generation = 0
async function load() {
  const id = ++generation
  busy.value = true
  error.value = ''
  try {
    const result = await travel.request<{ items: CatalogItem[]; total: number }>(
      `/catalog?${new URLSearchParams({ q: query.value, type: type.value, offset: String(offset.value), limit: '12' })}`,
    )
    if (id === generation) {
      items.value = result.items
      total.value = result.total
    }
  } catch (e) {
    if (id === generation) error.value = (e as Error).message
  } finally {
    if (id === generation) busy.value = false
  }
}
function search() {
  offset.value = 0
  void load()
}
function paginate(delta: number) {
  offset.value += delta
  void load()
}
watch(type, search)
void load()
</script>
<template>
  <div class="page home-page discovery-page v2-page">
    <section v-if="isHome" class="home-banner">
      <img src="/images/scenics/bianliang.jpg" alt="汴梁城市主题画" />
      <div class="home-banner-action">
        <RouterLink class="button primary" to="/basket"
          >规划我的开封之旅 <ArrowUpRight :size="17"
        /></RouterLink>
      </div>
    </section>
    <div class="v2-heading">
      <div>
        <small>汴梁游记 · 发现</small>
        <h1>{{ isHome ? '一城风物，随心入行' : '开封旅游目录' }}</h1>
      </div>
      <RouterLink
        v-if="travel.state.trip?.latest_job"
        :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
        class="text-link"
        >继续查看方案任务</RouterLink
      >
    </div>
    <form class="explore-toolbar" @submit.prevent="search">
      <div class="discovery-tabs" aria-label="类型筛选">
        <button
          v-for="[value, label] in [['', '全部'], ...Object.entries(TYPE_LABELS)]"
          :key="value"
          type="button"
          :class="{ active: type === value }"
          :aria-pressed="type === value"
          @click="type = value"
        >
          {{ label }}
        </button>
      </div>
      <label class="explore-search"
        ><Search :size="17" /><input
          v-model="query"
          aria-label="搜索目录"
          placeholder="找一处风景，寻一味开封"
        /><button type="submit">搜索</button></label
      >
    </form>
    <p v-if="error" role="alert" class="v2-error">
      {{ error }} <button @click="load">重试</button>
    </p>
    <p v-if="busy" role="status">正在翻阅目录…</p>
    <div class="v2-catalog-grid" :aria-busy="busy">
      <article v-for="item in items" :key="item.item_id" class="scenic-card catalog-card">
        <RouterLink :to="`/item/${item.item_id}`" class="catalog-main"
          ><div class="card-art">
            <Cover :media="item.cover" :title="item.title" :type="item.item_type" /><span
              class="pill card-category"
              >{{ TYPE_LABELS[item.item_type] }}</span
            >
          </div>
          <div class="card-copy">
            <div class="card-title">
              <h2>{{ item.title }}</h2>
              <ArrowUpRight :size="18" />
            </div>
            <p>{{ item.summary || item.place?.name || '简介资料待补' }}</p>
            <small
              >{{ item.status.validation_status === 'verified' ? '已核验' : '未核验' }} ·
              {{ item.status.planning_status === 'reference' ? '参考资料' : '目录资料' }}</small
            >
          </div></RouterLink
        >
      </article>
    </div>
    <div v-if="!busy && !items.length" class="journey-empty"><p>没有找到相符的资料</p></div>
    <div class="v2-pagination">
      <button class="button" :disabled="busy || offset === 0" @click="paginate(-12)">上一页</button
      ><span>第 {{ Math.floor(offset / 12) + 1 }} 页 · 共 {{ total }} 项</span
      ><button class="button" :disabled="busy || offset + 12 >= total" @click="paginate(12)">
        下一页
      </button>
    </div>
  </div>
</template>
