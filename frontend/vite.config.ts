import { defineConfig, type ProxyOptions } from 'vite'
import vue from '@vitejs/plugin-vue'
declare const process: {
  env: Record<string, string | undefined>
  on(event: 'uncaughtException', listener: (error: Error & { code?: string }) => void): void
  exit(code: number): never
}

// 局域网演示时，某个连接被对方重置（手机切网、关页面、本机虚拟网卡变动）会以未处理的 socket 错误抛出，
// 让整个前端进程退出，启动脚本随之停掉全部服务（11-29 17:04 出现过）。这类网络重置只记一行继续服务，其他错误照常退出。
const NETWORK_RESETS = new Set(['ECONNRESET', 'EPIPE', 'ECONNABORTED', 'ETIMEDOUT', 'EHOSTUNREACH', 'ENETUNREACH'])
process.on('uncaughtException', (error) => {
  if (error?.code && NETWORK_RESETS.has(error.code)) {
    console.warn(`[前端] 忽略一次连接重置：${error.code}`)
    return
  }
  console.error(error)
  process.exit(1)
})

const api: ProxyOptions = {
  target: `http://127.0.0.1:${process.env.BACKEND_V2_PORT || 8027}`,
  configure(server) {
    const proxy = server as unknown as { on(event: 'error', listener: (error: Error, req: unknown, res: unknown) => void): void }
    proxy.on('error', (_error, _req, res) => {
      const reply = res as { headersSent?: boolean; writeHead?: (code: number) => void; end?: () => void; destroy?: () => void }
      if (reply.writeHead && !reply.headersSent) {
        reply.writeHead(502)
        reply.end?.()
      } else {
        reply.destroy?.()
      }
    })
  },
}

export default defineConfig({
  envDir: false,
  cacheDir: 'test-results/v2-vite',
  plugins: [vue()],
  server: {
    port: Number(process.env.FRONTEND_PORT || 5178),
    strictPort: true,
    proxy: { '/api/v2': api },
  },
  // 局域网演示可用 <电脑名>.local 打开（换网络时不变）；临时公网测试走 Cloudflare Quick Tunnel 的随机地址。
  // Vite 默认只认 IP 和 localhost。
  preview: { allowedHosts: ['.local', '.trycloudflare.com'] },
})
