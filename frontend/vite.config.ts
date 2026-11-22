import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
declare const process: { env: Record<string, string | undefined> }
export default defineConfig({
  envDir: false,
  cacheDir: 'test-results/v2-vite',
  plugins: [vue()],
  server: {
    port: Number(process.env.FRONTEND_PORT || 5178),
    strictPort: true,
    proxy: {
      '/api/v2': {
        target: `http://127.0.0.1:${process.env.BACKEND_V2_PORT || 8027}`,
      },
    },
  },
})
