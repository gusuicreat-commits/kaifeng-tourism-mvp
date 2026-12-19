<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CalendarDays, ChevronLeft, CircleArrowRight, CircleCheck, CircleSlash, Compass, History, Info,
  MessageCircleQuestion, RefreshCw, SlidersHorizontal, Sparkles, Stamp, UserRoundCheck, X,
} from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import BasketAccess from './BasketAccess.vue'
import ChatCharacter from './ChatCharacter.vue'
import ChatComposer from './ChatComposer.vue'
import QuestionCard from './QuestionCard.vue'
import { JOB_LABELS, OUTCOME_STYLES, messageBody, previewId, proposalDescription } from '../assistant'
import { ApiError, errorMessage } from '../client'
import { fieldLabel } from '../utils'
import { arrangePrefill, type ArrangeInputs } from '../arrange'
import { travel } from '../store'
import type { AssistantInput, ChatMessage, OutcomeKind, OutcomeLine, Proposal } from '../types'
const props = defineProps<{ fullPage?: boolean }>()
const emit = defineEmits<{ close: [] }>()
const router = useRouter()
const transcript = ref<HTMLElement | null>(null)
const composer = ref<InstanceType<typeof ChatComposer> | null>(null)
const composerMood = ref<'idle' | 'typing' | 'listening' | 'processing'>('idle')
const composerLocked = ref(false)
const disabled = computed(() => travel.state.busy || composerLocked.value)
const viewportHeight = ref<number>()
function syncViewport() {
  viewportHeight.value = window.visualViewport?.height
}
const OUTCOME_ICONS: Record<OutcomeKind, typeof Info> = {
  saved: CircleCheck, replanning: RefreshCw, proposal: Stamp, question: MessageCircleQuestion,
  next_step: CircleArrowRight, not_applied: CircleSlash, confirmation_required: Info, arrange_card: Sparkles,
  traveler_note_added: UserRoundCheck, traveler_note_removed: CircleSlash, traveler_note_not_applied: CircleSlash,
}
const mood = computed(() => travel.state.assistantSending || composerMood.value === 'processing'
  ? 'thinking' : composerMood.value)
const response = computed(() => travel.state.assistantResponse)
const welcome = computed(() => !travel.state.messages.length && !travel.state.questions.length
  && !response.value && !travel.state.assistantSending && !travel.state.assistantError && !travel.state.error)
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
// 只在这一句发起了任务、或任务还没跑完时挂任务卡；早已结束的旧任务不跟在不相干（甚至失败）的回复后面，免得像这句办成了。
const JOB_DONE = ['succeeded', 'failed', 'cancelled', 'invalidated']
const job = computed(() => {
  const current = response.value?.job ? travel.state.job : null
  if (!current) return null
  const started = response.value?.applied?.some((row) => row.job_id === current.job_id)
  return started || !JOB_DONE.includes(current.status) ? current : null
})
const arrangeCard = computed(() => response.value?.applied?.find((row) => row.kind === 'arrange_card') as
  { inputs: ArrangeInputs; date_unconfirmed?: string } | undefined)
function openArrange() {
  arrangePrefill.inputs = arrangeCard.value?.inputs ?? null
  arrangePrefill.dateAsk = arrangeCard.value?.date_unconfirmed ?? null
  arrangePrefill.tripId = travel.state.trip?.trip_id ?? null
  if (!props.fullPage) emit('close')
}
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
async function send(input: AssistantInput) {
  if (disabled.value) return
  await travel.sendAssistant(input)
  composer.value?.focus()
}
async function forgetNote(noteId: string) {
  try {
    await travel.deleteTravelerNote(noteId)
  } catch (error) {
    // 已在别处删掉的，按已删除处理；其他错误照常提示。
    if (error instanceof ApiError && error.code === 'traveler_note_not_found') travel.state.removedTravelerNotes.push(noteId)
    else travel.state.assistantError = errorMessage(error instanceof ApiError ? error.code : 'unknown')
  }
}
function closePanel() {
  if (!props.fullPage) emit('close')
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
  syncViewport()
  window.visualViewport?.addEventListener('resize', syncViewport)
  try {
    await travel.ensureTrip()
    await travel.loadConversation()
    await travel.refresh()
  } catch (error) {
    travel.state.assistantError = (error as Error).message
  }
  await scroll(travel.state.questions.at(-1)?.question_id)
  composer.value?.focus()
})
onBeforeUnmount(() => window.visualViewport?.removeEventListener('resize', syncViewport))
</script>
<template>
  <section
    class="v2-chat"
    :class="{ 'v2-chat-full': props.fullPage }"
    :style="viewportHeight ? { '--chat-visible-height': viewportHeight + 'px' } : undefined"
    aria-label="小汴梁对话"
    @keydown.esc="emit('close')"
  >
    <header class="v2-chat-header">
      <button class="v2-chat-close" type="button" :aria-label="fullPage ? '返回页面' : '关闭对话'" @click="emit('close')">
        <ChevronLeft v-if="fullPage" :size="21" /><X v-else :size="19" />
      </button>
      <div class="v2-chat-identity">
        <img src="/images/assistant/xiaobianliang-avatar.webp" width="44" height="44" alt="" />
        <div>
          <h2>小汴梁</h2>
          <small>开封旅行助手</small>
        </div>
      </div>
      <BasketAccess @navigate="closePanel" />
    </header>
    <div ref="transcript" class="v2-chat-transcript" tabindex="0" aria-label="对话记录">
      <div v-if="welcome" class="v2-chat-welcome">
        <div class="v2-chat-stage"><ChatCharacter :mood="mood" /></div>
        <h3>{{ mood === 'listening' ? '我在听，你慢慢说。' : '今天想怎么逛开封？' }}</h3>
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
            <template v-if="line.kind === 'traveler_note_added' && line.note_id">
              <small v-if="travel.state.removedTravelerNotes.includes(line.note_id)" class="v2-note-gone">已删除</small>
              <button v-else type="button" class="v2-note-undo" :disabled="disabled"
                :aria-label="`删除同行情况：${line.note_text || line.text}`" @click="forgetNote(line.note_id)">删除</button>
            </template>
            <div v-if="line.action && line.action !== 'view_basket'" class="v2-next-step-action">
              <RouterLink v-if="line.action === 'confirm_interests'" class="button" to="/basket"
                @click="!fullPage && emit('close')">去确认兴趣</RouterLink>
              <button v-else-if="line.action === 'generate_plan'" class="button primary" type="button"
                :disabled="disabled" @click="generate">生成方案</button>
            </div>
            <div v-else-if="line.job_id" class="v2-next-step-action">
              <RouterLink class="button" :to="`/trip/jobs/${line.job_id}`" @click="!fullPage && emit('close')">查看进度</RouterLink>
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
        <p v-if="arrangeCard" class="v2-chat-card" data-testid="assistant-arrange">
          <RouterLink class="button primary" to="/trip/arrange" @click="openArrange">打开「帮我安排」卡 →</RouterLink>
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
    <div class="v2-chat-dock">
      <nav class="v2-chat-shortcuts" aria-label="旅行操作">
        <RouterLink to="/catalog?type=place" @click="closePanel"><Compass :size="15" />逛景点</RouterLink>
        <RouterLink to="/trip/requirements" @click="closePanel"><SlidersHorizontal :size="15" />出行条件</RouterLink>
        <RouterLink to="/trip/itinerary" @click="closePanel"><CalendarDays :size="15" />看行程</RouterLink>
      </nav>
      <ChatComposer ref="composer" @activity="composerMood = $event" @locked="composerLocked = $event" @send="send" />
    </div>
  </section>
</template>
