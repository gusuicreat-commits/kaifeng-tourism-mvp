<script setup lang="ts">
import { computed } from 'vue'
import AddBasketButton from './AddBasketButton.vue'
import { ArrowUpRight, Box } from 'lucide-vue-next'
import Cover from './Cover.vue'
import { TYPE_LABELS } from '../utils'
import { WANSUI_ITEM_ID } from '../parkAtlas'
import type { CatalogItem } from '../types'

const props = defineProps<{ item: CatalogItem; eager?: boolean }>()
// 卡片和飞入动效都用 Cover，缺图时按类型和标题回退到同一张插画。
const cardMedia = computed(() => props.item.cover ?? undefined)
</script>

<template>
  <article class="scenic-card catalog-card">
    <RouterLink :to="`/item/${item.item_id}`" class="catalog-main">
      <div class="card-art">
        <Cover :media="cardMedia" :title="item.title" :type="item.item_type" :eager="eager" />
        <span class="pill card-category">{{ TYPE_LABELS[item.item_type] }}</span>
        <span v-if="item.item_id === WANSUI_ITEM_ID" class="card-atlas-tag" data-testid="card-atlas-tag"><Box :size="13" aria-hidden="true" />立体地图</span>
      </div>
      <div class="card-copy">
        <div class="card-title">
          <h2>{{ item.title }}</h2>
          <ArrowUpRight :size="18" />
        </div>
        <p>{{ item.summary || item.place?.name || '还没有收录简介' }}</p>
        <p v-if="item.item_type === 'food' && item.vendor_count">{{ item.vendor_count }} 家店有售</p>
        <p v-if="item.item_type === 'place' && item.program_count">{{ item.program_count }} 个节目</p>
        <small>
          {{ item.status.validation_status === 'verified' ? '已核实' : '待核实' }} ·
          {{ item.status.planning_status === 'reference' ? '参考资料' : '目录资料' }}
        </small>
      </div>
    </RouterLink>
    <div class="destination-actions v2-card-actions">
      <AddBasketButton :item-id="item.item_id" :accessible-name="item.title" :media="cardMedia" />
    </div>
  </article>
</template>
<style scoped>
/* 有园区立体地图的景点在卡片右上角标出来，点卡片进详情页就能看到入口。 */
.card-atlas-tag {
  position: absolute;
  right: 12px;
  top: 12px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 6px 9px;
  border-radius: 5px;
  background: #244a36e8;
  color: #fff9ed;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.3;
  white-space: nowrap;
}
@media (max-width: 500px) {
  .card-atlas-tag { right: 9px; top: 9px; font-size: 9px; padding: 5px 7px; }
}
</style>
