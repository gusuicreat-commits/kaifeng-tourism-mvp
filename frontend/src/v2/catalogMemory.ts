// 记住目录上次看到哪里：回到目录（返回目录、继续浏览、浏览器后退）时回到同一屏、同一位置，
// 内容先用刚看过的显示、再悄悄刷新。只放在内存里，关掉网页就清。
const RESULT_LIMIT = 20

export const catalogMemory = {
  // 上次离开目录时的地址（含分类、搜索词、页码）和竖向滚动位置
  url: '',
  scroll: 0,
  // 首页各横排向右翻到的位置
  rails: {} as Record<string, number>,
}

const results = new Map<string, unknown>()

export function isCatalogPath(path: string) {
  return path === '/' || path === '/catalog'
}

export function lastCatalogUrl() {
  return catalogMemory.url || '/catalog'
}

export function rememberedScroll(fullPath: string) {
  return fullPath === catalogMemory.url ? catalogMemory.scroll : 0
}

export function cachedResult<T>(key: string): T | undefined {
  return results.get(key) as T | undefined
}

export function cacheResult(key: string, value: unknown) {
  results.delete(key)
  results.set(key, value)
  if (results.size > RESULT_LIMIT) results.delete(results.keys().next().value!)
}

// 等页面内容长到能滚到目标位置再滚（内容要先加载出来），最多等 1.5 秒。
export function whenScrollable(top: number) {
  return new Promise<void>((resolve) => {
    const deadline = Date.now() + 1500
    const check = () => {
      if (document.documentElement.scrollHeight - window.innerHeight >= top || Date.now() > deadline) resolve()
      else requestAnimationFrame(check)
    }
    check()
  })
}
