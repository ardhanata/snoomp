import type { Route } from '@playwright/test';
import { MONITORS, expect, monitorId, ok, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

test('pause shows before the server answers, and a failure undoes it', async ({ page, admin }) => {
  const id = await monitorId(admin, MONITORS.healthy.name);
  const before = (await ok(await admin.get('/api/targets'))).find((m: any) => m.id === id);
  const held: Route[] = [];
  await page.route(`**/api/targets/${id}`, async route => {
    if (route.request().method() === 'PUT') held.push(route);
    else await route.fallback();
  });

  try {
    await open(page, `/?monitor=${id}`, '.monitor-detail-header');
    const detail = page.locator('.monitor-detail-header');
    const dot = page.locator('.sidebar-list .monitor-row', { hasText: MONITORS.healthy.name }).locator('.status-dot');
    const pause = detail.getByRole('button', { name: 'Pause' });
    const resume = detail.getByRole('button', { name: 'Resume' });

    // Two clicks send one request.
    await pause.dblclick();
    await expect(resume).toBeVisible();
    await expect(dot).toHaveClass(/\boff\b/);
    await expect.poll(() => held.length).toBe(1);

    await held[0].fulfill({ status: 403, json: { detail: 'UI refusal' } });
    await expect(page.getByText('UI refusal')).toBeVisible();
    await expect(pause).toBeVisible();
    await expect(dot).not.toHaveClass(/\boff\b/);

    await pause.click();
    await expect(resume).toBeVisible();
    await expect.poll(() => held.length).toBe(2);
    await held[1].abort();
    await expect(page.getByText('The monitor is not saved.')).toBeVisible();
    await expect(pause).toBeVisible();
    await expect(dot).not.toHaveClass(/\boff\b/);

    await pause.click();
    await expect.poll(() => held.length).toBe(3);
    await held[2].continue();
    await expect(resume).toBeVisible();
    await expect(dot).toHaveClass(/\boff\b/);
  } finally {
    await ok(await admin.put(`/api/targets/${id}`, { data: before }));
  }
});
