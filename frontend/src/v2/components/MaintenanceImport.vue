<script setup lang="ts">
import { computed, ref } from 'vue'
import { OBJECT_TYPES } from '../maintenance'

defineProps<{ busy: boolean }>()
const emit = defineEmits<{ submit: [body: FormData] }>()

const mode = ref<'files' | 'paste'>('files')
const objectType = ref('')
const title = ref('')
const sourceNote = ref('')
const files = ref<File[]>([])
const pasted = ref('')
const error = ref('')
const ready = computed(() => !!sourceNote.value.trim() && (mode.value === 'files'
  ? files.value.length > 0
  : !!objectType.value && !!pasted.value.trim()))

function selectFiles(event: Event) {
  files.value = Array.from((event.target as HTMLInputElement).files ?? [])
}

function submit() {
  if (!ready.value) return
  error.value = ''
  const body = new FormData()
  if (objectType.value) body.set('object_type', objectType.value)
  body.set('title', title.value.trim() || '资料导入')
  body.set('source_note', sourceNote.value.trim())
  if (mode.value === 'paste') {
    const input = pasted.value.trim()
    try {
      const record: unknown = JSON.parse(input)
      if (!record || typeof record !== 'object' || Array.isArray(record)) throw new Error()
    } catch {
      error.value = '请输入一条 JSON 对象。'
      return
    }
    body.append('files', new Blob([`[${input}]`], { type: 'application/json' }), 'record.json')
  } else {
    if (files.value.some((file) => !/\.(json|csv)$/i.test(file.name))) {
      error.value = '请选择 .json 或 .csv 文件。'
      return
    }
    for (const file of files.value) body.append('files', file)
  }
  emit('submit', body)
}
</script>

<template>
  <form class="maintenance-panel maintenance-form" @submit.prevent="submit">
    <h2>新建导入</h2>
    <div class="maintenance-actions" role="group" aria-label="录入方式">
      <button type="button" :aria-pressed="mode === 'files'" :disabled="busy" @click="mode = 'files'; error = ''">
        文件导入
      </button>
      <button type="button" :aria-pressed="mode === 'paste'" :disabled="busy" @click="mode = 'paste'; error = ''">
        粘贴 JSON
      </button>
    </div>
    <label>对象类型
      <select v-model="objectType" :required="mode === 'paste'" :disabled="busy">
        <option value="" :disabled="mode === 'paste'">{{ mode === 'files' ? '按文件名识别' : '请选择对象类型' }}</option>
        <option v-for="(label, kind) in OBJECT_TYPES" :key="kind" :value="kind">{{ label }}（{{ kind }}）</option>
      </select>
    </label>
    <label>标题<input v-model="title" :disabled="busy" /></label>
    <label>来源说明（必填）<textarea v-model="sourceNote" rows="2" required :disabled="busy"></textarea></label>
    <label v-show="mode === 'files'">资料文件
      <input type="file" accept=".json,.csv" multiple :required="mode === 'files'" :disabled="busy" @change="selectFiles" />
    </label>
    <label v-if="mode === 'paste'">粘贴 JSON
      <textarea v-model="pasted" class="maintenance-json" rows="5" required :disabled="busy" spellcheck="false"></textarea>
    </label>
    <p v-if="error" class="maintenance-error" role="alert">{{ error }}</p>
    <div><button class="maintenance-primary" :disabled="busy || !ready">导入资料</button></div>
    <p class="maintenance-muted">更新只改填写的字段；要清空某字段写 null（CSV 写 null，留空表示不改）。</p>
  </form>
</template>
