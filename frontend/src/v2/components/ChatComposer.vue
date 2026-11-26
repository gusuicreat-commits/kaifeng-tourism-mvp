<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { ArrowUp, AudioLines, LoaderCircle, Square, X } from 'lucide-vue-next'
import { useSpeechInput } from '../speech'
import { travel } from '../store'
import type { AssistantInput } from '../types'
import { MAX_RECORDING_SECONDS } from '../wav'

type ComposerActivity = 'idle' | 'typing' | 'listening' | 'processing'
const emit = defineEmits<{
  activity: [activity: ComposerActivity]
  locked: [locked: boolean]
  send: [input: AssistantInput]
}>()

const MAX_TEXT = 12000
const form = ref<HTMLFormElement>(), input = ref<HTMLTextAreaElement>(), mic = ref<HTMLButtonElement>()
const stopControl = ref<HTMLButtonElement>(), cancelControl = ref<HTMLButtonElement>()
const inputId = useId(), voiceHintId = `${inputId}-voice`
const voiceEdit = ref(false), typing = ref(false)
let typingTimer: ReturnType<typeof setTimeout> | undefined
let focusAfterSpeech = false
const draft = computed({
  get: () => travel.state.assistantDraft,
  set: (value: string) => { travel.state.assistantDraft = value },
})
const hasDraft = computed(() => !!draft.value.trim())
const speech = useSpeechInput(travel.transcribe, (text) => {
  const previous = draft.value
  const prefix = previous ? previous + (previous.endsWith('\n') ? '' : '\n') : ''
  const available = MAX_TEXT - prefix.length
  if (text.length > available) {
    speech.error.value = '语音文字没有加入，消息字数不够。请精简草稿后再录。'
    return
  }
  voiceEdit.value = true
  focusAfterSpeech = true
  draft.value = prefix + text
})
const { recording, requesting, processing, elapsed, level, error, unavailable } = speech
const wave = [0.42, 0.68, 0.88, 0.57, 1, 0.76, 0.55, 0.83, 0.41]
const clock = computed(() => `${Math.floor(elapsed.value / 60)}:${String(elapsed.value % 60).padStart(2, '0')}`)
const speechActive = computed(() => recording.value || requesting.value || processing.value)
const locked = computed(() => speechActive.value || travel.state.busy || travel.state.assistantSending)
const activity = computed<ComposerActivity>(() => recording.value ? 'listening'
  : requesting.value || processing.value ? 'processing' : typing.value ? 'typing' : 'idle')

function focus() {
  if (!locked.value && !window.matchMedia('(max-width: 768px), (pointer: coarse)').matches)
    input.value?.focus({ preventScroll: true })
}
defineExpose({ focus })

function resizeInput() {
  const el = input.value
  if (!el || speechActive.value || CSS.supports('field-sizing', 'content')) return
  el.style.height = 'auto'
  el.style.height = `${el.scrollHeight}px`
}
onMounted(resizeInput)
onBeforeUnmount(stopTyping)
watch([draft, speechActive], ([value]) => {
  if (!value.trim()) voiceEdit.value = false
  resizeInput()
}, { flush: 'post' })
watch(locked, (value) => {
  emit('locked', value)
  if (!value && focusAfterSpeech) {
    focusAfterSpeech = false
    void nextTick(focus)
  }
}, { immediate: true, flush: 'sync' })
watch(activity, (value) => emit('activity', value), { immediate: true })
watch(activity, (value) => {
  if (!speechActive.value || (document.activeElement !== document.body && !form.value?.contains(document.activeElement))) return
  const control = value === 'listening' ? stopControl : cancelControl
  control.value?.focus({ preventScroll: true })
}, { flush: 'post' })
watch(() => travel.state.owner, () => {
  focusAfterSpeech = false
  speech.cancel()
  voiceEdit.value = false
  stopTyping()
}, { flush: 'sync' })

function stopTyping() {
  clearTimeout(typingTimer)
  typing.value = false
}
function noteTyping() {
  typing.value = true
  clearTimeout(typingTimer)
  typingTimer = setTimeout(stopTyping, 1200)
}
function startRecording() {
  if (locked.value || unavailable.value) return
  stopTyping()
  input.value?.blur()
  void speech.start()
}
function cancelRecording() {
  focusAfterSpeech = false
  speech.cancel()
  void nextTick(() => mic.value?.focus({ preventScroll: true }))
}
function send() {
  if (locked.value || !hasDraft.value) return
  stopTyping()
  emit('send', {
    text: draft.value,
    channel: voiceEdit.value ? 'voice' : 'text',
    page_context: { ...travel.state.pageContext },
  })
}
function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.isComposing || !(event.metaKey || event.ctrlKey)) return
  event.preventDefault()
  send()
}
</script>

