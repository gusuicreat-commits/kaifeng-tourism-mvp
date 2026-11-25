<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import {
  CircleArrowRight, CircleCheck, CircleSlash, History, Info, MessageCircleQuestion, Mic, RefreshCw, Send, Square, Stamp, X,
} from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import QuestionCard from './QuestionCard.vue'
import { JOB_LABELS, OUTCOME_STYLES, messageBody, previewId, proposalDescription } from '../assistant'
import { ApiError, errorMessage } from '../client'
import { fieldLabel } from '../utils'
import { useSpeechInput } from '../speech'
import { travel } from '../store'
import type { AssistantInput, ChatMessage, OutcomeKind, OutcomeLine, Proposal } from '../types'
const props = defineProps<{ fullPage?: boolean }>()
const emit = defineEmits<{ close: [] }>()
const router = useRouter()
const transcript = ref<HTMLElement | null>(null),
  input = ref<HTMLTextAreaElement | null>(null)
const channel = ref<'text' | 'voice'>('text')
const speech = useSpeechInput(travel.transcribe, (text) => {
  travel.state.assistantDraft = text
  channel.value = 'voice'
  void nextTick(() => input.value?.focus())
})
const { recording, processing, elapsed, level, error: speechError, unavailable } = speech
const disabled = computed(() => travel.state.busy || recording.value || processing.value)
const OUTCOME_ICONS: Record<OutcomeKind, typeof Info> = {
  saved: CircleCheck, replanning: RefreshCw, proposal: Stamp, question: MessageCircleQuestion,
  next_step: CircleArrowRight, not_applied: CircleSlash, confirmation_required: Info,
}
// 小汴梁 reacts to what the visitor is doing: leans in while they type, cups an ear while they speak, ponders
// while the reply is on its way.
const typing = ref(false)
let typingTimer: ReturnType<typeof setTimeout> | undefined
function noteTyping() {
  typing.value = true
  clearTimeout(typingTimer)
  typingTimer = setTimeout(() => { typing.value = false }, 1200)
}
const mood = computed(() =>
  recording.value || processing.value ? 'listening'
    : travel.state.assistantSending ? 'thinking'
      : typing.value ? 'typing' : 'idle')
const response = computed(() => travel.state.assistantResponse)
const proposals = computed(
  () =>
    response.value?.proposals.filter(
      (row) => row.status === 'open' && !travel.state.dismissedProposals.includes(row.proposal_id),
    ) || [],
)
// A proposal is made against the trip as it was then. Once the basket, interests or conditions move on
// (for example the plan was generated again), the server refuses it, so say so on the card instead of
// leaving an 接受 button that silently fails.
const staleLocal = ref<string[]>([])
function isStale(row: Proposal) {
  if (staleLocal.value.includes(row.proposal_id)) return true
  const expected = row.expected_versions
  const trip = travel.state.trip
  const requirements = travel.state.requirements
  if (!expected || !trip || !requirements) return false
  return expected.basket_revision !== trip.basket_revision
    || (expected.interest_snapshot_id ?? null) !== (trip.current_interest_snapshot?.snapshot_id ?? null)
    || expected.requirement_revision !== requirements.revision
}
const freshProposals = computed(() => proposals.value.filter((row) => !isStale(row)))
const staleProposals = computed(() => proposals.value.filter(isStale))
const latestPath = computed(() => (travel.state.job ? `/trip/jobs/${travel.state.job.job_id}` : '/trip/itinerary'))
function dismiss(rows: Proposal[]) {
  travel.state.dismissedProposals.push(...rows.map((row) => row.proposal_id))
}
// The cards below already carry each proposal's text, so the reply bubble doesn't repeat it.
const cardTexts = computed(() => new Set(response.value
  ? proposals.value.map((row) => proposalDescription(row, response.value!)) : []))
