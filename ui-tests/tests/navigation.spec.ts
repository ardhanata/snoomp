import { MONITORS, expect, monitorId, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

test('the menu, Back, Forward and a shared link', async ({ page, admin }) => {
  await open(page, '/', '.fleet-timeline');
  const menu = page.locator('nav.top-navbar');
  await menu.getByRole('button', { name: 'Incidents' }).click();
  await expect(page).toHaveURL(/view=incidents/);
  await menu.getByRole('button', { name: 'Executive summary' }).click();
  await expect(page).toHaveURL(/view=executive/);
  await page.goBack();
  await expect(page.getByRole('heading', { name: 'Incidents', level: 1 })).toBeVisible();
  await page.goForward();
  await expect(page.getByRole('heading', { name: 'Executive summary', level: 1 })).toBeVisible();

  const id = await monitorId(admin, MONITORS.healthy.name);
  await open(page, `/?monitor=${id}`, '.monitor-detail-header');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(MONITORS.healthy.name);
  await menu.getByRole('button', { name: 'Cockpit' }).click();
  await expect(page.locator('.fleet-timeline').first()).toBeVisible();
  await page.goBack();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(MONITORS.healthy.name);
});

test('search, status, system and group of the list of monitors', async ({ page }) => {
  await open(page, '/', '.fleet-timeline');
  const list = page.locator('.sidebar-list');
  const search = page.getByRole('searchbox', { name: 'Search monitors' });
  await search.fill('ui loaded');
  await expect(list.getByText('UI ')).toHaveCount(1);
  await expect(page).toHaveURL(/q=ui\+loaded/);
  await search.fill('');

  await page.locator('.sidebar-status-btn', { hasText: 'Warn' }).click();
  await expect(list.getByText(MONITORS.loaded.name)).toBeVisible();
  await expect(list.getByText(MONITORS.healthy.name)).toHaveCount(0);
  await page.locator('.sidebar-status-btn', { hasText: 'All' }).click();

  await page.locator('#sidebar-filter-panel').getByText('uialpha', { exact: true }).click();
  await expect(list.getByText('UI ')).toHaveCount(2);
  await expect(page).toHaveURL(/group=uialpha/);
  await page.getByRole('button', { name: 'All systems' }).click();

  await page.getByLabel('Group monitors by').selectOption('type');
  const group = page.getByRole('button', { name: 'Toggle PUSH group' });
  await group.click();
  await expect(group).toHaveAttribute('aria-expanded', 'false');
  await expect(list.getByText(MONITORS.healthy.name)).toHaveCount(0);
});

test('the list of monitors on a telephone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, '/', '.fleet-timeline');
  await page.getByRole('button', { name: 'Open monitor list' }).click();
  await expect(page.locator('#main-content')).toHaveAttribute('inert', '');
  await page.locator('.sidebar-list').getByText(MONITORS.healthy.name).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(MONITORS.healthy.name);
  await expect(page.locator('#main-content')).not.toHaveAttribute('inert', '');
});
