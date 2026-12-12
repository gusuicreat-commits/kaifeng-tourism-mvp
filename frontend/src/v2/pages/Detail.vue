<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ArrowUpRight, MapPin, Utensils, Store } from 'lucide-vue-next'
import AddBasketButton from '../components/AddBasketButton.vue'
import { lastCatalogUrl } from '../catalogMemory'
import { basketItems } from '../basketFeedback'
import Cover from '../components/Cover.vue'
import DetailMap from '../components/DetailMap.vue'
import ParkAtlasLink from '../components/ParkAtlasLink.vue'
import { WANSUI_ITEM_ID } from '../parkAtlas'
import ParkPrograms from '../components/ParkPrograms.vue'
import SupplyBasis from '../components/SupplyBasis.vue'
import { foodPriceText, type SupplyEvidence } from '../foodDetail'
import { travel } from '../store'
import { closedLabel, dateTime, localDate, timeOf, TYPE_LABELS } from '../utils'
import type { CatalogDetail, Json, Priority } from '../types'
const route = useRoute(),
  router = useRouter(),
  detail = ref<CatalogDetail | null>(null),
  error = ref(''),
  busy = ref(false)
const date = ref(
  String(
    route.query.date || travel.state.requirements?.fields.dates?.value?.start_date || localDate(),
  ),
)
const openingDate = computed(() => detail.value?.opening?.date || date.value)
const refreshingPrograms = computed(() => busy.value && detail.value?.item_type === 'place')
const priority = ref<Priority>('want')
// Once the item is in the basket, the picker mirrors its saved level (e.g. after a long-press 必去).
watch(() => detail.value && basketItems.value.get(detail.value.item_id)?.priority, (saved) => {
  if (saved) priority.value = saved
}, { immediate: true })
const sectionLimit = 6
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
  return [...groups.values()].map(([entry, ...others]) => ({
    entry,
    evidence: [entry, ...others].map((item) => (item.supply ?? item) as SupplyEvidence),
    price: foodPriceText(entry.price_band_text),
  }))
})
let initialized = false
const eat = computed(() => detail.value?.item_type === 'food' || detail.value?.item_type === 'vendor')
const vendorPrice = computed(() => detail.value?.item_type === 'vendor'
  ? foodPriceText(detail.value.price_band_text)
  : '')
