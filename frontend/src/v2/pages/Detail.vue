<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowUpRight, Drama, MapPin, Utensils, Store } from 'lucide-vue-next'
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
const sectionLimit = 6
const showAllPrograms = ref(false)
const showAllFood = ref(false)
const foodEntries = computed(() => {
  const entries: Json[] = detail.value?.supplies || detail.value?.foods || []
  const groups = new Map<string, Json[]>()
  for (const entry of entries) {
    const key = entry.vendor_id || entry.food_id
    const group = groups.get(key)
    if (group) group.push(entry)
    else groups.set(key, [entry])
  }
  return [...groups.values()].map(([entry, ...others]) => ({ entry, evidence: [entry, ...others] }))
})
let initialized = false
const eat = computed(() => ['food', 'vendor'].includes(detail.value?.item_type))
function add(itemId: string) {
  void travel.run(() => travel.basketWrite(itemId, { priority: priority.value }))
}
function priceText(value?: string | null) {
  const text = value?.trim()
  return text && !['unknown', '未知', '待补', '暂无资料'].includes(text.toLowerCase()) ? text : ''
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
  showAllPrograms.value = false
  showAllFood.value = false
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
        <div class="v2-detail-art">
          <Cover
            :media="detail.media?.find((m: Json) => m.kind === 'image')"
            :title="detail.title"
            :type="detail.item_type"
          />
        </div>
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
            ><button class="button primary" :disabled="travel.state.busy" @click="add(detail.item_id)">
              加入素材篮
            </button>
          </div>
          <small v-if="detail.item_type === 'food'" class="v2-block v2-muted">
            加入素材篮会收藏这道菜，由系统规划顺路门店；「去这家吃」会收藏指定门店。
          </small>
          <RouterLink class="text-link" to="/basket">查看旅行素材篮 →</RouterLink>
        </div>
      </div>
      <section v-if="eat" class="v2-detail-section" aria-labelledby="v2-food-heading">
        <h2 id="v2-food-heading">{{ detail.item_type === 'food' ? '哪里能吃到' : '招牌菜' }}</h2>
        <p v-if="!foodEntries.length" class="v2-muted">{{ detail.item_type === 'food' ? '供应门店资料待补' : '供餐资料待补' }}</p>
        <div id="v2-food-list">
          <article
            v-for="{ entry, evidence } in foodEntries.slice(0, showAllFood ? undefined : sectionLimit)"
            :key="entry.vendor_id || entry.food_id"
            class="v2-related-card v2-food-related-card"
          >
            <small class="v2-related-kicker">
              <component :is="detail.item_type === 'food' ? Store : Utensils" :size="15" aria-hidden="true" />
              {{ detail.item_type === 'food' ? '门店' : '美食' }}
            </small>
            <h3>{{ entry.vendor_name || entry.name }}</h3>
            <template v-if="detail.item_type === 'food'">
              <p class="v2-related-meta"><MapPin :size="14" aria-hidden="true" />{{ entry.address || '地址待补' }}</p>
              <p v-if="!entry.opening?.items?.length">营业时间待补</p>
              <p v-for="rule in entry.opening?.items || []" :key="rule.rule_id">
                {{ rule.basis === 'regular' ? '常规营业时间' : '当日营业时间' }}：
                <template v-if="rule.closed">停业</template>
                <template v-else-if="rule.opens_at && rule.closes_at">
                  {{ timeOf(rule.opens_at) }}–{{ timeOf(rule.closes_at) }}{{ rule.closes_at.slice(0, 10) > date ? '（次日）' : '' }}
                </template>
                <template v-else>待核实</template>
                <small v-if="rule.basis === 'regular'" class="v2-block v2-muted">{{ rule.planning_note }}</small>
              </p>
              <p v-if="priceText(entry.price_band_text)">价格参考：{{ priceText(entry.price_band_text) }}</p>
              <small v-for="record in evidence" :key="record.supply_id" class="v2-block v2-muted">
                供应依据：{{ record.planning_note || record.evidence_note || '待补' }} ·
                {{ record.status.validation_status === 'verified' ? '已核验' : '未核验' }}
                <template v-if="record.planning_note && record.evidence_note"> · {{ record.evidence_note }}</template>
              </small>
            </template>
            <template v-else>
              <p v-if="entry.description" class="v2-muted">{{ entry.description }}</p>
              <small class="v2-block v2-muted">{{ entry.supply.evidence_note || '供应依据待补' }} ·
                {{ entry.status.validation_status === 'verified' ? '已核验' : '未核验' }}</small>
            </template>
            <div class="v2-inline v2-food-actions">
              <button v-if="detail.item_type === 'food'" class="button primary" :disabled="travel.state.busy"
                @click="add(`vendor:${entry.vendor_id}`)">去这家吃</button>
              <RouterLink class="button" :to="{
                path: `/item/${detail.item_type === 'food' ? 'vendor:' + entry.vendor_id : 'food:' + entry.food_id}`,
                query: { date },
              }">{{ detail.item_type === 'food' ? '门店详情' : '美食详情' }} <ArrowUpRight :size="15" aria-hidden="true" /></RouterLink>
            </div>
          </article>
        </div>
        <button
          v-if="foodEntries.length > sectionLimit"
          type="button"
          class="button v2-section-toggle"
          aria-controls="v2-food-list"
          :aria-expanded="showAllFood"
          @click="showAllFood = !showAllFood"
        >{{ showAllFood ? '收起' : `展开全部 ${foodEntries.length} 项` }}</button>
      </section>
      <section v-if="detail.item_type !== 'food'" class="v2-panel">
        <h2>{{ date }} 开放时间</h2>
        <p v-if="!detail.opening?.items?.length">该日期开放时间待补</p>
        <p v-for="rule in detail.opening?.items || []" :key="rule.rule_id">
          <template v-if="rule.closed">闭馆 / 停业</template>
          <template v-else-if="rule.opens_at && rule.closes_at">
            {{ timeOf(rule.opens_at) }} — {{ timeOf(rule.closes_at) }}{{ rule.closes_at.slice(0, 10) > date ? '（次日）' : '' }}
          </template>
          <template v-else>开放时段待核实</template>
          · {{ rule.basis === 'regular' ? rule.planning_note : rule.status.validation_status === 'verified' ? '已核验' : '未核验' }}
          <small class="v2-block"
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
      <section v-if="detail.programs?.length" class="v2-detail-section" aria-labelledby="v2-program-heading">
        <h2 id="v2-program-heading">园内节目</h2>
        <div id="v2-program-list">
          <article
            v-for="program in detail.programs.slice(0, showAllPrograms ? undefined : sectionLimit)"
            :key="program.program_id"
            class="v2-related-card"
          >
            <small class="v2-related-kicker"><Drama :size="15" aria-hidden="true" /> 园内节目</small>
            <h3>{{ program.name }}</h3>
            <p class="v2-related-meta"><MapPin :size="14" aria-hidden="true" /> {{ program.stage_name || '舞台待补' }}</p>
            <p v-if="program.schedule_text" class="v2-muted">场次原文（仅供参考）：{{ program.schedule_text }}</p>
            <RouterLink
              class="button"
              :to="`/item/program:${program.program_id}?date=${date}`"
              :aria-label="`${program.name} ${program.stage_name || '舞台待补'} →`"
            >查看并加入素材篮 <ArrowUpRight :size="15" aria-hidden="true" /></RouterLink>
            <p v-if="program.description" class="v2-muted">{{ program.description }}</p>
          </article>
        </div>
        <button
          v-if="detail.programs.length > sectionLimit"
          type="button"
          class="button v2-section-toggle"
          aria-controls="v2-program-list"
          :aria-expanded="showAllPrograms"
          @click="showAllPrograms = !showAllPrograms"
        >{{ showAllPrograms ? '收起' : `展开全部 ${detail.programs.length} 项` }}</button>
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
              :use-fallback="false"
            />
          </div>
        </article>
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
