<script setup lang="ts">
import { computed } from 'vue'
import OvernightRow from './OvernightRow.vue'
import { travel } from '../store'
import type { CatalogItem } from '../types'
const props = defineProps<{
  days: string[]
  places: CatalogItem[]
  datesSaved: boolean
  datesActionable?: boolean
  ensureDatesSaved?: () => Promise<boolean>
  adultCount?: number | null
}>()
const actionable = computed(() => props.datesActionable ?? props.datesSaved)
</script>
<template>
  <section v-if="days.length > 1" id="overnights" class="v2-panel v2-field-card" tabindex="-1" data-testid="lodging-card">
    <p v-if="!actionable" class="v2-notice">请先保存旅行日期，再填写住宿。</p>
    <OvernightRow v-for="night in days.slice(0, -1)" :key="night" :night="night" :places="places"
      :dates-saved="datesSaved" :dates-actionable="actionable" :ensure-dates-saved="ensureDatesSaved" :adult-count="adultCount"
      :choice="travel.state.trip?.overnights?.find((row) => row.night_date === night)" />
  </section>
</template>
