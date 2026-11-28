<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight, RefreshCw, Shuffle, Sparkles } from 'lucide-vue-next'
import Cover from '../components/Cover.vue'
import EndpointInput from '../components/EndpointInput.vue'
import { travel } from '../store'
import { ApiError } from '../client'
import {
  DURATION_LABELS, FOCUS_LABELS, PARTY_CHOICES, adoptionSummary, arrangeApi, missingHint, submissionIdFor,
  type ArrangeCard, type ArrangeInputs, type ArrangeItem,
} from '../arrange'
import type { CatalogItem } from '../types'

const router = useRouter()
const card = ref<ArrangeCard | null>(null)
const inputs = ref<ArrangeInputs | null>(null)
const loadError = ref('')
const notice = ref('')
const error = ref('')
const previewing = ref(false)
const submitting = ref(false)
const places = ref<CatalogItem[]>([])
const moreParty = ref(false)
const arriveByOn = ref(false)
const swapping = ref<{ item_id: string; options: ArrangeItem[] | null } | null>(null)
let previewTimer: ReturnType<typeof setTimeout> | undefined
let previewSeq = 0

const api = computed(() => (travel.state.trip ? arrangeApi(travel.request, travel.state.trip.trip_id) : null))
const hint = computed(() => (inputs.value && card.value?.state !== 'ready' ? missingHint(inputs.value) : ''))
const summary = computed(() => (card.value ? adoptionSummary(card.value) : ''))
const recommended = computed(() => card.value?.recommendation?.items ?? [])

function adopt(next: ArrangeCard) {
  card.value = next
  inputs.value = structuredClone(next.inputs)
  moreParty.value = (next.inputs.party_size ?? 0) > PARTY_CHOICES.length
  arriveByOn.value = Boolean(next.inputs.arrive_by)
}

async function load() {
  loadError.value = ''
  try {
    await travel.ensureTrip()
    adopt(await api.value!.card())
  } catch (problem) {
    loadError.value = problem instanceof Error ? problem.message : '暂时打不开，请稍后再试'
  }
}
void load()
void travel.request<{ items: CatalogItem[] }>('/catalog?type=place&limit=5000')
  .then((data) => { places.value = data.items })
  .catch(() => undefined)

// 游客在卡上改了东西：稍等片刻再让后端重算推荐，期间按钮先停用，避免拿旧推荐提交。
function changed() {
  if (!card.value || !inputs.value) return
  error.value = ''
  swapping.value = null
  previewing.value = true
  clearTimeout(previewTimer)
  previewTimer = setTimeout(runPreview, 350)
}
async function runPreview() {
  if (!card.value || !inputs.value || !api.value) return
  if (hint.value) { previewing.value = false; return }
  const seq = ++previewSeq
  try {
    const next = await api.value.preview(card.value.card_id, inputs.value)
    if (seq !== previewSeq) return
    card.value = next
  } catch (problem) {
    if (seq !== previewSeq) return
    handleError(problem)
  } finally {
    if (seq === previewSeq) previewing.value = false
  }
}
onBeforeUnmount(() => clearTimeout(previewTimer))

function handleError(problem: unknown) {
  if (problem instanceof ApiError && problem.code === 'arrange_card_stale' && problem.data?.card) {
    adopt(problem.data.card as unknown as ArrangeCard)
    notice.value = '这趟行程刚有变化，卡片已刷新，请再核对一下'
    return
  }
  error.value = problem instanceof Error ? problem.message : '操作未完成，请稍后再试'
}

function setParty(size: number | null) {
  if (!inputs.value) return
  moreParty.value = size === null
  inputs.value.party_size = size ?? Math.max(4, inputs.value.party_size ?? 4)
  changed()
}
function setFocus(focus: ArrangeInputs['focus']) {
  if (!inputs.value || inputs.value.focus === focus) return
  inputs.value.focus = focus
  inputs.value.replaced = []
  changed()
}
watch(arriveByOn, (on) => {
  if (!inputs.value || on === Boolean(inputs.value.arrive_by)) return
  inputs.value.arrive_by = on ? (inputs.value.end_time || '18:00') : null
  if (on) inputs.value.end_choice = 'point'
  changed()
})

