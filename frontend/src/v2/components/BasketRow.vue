<script setup lang="ts">
import { computed, ref, watch } from 'vue'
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
    <RouterLink :to="`/item/${item.item_id}`"
      ><h3>{{ item.title }}</h3></RouterLink
    >
    <div v-if="timingLabel" class="v2-inline">
      <span class="pill" :title="item.expression?.timing_quote">{{ timingLabel }}</span>
      <button type="button" class="text-link" :disabled="travel.state.busy" @click="travel.run(clearTiming)">
        清除时段与日期偏好
      </button>
    </div>
    <div class="v2-form-grid">
      <label
        >档位<select v-model="priority" :aria-label="`${item.title}档位`">
          <option value="must">{{ group === 'eat' ? '必吃' : '必去' }}</option>
          <option value="want">{{ group === 'eat' ? '想吃' : '想去' }}</option>
          <option value="backup">候补</option>
        </select></label
      ><label
        >在同一等级里排第几位<input
          v-model="rank"
          type="number"
          min="1"
          step="1"
          placeholder="可并列 / 留空"
          :aria-label="`${item.title}在同一等级里排第几位`"
      /></label>
    </div>
    <label
      >备注<input v-model="note" :aria-label="`${item.title}备注`" placeholder="记下此行想法"
    /></label>
    <div class="v2-inline">
      <button class="button" :disabled="travel.state.busy" @click="travel.run(save)">
        保存修改</button
      ><button class="button v2-danger" :disabled="travel.state.busy" @click="remove()">删除</button>
    </div>
  </article>
</template>
