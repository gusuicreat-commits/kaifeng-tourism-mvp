<script setup lang="ts">
import { computed } from 'vue'
import {
  changeSetActions, formatFactValue, formatMaintenanceTime, issueDescription, objectTypeLabel, OPERATION_LABELS, STATUS_LABELS,
  type Change, type ChangeSet, type Issue,
} from '../maintenance'

const props = defineProps<{ detail: ChangeSet; busy: boolean }>()
defineEmits<{ validate: []; publish: [] }>()

const groups = computed(() => {
  const grouped = new Map<string, Change[]>()
  for (const change of props.detail.changes) {
    const group = grouped.get(change.object_type) ?? []
    group.push(change)
    grouped.set(change.object_type, group)
  }
  return grouped
})
const changesById = computed(() => new Map(props.detail.changes.map((change) => [change.change_id, change])))
const actions = computed(() => changeSetActions(props.detail.status, props.detail.errors.length))

function issueTarget(issue: Issue) {
  const change = changesById.value.get(issue.change_id)
  return change ? `${objectTypeLabel(change.object_type)} · ${change.object_id || '无编号'}` : '变更记录'
}
</script>

<template>
  <section class="maintenance-panel" aria-labelledby="maintenance-detail-title">
    <div class="maintenance-heading">
      <h2 id="maintenance-detail-title">{{ detail.title }}</h2>
      <span class="maintenance-status" :data-status="detail.status">{{ STATUS_LABELS[detail.status] }}</span>
    </div>
    <p v-if="detail.source_note" class="maintenance-source">来源说明 · {{ detail.source_note }}</p>
    <p v-if="detail.published_at">发布于 <time :datetime="detail.published_at">{{ formatMaintenanceTime(detail.published_at) }}</time></p>
    <p v-if="detail.gap_recheck" class="maintenance-success" role="status">
      重检缺口 {{ detail.gap_recheck.checked }} 个：补齐 {{ detail.gap_recheck.resolved }}、仍待补
      {{ detail.gap_recheck.checked - detail.gap_recheck.resolved }}、已不适用 0
    </p>
    <p class="maintenance-totals">错误 {{ detail.errors.length }} / 提醒 {{ detail.warnings.length }}</p>
    <ul v-if="detail.errors.length" class="maintenance-issues maintenance-error" aria-label="错误">
      <li v-for="(issue, index) in detail.errors" :key="index">
        <a :href="`#maintenance-change-${issue.change_id}`">{{ issueTarget(issue) }}</a>
        · {{ issueDescription(issue) }}
      </li>
    </ul>
    <ul v-if="detail.warnings.length" class="maintenance-issues" aria-label="提醒">
      <li v-for="(issue, index) in detail.warnings" :key="index">
        <a :href="`#maintenance-change-${issue.change_id}`">{{ issueTarget(issue) }}</a>
        · {{ issueDescription(issue) }}
      </li>
    </ul>
    <div class="maintenance-actions maintenance-review-actions">
      <button v-if="actions.canValidate" type="button" :disabled="busy" @click="$emit('validate')">校验</button>
      <button v-if="actions.canPublish" class="maintenance-primary" type="button" :disabled="busy" @click="$emit('publish')">
        发布
      </button>
      <p v-if="detail.errors.length && actions.canValidate" class="maintenance-error">请修正文件后重新导入</p>
    </div>
    <div v-for="[kind, changes] in groups" :key="kind" class="maintenance-change-group">
      <h3>{{ objectTypeLabel(kind) }}</h3>
      <article v-for="change in changes" :id="`maintenance-change-${change.change_id}`" :key="change.change_id"
        class="maintenance-record" tabindex="-1">
        <h4>{{ OPERATION_LABELS[change.operation] }} · {{ change.object_id || '无编号' }}</h4>
        <p v-if="!Object.keys(change.diff).length" class="maintenance-muted">没有字段差异</p>
        <dl v-else class="maintenance-diff">
          <div v-for="(values, field) in change.diff" :key="field" class="maintenance-diff-row">
            <dt>{{ field }}</dt>
            <dd>
              <span class="maintenance-before" aria-label="原值">{{ formatFactValue(values.before) }}</span>
              <span aria-hidden="true">→</span>
              <span class="maintenance-after" aria-label="新值">{{ formatFactValue(values.after) }}</span>
            </dd>
          </div>
        </dl>
      </article>
    </div>
  </section>
</template>
