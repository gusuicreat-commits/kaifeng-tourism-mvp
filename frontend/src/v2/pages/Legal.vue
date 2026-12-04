<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { LEGAL_DOCS } from '../legal'
const route = useRoute()
const doc = computed(() => LEGAL_DOCS[route.params.doc === 'privacy' ? 'privacy' : 'terms'])
</script>
<template>
  <article class="page v2-page v2-narrow v2-legal">
    <div class="v2-heading">
      <div><small>汴梁智游</small><h1>{{ doc.title }}</h1></div>
    </div>
    <p class="v2-muted">版本 {{ doc.version }}</p>
    <section v-for="(section, index) in doc.sections" :key="index" class="v2-legal-section">
      <h2 v-if="section.heading">{{ section.heading }}</h2>
      <p v-for="text in section.paragraphs" :key="text">{{ text }}</p>
      <div v-if="section.table" class="v2-legal-table">
        <table>
          <thead><tr><th v-for="cell in section.table.head" :key="cell" scope="col">{{ cell }}</th></tr></thead>
          <tbody><tr v-for="row in section.table.rows" :key="row[0]"><td v-for="cell in row" :key="cell">{{ cell }}</td></tr></tbody>
        </table>
      </div>
      <ol v-if="section.list && !section.heading"><li v-for="text in section.list" :key="text">{{ text }}</li></ol>
      <ul v-else-if="section.list"><li v-for="text in section.list" :key="text">{{ text }}</li></ul>
    </section>
    <p class="v2-legal-links">
      <RouterLink to="/legal/terms">用户协议</RouterLink> · <RouterLink to="/legal/privacy">隐私政策</RouterLink>
    </p>
  </article>
</template>