const ticketReference = computed(() => {
  if (detail.value?.item_type !== 'place') return ''
  const value = detail.value.price_band_text
  const text = typeof value === 'string' ? value.trim() : ''
  return /^(?:unknown|未知|待补|暂无资料)$/i.test(text) ? '' : text
})
const programTicketNotes = computed(() => {
  if (detail.value?.item_type !== 'program') return []
  return (detail.value.ticket_inclusions || []).map((row) => {
    const specific = Boolean(row.ticket_product_id)
    const scope = specific ? (row.ticket_product_name ? `「${row.ticket_product_name}」` : '指定票种') : '景区门票'
    const base = row.inclusion_status === 'included_in_park_ticket'
      ? `已含在${scope}中`
      : specific ? `不含在${scope}中，需另行购票` : '需另行购票'
    const note = row.evidence_note?.trim()
    return { id: row.inclusion_id, text: note ? `${base} · ${note}` : base }
  })
})
const cover = computed(() => detail.value?.media?.find((media: Json) => media.kind === 'image'))
let generation = 0
async function load() {
  const id = ++generation
  const itemId = String(route.params.item_id)
  const keepPlace = detail.value?.item_type === 'place' && detail.value?.item_id === itemId
  busy.value = true
  error.value = ''
  if (!keepPlace) detail.value = null
  try {
    const data = await travel.request<CatalogDetail>(
      `/catalog/${encodeURIComponent(itemId)}?date=${date.value}&include_program_sessions=true`,
    )
    if (id !== generation) return
    detail.value = data
    busy.value = false
    if (!keepPlace && ['#v2-program-heading', '#v2-ticket-reference'].includes(route.hash)) {
      await nextTick()
      if (id === generation) document.getElementById(route.hash.slice(1))?.scrollIntoView({ block: 'start' })
    }
  } catch (e) {
    if (id === generation) error.value = (e as Error).message
  } finally {
    if (id === generation) busy.value = false
  }
}
let unmounted = false
// 离开开始后不再写地址：目标页还在加载时，写地址会把这次离开取消掉、或把日期写到目标页的地址上。
let leaving = false
onBeforeRouteLeave(() => { leaving = true })
// 离开没成功（被取消）就照常写地址。
const stopWatchingNavigation = router.afterEach((_to, _from, failure) => { if (failure) leaving = false })
onBeforeUnmount(() => { generation++; unmounted = true; stopWatchingNavigation() })
function rememberDate() {
  if (leaving) return Promise.resolve()
  travel.state.pageContext = {
    route: route.path,
    item_id: String(route.params.item_id),
    date: date.value,
  }
  return router.replace({ query: { ...route.query, date: date.value }, hash: route.hash })
}
watch(date, () => {
  showAllFood.value = false
  void rememberDate()
  if (initialized) void load()
})
async function initialize() {
  await travel.ensureTrip()
  if (unmounted) return
  if (!route.query.date)
    date.value = travel.state.requirements?.fields.dates?.value?.start_date || localDate()
  initialized = true
  await rememberDate()
  await load()
}
void initialize().catch((e) => {
  error.value = e.message
})
</script>
<template>
  <div class="page v2-page v2-detail">
    <RouterLink class="text-link" :to="lastCatalogUrl()">← 返回目录</RouterLink>
    <p v-if="error && !detail" class="v2-error" role="alert">
      {{ error }} <button @click="load()">重试</button>
    </p>
    <p v-if="busy && !detail" role="status">正在翻阅资料…</p>
    <template v-if="detail">
      <div class="v2-detail-hero">
        <div class="v2-detail-art">
          <Cover
            :media="cover"
            :title="detail.title"
            :type="detail.item_type"
            prefer-media
          />
        </div>
        <div class="v2-panel">
          <small
            >{{ TYPE_LABELS[detail.item_type] }} ·
            {{ detail.status.validation_status === 'verified' ? '资料已核实' : '资料待核实' }}</small
          >
          <h1>{{ detail.title }}</h1>
          <RouterLink v-if="detail.park" class="text-link"
            :to="{ path: `/item/${detail.park.item_id}`, query: { date }, hash: '#v2-program-heading' }"
          >所属景区：{{ detail.park.title }} <ArrowUpRight :size="15" aria-hidden="true" /></RouterLink>
          <p>{{ detail.description || detail.summary || '还没有收录介绍' }}</p>
          <p v-if="vendorPrice" class="v2-food-fact">{{ vendorPrice }}</p>
          <dl v-if="programTicketNotes.length" id="v2-program-ticket-inclusion" class="v2-ticket-reference" data-testid="program-ticket-inclusion">
            <dt>观演收费</dt>
            <dd v-for="entry in programTicketNotes" :key="entry.id">{{ entry.text }}</dd>
          </dl>
          <dl v-if="ticketReference || detail.dated_ticket_notes?.length" id="v2-ticket-reference" class="v2-ticket-reference">
            <dt>{{ detail.dated_ticket_notes?.length ? '当日票价参考' : '门票参考' }}</dt>
            <dd v-for="note in detail.dated_ticket_notes?.length ? detail.dated_ticket_notes : [ticketReference]" :key="note">{{ note }}</dd>
          </dl>
          <label>查看日期<input v-model="date" type="date" aria-label="查看日期" /></label>
          <div class="v2-inline">
            <label class="v2-grow"
              >兴趣等级<select v-model="priority" aria-label="兴趣等级">
                <option value="must">{{ eat ? '必吃' : '必去' }}</option>
                <option value="want">{{ eat ? '想吃' : '想去' }}</option>
                <option value="backup">候补</option>
              </select></label
            ><AddBasketButton class="primary" :item-id="detail.item_id" :priority="priority" :media="cover" />
          </div>
          <small v-if="detail.item_type === 'food'" class="v2-block v2-muted">
            「加入素材篮」由系统挑顺路的店；点下面某家店的「去这家吃」，这道菜和这家店会一起放进素材篮，排行程时就在这家吃这道菜；点了几家，通常只在其中最合适的一家吃，其余作备选（几顿饭都要用到时也可能都去）；设成必吃的店都会去。
          </small>
          <RouterLink class="text-link" to="/basket">查看旅行素材篮 →</RouterLink>
        </div>
      </div>
      <ParkAtlasLink v-if="detail.item_id === WANSUI_ITEM_ID" from="detail" />
      <DetailMap v-if="detail.item_type === 'place' || detail.item_type === 'vendor'"
        :key="detail.item_id" :name="detail.title"
        :coordinates="detail.item_type === 'place' ? detail : detail.place" />
      <section v-if="eat" class="v2-detail-section" aria-labelledby="v2-food-heading">
        <h2 id="v2-food-heading">{{ detail.item_type === 'food' ? '哪里能吃到' : '招牌菜' }}</h2>
        <p v-if="!foodEntries.length" class="v2-muted">{{ detail.item_type === 'food' ? '还没有收录供应这道菜的门店' : '还没有收录这家店供应的菜品' }}</p>
        <div id="v2-food-list">
          <article
            v-for="{ entry, evidence, price } in foodEntries.slice(0, showAllFood ? undefined : sectionLimit)"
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
              <p v-if="!entry.opening?.items?.length" class="v2-food-fact">营业时间待补</p>
              <p v-for="rule in entry.opening?.items || []" :key="rule.rule_id" class="v2-food-fact">
                <template v-if="rule.closed">{{ closedLabel(rule, entry.opening?.items, '停业') }}</template>
                <template v-else-if="rule.opens_at && rule.closes_at">
                  {{ timeOf(rule.opens_at) }}–{{ timeOf(rule.closes_at) }}{{ rule.closes_at.slice(0, 10) > date ? '（次日）' : '' }}
                </template>
                <template v-else>营业时间待核实</template>
                <template v-if="rule.basis === 'regular'"> · 常规时间，出发前请核实</template>
                <template v-else> · 当天的营业时间{{ rule.status.validation_status === 'verified' ? '已核实' : '待核实' }}</template>
              </p>
              <p v-if="price" class="v2-food-fact">{{ price }}</p>
            </template>
            <p v-else-if="entry.description" class="v2-muted">{{ entry.description }}</p>
            <SupplyBasis :evidence="evidence" />
            <div class="v2-inline v2-food-actions">
              <AddBasketButton v-if="detail.item_type === 'food'" class="primary" label="去这家吃"
                :item-id="`vendor:${entry.vendor_id}`" :with-item-id="detail.item_id" :priority="priority" />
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
        <h2>{{ openingDate }} 开放时间</h2>
        <p v-if="!detail.opening?.items?.length">该日期开放时间待补</p>
        <p v-for="rule in detail.opening?.items || []" :key="rule.rule_id">
          <template v-if="rule.closed">{{ closedLabel(rule, detail.opening?.items, '闭馆 / 停业') }}</template>
          <template v-else-if="rule.opens_at && rule.closes_at">
            {{ timeOf(rule.opens_at) }} — {{ timeOf(rule.closes_at) }}{{ rule.closes_at.slice(0, 10) > openingDate ? '（次日）' : '' }}
          </template>
          <template v-else>开放时段待核实</template>
          · {{ rule.basis === 'regular' ? rule.planning_note : rule.status.validation_status === 'verified' ? '已核实' : '待核实' }}
          <small class="v2-block"
            >再入园：{{ rule.reentry === 'allowed' ? '可以' : rule.reentry === 'not_allowed' ? '不可以' : '未知' }} · 预约：{{
              rule.reservation === 'required' ? '需要' : rule.reservation === 'not_required' ? '不需要' : '未知'
            }}
            · 门票：{{
              rule.ticket_required === null ? '未知' : rule.ticket_required ? '需要' : '不需要'
            }}</small
          >
        </p>
        <p v-if="detail.opening?.hours_text || detail.business_hours_text">
          <small
            >{{ detail.opening?.items?.length ? '一般营业时间' : '只有一般的营业时间，没有这一天的确切安排' }}。{{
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
          <template v-if="session.business_status === 'cancelled' && !session.starts_at">
            <strong>当日停演</strong>
          </template>
          <template v-else>
            <strong>{{ timeOf(session.starts_at) }}<template v-if="session.ends_at"> — {{ timeOf(session.ends_at) }}</template></strong
            ><span>{{ session.schedule_basis === 'regular' ? '常规场次' : session.status?.validation_status === 'verified' ? '已核实' : '待核实' }}</span
            ><small v-if="session.schedule_note" data-testid="regular-show-note">{{ session.schedule_note }}</small
            ><small v-else-if="!session.ends_at">结束时间待补</small>
          </template>
        </div>
      </section>
      <section v-if="detail.item_type === 'place' && (refreshingPrograms || error)"
        class="v2-detail-section" aria-labelledby="v2-program-heading">
        <h2 id="v2-program-heading">园内节目</h2>
        <p v-if="refreshingPrograms" class="v2-muted" role="status">正在查询 {{ date }} 的节目场次…</p>
        <p v-else class="v2-error" role="alert">{{ error }} <button @click="load()">重试</button></p>
      </section>
      <ParkPrograms v-else-if="detail.programs?.length" :programs="detail.programs" :date="date"
        :priority="priority" />
      <section v-else-if="detail.item_type === 'place'" class="v2-detail-section" aria-labelledby="v2-program-heading">
        <h2 id="v2-program-heading">园内节目</h2>
        <p class="v2-muted">暂无园内节目资料。</p>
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
            highlight.status.validation_status === 'verified' ? '已核实' : '待核实'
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
      <section class="v2-panel" aria-labelledby="v2-detail-sources">
        <h2 id="v2-detail-sources">资料来源</h2>
        <p>
          {{ detail.status.validation_status === 'verified' ? '已核实' : '待核实' }} ·
          {{
            detail.status.planning_status === 'reference'
              ? '参考资料'
              : '目录资料'
          }}
        </p>
        <template v-if="eat">
          <p>营业时间与菜品供应请在出发前向门店核实。人均价格仅供参考，实际费用以店内菜单和点单为准。</p>
          <details v-if="detail.planning_note">
            <summary>查看原始资料说明</summary>
            <p>{{ detail.planning_note }}</p>
          </details>
        </template>
        <p v-else-if="detail.planning_note">{{ detail.planning_note }}</p>
        <ul v-if="detail.sources?.length">
          <li v-for="source in detail.sources" :key="source.source_id">
            {{ source.name }} <small v-if="source.url">{{ source.url }}</small>
          </li>
        </ul>
        <p v-else>来源信息待补</p>
        <small
          >资料更新：{{ dateTime(detail.updated_at) }} · 核实时间：{{
            dateTime(detail.verified_at)
          }}</small
        >
      </section>
    </template>
  </div>
</template>

<style scoped>
.v2-ticket-reference { color: var(--ink-soft); font-size: 14px; scroll-margin-top: 84px; }
.v2-ticket-reference dt { color: var(--ink); font-weight: 600; }
.v2-ticket-reference dd { margin-inline-start: 0; white-space: pre-line; }
</style>
