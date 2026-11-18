<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { LoaderCircle } from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import { basketFeedback, basketItems, pendingBasketItem } from '../basketFeedback'
import { travel } from '../store'
import type { BasketItem, Media, Priority } from '../types'

const props = withDefaults(defineProps<{
  itemId: string
  priority?: Priority
  label?: string
  accessibleName?: string
  media?: Media
  fromSuggestion?: boolean
}>(), { priority: 'want', label: '加入素材篮' })

const router = useRouter()
const addedId = ref<string | null>(null)
const item = computed(() => basketItems.value.get(props.itemId))
const pending = computed(() => pendingBasketItem.value === props.itemId)
const justAdded = computed(() => item.value && addedId.value === props.itemId)
const text = computed(() => pending.value ? '正在加入…' : justAdded.value ? '✓ 已加入'
  : item.value ? '✓ 已在素材篮' : props.label)
watch(item, (current) => { if (!current) addedId.value = null })

function priorityLabel(entry: BasketItem) {
  if (entry.priority === 'backup') return '候补'
  const food = entry.item_type === 'food' || entry.item_type === 'vendor'
  return (entry.priority === 'must' ? '必' : '想') + (food ? '吃' : '去')
}

async function add(event: MouseEvent) {
  if (pendingBasketItem.value || travel.state.busy) return
  if (justAdded.value) {
    await router.push('/basket')
    return
  }
  if (item.value) {
    basketFeedback.value = { kind: 'duplicate', message: '已在素材篮里' }
    return
  }

  const { itemId, priority, fromSuggestion, media } = props
  const button = event.currentTarget as HTMLButtonElement
  pendingBasketItem.value = itemId
  try {
    const saved = await travel.run(async () => {
      await travel.basketWrite(itemId, fromSuggestion
        ? { priority, rank: null, expression: { channel: 'card', quote: '来自空闲建议' } }
        : { priority })
      travel.state.notice = ''
      return basketItems.value.get(itemId)
    })
    if (!saved) {
      basketFeedback.value = { kind: 'error', message: travel.state.error || '操作未完成' }
      travel.state.error = ''
      travel.state.notice = ''
      return
    }
    addedId.value = itemId
    basketFeedback.value = {
      kind: 'added', itemId, media,
      origin: button.isConnected ? button.getBoundingClientRect() : undefined,
      message: `已加入素材篮 · ${priorityLabel(saved)}`,
    }
  } finally {
    pendingBasketItem.value = null
  }
}
</script>

<template>
  <button type="button" class="button v2-add-basket" :disabled="travel.state.busy || pending"
    :aria-busy="pending || undefined" :aria-label="accessibleName ? `${text}：${accessibleName}` : undefined"
    @click="add">
    <LoaderCircle v-if="pending" class="v2-basket-spinner" :size="16" aria-hidden="true" />{{ text }}
  </button>
</template>
