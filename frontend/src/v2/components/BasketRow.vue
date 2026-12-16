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
// 备注里写了时段、日期：问一句，游客点了才按这个排。点“不用”后这次打开的页面里不再问同一个时间。
const dismissKey = computed(() => `${travel.state.trip?.trip_id}:${props.item.item_id}`)
const noteSuggestion = computed(() => {
  const suggestion = props.item.note_timing
  if (!suggestion || note.value !== (props.item.note || '')) return ''
  if (travel.state.dismissedNoteTimings[dismissKey.value]?.includes(suggestion.quote)) return ''
  return [suggestion.timing.date_label, suggestion.timing.time_label].filter(Boolean).join('')
})
async function acceptNoteTiming() {
  const suggestion = props.item.note_timing!
  const expression = { ...props.item.expression, timing: suggestion.timing, timing_quote: suggestion.quote }
  // 依据点下时看到的这一项：别处先改过就不拿旧的覆盖。
  const outcome = await travel.basketAutosave(props.item.item_id, { expression, from_note: true }, props.item.updated_revision)
  if (outcome === 'overtaken')
    travel.state.notice = `${props.item.title}刚在别处改过，已换成最新内容；需要的话请再确认一次`
}
function dismissNoteTiming() {
  const dismissed = (travel.state.dismissedNoteTimings[dismissKey.value] ??= [])
  dismissed.push(props.item.note_timing!.quote)
}
function clearTiming() {
  const expression = { ...props.item.expression }
  delete expression.timing
  delete expression.timing_quote
  return travel.basketWrite(props.item.item_id, { expression })
}
// 改优先级、同档顺序马上自动保存；备注停手一会儿或离开输入框时保存。没有“保存修改”按钮。
type Fields = { priority: Priority; rank: number | null; note: string | null }
type Name = keyof Fields
const NAMES: Name[] = ['priority', 'rank', 'note']
const fromItem = (item: BasketItem): Fields => ({ priority: item.priority, rank: item.rank ?? null, note: item.note || null })
const priority = ref<Priority>(props.item.priority),
  rank = ref<string | number>(props.item.rank ?? ''),
  note = ref(props.item.note || '')
// 最后一次读到的已存内容；还在保存途中的改动另记（按发出的先后编号），页面上的内容和“已存 + 在途”不同的才算还没存。
let synced = fromItem(props.item)
const inflight: Partial<Record<Name, { value: Fields[Name]; id: number }>> = {}
let saveId = 0
// 开始改时看到的这一项版本：保存时据此认出这期间别处有没有改过这一项。
let editBase: number | null = null
let timer: ReturnType<typeof setTimeout> | undefined
let removed = false
// 这一行已经不在页面上（删了，或改了等级挪到别的分组，由新的一行接着显示）。
let gone = false
const saving = ref(0),
  saved = ref(false),
  failed = ref(false),
  rankError = ref('')
