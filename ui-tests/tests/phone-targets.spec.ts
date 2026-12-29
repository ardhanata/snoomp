import type { Locator } from '@playwright/test';
import { MONITORS, examine, expect, monitorId, ok, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin'), hasTouch: true, isMobile: true, viewport: { width: 360, height: 780 } });

async function heights(all: Locator): Promise<number[]> {
  await expect(all.first()).toBeVisible();
  return all.evaluateAll(found => found.map(e => (e as HTMLElement).offsetHeight));
}

test('the filter chips of the list are 36px on a touch screen', async ({ page }) => {
  await open(page, '/', '.fleet-timeline');
  await page.getByRole('button', { name: 'Open monitor list' }).click();
  for (const chips of ['.sidebar-chips .filter-chip', '.sidebar-chips .tag-chip']) {
    for (const height of await heights(page.locator(chips))) expect(height, chips).toBe(36);
  }
});

test('icon buttons are 44px and a status page card fits 360px', async ({ page, admin }) => {
  const made = await ok(await admin.post('/api/status-pages/', {
    data: { name: 'UI touch', slug: 'ui-touch', monitor_ids: [await monitorId(admin, MONITORS.healthy.name)], is_public: true },
  }));
  try {
    await open(page, '/?view=status-pages', '.sp-card');
    const card = page.locator('.sp-card', { hasText: 'UI touch' });
    const buttons = card.locator('.icon-btn');
    await expect(buttons).toHaveCount(5);
    for (const button of await buttons.all()) {
      const box = (await button.boundingBox())!;
      expect([box.width, box.height]).toEqual([44, 44]);
      expect(box.x + box.width).toBeLessThanOrEqual(360);
    }
    // The card can hide what is too wide, so the width of the screen alone does not show it.
    expect(await card.evaluate(e => e.scrollWidth - e.clientWidth)).toBeLessThanOrEqual(0);
    await examine(page);
  } finally {
    await ok(await admin.delete(`/api/status-pages/${made.id}`));
  }
});
