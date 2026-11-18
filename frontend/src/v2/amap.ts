import type { MapPoint } from './endpoint'

type LngLat = { getLng(): number; getLat(): number }
type MapEvent = { lnglat: LngLat }
type MapEvents = {
  on(event: 'click', handler: (event: MapEvent) => void): void
  on(event: 'complete' | 'error' | 'dragend', handler: () => void): void
}
type Marker = MapEvents & { getPosition(): LngLat; setPosition(position: MapPoint): void }
type MapInstance = MapEvents & {
  add(marker: Marker): void
  setCenter(position: MapPoint): void
  resize?(): void
  destroy(): void
}
type AmapSdk = {
  Map: new (container: HTMLElement, options: { center: MapPoint; zoom: number }) => MapInstance
  Marker: new (options: { position: MapPoint; draggable: boolean }) => Marker
}
type AmapWindow = Window & { AMap?: AmapSdk; _AMapSecurityConfig?: { serviceHost: string } }
let sdk: Promise<AmapSdk> | undefined

export function loadAmap(): Promise<AmapSdk> {
  if (sdk) return sdk
  sdk = (async () => {
    const response = await fetch('/api/v2/maps/config', {
      credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(5000),
    })
    if (!response.ok) throw new Error('地图配置暂不可用')
    const config = await response.json()
    if (!config.configured || !config.key) throw new Error('地图尚未配置')
    const browser = window as AmapWindow
    browser._AMapSecurityConfig = { serviceHost: location.origin + config.service_host }
    if (browser.AMap) return browser.AMap
    return new Promise<AmapSdk>((resolve, reject) => {
      const script = document.createElement('script')
      const timeout = setTimeout(fail, 12000)
      function fail() {
        clearTimeout(timeout)
        script.remove()
        reject(new Error('高德地图加载失败'))
      }
      script.referrerPolicy = 'strict-origin-when-cross-origin'
      script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(config.key)}`
      script.onerror = fail
      script.onload = () => {
        clearTimeout(timeout)
        if (browser.AMap) resolve(browser.AMap)
        else fail()
      }
      document.head.append(script)
    })
  })().catch((error) => {
    sdk = undefined
    throw error
  })
  return sdk
}
