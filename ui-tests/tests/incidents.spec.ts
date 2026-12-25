import { MONITORS, expect, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

test('the cause that Snoomp finds, and the cause that a person records', async ({ page }) => {
  await open(page, '/?view=incidents', '.inc-row');
  const row = page.locator('.inc-row', { hasText: MONITORS.loaded.name }).first();
  await expect(row).toContainText('Probably server');
  await expect(row).toContainText('CPU 99.0%');

  await row.getByRole('button', { name: /^Edit cause and owner/ }).click();
  const dialog = page.locator('dialog[open]');
  await expect(dialog).toContainText('Snoomp found');
  await expect(dialog.locator('#incident-cause')).toHaveValue('Server');
  await dialog.locator('#incident-cause').selectOption('Application');
  await dialog.locator('textarea').fill('A test of the interface');
  await dialog.getByRole('button', { name: 'Save' }).click();
  await expect(row).toContainText('Application');
  await expect(row).toContainText('A test of the interface');
  await expect(row).not.toContainText('Probably');
});

test('plan maintenance and cancel it', async ({ page }) => {
  await open(page, '/?view=incidents&incTab=maintenance', '.inc-tabs');
  await page.getByRole('button', { name: 'Plan maintenance' }).click();
  const dialog = page.locator('dialog[open]');
  const day = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 16);
  await dialog.locator('#maintenance-reason').fill('UI maintenance');
  await dialog.locator('#maintenance-start').fill(day(2));
  await dialog.locator('#maintenance-end').fill(day(3));
  await dialog.getByRole('searchbox', { name: 'Search monitors' }).fill(MONITORS.other.name);
  await dialog.getByRole('checkbox', { name: new RegExp(MONITORS.other.name) }).check();
  await dialog.getByRole('button', { name: /^Save for 1 monitor/ }).click();
  await expect(dialog).toHaveCount(0);
  const entry = page.locator('main li', { hasText: 'UI maintenance' });
  await expect(entry).toContainText(MONITORS.other.name);
  await entry.getByRole('button', { name: 'Cancel' }).click();
  await dialog.getByRole('button', { name: 'Cancel maintenance' }).click();
  await expect(entry).toHaveCount(0);
});