// Proposal lines in older replies have no card (and no 接受 button) any more: show them as what was suggested
// then, without the "click to accept" instruction.
function linesOf(message: ChatMessage): (OutcomeLine & { past?: boolean })[] {
  const lines = message.outcome_lines || []
  if (message.id !== response.value?.message_id)
    return lines.map((line) => line.kind === 'proposal'
      ? { ...line, past: true, text: line.text.replace(/——需要你点击接受$/, '') } : line)
  return lines.filter((line) => line.kind !== 'proposal' || !cardTexts.value.has(line.text))
}
const candidateId = computed(() => previewId(response.value))
const job = computed(() => (response.value?.job ? travel.state.job : null))
async function scroll(questionId?: string) {
  await nextTick()
  const panel = transcript.value
  if (!panel) return
  const question = questionId && panel.querySelector(`[data-question-id="${questionId}"]`)
  if (question)
    panel.scrollTop += question.getBoundingClientRect().top - panel.getBoundingClientRect().top
  else panel.scrollTop = panel.scrollHeight
}
watch(
  [() => travel.state.messages.length,
    () => travel.state.questions.map((question) => question.question_id).join(' ')],
  ([, current], [, previous]) => {
    const next = current.split(' ').find((identity) => !previous.split(' ').includes(identity))
    void scroll(next)
  },
  { flush: 'post' },
)
watch(
  () => travel.state.owner,
  () => {
    speech.cancel()
    channel.value = 'text'
  },
)
async function send(retry?: AssistantInput) {
  if (disabled.value) return
  await travel.sendAssistant(
    retry || {
      text: travel.state.assistantDraft,
      channel: channel.value,
      page_context: { ...travel.state.pageContext },
    },
  )
  channel.value = 'text'
  input.value?.focus()
}
function accept(id: string) {
  void travel.run(async () => {
    try {
      await travel.acceptProposal(id)
    } catch (error) {
      if (error instanceof ApiError && (error.code === 'proposal_stale' || error.code === 'proposal_not_open')) {
        staleLocal.value.push(id)
        travel.state.notice = ''
        return
      }
      throw error
    }
  })
}
function generate() {
  void travel.run(async () => {
    const result = await travel.startJob()
    await router.push(`/trip/jobs/${result.job_id}`)
    if (!props.fullPage) emit('close')
  })
}
onMounted(async () => {
  try {
    await travel.ensureTrip()
    await travel.loadConversation()
    await travel.refresh()
  } catch (error) {
    travel.state.assistantError = (error as Error).message
  }
  await scroll(travel.state.questions.at(-1)?.question_id)
  input.value?.focus()
})
</script>
<template>
  <section
    class="v2-chat"
    :class="{ 'v2-chat-full': props.fullPage }"
    aria-label="小汴梁对话"
    @keydown.esc="emit('close')"
  >
    <header class="v2-chat-header">
      <span class="v2-chat-avatar" :data-mood="mood" aria-hidden="true">
        <img src="/images/assistant/xiaobianliang-character.png" alt="" />
      </span>
      <div>
        <h2>小汴梁</h2>
        <small>开封智能旅游助手</small>
      </div>
      <button
        class="v2-chat-close"
        :aria-label="fullPage ? '返回页面' : '关闭对话'"
        @click="emit('close')"
      >
        <X :size="21" />
      </button>
    </header>
    <nav class="v2-chat-shortcuts" aria-label="旅行操作">
      <RouterLink to="/basket" @click="!fullPage && emit('close')">素材篮</RouterLink>
      <RouterLink to="/trip/requirements" @click="!fullPage && emit('close')">出行条件</RouterLink>
      <RouterLink to="/trip/itinerary" @click="!fullPage && emit('close')">行程</RouterLink>
    </nav>
    <div ref="transcript" class="v2-chat-transcript" tabindex="0" aria-label="对话记录">
      <div v-if="!travel.state.messages.length" class="v2-chat-welcome">
        <span class="v2-chat-figure" :data-mood="mood">
          <img src="/images/assistant/xiaobianliang-character.png" alt="小汴梁" />
        </span>
        <p>想了解哪处风物，或补充这次旅行的想法？</p>
      </div>
      <template v-for="message in travel.state.messages" :key="message.id">
      <article
        v-if="message.role !== 'assistant' || messageBody(message) || linesOf(message).length || message.unavailable || message.retry"
        :class="['v2-chat-message', `v2-chat-${message.role}`,
          { 'v2-chat-bare': message.role === 'assistant' && !messageBody(message) && linesOf(message).length }]"
        :aria-label="message.role === 'user' ? '我的消息' : '小汴梁回复'"
      >
        <p v-if="messageBody(message)" class="v2-chat-text" data-testid="assistant-text">
          {{ messageBody(message) }}
        </p>
        <ul v-if="linesOf(message).length" class="v2-chat-outcomes">
          <li
            v-for="(line, index) in linesOf(message)"
            :key="index"
            :class="[OUTCOME_STYLES[line.kind]?.className, { 'v2-outcome-past': line.past }]"
            :data-kind="line.kind"
          >
            <component :is="OUTCOME_ICONS[line.kind] || Info" class="v2-outcome-icon" :size="16" aria-hidden="true" />
            <small>{{ line.past ? '当时的提议' : OUTCOME_STYLES[line.kind]?.label }}</small
            ><span>{{ line.text }}</span>
            <div v-if="line.action && line.action !== 'view_basket'" class="v2-next-step-action">
              <RouterLink v-if="line.action === 'confirm_interests'" class="button" to="/basket"
                @click="!fullPage && emit('close')">去确认兴趣</RouterLink>
              <button v-else-if="line.action === 'generate_plan'" class="button primary" type="button"
                :disabled="disabled" @click="generate">生成方案</button>
            </div>
          </li>
        </ul>
        <p v-if="message.outcome_lines?.some((line) => line.action === 'view_basket')" class="v2-chat-followup">
          <RouterLink class="v2-chat-pill" to="/basket" @click="!fullPage && emit('close')"
            >去素材篮看看 →</RouterLink
          >
        </p>
        <p v-if="message.unavailable" class="v2-muted">小汴梁暂时不可用，可以先用页面操作</p>
        <button
          v-if="message.retry"
          class="button"
          :disabled="disabled"
          @click="send(message.retry)"
        >
          重试
        </button>
      </article>
      </template>
      <div v-if="travel.state.assistantSending" role="status" class="v2-chat-waiting">
        小汴梁正在核对…
      </div>
      <div v-if="response" class="v2-chat-current">
        <article
          v-for="proposal in freshProposals"
          :key="proposal.proposal_id"
          class="v2-chat-card"
          data-testid="assistant-proposal"
        >
          <h3><Stamp :size="16" aria-hidden="true" />待你确认</h3>
          <p>{{ proposalDescription(proposal, response) }}</p>
          <div class="v2-inline v2-chat-card-actions">
            <button
              class="button primary"
              :disabled="disabled"
              @click="accept(proposal.proposal_id)"
            >
              接受
            </button>
            <button
              class="button"
              :disabled="disabled"
              @click="travel.state.dismissedProposals.push(proposal.proposal_id)"
            >
              不用了
            </button>
          </div>
        </article>
        <article v-if="staleProposals.length" class="v2-chat-card v2-chat-card-stale" data-testid="assistant-proposal-stale">
          <h3><History :size="16" aria-hidden="true" />{{ staleProposals.length > 1 ? `这 ${staleProposals.length} 条建议已过时` : '这条建议已过时' }}</h3>
          <ul class="v2-chat-stale-list">
            <li v-for="proposal in staleProposals" :key="proposal.proposal_id">
              {{ proposalDescription(proposal, response).replace(/^提议：/, '').replace(/——需要你点击接受$/, '') }}
            </li>
          </ul>
          <p class="v2-chat-stale-why">之后素材篮或出行条件有了变化，方案也已重新核对，这些建议不再适用，不用再接受。</p>
          <div class="v2-inline v2-chat-card-actions">
            <RouterLink class="button primary" :to="latestPath" @click="!fullPage && emit('close')">看最新进度</RouterLink>
            <button class="button" type="button" @click="dismiss(staleProposals)">收起</button>
          </div>
        </article>
        <p v-if="candidateId" class="v2-chat-card">
          <RouterLink
            class="text-link"
            :to="`/trip/candidates/${candidateId}`"
            @click="!fullPage && emit('close')"
            >去预览方案 →</RouterLink
          >
        </p>
        <p v-if="job" class="v2-chat-card" data-testid="assistant-job">
          任务{{ JOB_LABELS[job.status] || '状态待更新' }} ·
          <RouterLink
            class="text-link"
            :to="`/trip/jobs/${job.job_id}`"
            @click="!fullPage && emit('close')"
            >查看任务 →</RouterLink
          >
        </p>
      </div>
      <QuestionCard
        v-for="question in travel.state.questions"
        :key="question.question_id"
        :question="question"
      />
      <p
        v-for="(rejected, index) in travel.state.answerRejections"
        :key="index"
        class="v2-error"
        role="alert"
        data-testid="answer-rejection"
      >
        {{ fieldLabel(rejected.field) }}：{{ rejected.message || errorMessage(rejected.reason) }}
      </p>
      <p
        v-if="travel.state.notice && travel.state.notice !== travel.state.error"
        class="v2-notice"
        aria-live="polite"
      >
        {{ travel.state.notice }}
      </p>
      <p v-if="travel.state.error" class="v2-error" role="alert">{{ travel.state.error }}</p>
      <div v-if="travel.state.assistantError" class="v2-error" role="alert">
        {{ travel.state.assistantError
        }}<button
          v-if="travel.state.assistantRetry"
          class="button"
          :disabled="disabled"
          @click="send(travel.state.assistantRetry)"
        >
          重试
        </button>
      </div>
    </div>
    <form class="v2-chat-composer" @submit.prevent="send()">
      <p v-if="speechError" class="v2-error" role="alert">{{ speechError }}</p>
      <p v-if="unavailable" id="v2-mic-hint" class="v2-muted">{{ unavailable }}</p>
      <p v-if="recording || processing" role="status" class="v2-muted">
        {{ recording ? `录音中 ${elapsed} / 60 秒，再点停止` : '正在处理语音…' }}
      </p>
      <label class="v2-sr-only" for="v2-chat-input">给小汴梁的消息</label>
      <textarea
        id="v2-chat-input"
        ref="input"
        v-model="travel.state.assistantDraft"
        :disabled="disabled"
        maxlength="12000"
        rows="3"
        placeholder="说说你的问题或旅行想法…"
        @input="noteTyping"
      />
      <div class="v2-chat-composer-actions">
        <button
          type="button"
          class="button v2-mic-button"
          :class="{ 'v2-mic-live': recording }"
          :style="recording ? { '--level': level.toFixed(3) } : undefined"
          :disabled="!!unavailable || travel.state.busy || processing"
          :aria-label="recording ? '停止录音' : '开始录音'"
          :aria-describedby="unavailable ? 'v2-mic-hint' : undefined"
          @click="recording ? speech.stop() : speech.start()"
        >
          <Square v-if="recording" :size="18" /><Mic v-else :size="18" />{{
            recording ? '停止' : '语音'
          }}
        </button>
        <small>语音转文字后，确认再发送</small>
        <button
          class="button primary"
          type="submit"
          :disabled="disabled || !travel.state.assistantDraft.trim()"
        >
          <Send :size="17" />发送
        </button>
      </div>
    </form>
  </section>
</template>
