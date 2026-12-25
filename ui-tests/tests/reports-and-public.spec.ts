import { readFile } from 'node:fs/promises';
import { MONITORS, examine, expect, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

for (const [name, path, ready] of [['Cockpit', '/', '.fleet-timeline'], ['Executive summary', '/?view=executive', '.exec-card']]) {
  test(`${name}: the PDF`, async ({ page }) => {
    await open(page, path, ready);
    const download = page.waitForEvent('download');
    await page.locator('main').getByRole('button', { name: 'Download PDF' }).first().click();
    const content = await readFile(await (await download).path());
    expect(content.subarray(0, 5).toString()).toBe('%PDF-');
  });
}

test('make a status page, open it without an account and delete it', async ({ page, browser, baseURL }) => {
  await open(page, '/?view=status-pages', '.status-pages-view');
  await page.getByRole('button', { name: 'New Status Page' }).click();
  await page.locator('#sp-page-name').fill('UI page');
  await page.locator('#sp-page-slug').fill('ui-page');
  await page.locator('dialog[open]').getByText(MONITORS.loaded.name).click();
  await page.locator('dialog[open]').getByRole('button', { name: /Create|Save/ }).click();
  const card = page.locator('.sp-card', { hasText: 'UI page' });
  await expect(card).toContainText('1 monitor');

  const guest = await (await browser.newContext({ baseURL, bypassCSP: true, reducedMotion: 'reduce', storageState: { cookies: [], origins: [] } })).newPage();
  await guest.goto('/status/ui-page');
  await expect(guest.getByText(MONITORS.loaded.name).first()).toBeVisible();
  // The public does not see addresses, readings or causes.
  await expect(guest.locator('body')).not.toContainText(/uibeta\.test|CPU|Probably/);
  await examine(guest);
  await guest.context().close();

  await card.getByRole('button', { name: 'Delete Status Page' }).click();
  await page.locator('dialog[open]').getByRole('button', { name: 'Delete status page' }).click();
  await expect(card).toHaveCount(0);
});
