<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { MapPinned, Drama, Utensils, Store } from 'lucide-vue-next'
import type { Media } from '../types'
import { TYPE_LABELS } from '../utils'
const props = defineProps<{ media?: Media | null; title: string; type: string }>()
const failed = ref(false)
const imageSrc = computed(() => {
  const path = props.media?.path?.trim()
  return path && /^(https?:\/\/|\/(?!\/))/i.test(path) ? path : null
})
const placeholderIcon = computed(
  () => ({ place: MapPinned, program: Drama, food: Utensils, vendor: Store })[props.type] ?? MapPinned,
)
watch(
  () => props.media?.path,
  () => {
    failed.value = false
  },
)
</script>
<template>
  <div class="v2-cover">
    <img
      v-if="imageSrc && !failed"
      :src="imageSrc"
      :alt="title"
      loading="lazy"
      @error="failed = true"
    />
    <div v-else class="v2-cover-placeholder" role="img" :aria-label="`${title}图片待补`">
      <component :is="placeholderIcon" :size="48" aria-hidden="true" />
      <span>{{ TYPE_LABELS[type] || '旅游资料' }}图片待补</span>
    </div>
    <span v-if="media?.usage_scope?.includes('不公开')" class="pill v2-demo-label">仅校内演示</span>
  </div>
</template>
