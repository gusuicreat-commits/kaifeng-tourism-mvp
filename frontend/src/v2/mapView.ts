import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { loadAmap, type AmapSdk } from './amap'
import { KAIFENG_CENTER } from './mapLocation'

export function useMap() {
  const container = ref<HTMLElement>()
  const map = shallowRef<InstanceType<AmapSdk['Map']>>()
  const sdk = shallowRef<AmapSdk>()
  const error = ref('')
  let instance: InstanceType<AmapSdk['Map']> | undefined
  let observer: ResizeObserver | undefined
  let timeout: ReturnType<typeof setTimeout> | undefined
  let active = true

  function fail(message: string) {
    if (!active || error.value) return
    clearTimeout(timeout)
    observer?.disconnect()
    map.value = undefined
    instance?.destroy()
    instance = undefined
    error.value = message
  }
  onMounted(async () => {
    const failure = '高德地图加载失败，请检查网络'
    try {
      const amap = await loadAmap()
      if (!active || !container.value) return
      const view = new amap.Map(container.value, { center: KAIFENG_CENTER, zoom: 12 })
      instance = view
      timeout = setTimeout(() => fail(failure), 12000)
      view.on('error', () => fail(failure))
      view.on('complete', () => {
        if (!active || error.value) return
        clearTimeout(timeout)
        sdk.value = amap
        map.value = view
      })
      observer = new ResizeObserver(() => view.resize?.())
      observer.observe(container.value)
    } catch (reason) {
      fail(reason instanceof Error ? reason.message : failure)
    }
  })
  onBeforeUnmount(() => {
    active = false
    clearTimeout(timeout)
    observer?.disconnect()
    instance?.destroy()
  })
  return { container, map, sdk, error }
}
