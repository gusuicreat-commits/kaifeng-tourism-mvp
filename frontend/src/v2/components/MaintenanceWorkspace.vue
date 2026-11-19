<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref } from 'vue'
import MaintenanceChanges from './MaintenanceChanges.vue'
import MaintenanceDuplicate from './MaintenanceDuplicate.vue'
import MaintenanceImport from './MaintenanceImport.vue'
import {
  CHANGE_SET_PAGE_SIZE, MaintenanceError, STATUS_LABELS, changeSetListPath, changeSetPath,
  formatMaintenanceTime, objectTypeLabel, safeMaintenanceMessage,
  type ChangeSet, type ChangeSetSummary, type DuplicateGroup, type FactGap, type MaintenanceRequest,
} from '../maintenance'

const props = defineProps<{ request: MaintenanceRequest; initialEntries: ChangeSetSummary[] }>()
const emit = defineEmits<{ unauthorized: [message: string] }>()
const entries = ref(props.initialEntries)
const offset = ref(0)
const counts = ref<Record<string, number | 'unavailable'>>({})
const detail = ref<ChangeSet | null>(null)
const duplicateGroups = ref<DuplicateGroup[] | null>(null)
const gaps = ref<FactGap[] | null>(null)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const detailRegion = ref<HTMLElement | null>(null)
const formVersion = ref(0)
const rechecks = new Map<string, NonNullable<ChangeSet['gap_recheck']>>()
let mounted = true
onUnmounted(() => { mounted = false })

function showError(failure: unknown) {
  if (!mounted) return
  const message = safeMaintenanceMessage(failure)
  if (failure instanceof MaintenanceError && failure.status === 401) {
    mounted = false
    emit('unauthorized', message)
  } else {
    error.value = message
  }
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  error.value = ''
  notice.value = ''
  busy.value = true
  try {
    await action()
  } catch (failure) {
    showError(failure)
  } finally {
    busy.value = false
  }
}

async function loadCounts() {
  await Promise.all(entries.value.filter(({ change_set_id }) => typeof counts.value[change_set_id] !== 'number')
    .map(async ({ change_set_id: id }) => {
      try {
        const result = await props.request<ChangeSet>(changeSetPath(id))
        counts.value[id] = result.changes.length
      } catch (failure) {
        counts.value[id] = 'unavailable'
        showError(failure)
      }
    }))
}

async function loadEntries(pageOffset: number) {
  const { items } = await props.request<{ items: ChangeSetSummary[] }>(changeSetListPath(pageOffset))
  entries.value = items
  offset.value = pageOffset
  await loadCounts()
}

function paginate(direction: number) {
  return run(() => loadEntries(offset.value + direction * CHANGE_SET_PAGE_SIZE))
}

async function loadGaps() {
  gaps.value = (await props.request<{ items: FactGap[] }>('/fact-gaps?status=open')).items
}

async function loadDuplicates() {
  duplicateGroups.value = (await props.request<{ items: DuplicateGroup[] }>('/possible-duplicates')).items
}

async function refreshLists() {
  await Promise.all([loadGaps().catch(showError), loadDuplicates().catch(showError)])
}

function showDetail(result: ChangeSet) {
  const id = result.change_set_id
  if (result.gap_recheck) rechecks.set(id, result.gap_recheck)
  detail.value = { ...result, gap_recheck: rechecks.get(id) }
  counts.value[id] = result.changes.length
  entries.value = entries.value.map((entry) => entry.change_set_id === id ? result : entry)
}

async function focusDetail() {
  await nextTick()
  detailRegion.value?.focus()
}

function openDetail(id: string) {
  return run(async () => {
    showDetail(await props.request<ChangeSet>(changeSetPath(id)))
    await focusDetail()
  })
}

function createDraft(path: '/imports' | '/merge', init: RequestInit) {
  return run(async () => {
    const result = await props.request<ChangeSet>(path, { ...init, method: 'POST' })
    if (path === '/imports') formVersion.value++
    notice.value = path === '/imports' ? '已导入草稿，请校验并核对差异。' : '已创建合并草稿，请校验并发布。'
    showDetail(result)
    await focusDetail()
    await loadEntries(0)
  })
}

function validate() {
  const id = detail.value?.change_set_id
  if (id) return run(async () => {
    showDetail(await props.request<ChangeSet>(`${changeSetPath(id)}/validate`, { method: 'POST' }))
  })
}

function publish() {
  const id = detail.value?.change_set_id
  if (!id || !window.confirm('发布后首页与查询立即可见，并重检相关旅行的资料缺口；不会自动重新生成任何行程。')) return
  return run(async () => {
    showDetail(await props.request<ChangeSet>(`/revisions/${encodeURIComponent(id)}/publish`, { method: 'POST' }))
    await refreshLists()
  })
}

