<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import ParkProgramRow from './ParkProgramRow.vue'
import type { ParkProgram, Priority } from '../types'

const props = defineProps<{ programs: ParkProgram[]; date: string; priority: Priority }>()
// 从万岁山立体导览点“看园内节目”时带 ?program=景观名，预先筛出名字里带它的节目。
const route = useRoute()
const query = ref(typeof route.query.program === 'string' ? route.query.program : '')
const showAll = ref(false)
const showUnscheduled = ref(false)
const showAllUnscheduled = ref(false)
const limit = 6
const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  return props.programs.filter((program) => [program.name, program.stage_name, ...program.sessions.map((session) => session.stage_name)]
    .some((value) => value?.toLowerCase().includes(term)))
})
const scheduled = computed(() => matches.value.filter((program) => program.sessions.length))
const unscheduled = computed(() => matches.value.filter((program) => !program.sessions.length))

watch(query, () => {
  showAll.value = false
  showAllUnscheduled.value = false
})
</script>

<template>
  <section class="v2-detail-section" aria-labelledby="v2-program-heading">
    <h2 id="v2-program-heading">园内节目</h2>
    <p class="v2-muted">{{ date }} · 场次以现场公告为准</p>
    <label class="v2-program-search">筛选园内节目<input v-model="query" type="search" placeholder="节目或舞台名称" /></label>
    <p v-if="!matches.length">没有匹配的节目</p>
    <div id="v2-program-list">
      <ParkProgramRow v-for="program in scheduled.slice(0, showAll ? undefined : limit)"
        :key="program.item_id" :program="program" :date="date" :priority="priority" />
    </div>
    <button v-if="scheduled.length > limit" type="button" class="button v2-section-toggle"
      aria-controls="v2-program-list" :aria-expanded="showAll" @click="showAll = !showAll"
    >{{ showAll ? '收起' : `展开全部 ${scheduled.length} 项` }}</button>
    <button v-if="unscheduled.length" type="button" class="button v2-section-toggle"
      aria-controls="v2-program-unscheduled" :aria-expanded="showUnscheduled" @click="showUnscheduled = !showUnscheduled"
    >该日暂无场次（{{ unscheduled.length }} 项）</button>
    <div v-if="showUnscheduled && unscheduled.length" id="v2-program-unscheduled">
      <p class="v2-muted">所选日期没有这些节目的场次资料，暂时无法从这里加入素材篮。</p>
      <ParkProgramRow v-for="program in unscheduled.slice(0, showAllUnscheduled ? undefined : limit)"
        :key="program.item_id" :program="program" :date="date" :priority="priority" />
      <button v-if="unscheduled.length > limit" type="button" class="button v2-section-toggle"
        :aria-expanded="showAllUnscheduled" @click="showAllUnscheduled = !showAllUnscheduled"
      >{{ showAllUnscheduled ? '收起无场次节目' : `展开剩余 ${unscheduled.length - limit} 项` }}</button>
    </div>
  </section>
</template>
