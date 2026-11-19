<script setup lang="ts">
import { onMounted, onUnmounted, ref, shallowRef } from 'vue'
import MaintenanceWorkspace from '../components/MaintenanceWorkspace.vue'
import {
  changeSetListPath, createMaintenanceRequest, MAINTENANCE_SESSION_KEY, MaintenanceError, safeMaintenanceMessage,
  type ChangeSetSummary, type MaintenanceRequest,
} from '../maintenance'

const tokenInput = ref('')
const verifying = ref(false)
const error = ref('')
const access = shallowRef<{ request: MaintenanceRequest; entries: ChangeSetSummary[] } | null>(null)

function exit(message = '') {
  sessionStorage.removeItem(MAINTENANCE_SESSION_KEY)
  tokenInput.value = ''
  access.value = null
  error.value = message
}

async function enter(token: string) {
  if (!token || verifying.value) return
  verifying.value = true
  error.value = ''
  try {
    const request = createMaintenanceRequest(token)
    const { items } = await request<{ items: ChangeSetSummary[] }>(changeSetListPath())
    sessionStorage.setItem(MAINTENANCE_SESSION_KEY, token)
    tokenInput.value = ''
    access.value = { request, entries: items }
  } catch (failure) {
    const message = safeMaintenanceMessage(failure)
    if (failure instanceof MaintenanceError && failure.status === 401) exit(message)
    else error.value = message
  } finally {
    verifying.value = false
  }
}

let previousTitle = ''
onMounted(() => {
  previousTitle = document.title
  document.title = '资料维护'
  const token = sessionStorage.getItem(MAINTENANCE_SESSION_KEY)
  if (token) void enter(token)
})
onUnmounted(() => { document.title = previousTitle })
</script>

<template>
  <main class="catalog-maintenance">
    <header class="maintenance-header">
      <h1>资料维护</h1>
      <button v-if="access" type="button" @click="exit()">退出维护</button>
    </header>
    <MaintenanceWorkspace
      v-if="access" :request="access.request" :initial-entries="access.entries" @unauthorized="exit"
    />
    <form v-else class="maintenance-panel maintenance-login" @submit.prevent="enter(tokenInput)">
      <label for="maintenance-token">维护口令</label>
      <input id="maintenance-token" v-model="tokenInput" type="password" autocomplete="off" required :disabled="verifying" />
      <p v-if="error" class="maintenance-error" role="alert">{{ error }}</p>
      <button class="maintenance-primary" :disabled="verifying || !tokenInput">
        {{ verifying ? '验证中…' : '进入维护' }}
      </button>
    </form>
  </main>
</template>

<style src="../maintenance.css"></style>