function changeCount(id: string) {
  const count = counts.value[id]
  return typeof count === 'number' ? `${count} 条` : count === 'unavailable' ? '条数未能读取' : '读取条数…'
}

onMounted(() => run(async () => { await Promise.all([loadCounts(), refreshLists()]) }))
</script>

<template>
  <p v-if="error" class="maintenance-error maintenance-banner" role="alert">{{ error }}</p>
  <p v-if="notice" class="maintenance-success maintenance-banner" role="status">{{ notice }}</p>
  <div class="maintenance-overview">
    <MaintenanceImport :key="formVersion" :busy="busy" @submit="createDraft('/imports', { body: $event })" />
    <section class="maintenance-panel" aria-labelledby="maintenance-list-title">
      <div class="maintenance-heading">
        <h2 id="maintenance-list-title">变更集</h2>
        <button type="button" :disabled="busy" @click="paginate(0)">刷新</button>
      </div>
      <p v-if="!entries.length" class="maintenance-muted">{{ offset ? '这一页没有变更集' : '暂无变更集' }}</p>
      <ul v-else class="maintenance-entry-list">
        <li v-for="entry in entries" :key="entry.change_set_id">
          <button type="button" :disabled="busy" :aria-pressed="detail?.change_set_id === entry.change_set_id"
            @click="openDetail(entry.change_set_id)">
            <strong>{{ entry.title }}</strong>
            <span class="maintenance-entry-meta">
              <span class="maintenance-status" :data-status="entry.status">{{ STATUS_LABELS[entry.status] }}</span>
              <time :datetime="entry.created_at">{{ formatMaintenanceTime(entry.created_at) }}</time>
              <span>{{ changeCount(entry.change_set_id) }}</span>
            </span>
          </button>
        </li>
      </ul>
      <div v-if="offset || entries.length === CHANGE_SET_PAGE_SIZE" class="maintenance-actions">
        <button type="button" :disabled="busy || !offset" @click="paginate(-1)">上一页</button>
        <button type="button" :disabled="busy || entries.length < CHANGE_SET_PAGE_SIZE" @click="paginate(1)">下一页</button>
      </div>
    </section>
  </div>
  <div v-if="detail" ref="detailRegion" class="maintenance-detail" tabindex="-1">
    <MaintenanceChanges :detail="detail" :busy="busy" @validate="validate" @publish="publish" />
  </div>
  <section class="maintenance-panel" aria-labelledby="maintenance-gaps-title">
    <div class="maintenance-heading">
      <h2 id="maintenance-gaps-title">待补缺口</h2>
      <button type="button" :disabled="busy" @click="run(loadGaps)">刷新</button>
    </div>
    <p v-if="gaps === null" class="maintenance-muted">{{ busy ? '读取缺口…' : '未能读取缺口' }}</p>
    <p v-else-if="!gaps.length" class="maintenance-muted">暂无待补缺口</p>
    <ul v-else class="maintenance-gaps">
      <li v-for="(gap, index) in gaps" :key="index" class="maintenance-record">
        <div class="maintenance-heading">
          <strong>{{ gap.object_name ?? gap.object_id ?? objectTypeLabel(gap.object_type) }}</strong>
          <span class="maintenance-status" :data-status="gap.requirement">{{ gap.requirement === 'blocking' ? '阻塞' : '提示' }}</span>
        </div>
        <p>{{ gap.target_date ?? '日期未指定' }} · {{ gap.field }} · {{ gap.reason }} · 影响 {{ gap.affected_trips }} 个旅行</p>
        <p class="maintenance-muted">补齐方法：导入含该对象该日期的资料并发布</p>
      </li>
    </ul>
  </section>
  <section class="maintenance-panel" aria-labelledby="maintenance-duplicates-title">
    <div class="maintenance-heading">
      <h2 id="maintenance-duplicates-title">疑似重复</h2>
      <button type="button" :disabled="busy" @click="run(loadDuplicates)">刷新</button>
    </div>
    <p v-if="duplicateGroups === null" class="maintenance-muted">{{ busy ? '读取疑似重复…' : '未能读取疑似重复' }}</p>
    <p v-else-if="!duplicateGroups.length" class="maintenance-muted">暂无疑似重复</p>
    <MaintenanceDuplicate v-for="group in duplicateGroups ?? []" :key="JSON.stringify(group.items.map((item) => item.item_id))"
      :group="group" :busy="busy"
      @merge="createDraft('/merge', { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify($event) })" />
  </section>
</template>
