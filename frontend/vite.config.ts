import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
declare const process: { env: Record<string, string | undefined> }
export default defineConfig(({ mode }) => {
  const v2 = process.env.VITE_BACKEND === 'v2'
  const skipEnvFiles = v2 || process.env.VITE_SKIP_ENV_FILES === '1'
  const env = skipEnvFiles ? process.env : loadEnv(mode, '..', '')
  return {
    envDir: skipEnvFiles ? false : '..',
    cacheDir: v2 ? 'test-results/v2-vite' : undefined,
    plugins: [vue()],
    server: {
      port: Number(v2 ? 5178 : env.FRONTEND_PORT || 5177),
      strictPort: true,
      proxy: {
        '/api/v2': {
          target: `http://127.0.0.1:${process.env.BACKEND_V2_PORT || env.BACKEND_V2_PORT || 8027}`,
        },
        '/api': { target: `http://127.0.0.1:${env.BACKEND_PORT || 8017}` },
      },
    },
  }
})
