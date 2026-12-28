import { defineConfig } from '@playwright/test';

/** Standalone visual, layout, and accessibility checks against the built frontend with mocked API data. */
export default defineConfig({
  testDir: './tests',
  testMatch: 'visual-smoke.spec.ts',
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  webServer: {
    command: 'npm run preview -- --host 127.0.0.1 --port 4173 --strictPort',
    cwd: '../frontend',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: true,
    timeout: 30_000,
  },
  use: {
    baseURL: process.env.VISUAL_URL ?? 'http://127.0.0.1:4173',
    channel: 'chrome',
    launchOptions: { args: ['--no-proxy-server'] },
    bypassCSP: true,
    reducedMotion: 'reduce',
    locale: 'en-GB',
    timezoneId: 'Asia/Jakarta',
    viewport: { width: 1440, height: 950 },
  },
});
