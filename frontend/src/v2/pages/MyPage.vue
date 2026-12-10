<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ApiError } from '../client'
import { onboardingOpen } from '../onboarding'
import { travel, type AccountDeletionPreview, type TripDeletionPreview, type TripSummary } from '../store'

const router = useRouter()
function replayOnboarding() {
  onboardingOpen.value = true
  void router.push('/')
}
const trips = ref<TripSummary[] | null>(null)
const listError = ref('')
const passwordOpen = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const passwordMessage = ref('')
const passwordError = ref('')
const deleting = ref<{ trip: TripSummary; preview: TripDeletionPreview | null; error: string } | null>(null)
const closing = ref<{ password: string; preview: AccountDeletionPreview | null; error: string } | null>(null)
const accountMessage = ref('')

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
onMounted(() => { void loadTrips(); void travel.loadAuthOptions() })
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
function deletionLines(preview: TripDeletionPreview) {
  return [
    ['正式路线', preview.route_count, '份'],
    ['候选方案', preview.candidate_count, '个'],
    ['费用记录', preview.expense_count, '笔'],
    ['途中进度', preview.progress_count, '条'],
    ['和小汴梁的对话', preview.message_count, '条'],
    ['同行情况', preview.traveler_note_count ?? 0, '条'],
    ['你选的起终点和住处', preview.personal_point_count, '个'],
    ['地图和酒店查询', preview.private_query_count, '次'],
    ['规划任务', preview.job_count, '个'],
  ].filter(([, count]) => Number(count) > 0) as [string, number, string][]
}
async function askDelete(trip: TripSummary) {
  deleting.value = { trip, preview: null, error: '' }
  try {
    deleting.value.preview = await travel.tripDeletionPreview(trip.trip_id)
  } catch (error) {
    if (deleting.value) deleting.value.error = error instanceof Error ? error.message : '暂时无法删除'
  }
}
async function confirmDelete() {
  const current = deleting.value
  if (!current?.preview) return
  try {
    await travel.deleteTrip(current.trip.trip_id, current.preview.expected_version)
    deleting.value = null
    travel.state.notice = `已删除「${current.trip.title}」`
    await loadTrips()
  } catch (error) {
    if (error instanceof ApiError && error.code === 'deletion_preview_changed') {
      current.preview = await travel.tripDeletionPreview(current.trip.trip_id).catch(() => null)
    }
    current.error = error instanceof Error ? error.message : '没能删除'
  }
}
async function previewClose() {
  const current = closing.value
  if (!current) return
  current.error = ''
  try {
    current.preview = await travel.accountDeletionPreview(current.password)
  } catch (error) {
    current.error = error instanceof Error ? error.message : '暂时无法注销'
  }
}
async function confirmClose() {
  const current = closing.value
  if (!current?.preview) return
  try {
    await travel.deleteAccount(current.preview.confirmation_token)
    closing.value = null
    accountMessage.value = '账号已注销，所有行程和相关资料已清除，各设备的登录也已退出。'
  } catch (error) {
    if (error instanceof ApiError && ['deletion_preview_changed', 'deletion_confirmation_required'].includes(error.code))
      current.preview = null
    current.error = error instanceof Error ? error.message : '没能注销'
  }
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
        <div v-if="closing" class="v2-danger-box" data-testid="account-closing">
          <template v-if="!closing.preview">
            <p>注销后，账号和名下全部行程、对话、费用记录都会删除，<strong>不能恢复</strong>；所有设备会退出登录。请先输入密码确认是你本人。</p>
            <form class="v2-inline" novalidate @submit.prevent="previewClose">
              <label class="v2-grow">当前密码
                <input v-model="closing.password" type="password" autocomplete="current-password" required />
              </label>
              <button class="button" type="submit" :disabled="!closing.password">下一步</button>
            </form>
          </template>
          <template v-else>
            <p>将删除账号 <strong>{{ travel.state.account.email }}</strong> 和名下 <strong>{{ closing.preview.trip_count }} 趟行程</strong>。之后用同一邮箱注册，得到的是一个新的空账号。</p>
            <div class="v2-inline">
              <button class="button v2-danger" type="button" @click="confirmClose">确认注销</button>
            </div>
          </template>
          <p v-if="closing.error" class="v2-error" role="alert">{{ closing.error }}</p>
          <button class="v2-text-button" type="button" @click="closing = null">不注销了</button>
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
        <button v-if="!closing" class="v2-text-button v2-close-account" type="button"
          @click="closing = { password: '', preview: null, error: '' }">注销账号</button>
      </template>
      <template v-else>
        <p v-if="accountMessage" class="v2-notice" role="status">{{ accountMessage }}</p>
        <div class="v2-account-who">
          <small>试用中</small>
          <strong>还没登录</strong>
        </div>
        <p class="v2-muted">
          现在试排的行程只存在这台设备上。登录后会保存到你的账号，换手机、换电脑都能接着看。
        </p>
        <div class="v2-inline">
          <RouterLink class="button primary" to="/login?redirect=/me">登录</RouterLink>
          <RouterLink v-if="travel.state.registrationOpen" class="button" to="/login?mode=register&redirect=/me">注册</RouterLink>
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
            <button class="v2-trip-delete" type="button" :aria-label="`删除「${trip.title}」`" :disabled="travel.state.busy"
              @click="askDelete(trip)">删除</button>
            <div v-if="deleting?.trip.trip_id === trip.trip_id" class="v2-danger-box" data-testid="trip-deletion">
              <p v-if="!deleting.preview && !deleting.error">正在核对要删除的内容……</p>
              <template v-else-if="deleting.preview">
                <p>删除后，这趟行程会从所有设备上消失，<strong>不能恢复</strong>。会一并删除：</p>
                <ul v-if="deletionLines(deleting.preview).length">
                  <li v-for="[label, count, unit] in deletionLines(deleting.preview)" :key="label">{{ label }} {{ count }} {{ unit }}</li>
                </ul>
                <p v-else class="v2-muted">这趟行程还是空的。</p>
              </template>
              <p v-if="deleting.error" class="v2-error" role="alert">{{ deleting.error }}</p>
              <div class="v2-inline">
                <button class="button v2-danger" type="button" :disabled="!deleting.preview" @click="confirmDelete">确认删除</button>
                <button class="button" type="button" @click="deleting = null">取消</button>
              </div>
            </div>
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
      ><RouterLink to="/assistant">问小汴梁 →</RouterLink
      ><button type="button" class="v2-link-button" @click="replayOnboarding">重看新手引导 →</button>
    </section>
    <p class="v2-legal-links">
      <RouterLink to="/legal/terms">用户协议</RouterLink> · <RouterLink to="/legal/privacy">隐私政策</RouterLink>
    </p>
  </div>
</template>
