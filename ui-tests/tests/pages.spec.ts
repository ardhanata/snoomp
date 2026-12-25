import { MONITORS, examine, expect, monitorId, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

const PAGES: [string, string, string][] = [
  ['Cockpit', '/', '.fleet-timeline'],
  ['Executive summary', '/?view=executive', '.exec-card'],
  ['Incidents', '/?view=incidents', '.inc-row'],
  ['Maintenance', '/?view=incidents&incTab=maintenance', '.inc-tabs'],
  ['Status pages', '/?view=status-pages', '.status-pages-view'],
  ['HCP storage', '/?view=hcp', 'main h1'],
];

for (const [name, path, ready] of PAGES) {
  test(`${name}: opens, is accessible and fits a telephone`, async ({ page }) => {
    await open(page, path, ready);
    await examine(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await examine(page);
  });
}

test('the page of a monitor: opens, is accessible and fits a telephone', async ({ page, admin }) => {
  await open(page, `/?monitor=${await monitorId(admin, MONITORS.loaded.name)}`, '.monitor-detail-header');
  await expect(page.getByRole('heading', { name: 'Resource history' })).toBeVisible();
  await examine(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await examine(page);
});

test('each section of Preferences', async ({ page }) => {
  await open(page, '/?view=preferences', '.prefs-tab');
  const tabs = page.locator('.prefs-tab');
  expect(await tabs.count()).toBeGreaterThan(8);
  for (let n = 0; n < await tabs.count(); n++) {
    await tabs.nth(n).click();
    await expect(tabs.nth(n)).toHaveAttribute('aria-selected', 'true');
    await examine(page);
  }
});

test('the light theme', async ({ page }) => {
  await open(page, '/', '.fleet-timeline');
  await page.getByRole('button', { name: 'Switch to light theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await examine(page);
});

/** One of these stopped the whole Incidents page once. */
test('every choice of period, filter and grouping', async ({ page }) => {
  for (const [name, path, ready] of PAGES.slice(0, 4)) {
    await open(page, path, ready);
    const chips = page.locator('main .filter-chip:not([disabled]), main .segmented-btn');
    for (let n = 0, count = await chips.count(); n < count; n++) {
      const chip = chips.nth(n);
      if (!(await chip.count()) || !(await chip.isVisible())) continue;
      const label = await chip.innerText();
      await chip.click();
      await expect(page.locator('main h1').first(), `${name}, after "${label}"`).toBeVisible();
      await expect(page.getByText('stopped rendering'), `${name}, after "${label}"`).toHaveCount(0);
    }
  }
});
