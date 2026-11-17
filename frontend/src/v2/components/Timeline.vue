<script setup lang="ts">
import { computed } from 'vue'
import { minuteToClock, PROGRESS_LABELS } from '../utils'
import type { Activity } from '../types'
const props = defineProps<{
  activities: Activity[]
  affected?: { activity_id: string; reason: string }[]
}>()
const rows = computed(() =>
  props.activities.filter((row) => !row.parent_activity_id).sort((a, b) => a.start - b.start),
)
const children = (id: string) =>
  props.activities.filter((row) => row.parent_activity_id === id).sort((a, b) => a.start - b.start)
const affectedLabels: Record<string, string> = {
  skipped: '已跳过，原安排受影响',
  session_time_passed: '场次时间已过',
  previous_ran_late: '受前项延误影响',
}
</script>
<template>
  <ol class="v2-timeline">
    <li
      v-for="row in rows"
      :key="row.activity_id"
      class="v2-timeline-item"
      :data-activity-kind="row.kind"
    >
      <div class="v2-timeline-time">
        <strong>{{ minuteToClock(row.start) }}</strong
        ><small>{{ minuteToClock(row.end) }}</small>
      </div>
      <article class="v2-panel v2-activity">
        <div class="v2-heading">
          <h3>
            {{ row.title
            }}<span v-if="row.kind === 'park_visit'" class="v2-muted"> · 景区游览段</span>
          </h3>
          <span class="pill">{{ row.origin === 'basket' ? '素材' : '系统补充' }}</span>
        </div>
        <p v-if="row.selected_vendor">
          选中门店：{{
            row.selected_vendor.name || row.selected_vendor.title || row.selected_vendor.vendor_id
          }}
        </p>
        <small v-if="row.entry_only">仅为节目必要进入，非完整游览目标</small
        ><span v-if="row.progress" class="v2-progress" data-testid="progress-state">{{
          PROGRESS_LABELS[row.progress.state] || row.progress.state
        }}</span>
        <p
          v-for="mark in affected?.filter((mark) => mark.activity_id === row.activity_id) || []"
          :key="mark.reason"
          class="v2-error"
        >
          {{ affectedLabels[mark.reason] || mark.reason }}
        </p>
        <slot :activity="row" />
        <ol v-if="children(row.activity_id).length" class="v2-nested-sessions">
          <li
            v-for="child in children(row.activity_id)"
            :key="child.activity_id"
            data-activity-kind="session"
          >
            <div class="v2-inline">
              <strong>{{ minuteToClock(child.start) }} — {{ minuteToClock(child.end) }}</strong
              ><span class="pill">{{ child.origin === 'basket' ? '素材' : '系统补充' }}</span>
            </div>
            <h4>{{ child.title }}</h4>
            <small>园内场次 · 包含在景区游览段中</small
            ><span v-if="child.progress" class="v2-progress" data-testid="progress-state">{{
              PROGRESS_LABELS[child.progress.state]
            }}</span>
            <p
              v-for="mark in affected?.filter((mark) => mark.activity_id === child.activity_id) ||
              []"
              :key="mark.reason"
              class="v2-error"
            >
              {{ affectedLabels[mark.reason] || mark.reason }}
            </p>
            <slot :activity="child" />
          </li>
        </ol>
      </article>
    </li>
  </ol>
</template>
