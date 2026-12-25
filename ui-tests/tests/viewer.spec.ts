import { MONITORS, expect, monitorId, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('viewer') });

test('a viewer sees everything and no button that the server refuses', async ({ page, admin }) => {
  await open(page, '/', '.fleet-timeline');
  await expect(page.locator('.sidebar-list').getByText(MONITORS.healthy.name)).toBeVisible();
  const offered = async () => (await page.locator('button:visible').allInnerTexts()).map(t => t.trim())
    .filter(t => /^(Add|New|Edit|Delete|Pause|Resume|Check now|Select|Plan|Set cause|Sync|Remove)/.test(t));
  expect(await offered()).toEqual([]);

  await open(page, `/?monitor=${await monitorId(admin, MONITORS.healthy.name)}`, '.monitor-detail-header');
  await page.getByRole('button', { name: 'More actions' }).click();
  expect(await offered()).toEqual([]);
  for (const [path, ready] of [['/?view=incidents', '.inc-row'], ['/?view=status-pages', '.status-pages-view'], ['/?view=hcp', 'main h1']]) {
    await open(page, path, ready);
    expect(await offered(), path).toEqual([]);
  }

  await open(page, '/?view=preferences', '.prefs-tab');
  for (const tab of ['Users', 'Change log', 'Credentials', 'Backup & Restore']) await expect(page.getByRole('tab', { name: tab })).toHaveCount(0);
});
