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
const canHold = computed(() => props.priority !== 'must' && item.value?.priority !== 'must')
const holdTitle = computed(() => /^(food|vendor):/.test(props.itemId) ? '长按可直接设为必吃' : '长按可直接设为必去')
function pressStart(event: PointerEvent) {
  if (event.button !== 0 || !canHold.value || pendingBasketItem.value || travel.state.busy) return
  const button = event.currentTarget as HTMLButtonElement
  heldAction = false
  charging.value = true
  clearTimeout(holdTimer)
  holdTimer = setTimeout(() => {
    charging.value = false
    heldAction = true
    void write(button, 'must', true)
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
  await write(event.currentTarget as HTMLButtonElement, props.priority)
}

async function write(button: HTMLButtonElement, priority: Priority, allowUpgrade = false) {
  const { itemId, media, withItemId } = props
  pendingBasketItem.value = itemId
  try {
    const result = await travel.run(async () => {
      // 初次加载失败时，按钮显示的状态可能已过时。
      await travel.ensureTrip()
      const current = basketItems.value.get(itemId)
      const companion = withItemId && !basketItems.value.has(withItemId) ? withItemId : null
      const upgrade = !!current && allowUpgrade && priority === 'must' && current.priority !== 'must'
      if (current && !upgrade && !companion) return 'duplicate'
      // PUT 只更新传入的字段。补加菜品沿用店铺等级，只有跨等级升级才重置组内顺位。
      const values = current && !upgrade ? { priority: current.priority } : { priority }
      // 菜和店由后端在同一次写入里一起保存，任何一项失败都不会只留下半套。
      await travel.basketWrite(itemId, values, companion ?? undefined)
      travel.state.notice = ''
      return { saved: basketItems.value.get(itemId), companion, upgrade }
    })
    if (result === 'duplicate') {
      basketFeedback.value = { kind: 'duplicate', message: '已在素材篮里' }
      return
    }
    if (!result?.saved) {
      basketFeedback.value = { kind: 'error', message: travel.state.error || '操作未完成' }
      travel.state.error = ''
      travel.state.notice = ''
      return
    }
    const { saved, companion, upgrade } = result
    addedId.value = itemId
    basketFeedback.value = {
      kind: 'added', itemId, media, must: saved.priority === 'must',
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
    :title="canHold ? holdTitle : undefined"
    @click="add" @pointerdown="pressStart" @pointerup="pressEnd" @pointerleave="pressEnd" @pointercancel="pressEnd"
    @contextmenu="canHold && $event.preventDefault()">
    <LoaderCircle v-if="pending" class="v2-basket-spinner" :size="16" aria-hidden="true" />{{ text }}
  </button>
</template>
