import { expect, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

const GROUPS = {
  'Web and network': ['http', 'ping', 'tcp', 'dns'],
  'Server and device': ['snmp', 'ssh', 'winrm'],
  'Database': ['db', 'mongodb', 'redis'],
  'Push': ['push'],
};

test('the monitor types are in groups', async ({ page }) => {
  await open(page, '/', '.fleet-timeline');
  await page.getByRole('button', { name: 'Add monitor' }).click();
  const select = page.locator('#monitor-type');
  const groups = await select.locator('optgroup').evaluateAll(found => found.map(
    group => [(group as HTMLOptGroupElement).label, Array.from(group.querySelectorAll('option'), o => o.value)]));
  expect(groups).toEqual(Object.entries(GROUPS));
  // No type outside a group.
  await expect(select.locator('> option')).toHaveCount(0);
});