<template>
  <form ref="form" class="chat-composer" @submit.prevent="send">
    <p v-if="error" class="composer-status v2-error" role="alert">{{ error }}</p>
    <p v-else-if="unavailable" :id="voiceHintId" class="composer-status">{{ unavailable }}</p>
    <p v-else-if="voiceEdit && !speechActive && hasDraft" class="composer-status" role="status">
      转写已加入，可修改后再发送。
    </p>
    <span v-if="!unavailable" :id="voiceHintId" class="v2-sr-only">录音转成文字后，可以修改再发送。</span>

    <div class="composer-pill" :class="{ 'composer-pill-recording': recording }">
      <label :for="inputId" class="v2-sr-only">给小汴梁的消息</label>
      <textarea
        v-show="!speechActive" :id="inputId" ref="input" v-model="draft" :disabled="locked"
        rows="1" :maxlength="MAX_TEXT" placeholder="说说你的问题或旅行想法…"
        @input="noteTyping" @keydown="onKeydown"
      />
      <template v-if="speechActive">
        <div class="composer-voice-status" role="status">
          <template v-if="recording">
            <span>录音中<span class="v2-sr-only">，最多 {{ MAX_RECORDING_SECONDS }} 秒</span></span>
            <span class="composer-wave" aria-hidden="true">
              <i v-for="(amplitude, index) in wave" :key="index"
                :style="{ transform: `scaleY(${0.2 + level * amplitude * 0.8})` }" />
            </span>
            <time class="composer-timer" role="timer" aria-live="off"
              :datetime="`PT${elapsed}S`" :aria-label="`已录 ${elapsed} 秒`">{{ clock }}</time>
          </template>
          <template v-else>
            <LoaderCircle class="composer-spinner" :size="17" aria-hidden="true" />
            <span>{{ requesting ? '等待麦克风授权…' : '正在把语音转成文字…' }}</span>
          </template>
        </div>
        <button ref="cancelControl" type="button" class="composer-action" aria-label="取消录音" title="取消录音" @click="cancelRecording">
          <X :size="18" aria-hidden="true" />
        </button>
        <button v-if="recording" ref="stopControl" type="button" class="composer-action composer-action-main" aria-label="停止录音"
          title="停止录音并转为文字" :disabled="processing" @click="speech.stop">
          <Square :size="16" aria-hidden="true" />
        </button>
      </template>
      <template v-else>
        <button ref="mic" type="button" class="composer-action" :class="{ 'composer-action-main': !hasDraft }"
          :disabled="locked || !!unavailable" aria-label="开始录音" :aria-describedby="voiceHintId"
          title="录音转成文字，可修改再发送" @click="startRecording">
          <AudioLines :size="20" aria-hidden="true" />
        </button>
        <button v-if="hasDraft" type="submit" class="composer-action composer-action-main" :disabled="locked"
          aria-label="发送" aria-keyshortcuts="Control+Enter Meta+Enter" title="发送">
          <ArrowUp :size="20" aria-hidden="true" />
        </button>
      </template>
    </div>
  </form>
</template>

<style scoped>
.chat-composer {
  min-width: 0;
  width: 100%;
  margin: 0;
}
.composer-status {
  margin: 0 0 7px;
  padding-inline: 12px;
  color: #635e52;
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.composer-status.v2-error { color: #8d4536; }
.composer-pill {
  display: flex;
  align-items: flex-end;
  gap: 3px;
  min-height: 54px;
  padding: 4px;
  border: 1px solid #dcd4c4;
  border-radius: 24px;
  background: #fffdf8;
  box-shadow: 0 3px 12px #492f1609;
  transition: border-color 150ms ease;
}
.composer-pill:focus-within { border-color: #8a9b88; }
.composer-pill-recording { border-color: #8a9b88; background: #f6f7ef; }
.chat-composer .composer-pill textarea {
  field-sizing: content;
  flex: 1 1 0%;
  width: 0;
  min-width: 0;
  min-height: 44px;
  max-height: 128px;
  padding: 10px 4px 10px 10px;
  border: 0;
  outline: 0;
  background: transparent;
  color: #253b32;
  font-family: inherit;
  font-size: 16px;
  line-height: 24px;
  resize: none;
  overflow: auto;
}
.composer-pill textarea::placeholder { color: #777468; }
.composer-action {
  display: grid;
  flex: 0 0 44px;
  width: 44px;
  height: 44px;
  place-items: center;
  padding: 0;
  border-radius: 50%;
  color: #355746;
}
.composer-action:not(:disabled):hover { background: #e8eadf; }
.composer-action-main { background: #2c5144; color: #fffdf8; }
.composer-action-main:not(:disabled):hover { background: #214137; }
.composer-voice-status {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  min-width: 0;
  min-height: 44px;
  gap: 10px;
  padding-left: 12px;
  color: #355746;
  font-size: 13px;
}
.composer-wave { display: inline-flex; align-items: center; gap: 3px; height: 24px; }
.composer-wave i { width: 3px; height: 22px; border-radius: 2px; background: #426752; }
.composer-timer { font-size: 14px; font-weight: 500; font-variant-numeric: tabular-nums; }
.composer-spinner { animation: composer-spin 1.2s linear infinite; }
@keyframes composer-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) {
  .composer-spinner { animation: none; }
  .composer-pill { transition: none; }
}
</style>
