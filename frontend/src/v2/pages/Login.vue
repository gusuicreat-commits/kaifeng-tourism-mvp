<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { travel } from '../store'

type Mode = 'login' | 'register' | 'forgot'
const route = useRoute()
const router = useRouter()
const mode = computed<Mode>(() =>
  route.query.mode === 'register' || route.query.mode === 'forgot' ? route.query.mode : 'login',
)
const email = ref(typeof route.query.email === 'string' ? route.query.email : '')
const password = ref('')
const confirm = ref('')
const agreed = ref(false)
const sent = ref<'' | 'register' | 'forgot' | 'resend'>('')
const error = ref('')
const busy = ref(false)
const closed = computed(() => mode.value === 'register' && !travel.state.registrationOpen)
onMounted(() => void travel.loadAuthOptions())
watch(mode, () => {
  sent.value = ''
  error.value = ''
  password.value = confirm.value = ''
})
function back() {
  const target = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/')
    ? route.query.redirect : '/me'
  void router.replace(target)
}
function to(next: Mode) {
  void router.replace({ query: { ...route.query, mode: next === 'login' ? undefined : next } })
}
const passwordProblem = computed(() => {
  if (mode.value !== 'register' || !password.value) return ''
  if (password.value.length < 8) return '密码至少 8 位'
  if (confirm.value && confirm.value !== password.value) return '两次输入的密码不一样'
  return ''
})
async function act(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (problem) {
    error.value = problem instanceof Error ? problem.message : '操作未完成，请稍后再试'
  } finally {
    busy.value = false
  }
}
function submit() {
  const address = email.value.trim()
  if (mode.value === 'login')
    return act(async () => {
      await travel.login(address, password.value)
      back()
    })
  if (mode.value === 'register') {
    if (!agreed.value) {
      error.value = '请先阅读并勾选同意《用户协议》和《隐私政策》'
      return
    }
    if (passwordProblem.value || password.value !== confirm.value) {
      error.value = passwordProblem.value || '两次输入的密码不一样'
      return
    }
    return act(async () => {
      await travel.register(address, password.value)
      sent.value = 'register'
    })
  }
  return act(async () => {
    await travel.forgotPassword(address)
    sent.value = 'forgot'
  })
}
function resend() {
  return act(async () => {
    await travel.resendVerification(email.value.trim())
    sent.value = 'resend'
  })
}
const titles: Record<Mode, string> = { login: '登录', register: '注册账号', forgot: '找回密码' }
</script>
<template>
  <div class="page v2-page v2-account-page">
    <div class="v2-heading">
      <div><small>汴梁智游账号</small><h1>{{ titles[mode] }}</h1></div>
    </div>
    <section class="v2-panel v2-account-card">
      <p v-if="mode === 'login'" class="v2-muted">
        登录后，这台设备上试排的行程会保存到你的账号里，换设备也能接着看。
      </p>
      <p v-else-if="closed" class="v2-notice" role="status" data-testid="registration-closed">
        暂不开放注册。已有账号可以直接登录；不登录也能先逛、先试排行程。
      </p>
      <p v-else-if="mode === 'register'" class="v2-muted">
        用邮箱注册。注册后要去邮箱点一下验证链接，才能登录。
      </p>
      <p v-else class="v2-muted">输入注册用的邮箱，我们会发一封重设密码的邮件，链接 30 分钟内有效。</p>

      <div v-if="sent" class="v2-account-sent" role="status" data-testid="auth-sent">
        <template v-if="sent === 'register' || sent === 'resend'">
          <strong>验证邮件已发出</strong>
          <p>请到 {{ email.trim() }} 的邮箱里点验证链接（24 小时内有效），然后回来登录。没收到的话看看垃圾邮件，或者稍后重发。</p>
        </template>
        <template v-else>
          <strong>邮件已发出</strong>
          <p>如果 {{ email.trim() }} 注册过汴梁智游，会收到一封重设密码的邮件。</p>
        </template>
        <div class="v2-inline">
          <button class="button primary" type="button" @click="to('login')">去登录</button>
          <button v-if="sent !== 'forgot'" class="button" type="button" :disabled="busy" @click="resend">重发验证邮件</button>
        </div>
      </div>

      <form v-else-if="!closed" class="v2-account-form" novalidate @submit.prevent="submit">
        <label>邮箱
          <input v-model="email" type="email" name="email" autocomplete="email" inputmode="email" required
            maxlength="254" placeholder="name@example.com" />
        </label>
        <label v-if="mode !== 'forgot'">密码
          <input v-model="password" type="password" name="password" required minlength="8" maxlength="128"
            :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
            :placeholder="mode === 'register' ? '至少 8 位' : ''" />
        </label>
        <label v-if="mode === 'register'">再输一次密码
          <input v-model="confirm" type="password" name="confirm" required minlength="8" maxlength="128"
            autocomplete="new-password" />
        </label>
        <p v-if="passwordProblem" class="v2-account-hint">{{ passwordProblem }}</p>
        <label v-if="mode === 'register'" class="v2-account-agree">
          <input v-model="agreed" type="checkbox" name="agreed" />
          <span>我已阅读并同意
            <RouterLink to="/legal/terms" target="_blank">《用户协议》</RouterLink>和
            <RouterLink to="/legal/privacy" target="_blank">《隐私政策》</RouterLink></span>
        </label>
        <p v-if="error" class="v2-error" role="alert" data-testid="auth-error">{{ error }}</p>
        <button class="button primary" type="submit" :disabled="busy || !email.trim()">
          {{ mode === 'login' ? '登录' : mode === 'register' ? '注册' : '发送重设邮件' }}
        </button>
      </form>

      <nav class="v2-account-switch" aria-label="账号操作">
        <template v-if="mode === 'login'">
          <button v-if="travel.state.registrationOpen" type="button" @click="to('register')">没有账号？注册</button>
          <button type="button" @click="to('forgot')">忘记密码</button>
          <button type="button" :disabled="busy || !email.trim()" @click="resend">没收到验证邮件？重发</button>
        </template>
        <button v-else type="button" @click="to('login')">已有账号，去登录</button>
      </nav>
    </section>
    <p class="v2-muted v2-account-later">
      不登录也能先逛、先让小汴梁试排一趟，行程会存在这台设备上。
      <RouterLink to="/">先随便看看 →</RouterLink>
    </p>
  </div>
</template>
