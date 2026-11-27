<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { travel } from '../store'

const route = useRoute()
const purpose = computed(() => (route.path.endsWith('reset-password') ? 'reset' : 'verify'))
const token = ref('')
const status = ref<'idle' | 'working' | 'done' | 'failed'>('idle')
const error = ref('')
const password = ref('')
const confirm = ref('')

onMounted(() => {
  // 令牌放在 # 后面，不会进服务器日志；读出来后马上从地址栏抹掉。
  token.value = new URLSearchParams(window.location.hash.slice(1)).get('token') || ''
  if (window.location.hash) history.replaceState(history.state, '', window.location.pathname)
  if (!token.value) {
    status.value = 'failed'
    error.value = '链接不完整，请从邮件里重新打开，或重新申请'
  } else if (purpose.value === 'verify') void run(() => travel.verifyEmail(token.value))
})
async function run(action: () => Promise<void>) {
  status.value = 'working'
  error.value = ''
  try {
    await action()
    status.value = 'done'
  } catch (problem) {
    status.value = purpose.value === 'reset' && problem instanceof Error && !/链接/.test(problem.message) ? 'idle' : 'failed'
    error.value = problem instanceof Error ? problem.message : '操作未完成，请稍后再试'
  }
}
function reset() {
  if (password.value.length < 8) return (error.value = '密码至少 8 位')
  if (password.value !== confirm.value) return (error.value = '两次输入的密码不一样')
  void run(() => travel.resetPassword(token.value, password.value))
}
</script>
<template>
  <div class="page v2-page v2-account-page">
    <div class="v2-heading">
      <div><small>汴梁游记账号</small><h1>{{ purpose === 'verify' ? '验证邮箱' : '设置新密码' }}</h1></div>
    </div>
    <section class="v2-panel v2-account-card" aria-live="polite">
      <template v-if="status === 'done'">
        <strong data-testid="auth-link-done">{{ purpose === 'verify' ? '邮箱已验证' : '新密码已设置' }}</strong>
        <p>{{ purpose === 'verify' ? '现在可以登录了。' : '其他设备上的登录已经全部退出，请用新密码重新登录。' }}</p>
        <RouterLink class="button primary" to="/login">去登录</RouterLink>
      </template>
      <template v-else-if="status === 'failed'">
        <p class="v2-error" role="alert">{{ error }}</p>
        <RouterLink class="button" :to="purpose === 'verify' ? '/login' : '/login?mode=forgot'">
          {{ purpose === 'verify' ? '去登录页重发验证邮件' : '重新申请重设邮件' }}
        </RouterLink>
      </template>
      <p v-else-if="purpose === 'verify'">正在验证……</p>
      <form v-else class="v2-account-form" novalidate @submit.prevent="reset">
        <label>新密码
          <input v-model="password" type="password" autocomplete="new-password" minlength="8" maxlength="128"
            placeholder="至少 8 位" required />
        </label>
        <label>再输一次
          <input v-model="confirm" type="password" autocomplete="new-password" minlength="8" maxlength="128" required />
        </label>
        <p v-if="error" class="v2-error" role="alert">{{ error }}</p>
        <button class="button primary" type="submit" :disabled="status === 'working'">设置新密码</button>
      </form>
    </section>
  </div>
</template>
