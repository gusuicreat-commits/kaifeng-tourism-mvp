import { ref } from 'vue'

// 新手引导只在这台设备上记一次；读写失败（隐私模式等）时当作没看过，最多多看一遍。
const KEY = 'bl-onboarding-done'
export const onboardingOpen = ref(false)

export function onboardingDone() {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return false
  }
}

export function finishOnboarding() {
  onboardingOpen.value = false
  try {
    localStorage.setItem(KEY, '1')
  } catch {
    /* 存不下就下次再看 */
  }
}