async function openSwap(item: ArrangeItem) {
  if (!card.value || !inputs.value || !api.value) return
  if (swapping.value?.item_id === item.item_id) { swapping.value = null; return }
  swapping.value = { item_id: item.item_id, options: null }
  try {
    const { items } = await api.value.alternatives(card.value.card_id, inputs.value, item.item_id)
    if (swapping.value?.item_id === item.item_id) swapping.value.options = items
  } catch (problem) {
    swapping.value = null
    handleError(problem)
  }
}
function swap(item: ArrangeItem, replacement: ArrangeItem) {
  if (!inputs.value) return
  const replaced = inputs.value.replaced.filter((row) => row.with_item_id !== item.item_id && row.item_id !== item.item_id)
  // 换过一次再换：记“原推荐 → 新的”，不记中间那一项。
  const original = inputs.value.replaced.find((row) => row.with_item_id === item.item_id)?.item_id ?? item.item_id
  inputs.value.replaced = [...replaced, { item_id: original, with_item_id: replacement.item_id }]
  changed()
}

async function submit() {
  if (!card.value || !inputs.value || !api.value || hint.value || previewing.value || submitting.value) return
  submitting.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.value.submit(card.value.card_id, submissionIdFor(card.value.card_id), inputs.value)
    await travel.refresh({ includeCandidate: false }).catch(() => undefined)
    await router.push(`/trip/jobs/${result.job.job_id}`)
  } catch (problem) {
    handleError(problem)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="page v2-page v2-req v2-arrange">
    <header class="v2-req-head">
      <small>汴梁游记 · 帮我安排</small>
      <h1>帮我安排</h1>
      <p class="v2-arrange-lead">说清时间和人数，小汴梁先给一组排得下的地点。满意就生成行程，生成后还能接着改。</p>
      <RouterLink class="text-link v2-arrange-switch" to="/basket">想自己挑地点、调预算？自己细选<ArrowRight :size="14" aria-hidden="true" /></RouterLink>
    </header>

    <p v-if="loadError" class="v2-error" role="alert">{{ loadError }} <button class="text-link" type="button" @click="load">重试</button></p>
    <p v-else-if="!card || !inputs" class="v2-muted">正在准备卡片……</p>

    <template v-else-if="card.state === 'ready'">
      <section class="v2-req-section" aria-labelledby="v2-arrange-ready">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">齐</span>
          <div><h2 id="v2-arrange-ready">条件都齐了</h2><p>这趟行程想玩想吃的和出行条件都已确认，可以直接生成。</p></div>
        </div>
        <div class="v2-req-card v2-arrange-echo">
          <dl><template v-for="row in card.echo" :key="row.field"><dt>{{ row.label }}</dt><dd>{{ row.text }}</dd></template></dl>
        </div>
      </section>
    </template>

    <template v-else>
      <p v-if="notice" class="v2-arrange-notice" role="status">{{ notice }}</p>

      <!-- 一、时间 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-time">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">一</span>
          <div><h2 id="v2-arrange-time">什么时候</h2><p v-if="card.window_label">{{ card.window_label }}</p></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>出发</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="什么时候出发">
              <label><input v-model="inputs.when" type="radio" value="now" @change="changed" />现在出发</label>
              <label><input v-model="inputs.when" type="radio" value="date" @change="changed" />指定日期</label>
            </div>
            <label v-if="inputs.when === 'date'" class="v2-arrange-inline">日期
              <input v-model="inputs.date" type="date" aria-label="出游日期" @change="changed" /></label>
          </div>
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>玩多久</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="玩多久">
              <label v-for="(label, value) in DURATION_LABELS" :key="value">
                <input v-model="inputs.duration" type="radio" :value="value" @change="changed" />{{ label }}</label>
            </div>
            <div v-if="inputs.duration === 'custom' || inputs.when === 'date'" class="v2-arrange-times">
              <label>开始<input v-model="inputs.start_time" type="time" aria-label="开始时间" @change="changed" /></label>
              <label v-if="inputs.duration === 'custom'">结束<input v-model="inputs.end_time" type="time" aria-label="结束时间" @change="changed" /></label>
            </div>
            <p v-if="card.window_note" class="v2-muted">{{ card.window_note }}</p>
          </div>
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>赶时间回去</h2></div>
            <label class="v2-check"><input v-model="arriveByOn" type="checkbox" />要在某个时间前回到某地（比如赶火车）</label>
            <template v-if="arriveByOn">
              <label class="v2-arrange-inline">最晚几点到<input v-model="inputs.arrive_by" type="time" aria-label="最晚到达时间" @change="changed" /></label>
              <p class="v2-muted">坐火车的话，填你最晚要几点到车站，不是开车时间。</p>
              <EndpointInput name="end_point" :model-value="inputs.end_point" :places="places" :start-point="inputs.start_point"
                @update:model-value="inputs.end_point = $event; changed()" />
            </template>
          </div>
        </div>
      </section>

      <!-- 二、几个人 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-party">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">二</span>
          <div><h2 id="v2-arrange-party">几个人去</h2><p>门票按成人价估算；有学生、老人、儿童可以在自己细选里补。</p></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>人数</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="几个人去">
              <label v-for="size in PARTY_CHOICES" :key="size">
                <input type="radio" name="arrange-party" :checked="!moreParty && inputs.party_size === size" @change="setParty(size)" />{{ size }} 人</label>
              <label><input type="radio" name="arrange-party" :checked="moreParty" @change="setParty(null)" />更多</label>
            </div>
            <label v-if="moreParty" class="v2-arrange-inline">实际人数
              <input v-model.number="inputs.party_size" type="number" min="1" max="20" aria-label="实际人数" @change="changed" /></label>
          </div>
        </div>
      </section>

      <!-- 三、去哪儿 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-where">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">三</span>
          <div><h2 id="v2-arrange-where">去哪儿</h2><p>按你的时间核对过营业和路程，排得下才推荐。不喜欢哪一个可以单独换。</p></div>
        </div>
        <div class="v2-req-card v2-arrange-where">
          <div class="v2-arrange-focus" role="radiogroup" aria-label="推荐方向">
            <button v-for="(label, value) in FOCUS_LABELS" :key="value" type="button" role="radio"
              :aria-checked="inputs.focus === value" @click="setFocus(value)">{{ label }}</button>
          </div>

          <div v-if="card.manual_items.length" class="v2-arrange-group">
            <h3>你选的</h3>
            <ul class="v2-arrange-items">
              <li v-for="item in card.manual_items" :key="item.item_id" data-testid="arrange-manual">
                <div class="v2-arrange-thumb"><Cover :media="item.cover" :title="item.title" :type="item.item_type || (item.group === 'eat' ? 'food' : 'place')" /></div>
                <div><strong>{{ item.title }}</strong><small>{{ item.priority === 'must' ? (item.group === 'eat' ? '必吃' : '必去') : item.group === 'eat' ? '想吃' : '想去' }}</small></div>
              </li>
            </ul>
          </div>
          <ul v-if="card.pending_changes.length" class="v2-arrange-pending">
            <li v-for="text in card.pending_changes" :key="text">{{ text }}</li>
          </ul>

          <div class="v2-arrange-group" :aria-busy="previewing">
            <h3><Sparkles :size="15" aria-hidden="true" />{{ card.recommendation?.title || '小汴梁推荐' }}</h3>
            <p v-if="card.recommendation?.reason" class="v2-muted">{{ card.recommendation.reason }}</p>
            <p v-if="!card.recommendation" class="v2-arrange-empty">{{ card.recommendation_note || '这个时段没有排得下的推荐，换个时间或延长一点试试。' }}</p>
            <ol v-else class="v2-arrange-items">
              <li v-for="(item, index) in recommended" :key="item.item_id" data-testid="arrange-recommended">
                <div class="v2-arrange-thumb"><Cover :media="item.cover" :title="item.title" :type="item.item_type || (item.group === 'eat' ? 'food' : 'place')" /></div>
                <div>
                  <strong>{{ item.title }}</strong>
                  <small>{{ index === 0 && inputs.start_choice === 'first_stop' ? '第一站 · 请自行到达' : item.group === 'eat' ? '想吃' : '想去' }}</small>
                  <p v-if="item.reason">{{ item.reason }}</p>
                </div>
                <button type="button" class="button v2-arrange-swap" :aria-expanded="swapping?.item_id === item.item_id"
                  :aria-label="`换掉${item.title}`" :disabled="previewing" @click="openSwap(item)"><Shuffle :size="14" aria-hidden="true" />换一个</button>
                <div v-if="swapping?.item_id === item.item_id" class="v2-arrange-options">
                  <p v-if="swapping.options === null" class="v2-muted">正在找排得下的替换……</p>
                  <p v-else-if="!swapping.options.length" class="v2-muted">这个时段没有能替换它、又排得下的地方。</p>
                  <button v-for="option in swapping.options ?? []" :key="option.item_id" type="button" class="v2-arrange-option"
                    @click="swap(item, option)"><strong>{{ option.title }}</strong><small v-if="option.reason">{{ option.reason }}</small></button>
                </div>
              </li>
            </ol>
          </div>
        </div>
      </section>

      <!-- 四、起终点 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-ends">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">四</span>
          <div><h2 id="v2-arrange-ends">从哪出发</h2></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>起点</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="起点">
              <label><input v-model="inputs.start_choice" type="radio" value="first_stop" @change="changed" />从第一站开始</label>
              <label><input v-model="inputs.start_choice" type="radio" value="point" @change="changed" />选一个起点</label>
            </div>
            <p v-if="inputs.start_choice === 'first_stop'" class="v2-muted">时间和费用从第一站入口算起，到第一站的路需要你自己安排。</p>
            <EndpointInput v-else name="start_point" :model-value="inputs.start_point" :places="places"
              @update:model-value="inputs.start_point = $event; changed()" />
          </div>
          <div v-if="!arriveByOn" class="v2-field-row">
            <div class="v2-field-heading"><h2>终点</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="终点">
              <label><input v-model="inputs.end_choice" type="radio" value="same_as_start" @change="changed" />回到起点</label>
              <label><input v-model="inputs.end_choice" type="radio" value="point" @change="changed" />另选终点</label>
            </div>
            <EndpointInput v-if="inputs.end_choice === 'point'" name="end_point" :model-value="inputs.end_point" :places="places"
              :start-point="inputs.start_point" @update:model-value="inputs.end_point = $event; changed()" />
          </div>
        </div>
      </section>

      <!-- 五、预算 -->
      <section class="v2-req-section" aria-labelledby="v2-arrange-budget">
        <div class="v2-req-section-head">
          <span class="v2-req-numeral" aria-hidden="true">五</span>
          <div><h2 id="v2-arrange-budget">预算</h2></div>
        </div>
        <div class="v2-req-card">
          <div class="v2-field-row">
            <div class="v2-field-heading"><h2>上限</h2></div>
            <div class="v2-segment" role="radiogroup" aria-label="预算">
              <label v-if="card.echo.some((row) => row.field === 'budget')"><input v-model="inputs.budget_choice" type="radio" value="keep" @change="changed" />沿用已设的</label>
              <label><input v-model="inputs.budget_choice" type="radio" value="no_hard_budget" @change="changed" />暂不设上限</label>
              <label><input v-model="inputs.budget_choice" type="radio" value="custom" @change="changed" />设一个上限</label>
            </div>
            <p v-if="inputs.budget_choice === 'no_hard_budget'" class="v2-muted">行程里照样会显示费用估算。</p>
            <p v-else-if="inputs.budget_choice === 'keep'" class="v2-muted">{{ card.echo.find((row) => row.field === 'budget')?.text }}</p>
            <label v-else class="v2-arrange-inline">每人全程（元）
              <input v-model.number="inputs.budget_amount" type="number" min="1" step="1" aria-label="每人预算" @change="changed" /></label>
          </div>
        </div>
      </section>

      <section v-if="card.echo.length" class="v2-arrange-known" aria-label="沿用你之前填的">
        <h3>沿用你之前填的</h3>
        <dl><template v-for="row in card.echo" :key="row.field"><dt>{{ row.label }}</dt><dd>{{ row.text }}</dd></template></dl>
      </section>
    </template>

    <div v-if="card && inputs" class="v2-req-bar" role="region" aria-label="生成行程">
      <div class="v2-req-bar-inner">
        <p class="v2-req-bar-status" :class="{ 'is-pending': hint || previewing }" aria-live="polite">
          <span>{{ previewing ? '正在按新条件核对推荐……' : hint || summary }}</span>
          <span v-if="error" class="v2-error" role="alert">{{ error }}</span>
        </p>
        <div class="v2-req-bar-actions">
          <button class="button primary" type="button" :disabled="Boolean(hint) || previewing || submitting" @click="submit">
            <RefreshCw v-if="submitting" :size="15" class="spin" aria-hidden="true" />
            {{ card.state === 'ready' ? '直接生成行程' : '用这些生成行程' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
