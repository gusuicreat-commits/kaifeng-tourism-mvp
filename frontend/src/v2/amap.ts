import { gcjPoint, type MapPoint, type PlaceLocation } from './endpoint'
import { LOCATION_FAILED, type MapLocation } from './mapLocation'

type LngLat = { getLng(): number; getLat(): number }
type SdkPoint = Partial<LngLat> & { lng?: number; lat?: number }
type Overlay = object
type MapEvent = { lnglat: LngLat }
type MapEvents = {
  on(event: 'click', handler: (event: MapEvent) => void): void
  on(event: 'complete' | 'error' | 'dragend', handler: () => void): void
}
type Marker = MapEvents & { getPosition(): LngLat; setPosition(position: MapPoint): void }
type MapInstance = MapEvents & {
  add(overlays: Overlay | Overlay[]): void
  remove(overlays: Overlay | Overlay[]): void
  setFitView(overlays: Overlay[], immediately?: boolean, padding?: number[], maxZoom?: number): void
  setZoom(zoom: number): void
  setCenter(position: MapPoint): void
  resize?(): void
  destroy(): void
}
export type AmapSdk = {
  Map: new (container: HTMLElement, options: { center: MapPoint; zoom: number }) => MapInstance
  Marker: new (options: { position: MapPoint; draggable?: boolean; title?: string; content?: HTMLElement; anchor?: string;
    zIndex?: number }) => Marker
  Polyline: new (options: { path: MapPoint[]; strokeColor: string; strokeWeight: number; strokeStyle: 'dashed' }) => Overlay
  Circle: new (options: { center: MapPoint; radius: number; strokeColor: string; fillColor: string; fillOpacity: number }) => Overlay
  plugin(name: string, ready: () => void): void
  convertFrom(point: MapPoint, type: 'gps', callback: (status: string, result: { locations?: SdkPoint[] }) => void): void
  Geolocation: new (options: { enableHighAccuracy: boolean; timeout: number; convert: boolean; needAddress: boolean;
    showMarker: boolean; showCircle: boolean; panToLocation: boolean; zoomToAccuracy: boolean }) => {
    getCurrentPosition(callback: (status: string, result: { position?: SdkPoint; accuracy?: number;
      location_type?: string; type?: string }) => void): void
  }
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
        reject(new Error('高德地图加载失败，请检查网络'))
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

function withTimeout<T>(run: (resolve: (value: T) => void, reject: (error: Error) => void) => void,
  timeout: number, message: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(message)), timeout)
    try {
      run((value) => { clearTimeout(timer); resolve(value) }, (error) => { clearTimeout(timer); reject(error) })
    } catch (error) {
      clearTimeout(timer)
      reject(error)
    }
  })
}

function sdkPoint(point?: SdkPoint) {
  return gcjPoint({ lon: point?.getLng?.() ?? point?.lng, lat: point?.getLat?.() ?? point?.lat, coordinate_system: 'gcj02' })
}

export async function gcjPosition(location?: PlaceLocation | null, sdk?: AmapSdk): Promise<MapPoint | null> {
  if (location?.coordinate_system !== 'wgs84') return gcjPoint(location ?? null)
  const position = gcjPoint({ ...location, coordinate_system: 'gcj02' })
  if (!position) return null
  try {
    const amap = sdk ?? await loadAmap()
    return await withTimeout<MapPoint | null>((resolve) => {
      amap.convertFrom(position, 'gps', (status, result) => {
        resolve(status === 'complete' ? sdkPoint(result?.locations?.[0]) : null)
      })
    }, 8000, '坐标转换超时')
  } catch {
    return null
  }
}

export function locateAmap(): Promise<MapLocation | null> {
  const deadline = Date.now() + 11000
  return withTimeout<MapLocation | null>((resolve, reject) => {
    void loadAmap().then((amap) => {
      amap.plugin('AMap.Geolocation', () => {
        if (Date.now() >= deadline) return
        new amap.Geolocation({ enableHighAccuracy: true, timeout: 10000, convert: true, needAddress: false,
          showMarker: false, showCircle: false, panToLocation: false, zoomToAccuracy: false })
          .getCurrentPosition((status, result) => {
            if (status !== 'complete') return reject(new Error(LOCATION_FAILED))
            const point = sdkPoint(result?.position)
            resolve(point ? { lon: point[0], lat: point[1], coordinate_system: 'gcj02', label: '我的位置',
              accuracy_m: typeof result.accuracy === 'number' ? result.accuracy : null,
              obtained_at: new Date().toISOString(), method: result.location_type || result.type || 'unknown' } : null)
          })
      })
    }).catch(() => reject(new Error(LOCATION_FAILED)))
  }, 11000, LOCATION_FAILED)
}
