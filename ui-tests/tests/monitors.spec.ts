import { MONITORS, expect, monitorId, ok, open, push, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

test('add, edit, pause and delete a monitor', async ({ page }) => {
  await open(page, '/', '.fleet-timeline');
  await page.getByRole('button', { name: 'Add monitor' }).click();
  await page.locator('#monitor-name').fill('UI added');
  await page.locator('#monitor-type').selectOption('tcp');
  await page.locator('#monitor-host').fill('192.0.2.1');
  await page.locator('#monitor-port').fill('443');
  await page.getByRole('button', { name: 'Save Monitor' }).click();
  await page.locator('.sidebar-list').getByText('UI added').click();
  const detail = page.locator('.monitor-detail-header');
  await expect(detail).toContainText('192.0.2.1:443');

  // The page follows each change at once, without a reload.
  await detail.getByRole('button', { name: 'Pause' }).click();
  await expect(detail.getByRole('button', { name: 'Resume' })).toBeVisible();
  await page.getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('button', { name: 'Edit monitor' }).click();
  await page.locator('#monitor-host').fill('192.0.2.2');
  await page.getByRole('button', { name: 'Save Monitor' }).click();
  await expect(detail).toContainText('192.0.2.2:443');
  await expect(detail.getByRole('button', { name: 'Resume' })).toBeVisible();

  await page.getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('button', { name: 'Delete monitor' }).click();
  await page.locator('dialog[open]').getByRole('button', { name: 'Delete monitor' }).click();
  await expect(page.locator('.fleet-timeline').first()).toBeVisible();
  await expect(page.locator('.sidebar-list').getByText('UI added')).toHaveCount(0);
});

test('an edit keeps the shared credential when the list does not load', async ({ page, admin }) => {
  const shared = await ok(await admin.post('/api/credentials', { data: {
    name: 'UI shared', kind: 'ssh', username: 'ui', password: 'Ui-shared-1', allowed_hosts: ['192.0.2.3'] } }));
  const monitor = await ok(await admin.post('/api/targets', { data: {
    name: 'UI credential', type: 'ssh', host: '192.0.2.3', check_interval: 3600, enabled: false, tags: [], config_json: {},
    credential_id: shared.id } }));
  try {
    await page.route('**/api/credentials', route => route.fulfill({ status: 429, json: { detail: 'Try again.' } }));
    await open(page, `/?monitor=${monitor.id}`, '.monitor-detail-header');
    await page.getByRole('button', { name: 'More actions' }).click();
    await page.getByRole('button', { name: 'Edit monitor' }).click();
    await page.locator('#monitor-name').fill('UI credential 2');
    await page.getByRole('button', { name: 'Save Monitor' }).click();
    await expect(page.locator('.monitor-detail-header')).toContainText('UI credential 2');
    const saved = (await ok(await admin.get('/api/targets'))).find((m: any) => m.id === monitor.id);
    expect(saved.credential_id).toBe(shared.id);
  } finally {
    await ok(await admin.delete(`/api/targets/${monitor.id}`));
    await ok(await admin.delete(`/api/credentials/${shared.id}`));
  }
});

test('change several monitors in one step', async ({ page, admin }) => {
  await open(page, '/?q=UI+', '.fleet-timeline');
  await page.getByRole('button', { name: 'Select', exact: true }).click();
  for (const { name } of [MONITORS.healthy, MONITORS.other]) await page.locator('.sidebar-list').getByText(name).click();
  await expect(page.getByText('2 Selected')).toBeVisible();
  await page.locator('aside').getByRole('button', { name: 'Edit', exact: true }).click();
  await page.getByRole('button', { name: '+ Append' }).click();
  await page.getByPlaceholder(/^Tags to add/).fill('uibatch');
  await page.locator('dialog[open] button[type=submit]').click();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  const tagged = async () => (await ok(await admin.get('/api/targets'))).filter((m: any) => m.tags.includes('uibatch')).map((m: any) => m.name).sort();
  await expect.poll(tagged).toEqual([MONITORS.healthy.name, MONITORS.other.name]);
});

test('a new check shows without a reload', async ({ page, admin }) => {
  const id = await monitorId(admin, MONITORS.other.name);
  await open(page, `/?monitor=${id}`, '.monitor-detail-header');
  await expect(page.locator('.monitor-detail-header')).toContainText('Up');
  await push(admin, id, 99);
  await expect(page.locator('.monitor-detail-header')).toContainText('Critical');
  await expect(page.locator('.error-alert')).toContainText('CPU 99.0%');
  await push(admin, id, 30);
  await expect(page.locator('.monitor-detail-header')).toContainText('Up');
  // The error goes away with the problem.
  await expect(page.locator('.error-alert')).toHaveCount(0);
});

test('the reports of a monitor', async ({ page, admin }) => {
  await open(page, `/?monitor=${await monitorId(admin, MONITORS.healthy.name)}`, '.monitor-detail-header');
  await page.getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('button', { name: 'Reports' }).click();
  const dialog = page.locator('dialog[open]');
  for (const tab of ['Availability', 'Utilization']) {
    await dialog.getByRole('tab', { name: tab }).click();
    // The last one is 24 hours: the longer periods count a new monitor some minutes later.
    for (const hours of ['720', '2160', '24']) await dialog.getByLabel('Report period').selectOption(hours);
    const download = page.waitForEvent('download');
    await dialog.getByRole('button', { name: /PDF/ }).click();
    expect((await download).suggestedFilename()).toMatch(/\.pdf$/);
  }
});

test('a slow answer for one period does not replace the report of the next', async ({ page, admin }) => {
  await open(page, `/?monitor=${await monitorId(admin, MONITORS.healthy.name)}`, '.monitor-detail-header');
  const answered: string[] = [];
  await page.route('**/report?hours=*', async route => {
    const hours = new URL(route.request().url()).searchParams.get('hours')!;
    const answer = await route.fetch();
    if (hours === '168') await new Promise(done => setTimeout(done, 1500));
    // The number of outages shows which period is on the screen.
    await route.fulfill({ response: answer, json: { ...await answer.json(), uptime_pct: 99, total_downtime_sec: 0, mttr_min: null, failures: Number(hours) } });
    answered.push(hours);
  });
  await page.getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('button', { name: 'Reports' }).click();
  await page.locator('dialog[open]').getByLabel('Report period').selectOption('24');
  await expect.poll(() => answered).toEqual(['24', '168']);
  await expect(page.locator('.report-facts')).toContainText('Outages24');
});