function localValue(name: Name): Fields[Name] | undefined {
  if (name === 'priority') return priority.value
  if (name === 'note') return note.value || null
  if (rank.value === '' || rank.value === null) return null
  const value = Number(rank.value)
  return Number.isInteger(value) && value >= 1 ? value : undefined
}
function setLocal(name: Name, value: Fields[Name]) {
  if (name === 'priority') priority.value = value as Priority
  else if (name === 'rank') rank.value = (value as number | null) ?? ''
  else note.value = (value as string | null) || ''
}
const baseline = (name: Name) => (inflight[name] ? inflight[name]!.value : synced[name])
// 上次没存上的改动：恢复到页面上，可重试。
const draft = travel.basketDraft(props.item.item_id)
if (draft) {
  for (const name of NAMES) if (name in draft.values) setLocal(name, draft.values[name] as Fields[Name])
  editBase = draft.base
  failed.value = true
}
watch(
  () => props.item,
  (item) => {
    // 别处或自己刚存下的新内容：游客没在改、也没在保存途中的栏换成新的，正在改的栏留着。
    const next = fromItem(item)
    for (const name of NAMES) if (!inflight[name] && localValue(name) === synced[name]) setLocal(name, next[name])
    synced = next
  },
)
function startEdit() {
  saved.value = false
  if (editBase === null) editBase = props.item.updated_revision
}
function pendingChanges(): Partial<Fields> {
  const values: Partial<Record<Name, Fields[Name]>> = {}
  rankError.value = localValue('rank') === undefined ? '同档顺序请填 1 及以上的整数，或留空' : ''
  for (const name of NAMES) {
    const value = localValue(name)
    if (value !== undefined && value !== baseline(name)) values[name] = value
  }
  // 只改等级时连同顺序一起存，顺序照旧保留（不带顺序时后端会清空它）。
  const currentRank = localValue('rank')
  if ('priority' in values && !('rank' in values) && currentRank !== undefined) values.rank = currentRank
  return values as Partial<Fields>
}
async function save() {
  clearTimeout(timer)
  timer = undefined
  if (removed) return
  const values = pendingChanges()
  const names = Object.keys(values) as Name[]
  if (!names.length) {
    if (!saving.value) editBase = null
    return
  }
  const base = editBase ?? props.item.updated_revision,
    title = props.item.title,
    id = ++saveId
  editBase = null
  for (const name of names) inflight[name] = { value: values[name]!, id }
  saving.value += 1
  try {
    const outcome = await travel.basketAutosave(props.item.item_id, values, base)
    failed.value = false
    travel.markBasketUnsaved(props.item.item_id, null)
    if (outcome === 'overtaken') {
      // 别处改过这一项：不拿这次的改动覆盖，换成最新内容。
      const latest = fromItem(props.item)
      for (const name of names) if (localValue(name) === values[name]) setLocal(name, latest[name])
      synced = latest
      travel.state.notice = `${title}刚在别处改过，已换成最新内容；需要的话请再改一次`
    } else if (outcome === 'saved') {
      saved.value = true
      // 改了等级，这一项会挪到别的分组下面，在页面顶部说一声挪到了哪里。
      if (values.priority) travel.state.notice = `${title}已移到「${tierLabel(values.priority)}」`
    }
  } catch (error) {
    // 没存上：页面上的改动留着，点“重试”或再改一次时重新保存；存上之前不能确认兴趣点。
    failed.value = true
    // 没存上的改动和依据的版本记在行程名下：离开素材篮再回来，这一项仍显示这些改动和“重试”。
    travel.markBasketUnsaved(props.item.item_id, { values: { ...values, ...pendingChanges() }, base })
    travel.state.error = `${title}没能自动保存：${error instanceof Error ? error.message : '请稍后重试'}`
  } finally {
    for (const name of names) if (inflight[name]?.id === id) delete inflight[name]
    saving.value -= 1
  }
  // 保存途中又改了（包括改回原样）：按最新的内容接着存。已经挪走的行读不到新内容，交给新的一行。
  if (!failed.value && !removed && !gone && !timer && Object.keys(pendingChanges()).length) void save()
}
function tierLabel(value: Priority) {
  if (value === 'backup') return '候补'
  if (value === 'must') return props.group === 'eat' ? '必吃' : '必去'
  return props.group === 'eat' ? '想吃' : '想去'
}
function typeNote() {
  startEdit()
  clearTimeout(timer)
  timer = setTimeout(() => void save(), 600)
}
// 离开素材篮时，还没存的备注马上存。
onBeforeUnmount(() => {
  gone = true
  if (timer || Object.keys(pendingChanges()).length) void save()
})
function remove() {
  removed = true
  clearTimeout(timer)
  void travel.run(() => travel.basketWrite(props.item.item_id, null)).then(() => {
    if (basketHas(props.item.item_id)) removed = false
    else travel.markBasketUnsaved(props.item.item_id, null)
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
        <select v-model="priority" :aria-label="`${item.title}优先级`" :disabled="travel.state.busy" @change="startEdit(); save()">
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
          :disabled="travel.state.busy"
          @input="startEdit()"
          @change="save()"
        />
      </label>
      <label class="v2-basket-note">
        <span>备注</span>
        <input v-model="note" :aria-label="`${item.title}备注`" placeholder="写点想法（选填）" :disabled="travel.state.busy"
          @input="typeNote()" @blur="save()" />
      </label>
    </div>
    <div v-if="noteSuggestion" class="v2-inline">
      <small>备注里说想{{ noteSuggestion }}，按这个时间排？</small>
      <button type="button" class="text-link" :disabled="travel.state.busy" @click="travel.run(acceptNoteTiming)">按这个排</button>
      <button type="button" class="text-link" :disabled="travel.state.busy" @click="dismissNoteTiming()">不用</button>
    </div>
    <p v-if="rankError" class="v2-error" role="alert">{{ rankError }}</p>
    <div class="v2-basket-actions">
      <button class="v2-basket-remove" type="button" :disabled="travel.state.busy" @click="remove()">删除</button>
      <span v-if="failed && !saving" class="v2-inline">
        <small class="v2-error">没存上</small>
        <button type="button" class="text-link" @click="save()">重试</button>
      </span>
      <small v-else class="v2-muted" role="status">{{ saving ? '正在保存…' : saved ? '已保存' : '' }}</small>
    </div>
  </article>
</template>
