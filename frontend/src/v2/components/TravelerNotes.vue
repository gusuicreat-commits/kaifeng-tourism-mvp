<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { Plus, X } from 'lucide-vue-next'
import { travel, type TravelerNote } from '../store'

const MAX_LENGTH = 40
const notes = ref<TravelerNote[] | null>(null)
const draft = ref('')
const error = ref('')
const pending = ref(false)

async function load() {
  error.value = ''
  try {
    notes.value = await travel.listTravelerNotes()
  } catch (problem) {
    notes.value = notes.value ?? []
    error.value = problem instanceof Error ? problem.message : '同行情况暂时读不到'
  }
}
onMounted(() => void load())
// 换了行程，或小汴梁在对话里记下 / 删掉一条后，列表跟着刷新。
watch(() => [travel.state.trip?.trip_id, travel.state.messages.length, travel.state.removedTravelerNotes.length], () => void load())

async function add() {
  const text = draft.value.trim()
  if (!text || pending.value) return
  pending.value = true
  error.value = ''
  try {
    await travel.addTravelerNote(text)
    draft.value = ''
    await load()
  } catch (problem) {
    error.value = problem instanceof Error ? problem.message : '没能记下这条'
  } finally {
    pending.value = false
  }
}
async function remove(note: TravelerNote) {
  if (pending.value) return
  pending.value = true
  error.value = ''
  try {
    await travel.deleteTravelerNote(note.note_id)
    notes.value = (notes.value || []).filter((row) => row.note_id !== note.note_id)
  } catch (problem) {
    error.value = problem instanceof Error ? problem.message : '没能删除这条'
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <section class="v2-req-section v2-req-notes" aria-labelledby="v2-req-title-notes">
    <div class="v2-req-section-head">
      <span class="v2-req-numeral" aria-hidden="true">记</span>
      <div>
        <h2 id="v2-req-title-notes">同行情况</h2>
        <p>小汴梁回答和建议时会考虑这些情况，不会自动改条件</p>
      </div>
    </div>
    <div class="v2-req-card">
      <p v-if="notes === null" class="v2-muted">正在读取……</p>
      <ul v-else-if="notes.length" class="v2-note-list">
        <li v-for="note in notes" :key="note.note_id" data-testid="traveler-note">
          <span>{{ note.text }}</span>
          <button type="button" class="v2-note-remove" :disabled="pending" :aria-label="`删除同行情况：${note.text}`"
            @click="remove(note)"><X :size="14" aria-hidden="true" /></button>
        </li>
      </ul>
      <p v-else class="v2-muted v2-note-empty">
        还没有记下的情况。可以直接告诉小汴梁，比如“我妈膝盖不好”“带着婴儿车”，或者在这里写一句。
      </p>
      <form class="v2-note-add" novalidate @submit.prevent="add">
        <label class="visually-hidden" for="v2-note-input">添加同行情况</label>
        <input id="v2-note-input" v-model="draft" type="text" :maxlength="MAX_LENGTH"
          placeholder="例如：同行老人爬不了高" autocomplete="off" />
        <button class="button" type="submit" :disabled="pending || !draft.trim()">
          <Plus :size="15" aria-hidden="true" />记下
        </button>
      </form>
      <p v-if="error" class="v2-error" role="alert">{{ error }}</p>
    </div>
  </section>
</template>
