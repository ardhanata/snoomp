import { AxeBuilder } from '@axe-core/playwright';
import { test as base, expect, request, type APIRequestContext, type Page, type Request } from '@playwright/test';

export const ADMIN = { username: 'admin', password: process.env.UI_TEST_PASSWORD ?? '' };
export const VIEWER = { username: 'ui-viewer', password: 'Ui-viewer-2' };
export const signedIn = (role: 'admin' | 'viewer') => `.state/${role}.json`;

/** Healthy, above a limit, and a second system. All get their data by push, so no worker is necessary. */
export const MONITORS = {
  healthy: { name: 'UI healthy', tags: ['uialpha', 'prod', 'dc'], cpu: 20 },
  loaded: { name: 'UI loaded', tags: ['uibeta', 'prod', 'drc'], cpu: 99 },
  other: { name: 'UI other', tags: ['uialpha', 'dev', 'dc'], cpu: 30 },
};

export async function signIn(url: string, account: { username: string; password: string }): Promise<{ api: APIRequestContext; token: string }> {
  const guest = await request.newContext({ baseURL: url });
  const answer = await guest.post('/api/auth/login', { form: account });
  expect(answer.ok(), `sign in as ${account.username}: HTTP ${answer.status()}`).toBe(true);
  const { access_token: token } = await answer.json();
  await guest.dispose();
  return { token, api: await request.newContext({ baseURL: url, extraHTTPHeaders: { Authorization: `Bearer ${token}` } }) };
}

export async function ok(answer: { ok(): boolean; status(): number; text(): Promise<string>; json(): Promise<any> }): Promise<any> {
  if (!answer.ok()) throw new Error(`HTTP ${answer.status()}: ${(await answer.text()).slice(0, 300)}`);
  return answer.status() === 204 ? null : answer.json().catch(() => null);
}

/** Above the limit it takes some checks in a row before Snoomp reports a problem. */
export async function push(api: APIRequestContext, id: string, cpu: number, times = 6): Promise<void> {
  const { push_token: pushToken } = await ok(await api.get(`/api/targets/${id}/push-token`));
  for (let n = 0; n < times; n++) {
    await ok(await api.post(`/api/dashboard/push/${id}`, {
      headers: { 'X-Push-Token': pushToken },
      data: { cpu_percent: cpu, mem_percent: 40, disk_percent: 30, uptime: '5 days' },
    }));
  }
}

export async function monitorId(api: APIRequestContext, name: string): Promise<string> {
  const found = (await ok(await api.get('/api/targets'))).find((m: any) => m.name === name);
  if (!found) throw new Error(`No monitor ${name}`);
  return found.id;
}

/** Requests to Snoomp that have no answer yet. */
const waiting = new WeakMap<Page, Set<Request>>();

function watchRequests(page: Page): void {
  const open = new Set<Request>();
  waiting.set(page, open);
  page.on('request', r => { if (r.url().includes('/api/')) open.add(r); });
  page.on('requestfinished', r => open.delete(r));
  page.on('requestfailed', r => open.delete(r));
}

/** Playwright's "networkidle" is true for good after the first time, also when a click starts a new request. */
async function settle(page: Page): Promise<void> {
  await page.waitForLoadState('networkidle');
  let quiet = 0;
  await expect.poll(() => { quiet = waiting.get(page)?.size ? 0 : quiet + 1; return quiet; }, { intervals: [100] }).toBeGreaterThan(3);
}

/** Each test fails on an error in the page or a server error, also when the page still looks correct. */
export const test = base.extend<{ admin: APIRequestContext; noErrors: void }>({
  admin: async ({ baseURL }, use) => {
    const { api } = await signIn(baseURL!, ADMIN);
    await use(api);
    await api.dispose();
  },
  noErrors: [async ({ page }, use) => {
    watchRequests(page);
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(String(error)));
    page.on('console', message => {
      // The browser also reports each refused request here, and some tests want one.
      if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) errors.push(message.text());
    });
    page.on('response', answer => { if (answer.status() >= 500) errors.push(`HTTP ${answer.status()} ${answer.url()}`); });
    await use();
    expect(errors).toEqual([]);
  }, { auto: true }],
});

export { expect };

/** Opens a page and waits until it has its content. */
export async function open(page: Page, path: string, ready: string): Promise<void> {
  await page.goto(path);
  await expect(page.locator(ready).first()).toBeVisible();
}

/** No accessibility faults, and nothing wider than the screen. */
export async function examine(page: Page): Promise<void> {
  // A button that becomes active during the check is seen with the faint colour of a disabled one.
  await settle(page);
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).slice(0, 3).join(' | ')}`)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}
