import { defineConfig } from '@playwright/test';

/** Needs a running Snoomp without monitors, because the tests make and delete data. See README.md. */
export default defineConfig({
  testDir: './tests',
  // One database, so one test at a time.
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  forbidOnly: !!process.env.CI,
  reporter: [['list']],
  use: {
    baseURL: process.env.UI_TEST_URL ?? 'http://localhost:8008',
    channel: 'chrome',
    launchOptions: { args: ['--no-proxy-server'] },
    // Axe is added to the page, which the security headers forbid.
    bypassCSP: true,
    reducedMotion: 'reduce',
    locale: 'en-GB',
    timezoneId: 'Asia/Jakarta',
    viewport: { width: 1440, height: 950 },
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'data', testMatch: 'data.setup.ts', teardown: 'clean' },
    { name: 'clean', testMatch: 'data.teardown.ts' },
    { name: 'pages', testMatch: '*.spec.ts', dependencies: ['data'] },
  ],
});
