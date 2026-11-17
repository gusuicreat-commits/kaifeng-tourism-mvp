import { defineConfig } from '@playwright/test'
import { browserLaunchOptions } from './playwright.runtime'
const frontendPort = Number(process.env.BL_TEST_FRONTEND_PORT || 5178)
const frontendURL = `http://127.0.0.1:${frontendPort}`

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
      command: 'BL_TEST_SCRIPTED_MODEL=1 BL_TEST_F3_FIXTURES=1 ../.venv/bin/python tests/v2/run_server.py',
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
