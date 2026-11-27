<script setup lang="ts">
import type { Json } from '../types'

defineProps<{ meal: Json; label: string; question?: boolean }>()
</script>

<template>
  <label>
    {{ question ? '用餐窗口开始' : '窗口开始' }}<input v-model="meal.window.start" type="time"
      :aria-label="question ? undefined : `${label}开始`" :required="question" />
  </label>
  <label>
    {{ question ? '用餐窗口结束' : '窗口结束' }}<input v-model="meal.window.end" type="time"
      :aria-label="question ? undefined : `${label}结束`" :required="question" />
  </label>
  <label>
    {{ question ? '用餐分钟' : '停留分钟' }}<input v-model.number="meal.stay_min" type="number" min="1"
      :aria-label="question ? undefined : `${label}停留分钟`" :required="question" />
  </label>
  <label class="v2-check" title="打开后这顿饭必须安排；放不下时会说明冲突，由你决定放宽哪一项">
    <input v-model="meal.required" type="checkbox" :aria-label="`${label}一定要吃`" data-testid="meal-required" />
    这顿一定要吃
  </label>
</template>
