<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronRight } from 'lucide-vue-next'
import { travel } from '../store'
import type { BasketItem, Group, Priority } from '../types'
const props = defineProps<{ item: BasketItem; group: Group }>()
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
const priority = ref<Priority>(props.item.priority),
  rank = ref<string | number>(props.item.rank ?? ''),
  note = ref(props.item.note || '')
watch(
  () => props.item,
  (item) => {
    priority.value = item.priority
    rank.value = item.rank ?? ''
    note.value = item.note || ''
  },
)
function save() {
  return travel.basketWrite(props.item.item_id, {
    priority: priority.value,
    rank: rank.value === '' ? null : Number(rank.value),
    note: note.value || null,
  })
}
function remove() {
  void travel.run(() => travel.basketWrite(props.item.item_id, null))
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
        <select v-model="priority" :aria-label="`${item.title}优先级`">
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
        />
      </label>
      <label class="v2-basket-note">
        <span>备注</span>
        <input v-model="note" :aria-label="`${item.title}备注`" placeholder="写点想法（选填）" />
      </label>
    </div>
    <div class="v2-basket-actions">
      <button class="v2-basket-remove" type="button" :disabled="travel.state.busy" @click="remove()">删除</button>
      <button class="button primary" type="button" :disabled="travel.state.busy" @click="travel.run(save)">保存修改</button>
    </div>
  </article>
</template>
