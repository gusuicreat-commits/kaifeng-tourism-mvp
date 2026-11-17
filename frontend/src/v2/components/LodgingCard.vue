<script setup lang="ts">
import OvernightRow from './OvernightRow.vue'
import { travel } from '../store'
import type { CatalogItem } from '../types'
defineProps<{ days: string[]; places: CatalogItem[]; datesSaved: boolean; adultCount?: number | null }>()
</script>
<template>
  <section v-if="days.length > 1" id="overnights" class="v2-panel v2-field-card" tabindex="-1" data-testid="lodging-card">
    <h2>住宿</h2>
    <p>每晚选择一个落脚点，用于前后两天的行程衔接。</p>
    <p v-if="!datesSaved" class="v2-notice">请先保存旅行日期，再填写住宿。</p>
    <OvernightRow v-for="night in days.slice(0, -1)" :key="night" :night="night" :places="places"
      :dates-saved="datesSaved" :adult-count="adultCount"
      :choice="travel.state.trip?.overnights?.find((row) => row.night_date === night)" />
  </section>
</template>
