import path from 'node:path'
import { defineConfig } from '@playwright/test'
import { browserLaunchOptions } from './playwright.runtime'
const frontendPort = Number(process.env.BL_TEST_FRONTEND_PORT || 5178)
const frontendURL = `http://127.0.0.1:${frontendPort}`
export const outbox = path.resolve('test-results/v2-outbox')
// 已看过新手引导：其余用例不被首页引导挡住；引导本身在 onboarding.spec.ts 里从空白状态测。
export const tourSeen = {
  cookies: [],
  origins: [{ origin: frontendURL, localStorage: [{ name: 'bl-onboarding-done', value: '1' }] }],
}

export default defineConfig({
  testDir: './tests/v2',
  testMatch: '*.spec.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 60000,
  expect: { timeout: 10000 },
  reporter: [['list']],
  outputDir: './test-results/v2-runs',
  use: {
    baseURL: frontendURL,
    storageState: tourSeen,
    headless: true,
    launchOptions: browserLaunchOptions,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1280, height: 800 } } },
    { name: 'mobile', use: { viewport: { width: 390, height: 844 } } },
  ],
  webServer: [
    {
      // 账号：本地 HTTP 用 development；带 X-BL-Owner 的旧测试走测试身份，其余走真实 Cookie；邮件写进测试目录。
      command: `BL_AUTH_ENV=development BL_TEST_OWNER_HEADER=mixed BL_PUBLIC_BASE_URL=${frontendURL} BL_MAIL_OUTBOX=${outbox} BL_TEST_SCRIPTED_MODEL=1 BL_TEST_F3_FIXTURES=1 ../.venv/bin/python tests/v2/run_server.py`,
      url: 'http://127.0.0.1:8127/api/v2/health',
      reuseExistingServer: false,
      timeout: 90000,
      gracefulShutdown: { signal: 'SIGTERM', timeout: 15000 },
    },
    {
      command: `BACKEND_V2_PORT=8127 npm run dev:v2 -- --port ${frontendPort}`,
      url: frontendURL,
      reuseExistingServer: false,
      timeout: 30000,
      gracefulShutdown: { signal: 'SIGTERM', timeout: 10000 },
    },
  ],
})
