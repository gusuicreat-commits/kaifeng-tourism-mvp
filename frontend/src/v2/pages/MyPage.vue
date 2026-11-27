<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { travel, type TripSummary } from '../store'

const router = useRouter()
const trips = ref<TripSummary[] | null>(null)
const listError = ref('')
const passwordOpen = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const passwordMessage = ref('')
const passwordError = ref('')

const STATUS: Record<string, string> = {
  draft: '草稿',
  confirmed: '已确认',
  in_progress: '旅行中',
  finished: '已结束',
}
const groups = computed(() => {
  const rows = trips.value || []
  return [
    { key: 'active', title: '已确认的行程', rows: rows.filter((trip) => ['confirmed', 'in_progress'].includes(trip.lifecycle)) },
    { key: 'draft', title: '草稿', rows: rows.filter((trip) => trip.lifecycle === 'draft') },
    { key: 'finished', title: '历史行程', rows: rows.filter((trip) => trip.lifecycle === 'finished') },
  ].filter((group) => group.rows.length)
})
function dates(trip: TripSummary) {
  if (!trip.start_date) return '日期未定'
  const short = (value: string) => value.slice(5).replace('-', '月') + '日'
  return trip.end_date && trip.end_date !== trip.start_date
    ? `${short(trip.start_date)}–${short(trip.end_date)}`
    : short(trip.start_date)
}
function updated(value: string) {
  const time = new Date(value)
  return Number.isNaN(time.getTime())
    ? ''
    : `${time.getMonth() + 1}月${time.getDate()}日 ${String(time.getHours()).padStart(2, '0')}:${String(time.getMinutes()).padStart(2, '0')} 更新`
}
async function loadTrips() {
  listError.value = ''
  try {
    trips.value = await travel.listTrips()
  } catch (error) {
    listError.value = error instanceof Error ? error.message : '行程列表暂时打不开'
  }
}
onMounted(() => void loadTrips())
watch(() => travel.state.owner, () => void loadTrips())
async function open(trip: TripSummary) {
  await travel.run(async () => {
    await travel.openTrip(trip.trip_id)
    await router.push(trip.lifecycle === 'draft' ? '/trip/requirements' : '/trip/itinerary')
  })
}
async function startNew() {
  await travel.run(async () => {
    await travel.newTrip()
    await router.push('/')
    travel.state.notice = '已新建一趟行程，先去挑想去的地方吧'
  })
}
async function logout() {
  await travel.run(async () => {
    await travel.logout()
    await travel.boot()
  })
}
async function changePassword() {
  passwordMessage.value = passwordError.value = ''
  if (newPassword.value.length < 8) {
    passwordError.value = '新密码至少 8 位'
    return
  }
  try {
    await travel.changePassword(currentPassword.value, newPassword.value)
    currentPassword.value = newPassword.value = ''
    passwordOpen.value = false
    passwordMessage.value = '密码已修改，其他设备上的登录已退出'
  } catch (error) {
    passwordError.value = error instanceof Error ? error.message : '没能修改密码'
  }
}
</script>
<template>
  <div class="page v2-page v2-narrow">
    <div class="v2-heading">
      <div><small>我的游记</small><h1>我的</h1></div>
    </div>

    <section class="v2-panel v2-account-summary" data-testid="account-summary">
      <template v-if="travel.state.account">
        <div class="v2-account-who">
          <small>已登录</small>
          <strong>{{ travel.state.account.email }}</strong>
        </div>
        <div class="v2-inline">
          <button class="button" type="button" @click="passwordOpen = !passwordOpen">修改密码</button>
          <button class="button" type="button" :disabled="travel.state.busy" @click="logout">退出登录</button>
        </div>
        <p v-if="passwordMessage" class="v2-notice" role="status">{{ passwordMessage }}</p>
        <form v-if="passwordOpen" class="v2-account-form" novalidate @submit.prevent="changePassword">
          <label>当前密码
            <input v-model="currentPassword" type="password" autocomplete="current-password" required />
          </label>
          <label>新密码
            <input v-model="newPassword" type="password" autocomplete="new-password" minlength="8" maxlength="128"
              placeholder="至少 8 位" required />
          </label>
          <p v-if="passwordError" class="v2-error" role="alert">{{ passwordError }}</p>
          <button class="button primary" type="submit">保存新密码</button>
        </form>
      </template>
      <template v-else>
        <div class="v2-account-who">
          <small>试用中</small>
          <strong>还没登录</strong>
        </div>
        <p class="v2-muted">
          现在试排的行程只存在这台设备上。登录后会保存到你的账号，换手机、换电脑都能接着看。
        </p>
        <div class="v2-inline">
          <RouterLink class="button primary" to="/login?redirect=/me">登录</RouterLink>
          <RouterLink class="button" to="/login?mode=register&redirect=/me">注册</RouterLink>
        </div>
      </template>
    </section>

    <section class="v2-panel" aria-labelledby="my-trips-title">
      <div class="v2-heading">
        <h2 id="my-trips-title">我的行程</h2>
        <button class="button" type="button" :disabled="travel.state.busy" @click="startNew">新建一趟</button>
      </div>
      <p v-if="listError" class="v2-error" role="alert">{{ listError }}</p>
      <p v-else-if="trips === null" class="v2-muted">正在读取……</p>
      <p v-else-if="!trips.length" class="v2-muted">还没有行程。去发现页挑几个想去的地方，或者问问小汴梁。</p>
      <template v-for="group in groups" :key="group.key">
        <h3 class="v2-trip-group">{{ group.title }}</h3>
        <ul class="v2-trip-list">
          <li v-for="trip in group.rows" :key="trip.trip_id" :class="{ current: trip.trip_id === travel.state.trip?.trip_id }">
            <button type="button" :disabled="travel.state.busy" data-testid="my-trip" @click="open(trip)">
              <span class="v2-trip-title">{{ trip.title }}</span>
              <span class="v2-trip-meta">
                <span class="v2-trip-status" :data-status="trip.lifecycle">{{ STATUS[trip.lifecycle] || trip.lifecycle }}</span>
                <span>{{ dates(trip) }}</span>
                <span>{{ updated(trip.updated_at) }}</span>
              </span>
              <span v-if="trip.trip_id === travel.state.trip?.trip_id" class="v2-trip-current">正在看</span>
            </button>
          </li>
        </ul>
      </template>
      <p v-if="!travel.state.account && trips?.length" class="v2-muted">这些行程存在这台设备上，登录后会一起转到账号里。</p>
    </section>

    <section class="v2-panel v2-link-grid">
      <RouterLink to="/catalog">浏览旅游目录 →</RouterLink
      ><RouterLink to="/basket">旅行素材篮 →</RouterLink
      ><RouterLink to="/trip/requirements">出行条件 →</RouterLink
      ><RouterLink
        v-if="travel.state.trip?.latest_job"
        :to="`/trip/jobs/${travel.state.trip.latest_job.job_id}`"
        >恢复上次任务 →</RouterLink
      ><RouterLink to="/assistant">问小汴梁 →</RouterLink>
    </section>
    <p class="v2-legal-links">
      <RouterLink to="/legal/terms">用户协议</RouterLink> · <RouterLink to="/legal/privacy">隐私政策</RouterLink>
    </p>
  </div>
</template>
