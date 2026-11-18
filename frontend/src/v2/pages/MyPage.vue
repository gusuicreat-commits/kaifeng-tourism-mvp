<script setup lang="ts">
import { travel } from '../store'
</script>
<template>
  <div class="page v2-page v2-narrow">
    <div class="v2-heading">
      <div><small>我的游记</small><h1>我的</h1></div>
    </div>
    <section class="v2-panel">
      <h2>此刻的旅行身份</h2>
      <p>开发期临时身份，正式登录暂缓</p>
      <code class="v2-owner">{{ travel.state.owner }}</code>
      <p class="v2-muted">更换身份会清空此设备当前旅行入口。</p>
      <button class="button" :disabled="travel.state.busy" @click="travel.resetIdentity()">
        换一个身份
      </button>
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
  </div>
</template>
