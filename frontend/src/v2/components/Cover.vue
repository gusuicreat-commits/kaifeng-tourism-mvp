<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { MapPinned, Drama, Utensils, Store } from 'lucide-vue-next'
import type { Media } from '../types'
import { TYPE_LABELS } from '../utils'
import { fallbackCover, mediaCoverPath } from '../coverFallback'
const props = withDefaults(
  defineProps<{
    media?: Media | null; title: string; type: string; useFallback?: boolean; eager?: boolean; preferMedia?: boolean
  }>(),
  { useFallback: true, preferMedia: false },
)
const failed = ref<string[]>([])
const mediaSrc = computed(() => mediaCoverPath(props.media))
const localSrc = computed(() => props.useFallback ? fallbackCover(props.type, props.title) : null)
// Cards keep the hand-drawn illustrations for a consistent look; detail pages ask for the photo first.
const imageSrc = computed(() =>
  (props.preferMedia ? [mediaSrc.value, localSrc.value] : [localSrc.value, mediaSrc.value])
    .find((path) => path && !failed.value.includes(path)),
)
const placeholderIcon = computed(
  () => ({ place: MapPinned, program: Drama, food: Utensils, vendor: Store })[props.type] ?? MapPinned,
)
watch([mediaSrc, localSrc], () => { failed.value = [] })
</script>
<template>
  <div class="v2-cover">
    <img
      v-if="imageSrc"
      :key="imageSrc"
      :src="imageSrc"
      :alt="title"
      :loading="eager ? 'eager' : 'lazy'"
      @error="failed.push(imageSrc)"
    />
    <div v-else class="v2-cover-placeholder" role="img" :aria-label="`${title}图片待补`">
      <component :is="placeholderIcon" :size="48" aria-hidden="true" />
      <span>{{ TYPE_LABELS[type] || '旅游资料' }}图片待补</span>
    </div>
    <span v-if="imageSrc && imageSrc === mediaSrc && media?.usage_scope?.includes('不公开')" class="pill v2-demo-label"
      >仅校内演示</span
    >
  </div>
</template>
