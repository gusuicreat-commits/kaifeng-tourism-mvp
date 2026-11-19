<script setup lang="ts">
import { computed, ref } from 'vue'
import { objectTypeLabel, type DuplicateGroup } from '../maintenance'

const props = defineProps<{ group: DuplicateGroup; busy: boolean }>()
const emit = defineEmits<{ merge: [body: { keep: string; retire: string[]; note: string }] }>()
const keep = ref('')
const retire = ref('')
const note = ref('')
const allowed = computed(() => keep.value && retire.value && keep.value !== retire.value && note.value.trim())

function submit() {
  if (!allowed.value || props.busy) return
  const confirmed = window.confirm(`保留「${keep.value}」，停用「${retire.value}」？停用不会抹去已有方案的依据。确认后生成待校验的变更集。`)
  if (confirmed) emit('merge', { keep: keep.value, retire: [retire.value], note: note.value.trim() })
}
</script>

<template>
  <details class="maintenance-record maintenance-duplicate">
    <summary>{{ group.normalized_title }} · {{ objectTypeLabel(group.item_type) }} · {{ group.items.length }} 条</summary>
    <p class="maintenance-muted">共同地点 · {{ group.place_id ?? '未提供' }}</p>
    <ul class="maintenance-duplicate-items">
      <li v-for="item in group.items" :key="item.item_id">
        <strong>{{ item.item_id }}</strong>
        <span>来源 · {{ item.source_ids.length ? item.source_ids.join('、') : '空' }}</span>
      </li>
    </ul>
    <form class="maintenance-merge" @submit.prevent="submit">
      <label>保留哪一条
        <select v-model="keep" required :disabled="busy">
          <option value="" disabled>请选择保留项</option>
          <option v-for="item in group.items" :key="item.item_id" :value="item.item_id" :disabled="retire === item.item_id">
            {{ item.item_id }}
          </option>
        </select>
      </label>
      <label>停用哪一条
        <select v-model="retire" required :disabled="busy">
          <option value="" disabled>请选择停用项</option>
          <option v-for="item in group.items" :key="item.item_id" :value="item.item_id" :disabled="keep === item.item_id">
            {{ item.item_id }}
          </option>
        </select>
      </label>
      <label class="maintenance-merge-note">合并说明（必填）
        <textarea v-model="note" rows="2" required :disabled="busy"></textarea>
      </label>
      <div><button class="maintenance-primary" :disabled="busy || !allowed">提交合并</button></div>
    </form>
  </details>
</template>
