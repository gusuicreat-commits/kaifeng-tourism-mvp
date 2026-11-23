<script setup lang="ts">
import { ArrowUpRight } from 'lucide-vue-next'
import Cover from './Cover.vue'
import { TYPE_LABELS } from '../utils'
import type { CatalogItem } from '../types'

defineProps<{ item: CatalogItem; eager?: boolean }>()
</script>

<template>
  <article class="scenic-card catalog-card">
    <RouterLink :to="`/item/${item.item_id}`" class="catalog-main">
      <div class="card-art">
        <Cover :media="item.cover" :title="item.title" :type="item.item_type" :eager="eager" />
        <span class="pill card-category">{{ TYPE_LABELS[item.item_type] }}</span>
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
  </article>
</template>
