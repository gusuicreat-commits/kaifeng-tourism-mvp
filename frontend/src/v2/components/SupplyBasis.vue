<script setup lang="ts">
import { ref, useId } from 'vue'
import { ChevronDown } from 'lucide-vue-next'
import { supplyBasis, type SupplyEvidence } from '../foodDetail'

defineProps<{ evidence: SupplyEvidence[] }>()

const open = ref(false)
const sourceId = useId()
</script>

<template>
  <div class="v2-supply-basis">
    <div class="v2-supply-heading">
      <span class="v2-supply-tag">{{ supplyBasis(evidence) }}</span>
      <button type="button" class="v2-supply-toggle" :aria-expanded="open" :aria-controls="sourceId"
        @click="open = !open">
        来源 <ChevronDown :size="14" aria-hidden="true" />
      </button>
    </div>
    <div :id="sourceId">
      <div v-if="open" class="v2-supply-notes">
        <div v-for="record in evidence" :key="record.supply_id">
          <p v-if="record.planning_note">{{ record.planning_note }}</p>
          <p v-if="record.evidence_note">{{ record.evidence_note }}</p>
          <p v-if="!record.planning_note && !record.evidence_note">供应说明待补</p>
          <small>{{ record.status.validation_status === 'verified' ? '已核验' : '未核验' }}</small>
          <ul v-if="record.sources.length">
            <li v-for="source in record.sources" :key="source.source_id">
              <a v-if="source.url && /^https?:\/\//i.test(source.url)" :href="source.url"
                target="_blank" rel="noopener noreferrer">{{ source.name }}</a>
              <template v-else>{{ source.name }}</template>
            </li>
          </ul>
          <p v-else>来源信息待补</p>
        </div>
      </div>
    </div>
  </div>
</template>
