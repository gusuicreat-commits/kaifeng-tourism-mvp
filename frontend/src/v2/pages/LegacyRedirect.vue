<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { travel } from '../store'
import { foodCatalog } from '../../data/foods'
import type { CatalogItem } from '../types'
const route = useRoute(),
  router = useRouter()
const kind = route.path.split('/')[1],
  id = String(route.params.id)
const type = kind === 'scenic' ? 'place' : kind === 'food-vendor' ? 'vendor' : kind
const scenicNames: Record<string, string> = {
  qingming: '清明上河园',
  wansui: '万岁山',
  tieta: '铁塔',
  longting: '龙亭',
  kaifengfu: '开封府',
}
async function resolve() {
  const name =
    kind === 'scenic'
      ? scenicNames[id]
      : kind === 'food'
        ? foodCatalog.find((food) => food.id === id)?.name
        : null
  if (!name) {
    await router.replace({
      path: `/item/${id.includes(':') ? id : `${type}:${id}`}`,
      query: route.query,
    })
    return
  }
  const { items } = await travel.request<{ items: CatalogItem[] }>(
    `/catalog?${new URLSearchParams({ type, q: name, limit: '500' })}`,
  )
  const exact = items.filter((item) => item.title === name)
  const selected = exact.length === 1 ? exact[0] : items.length === 1 ? items[0] : null
  await router.replace(
    selected
      ? { path: `/item/${selected.item_id}`, query: route.query }
      : { path: '/catalog', query: { q: name, type } },
  )
}
void resolve().catch((error) => {
  travel.state.error = error.message
})
</script>
<template>
  <div class="page v2-page"><p role="status">正在查找对应资料…</p></div>
</template>
