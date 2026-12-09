<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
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
  // 一起收下的另一项：美食页的「去这家吃」把这道菜也放进篮子，排行程时就在这家店吃这道菜（总纲第 6 节）。
  withItemId?: string
}>(), { priority: 'want', label: '加入素材篮' })

const router = useRouter()
const addedId = ref<string | null>(null)
const item = computed(() => basketItems.value.get(props.itemId))
const pending = computed(() => pendingBasketItem.value === props.itemId)
const justAdded = computed(() => item.value && addedId.value === props.itemId)
const text = computed(() => pending.value ? '正在加入…' : justAdded.value ? '✓ 已加入'
  : item.value ? '✓ 已在素材篮' : props.label)
watch(item, (current) => { if (!current) addedId.value = null })
onBeforeUnmount(() => clearTimeout(holdTimer))

function priorityLabel(entry: BasketItem) {
  if (entry.priority === 'backup') return '候补'
  const food = entry.item_type === 'food' || entry.item_type === 'vendor'
  return (entry.priority === 'must' ? '必' : '想') + (food ? '吃' : '去')
}

// Press and hold (Design Spells #7, Instagram's super like): a tap adds as 想去, holding adds — or upgrades — to 必去.
const HOLD_MS = 550
const charging = ref(false)
let holdTimer: ReturnType<typeof setTimeout> | undefined
let heldAction = false
const canHold = computed(() => !props.fromSuggestion && props.priority !== 'must' && item.value?.priority !== 'must')
function pressStart(event: PointerEvent) {
  if (event.button !== 0 || !canHold.value || pendingBasketItem.value || travel.state.busy) return
  const button = event.currentTarget as HTMLButtonElement
  heldAction = false
  charging.value = true
  clearTimeout(holdTimer)
  holdTimer = setTimeout(() => {
    charging.value = false
    heldAction = true
    void write(button, 'must')
  }, HOLD_MS)
}
function pressEnd() {
  clearTimeout(holdTimer)
  charging.value = false
}
async function add(event: MouseEvent) {
  if (heldAction) {
    heldAction = false
    return
  }
  if (pendingBasketItem.value || travel.state.busy) return
  if (justAdded.value) {
    await router.push('/basket')
    return
  }
  if (item.value) {
    if (props.withItemId && !basketItems.value.has(props.withItemId)) {
      await write(event.currentTarget as HTMLButtonElement, item.value.priority)
      return
    }
    basketFeedback.value = { kind: 'duplicate', message: '已在素材篮里' }
    return
  }
  await write(event.currentTarget as HTMLButtonElement, props.priority)
}

async function write(button: HTMLButtonElement, priority: Priority) {
  const { itemId, fromSuggestion, media, withItemId } = props
  const upgrade = !!item.value
  const companion = withItemId && !basketItems.value.has(withItemId) ? withItemId : null
  if (upgrade && item.value!.priority === priority && !companion) return
  pendingBasketItem.value = itemId
  try {
    const saved = await travel.run(async () => {
      // 先放菜再放店：店那一步失败时篮子里只多一道菜（系统照常挑店），不会只剩一家没说吃什么的店。
      if (companion) await travel.basketWrite(companion, { priority })
      if (!upgrade || item.value!.priority !== priority) {
        await travel.basketWrite(itemId, upgrade ? { priority }
          : fromSuggestion
            ? { priority, rank: null, expression: { channel: 'card', quote: '来自空闲建议' } }
            : { priority })
      }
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
      kind: 'added', itemId, media, must: priority === 'must',
      origin: button.isConnected ? button.getBoundingClientRect() : undefined,
      message: companion ? `已加入素材篮 · ${priorityLabel(saved)} · 就在这家吃这道菜`
        : upgrade ? `已改为${priorityLabel(saved)}` : `已加入素材篮 · ${priorityLabel(saved)}`,
    }
  } finally {
    pendingBasketItem.value = null
  }
}
</script>

<template>
  <button type="button" class="button v2-add-basket" :class="{ 'v2-add-charging': charging }"
    :disabled="travel.state.busy || pending"
    :aria-busy="pending || undefined" :aria-label="accessibleName ? `${text}：${accessibleName}` : undefined"
    :title="canHold ? '长按可直接设为必去' : undefined"
    @click="add" @pointerdown="pressStart" @pointerup="pressEnd" @pointerleave="pressEnd" @pointercancel="pressEnd"
    @contextmenu="canHold && $event.preventDefault()">
    <LoaderCircle v-if="pending" class="v2-basket-spinner" :size="16" aria-hidden="true" />{{ text }}
  </button>
</template>
