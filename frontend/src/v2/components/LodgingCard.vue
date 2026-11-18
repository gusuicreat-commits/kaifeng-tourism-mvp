<script setup lang="ts">
import OvernightRow from './OvernightRow.vue'
import { travel } from '../store'
import type { CatalogItem } from '../types'
defineProps<{ days: string[]; places: CatalogItem[]; datesSaved: boolean; adultCount?: number | null }>()
</script>
<template>
  <section v-if="days.length > 1" id="overnights" class="v2-panel v2-field-card" tabindex="-1" data-testid="lodging-card">
    <h2>住宿</h2>
    <p>可以留空，生成方案时会查询酒店并安排落脚点。已选或已订的住宿会保留。</p>
    <p v-if="!datesSaved" class="v2-notice">请先保存旅行日期，再填写住宿。</p>
    <OvernightRow v-for="night in days.slice(0, -1)" :key="night" :night="night" :places="places"
      :dates-saved="datesSaved" :adult-count="adultCount"
      :choice="travel.state.trip?.overnights?.find((row) => row.night_date === night)" />
  </section>
</template>
