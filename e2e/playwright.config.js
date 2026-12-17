// @ts-check
const { defineConfig } = require('@playwright/test');

// Runs against the app that is already running (python run_server.py on 127.0.0.1:8000).
// It never starts or restarts the server, so reels that are processing are left alone.
module.exports = defineConfig({
  testDir: './tests',
  timeout: 30_000,
  expect: { timeout: 8_000 },
  fullyParallel: false,
  workers: 1,               // one browser at a time: the app is a single local server
  retries: 0,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:8000',
    // Use the Edge that ships with Windows (fresh, headless profile) so no browser download is needed.
    // Set E2E_CHANNEL=chromium to use Playwright's own Chromium instead.
    channel: process.env.E2E_CHANNEL || 'msedge',
    headless: true,
    trace: 'off',
    screenshot: 'only-on-failure',
    viewport: { width: 1440, height: 900 },
  },
});
