import { MONITORS, expect, monitorId, open, push, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

test('the result of "Check now" pulses once', async ({ page, admin }) => {
  const id = await monitorId(admin, MONITORS.healthy.name);
  await open(page, `/?monitor=${id}`, '.monitor-detail-header');
  const blocks = page.locator('.heartbeat-timeline .hb-block');
  await expect(blocks.first()).toBeVisible();
  const pulsing = page.locator('.result-pulse');

  // A check without a click must not pulse.
  const before = await blocks.count();
  await push(admin, id, MONITORS.healthy.cpu, 1);
  await expect.poll(() => blocks.count()).toBeGreaterThan(Math.min(before, 59));
  await expect(pulsing).toHaveCount(0);

  await page.getByRole('button', { name: 'Check now' }).click();
  // Watched in the page: the class is there for about a second only.
  const seen = page.waitForFunction(() =>
    document.querySelector('.status-badge.result-pulse') && document.querySelector('.hb-block:last-child.result-pulse'));
  await push(admin, id, MONITORS.healthy.cpu, 1);
  await seen;
  await expect(page.getByRole('status').filter({ hasText: 'New check result' })).toHaveCount(1);
  await expect(pulsing).toHaveCount(0);
});
