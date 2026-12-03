<script setup lang="ts">
import { ArrowUpRight } from 'lucide-vue-next'
defineProps<{ from: 'detail' | 'guide' }>()
</script>
<template>
  <a :href="'/parks/wansui/index.html?from=' + from" class="park-atlas-entry">
    <img src="/parks/wansui/media/atlas-entry.webp" alt="" width="122" height="66" loading="lazy" />
    <span><strong>万岁山园区立体地图</strong><small>在园区图上选景，环绕、俯看建筑</small></span>
    <ArrowUpRight :size="20" aria-hidden="true" />
  </a>
</template>
<style scoped>
.park-atlas-entry {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 10px 14px 10px 10px;
  border: 1px solid #c8d3c0;
  background: #f3f5e9;
  color: #244a36;
  text-decoration: none;
  border-radius: 12px;
  margin: 15px 0;
}
.park-atlas-entry img {
  width: clamp(78px, 14vw, 122px);
  height: 66px;
  object-fit: cover;
  border-radius: 7px;
}
.park-atlas-entry span {
  flex: 1;
}
.park-atlas-entry strong,
.park-atlas-entry small {
  display: block;
}
.park-atlas-entry small {
  font-size: 12px;
  margin-top: 5px;
  color: #536659;
}
</style>
