<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import Cover from '../components/Cover.vue'
import { travel } from '../store'
import { dateTime, localDate, timeOf, TYPE_LABELS } from '../utils'
import type { Json, Priority } from '../types'
const route = useRoute(),
  router = useRouter(),
  detail = ref<Json | null>(null),
  error = ref(''),
  busy = ref(false)
const date = ref(
  String(
    route.query.date || travel.state.requirements?.fields.dates?.value?.start_date || localDate(),
  ),
)
const priority = ref<Priority>('want')
let initialized = false
const eat = computed(() => ['food', 'vendor'].includes(detail.value?.item_type))
function add() {
  void travel.run(() => travel.basketWrite(detail.value!.item_id, { priority: priority.value }))
}
let generation = 0
async function load() {
  const id = ++generation
  busy.value = true
  error.value = ''
  detail.value = null
  try {
    const data = await travel.request(
      `/catalog/${encodeURIComponent(String(route.params.item_id))}?date=${date.value}`,
    )
    if (id === generation) detail.value = data
  } catch (e) {
    if (id === generation) error.value = (e as Error).message
  } finally {
    if (id === generation) busy.value = false
  }
}
watch(date, () => {
  travel.state.pageContext = {
    route: route.path,
    item_id: String(route.params.item_id),
    date: date.value,
  }
  void router.replace({ query: { ...route.query, date: date.value } })
  if (initialized) void load()
})
async function initialize() {
  await travel.ensureTrip()
  if (!route.query.date)
    date.value = travel.state.requirements?.fields.dates?.value?.start_date || localDate()
  initialized = true
  travel.state.pageContext = {
    route: route.path,
    item_id: String(route.params.item_id),
    date: date.value,
  }
  await router.replace({ query: { ...route.query, date: date.value } })
  await load()
}
void initialize().catch((e) => {
  error.value = e.message
})
</script>
<template>
  <div class="page v2-page v2-detail">
    <RouterLink class="text-link" to="/catalog">← 返回目录</RouterLink>
    <p v-if="error" class="v2-error" role="alert">
      {{ error }} <button @click="load">重试</button>
    </p>
    <p v-if="busy" role="status">正在翻阅资料…</p>
    <template v-if="detail">
      <div class="v2-detail-hero">
        <Cover
          :media="detail.media?.find((m: Json) => m.kind === 'image')"
          :title="detail.title"
          :type="detail.item_type"
        />
        <div class="v2-panel">
          <small
            >{{ TYPE_LABELS[detail.item_type] }} ·
            {{ detail.status.validation_status === 'verified' ? '已核验' : '未核验' }}</small
          >
          <h1>{{ detail.title }}</h1>
          <p>{{ detail.description || detail.summary || '介绍资料待补' }}</p>
          <label>查看日期<input v-model="date" type="date" aria-label="查看日期" /></label>
          <div class="v2-inline">
            <label class="v2-grow"
              >兴趣等级<select v-model="priority" aria-label="兴趣等级">
                <option value="must">{{ eat ? '必吃' : '必去' }}</option>
                <option value="want">{{ eat ? '想吃' : '想去' }}</option>
                <option value="backup">候补</option>
              </select></label
            ><button class="button primary" :disabled="travel.state.busy" @click="add()">
              加入素材篮
            </button>
          </div>
          <RouterLink class="text-link" to="/basket">查看旅行素材篮 →</RouterLink>
        </div>
      </div>
      <section class="v2-panel">
        <h2>{{ date }} 开放时间</h2>
        <p v-if="!detail.opening?.items?.length">该日期开放时间待补</p>
        <p v-for="rule in detail.opening?.items || []" :key="rule.rule_id">
          {{ timeOf(rule.opens_at) }} — {{ timeOf(rule.closes_at) }} ·
          {{ rule.status.validation_status === 'verified' ? '已核验' : '未核验'
          }}<small class="v2-block"
            >再入园：{{ rule.reentry === 'unknown' ? '未知' : rule.reentry }} · 预约：{{
              rule.reservation === 'unknown' ? '未知' : rule.reservation
            }}
            · 门票：{{
              rule.ticket_required === null ? '未知' : rule.ticket_required ? '需要' : '不需要'
            }}</small
          >
        </p>
        <p v-if="detail.opening?.hours_text || detail.business_hours_text">
          <small
            >营业时间原文（不代表所选日期已核实）：{{
              detail.opening?.hours_text || detail.business_hours_text
            }}</small
          >
        </p>
      </section>
      <section v-if="detail.sessions" class="v2-panel">
        <h2>{{ date }} 场次</h2>
        <p v-if="!detail.sessions.items.length" data-testid="no-sessions">
          该日期没有场次资料，最近有资料的日期：{{
            detail.sessions.nearest_known_dates.join('、') || '暂无'
          }}
        </p>
        <div
          v-for="session in detail.sessions.items.filter((s: Json) => s.business_date === date)"
          :key="session.session_id"
          class="v2-list-row"
          data-testid="dated-session"
        >
          <strong>{{ timeOf(session.starts_at) }} — {{ timeOf(session.ends_at) }}</strong
          ><span>{{ session.status.validation_status === 'verified' ? '已核验' : '未核验' }}</span
          ><small v-if="!session.ends_at">结束时间待补</small>
        </div>
      </section>
      <section v-if="detail.programs?.length" class="v2-panel">
        <h2>园内节目</h2>
        <div class="v2-link-grid">
          <RouterLink
            v-for="program in detail.programs"
            :key="program.program_id"
            :to="`/item/program:${program.program_id}?date=${date}`"
            class="v2-list-row"
            ><span>{{ program.name }}</span
            ><small>{{ program.stage_name || '舞台待补' }} →</small></RouterLink
          >
        </div>
      </section>
      <section v-if="detail.highlights?.length" class="v2-panel">
        <h2>园中看点</h2>
        <article
          v-for="highlight in detail.highlights"
          :key="highlight.highlight_id"
          class="v2-highlight"
        >
          <h3>{{ highlight.name }}</h3>
          <p>{{ highlight.description || '说明待补' }}</p>
          <small>{{
            highlight.status.validation_status === 'verified' ? '已核验' : '未核验'
          }}</small>
          <div class="v2-gallery">
            <Cover
              v-for="media in highlight.media.filter((m: Json) => m.kind === 'image')"
              :key="media.path"
              :media="media"
              :title="highlight.name"
              type="place"
            />
          </div>
        </article>
      </section>
      <section v-if="detail.supplies?.length || detail.foods?.length" class="v2-panel">
        <h2>{{ detail.item_type === 'food' ? '供应门店' : '门店美食' }}</h2>
        <div
          v-for="entry in detail.supplies || detail.foods"
          :key="entry.supply_id || entry.food_id"
          class="v2-list-row"
        >
          <RouterLink
            :to="`/item/${detail.item_type === 'food' ? 'vendor:' + entry.vendor_id : 'food:' + entry.food_id}`"
            >{{ entry.vendor_name || entry.name }} →</RouterLink
          ><small
            >{{ entry.evidence_note || entry.supply?.evidence_note || '供应依据待补' }} ·
            {{ entry.status.validation_status === 'verified' ? '已核验' : '未核验' }}</small
          >
        </div>
      </section>
      <section class="v2-panel">
        <h2>资料来源与核验</h2>
        <p>
          {{ detail.status.validation_status === 'verified' ? '已核验' : '未核验' }} ·
          {{
            detail.status.planning_status === 'reference'
              ? '参考资料'
              : detail.status.planning_status
          }}
        </p>
        <p v-if="detail.planning_note">{{ detail.planning_note }}</p>
        <ul v-if="detail.sources?.length">
          <li v-for="source in detail.sources" :key="source.source_id">
            {{ source.name }} <small>{{ source.url || source.source_id }}</small>
          </li>
        </ul>
        <p v-else>来源信息待补</p>
        <small
          >资料更新：{{ dateTime(detail.updated_at) }} · 核验时间：{{
            dateTime(detail.verified_at)
          }}</small
        >
      </section>
    </template>
  </div>
</template>
