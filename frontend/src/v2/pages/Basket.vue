<script setup lang="ts">
import { computed } from 'vue'
import { ShoppingBag } from 'lucide-vue-next'
import BasketRow from '../components/BasketRow.vue'
import { lastCatalogUrl } from '../catalogMemory'
import { travel } from '../store'
import { dateTime } from '../utils'
import type { Group, Priority } from '../types'
const groups: Group[] = ['play', 'eat'],
  priorities: Priority[] = ['must', 'want', 'backup']
const count = computed(() =>
  groups.reduce((total, group) => total + priorities.reduce(
    (subtotal, priority) => subtotal + (travel.state.trip?.basket[group][priority].length ?? 0),
    0,
  ), 0),
)
const participating = computed(() =>
  groups.some(
    (group) =>
      travel.state.trip &&
      travel.state.trip.basket[group].must.length + travel.state.trip.basket[group].want.length > 0,
  ),
)
function confirm() {
  void travel.run(() => travel.confirmInterests())
}
</script>
<template>
  <div class="page v2-page">
    <RouterLink :to="lastCatalogUrl()" class="text-link v2-back-link">继续浏览 →</RouterLink>
    <div class="v2-heading">
      <div>
        <small>先收集，再安排</small>
        <h1>旅行素材篮</h1>
      </div>
      <span class="v2-heading-count">{{ count }} 项</span>
    </div>
    <p v-if="travel.state.trip?.needs_interest_confirmation" class="v2-notice">
      有未确认变化，请确定此行兴趣点
    </p>
    <section v-if="!count" class="v2-empty v2-empty-basket">
      <ShoppingBag :size="32" aria-hidden="true" />
      <h2>先收下一点心意</h2>
      <p>在景点或美食旁点“加入素材篮”。</p>
      <RouterLink class="button" :to="lastCatalogUrl()">去发现开封</RouterLink>
    </section>
    <div v-if="travel.state.trip && count" class="v2-two-columns">
      <section v-for="group in groups" :key="group" class="v2-panel" :aria-labelledby="`v2-basket-${group}`">
        <h2 :id="`v2-basket-${group}`">{{ group === 'play' ? '玩 · 此行风景' : '吃 · 此行风味' }}</h2>
        <div v-for="priority in priorities" :key="priority" class="v2-basket-tier">
          <h3>
            {{
              priority === 'backup'
                ? '候补'
                : priority === 'must'
                  ? group === 'eat'
                    ? '必吃'
                    : '必去'
                  : group === 'eat'
                    ? '想吃'
                    : '想去'
            }}
          </h3>
          <BasketRow
            v-for="item in travel.state.trip.basket[group][priority]"
            :key="`${item.item_id}:${item.priority}:${item.rank}:${item.note}`"
            :item="item"
            :group="group"
          />
          <p v-if="!travel.state.trip.basket[group][priority].length" class="v2-muted">
            还没有添加，<RouterLink class="text-link" :to="`/catalog?type=${group === 'eat' ? 'food' : 'place'}`"
              >去挑{{ group === 'eat' ? '美食' : '景点' }} →</RouterLink>
          </p>
        </div>
      </section>
    </div>
    <section class="v2-panel">
      <p>同一等级的兴趣可以并列，也可以不填顺序。候补不会自动参与安排。</p>
      <p v-if="!participating">至少要有一项必去 / 想去或必吃 / 想吃</p>
      <div class="v2-inline">
        <button
          class="button primary"
          :disabled="travel.state.busy || !participating"
          @click="confirm()"
        >
          确定此行兴趣点</button
        ><RouterLink
          v-if="
            travel.state.trip?.current_interest_snapshot &&
            !travel.state.trip.needs_interest_confirmation
          "
          class="button"
          to="/trip/requirements"
          >填写出行条件 →</RouterLink
        >
      </div>
      <small v-if="travel.state.trip?.current_interest_snapshot" class="v2-block"
        >兴趣确认于 {{ dateTime(travel.state.trip.current_interest_snapshot.created_at) }}</small
      >
    </section>
  </div>
</template>
