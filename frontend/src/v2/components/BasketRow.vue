<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronRight } from 'lucide-vue-next'
import { travel } from '../store'
import type { BasketEntry, BasketItem, Group, Priority } from '../types'
const props = defineProps<{ item: BasketEntry; group: Group }>()
const timingLabel = computed(() => {
  const timing = props.item.expression?.timing
  return [timing?.time_label, timing?.date_label || timing?.date].filter(Boolean).join(' · ')
})
function clearTiming() {
  const expression = { ...props.item.expression }
  delete expression.timing
  delete expression.timing_quote
  return travel.basketWrite(props.item.item_id, { expression })
}
// 改优先级、同档顺序马上自动保存；备注停手一会儿或离开输入框时保存。没有“保存修改”按钮。
type Fields = { priority: Priority; rank: number | null; note: string | null }
const fromItem = (item: BasketItem): Fields => ({ priority: item.priority, rank: item.rank ?? null, note: item.note || null })
const priority = ref<Priority>(props.item.priority),
  rank = ref<string | number>(props.item.rank ?? ''),
  note = ref(props.item.note || '')
// 页面上显示的内容最后一次和保存下来的内容对齐时的样子；和它不同的就是还没存的改动。
let synced = fromItem(props.item)
// 开始改时看到的这一项版本：保存时据此认出这期间别处有没有改过这一项。
let editBase: number | null = null
let timer: ReturnType<typeof setTimeout> | undefined
let removed = false
const saving = ref(0),
  saved = ref(false),
  rankError = ref('')
watch(
  () => props.item,
  (item) => {
    // 别处或自己刚存下的新内容：游客没在改的栏换成新的，正在改、还没存的栏留着。
    const next = fromItem(item)
    if (priority.value === synced.priority) priority.value = next.priority
    if (rank.value === (synced.rank ?? '')) rank.value = next.rank ?? ''
    if ((note.value || null) === synced.note) note.value = next.note || ''
    synced = next
  },
)
function startEdit() {
  saved.value = false
  if (editBase === null) editBase = props.item.updated_revision
}
function rankValue(): number | null | undefined {
  if (rank.value === '' || rank.value === null) return null
  const value = Number(rank.value)
  return Number.isInteger(value) && value >= 1 ? value : undefined
}
function pendingChanges(): Partial<Fields> {
  const values: Partial<Fields> = {}
  if (priority.value !== synced.priority) values.priority = priority.value
  const nextRank = rankValue()
  rankError.value = nextRank === undefined ? '同档顺序请填 1 及以上的整数，或留空' : ''
  if (nextRank !== undefined && nextRank !== synced.rank) values.rank = nextRank
  if ((note.value.trim() || null) !== synced.note) values.note = note.value.trim() || null
  return values
}
async function save() {
  clearTimeout(timer)
  timer = undefined
  if (removed) return
  const values = pendingChanges()
  if (!Object.keys(values).length) {
    editBase = null
    return
  }
  const base = editBase ?? props.item.updated_revision,
    title = props.item.title
  editBase = null
  saving.value += 1
  try {
    const outcome = await travel.basketAutosave(props.item.item_id, values, base)
    if (outcome === 'overtaken') {
      // 别处改过这一项：不拿这次的改动覆盖，换成最新内容。
      const latest = fromItem(props.item)
      if ('priority' in values && priority.value === values.priority) priority.value = latest.priority
      if ('rank' in values && rankValue() === values.rank) rank.value = latest.rank ?? ''
      if ('note' in values && (note.value.trim() || null) === values.note) note.value = latest.note || ''
      synced = latest
      travel.state.notice = `${title}刚在别处改过，已换成最新内容；需要的话请再改一次`
    } else if (outcome === 'saved') saved.value = true
  } catch (error) {
    travel.state.error = `${title}没能自动保存：${error instanceof Error ? error.message : '请稍后再改一次'}`
  } finally {
    saving.value -= 1
  }
}
function typeNote() {
  startEdit()
  clearTimeout(timer)
  timer = setTimeout(() => void save(), 600)
}
// 离开素材篮时，还没存的备注马上存。
onBeforeUnmount(() => {
  if (timer || (!saving.value && Object.keys(pendingChanges()).length)) void save()
})
function remove() {
  removed = true
  clearTimeout(timer)
  void travel.run(() => travel.basketWrite(props.item.item_id, null)).then(() => {
    if (basketHas(props.item.item_id)) removed = false
  })
}
function basketHas(itemId: string) {
  const basket = travel.state.trip?.basket
  return Boolean(basket && [basket.play, basket.eat].some((group) =>
    [group.must, group.want, group.backup].some((items) => items.some((entry) => entry.item_id === itemId))))
}
</script>
<template>
  <article class="v2-basket-row">
    <h3>
      <RouterLink class="v2-basket-item-link" :to="`/item/${item.item_id}`">
        <span>{{ item.title }}</span>
        <ChevronRight :size="16" aria-hidden="true" />
      </RouterLink>
    </h3>
    <div v-if="timingLabel" class="v2-inline">
      <span class="pill" :title="item.expression?.timing_quote">{{ timingLabel }}</span>
      <button type="button" class="text-link" :disabled="travel.state.busy" @click="travel.run(clearTiming)">
        清除时段与日期偏好
      </button>
    </div>
    <div class="v2-basket-fields">
      <label>
        <span>优先级</span>
        <select v-model="priority" :aria-label="`${item.title}优先级`" @change="startEdit(); save()">
          <option value="must">{{ group === 'eat' ? '必吃' : '必去' }}</option>
          <option value="want">{{ group === 'eat' ? '想吃' : '想去' }}</option>
          <option value="backup">候补</option>
        </select>
      </label>
      <label>
        <span>同档顺序</span>
        <input
          v-model="rank"
          type="number"
          min="1"
          step="1"
          placeholder="不指定"
          :aria-label="`${item.title}同档顺序`"
          :aria-invalid="Boolean(rankError)"
          @input="startEdit()"
          @change="save()"
        />
      </label>
      <label class="v2-basket-note">
        <span>备注</span>
        <input v-model="note" :aria-label="`${item.title}备注`" placeholder="写点想法（选填）"
          @input="typeNote()" @blur="save()" />
      </label>
    </div>
    <p v-if="rankError" class="v2-error" role="alert">{{ rankError }}</p>
    <div class="v2-basket-actions">
      <button class="v2-basket-remove" type="button" :disabled="travel.state.busy" @click="remove()">删除</button>
      <small class="v2-muted" role="status">{{ saving ? '正在保存…' : saved ? '已保存' : '' }}</small>
    </div>
  </article>
</template>
