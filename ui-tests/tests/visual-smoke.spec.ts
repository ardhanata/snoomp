import fs from 'node:fs';
import path from 'node:path';
import { AxeBuilder } from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { DATABASE_ID, DEFAULT_SCREENSHOT_DIR, WEBSITE_ID, WINRM_ID, resolveMockApi } from './visual-fixtures';

const SHOT_DIR = process.env.SCREENSHOT_DIR || DEFAULT_SCREENSHOT_DIR;

async function setupMockSession(page: Page, role: 'admin' | 'viewer' = 'admin') {
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  let winrmMetricsFetched = false;
  const pageErrors: string[] = [];

  page.on('pageerror', err => pageErrors.push(String(err)));

  await page.addInitScript(({ userRole }) => {
    localStorage.setItem('snoomp_token', 'mock-visual-token');
    localStorage.setItem('snoomp_role', userRole);
    localStorage.setItem('snoomp_theme', 'dark');
    localStorage.removeItem('snoomp_user_theme_v1');
  }, { userRole: role });

  await page.route('**/api/**', async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === `/api/dashboard/targets/${WINRM_ID}/metrics`) {
      winrmMetricsFetched = true;
    }
    const result = resolveMockApi(url.pathname, req.method(), role);
    if (!result) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: result.status,
      contentType: 'application/json',
      body: JSON.stringify(result.body),
    });
  });

  // Prevent live WebSocket reconnect loops from spamming errors during static mock checks.
  await page.routeWebSocket('**/ws/**', ws => ws.close());

  page.on('console', msg => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      if (!txt.startsWith('Failed to load resource')) {
        console.warn(`[browser console.error] ${txt}`);
      }
    }
  });

  return {
    wasWinrmMetricsFetched: () => winrmMetricsFetched,
    getPageErrors: () => pageErrors,
  };
}

async function assertNoHorizontalOverflow(page: Page, label: string) {
  const delta = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(delta, `${label}: horizontal overflow ${delta}px`).toBeLessThanOrEqual(0);
}

async function assertGroupByInsideSidebar(page: Page, label: string) {
  const aside = page.locator('aside#sidebar-nav');
  const select = page.locator('#sidebar-group-by-select');
  await expect(aside).toBeVisible();
  await expect(select).toBeVisible();
  const asideBox = await aside.boundingBox();
  const selectBox = await select.boundingBox();
  expect(asideBox, `${label}: aside bounding box`).not.toBeNull();
  expect(selectBox, `${label}: group-by select bounding box`).not.toBeNull();
  expect(selectBox!.x, `${label}: select left inside aside`).toBeGreaterThanOrEqual(asideBox!.x - 1);
  expect(
    selectBox!.x + selectBox!.width,
    `${label}: select right (${selectBox!.x + selectBox!.width}) must stay inside aside right (${asideBox!.x + asideBox!.width})`,
  ).toBeLessThanOrEqual(asideBox!.x + asideBox!.width + 1);
}

async function runAxeCheck(page: Page, label: string) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa'])
    .analyze();
  const summary = violations.map(v => `${v.id} (${v.impact}): ${v.nodes.map(n => n.target.join(' ')).slice(0, 3).join(' | ')}`);
  if (summary.length > 0) {
    console.warn(`[axe] ${label}: ${summary.join(' ; ')}`);
  }
  const critical = violations.filter(v => v.impact === 'critical' || v.impact === 'serious');
  expect(
    critical.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).slice(0, 3).join(' | ')}`),
    `${label}: serious/critical axe violations`,
  ).toEqual([]);
}

test('cockpit unfiltered and filtered layout + Group by alignment', async ({ page }) => {
  const ctx = await setupMockSession(page, 'admin');
  await page.goto('/');
  await expect(page.locator('.fleet-timeline').first()).toBeVisible();
  await page.waitForTimeout(300);

  await assertNoHorizontalOverflow(page, 'cockpit 1440 unfiltered');
  await assertGroupByInsideSidebar(page, 'cockpit 1440 unfiltered');
  await expect(page.locator('.sidebar-status-btn').first()).toContainText('4');
  await runAxeCheck(page, 'cockpit unfiltered');
  await page.screenshot({ path: path.join(SHOT_DIR, '01-cockpit-unfiltered.png'), fullPage: false });

  // Filter by gis-bpdlh tag and verify All tile reflects filtered count (1, not 4).
  await page.locator('aside#sidebar-nav').getByRole('button', { name: 'gis-bpdlh', exact: true }).click();
  await page.waitForTimeout(250);
  await assertNoHorizontalOverflow(page, 'cockpit 1440 filtered');
  await assertGroupByInsideSidebar(page, 'cockpit 1440 filtered');
  await expect(page.locator('.sidebar-status-count.all')).toHaveText('1');
  // The choice shows without color: a check mark takes the place of the dot.
  const chosen = page.locator('aside#sidebar-nav').getByRole('button', { name: 'gis-bpdlh', exact: true });
  await expect(chosen).toHaveAttribute('aria-pressed', 'true');
  await expect(chosen.locator('svg')).toBeVisible();
  await expect(chosen.locator('.tag-chip-dot')).toHaveCount(0);
  await runAxeCheck(page, 'cockpit filtered');
  await page.screenshot({ path: path.join(SHOT_DIR, '02-cockpit-filtered.png'), fullPage: false });

  // Also verify narrower laptop viewport (1280x800).
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.waitForTimeout(200);
  await assertNoHorizontalOverflow(page, 'cockpit 1280 filtered');
  await assertGroupByInsideSidebar(page, 'cockpit 1280 filtered');

  expect(ctx.getPageErrors()).toEqual([]);
});

test('WinRM monitor detail fetches 24h metrics, renders curve, clean volumes and services', async ({ page }) => {
  const ctx = await setupMockSession(page, 'admin');
  await page.goto('/');
  await expect(page.locator('.sidebar-list').getByText('BPDLH-GISDB')).toBeVisible();
  await page.locator('.sidebar-list').getByText('BPDLH-GISDB').click();

  await expect(page.locator('.monitor-detail-header')).toContainText('BPDLH-GISDB', { timeout: 5000 }).catch(async err => {
    const details = await page.locator('summary:has-text("Technical details")').click().then(() => page.locator('pre').innerText()).catch(() => 'none');
    console.error(`[ErrorBoundary details]: ${details}`);
    throw err;
  });
  await expect.poll(() => ctx.wasWinrmMetricsFetched()).toBe(true);

  const curves = page.locator('.resource-history-panel svg .recharts-area-curve');
  await expect(curves).toHaveCount(3);
  for (let i = 0; i < 3; i++) {
    const d = await curves.nth(i).getAttribute('d');
    expect(d && d.length > 30, `curve ${i} should span multiple points, got ${d?.slice(0, 40)}`).toBe(true);
  }

  // Volumes: C: must not duplicate "C:" sub-label, while E: keeps "Data".
  const cRow = page.locator('.volumes-table tbody tr').nth(0);
  const cText = (await cRow.innerText()).replace(/\s+/g, ' ').trim();
  const cMatches = cText.match(/C:/g) ?? [];
  expect(cMatches.length, `C: volume row should show "C:" once, got "${cText}"`).toBe(1);
  const eRow = page.locator('.volumes-table tbody tr').nth(1);
  await expect(eRow).toContainText('Data');

  // Windows Services section renders with icon+text badges.
  await expect(page.locator('.services-table')).toBeVisible();
  await expect(page.locator('.services-table')).toContainText('Spooler');
  await expect(page.locator('.services-table')).toContainText('Running');
  await expect(page.locator('.services-table')).toContainText('Stopped');

  await assertNoHorizontalOverflow(page, 'winrm detail');
  await assertGroupByInsideSidebar(page, 'winrm detail');
  await page.screenshot({ path: path.join(SHOT_DIR, '03-winrm-detail.png'), fullPage: true });
  expect(ctx.getPageErrors()).toEqual([]);
});

test('full-page Add monitor (/monitors/new) has 2-column thresholds and visible sticky bar', async ({ page }) => {
  const ctx = await setupMockSession(page, 'admin');
  await page.goto('/monitors/new');
  await expect(page.locator('#monitor-type')).toBeVisible();
  await page.locator('#monitor-type').selectOption('winrm');
  await page.waitForTimeout(250);

  const grid = page.locator('.monitor-thresholds-grid');
  await expect(grid).toBeVisible();
  const fields = grid.locator('> *');
  const count = await fields.count();
  expect(count).toBeGreaterThanOrEqual(8);

  const boxes = await Promise.all(Array.from({ length: 8 }, (_, i) => fields.nth(i).boundingBox()));
  for (let row = 0; row < 4; row++) {
    const left = boxes[row * 2]!;
    const right = boxes[row * 2 + 1]!;
    expect(Math.abs(left.y - right.y), `threshold row ${row} should align horizontally`).toBeLessThanOrEqual(2);
    expect(right.x, `threshold row ${row} right col should be right of left col`).toBeGreaterThan(left.x + left.width * 0.5);
    if (row > 0) {
      const prev = boxes[(row - 1) * 2]!;
      expect(left.y, `threshold row ${row} should sit below row ${row - 1}`).toBeGreaterThan(prev.y + 20);
    }
  }

  const saveBtn = page.getByRole('button', { name: 'Save Monitor' });
  const saveBox = await saveBtn.boundingBox();
  expect(saveBox).not.toBeNull();
  expect(saveBox!.y + saveBox!.height, 'sticky footer Save Monitor visible in viewport').toBeLessThanOrEqual(951);

  await assertNoHorizontalOverflow(page, 'add monitor winrm');
  await runAxeCheck(page, 'add monitor winrm');
  await page.screenshot({ path: path.join(SHOT_DIR, '04-add-monitor-winrm.png'), fullPage: true });
  expect(ctx.getPageErrors()).toEqual([]);
});

test('Preferences Appearance (admin & viewer) and Scheduled Reports', async ({ page, browser }) => {
  const adminCtx = await setupMockSession(page, 'admin');
  await page.goto('/?view=preferences&section=appearance');
  await expect(page.getByText('Your theme (this browser)')).toBeVisible();
  await expect(page.getByText('Instance default theme')).toBeVisible();

  await page.getByRole('radiogroup', { name: 'Personal theme preset' }).getByRole('radio', { name: /Emerald/ }).click();
  await page.waitForTimeout(200);
  const presetAttr = await page.evaluate(() => document.documentElement.getAttribute('data-preset'));
  const accent = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim());
  const stored = await page.evaluate(() => localStorage.getItem('snoomp_user_theme_v1'));
  expect(presetAttr).toBe('emerald');
  expect(accent.toLowerCase()).toBe('#047857');
  expect(stored).toContain('"emerald"');

  await assertNoHorizontalOverflow(page, 'preferences appearance admin');
  await page.screenshot({ path: path.join(SHOT_DIR, '05-preferences-appearance-admin.png'), fullPage: true });

  await page.getByRole('tab', { name: 'Scheduled Reports' }).click();
  await expect(page.getByText('Weekly Executive PDF')).toBeVisible();
  await assertNoHorizontalOverflow(page, 'preferences scheduled reports');
  await page.screenshot({ path: path.join(SHOT_DIR, '06-preferences-schedules.png'), fullPage: true });
  expect(adminCtx.getPageErrors()).toEqual([]);

  // Viewer role in an isolated browser context so localStorage stays separate from admin.
  const viewerContext = await browser.newContext({ viewport: { width: 1440, height: 950 }, reducedMotion: 'reduce', locale: 'en-GB', timezoneId: 'Asia/Jakarta' });
  const viewerPage = await viewerContext.newPage();
  const viewerCtx = await setupMockSession(viewerPage, 'viewer');
  await viewerPage.goto('/?view=preferences&section=appearance');
  await expect(viewerPage.getByText('Your theme (this browser)')).toBeVisible();
  const instancePresetRadio = viewerPage.getByRole('radiogroup', { name: 'Theme preset', exact: true }).getByRole('radio').first();
  await expect(instancePresetRadio).toBeDisabled();
  await viewerPage.getByRole('radiogroup', { name: 'Personal theme preset' }).getByRole('radio', { name: /Slate/ }).click();
  await viewerPage.waitForTimeout(200);
  const viewerStored = await viewerPage.evaluate(() => localStorage.getItem('snoomp_user_theme_v1'));
  expect(viewerStored).toContain('"slate"');
  await assertNoHorizontalOverflow(viewerPage, 'preferences appearance viewer');
  await viewerPage.screenshot({ path: path.join(SHOT_DIR, '07-preferences-appearance-viewer.png'), fullPage: true });
  expect(viewerCtx.getPageErrors()).toEqual([]);
  await viewerContext.close();
});

/** The stack of the interface tests has no HCP, database or website to show, so these pages use sample data. */
const SAMPLE_PAGES: [string, string, string, string][] = [
  ['hcp', '/?view=hcp', '.hcp-facts', 'Buckets (2)'],
  ['database', `/?monitor=${DATABASE_ID}`, '.db-figures', 'Databases'],
  ['website', `/?monitor=${WEBSITE_ID}`, '.http-steps', 'Show details'],
];

for (const [name, url, ready, next] of SAMPLE_PAGES) {
  for (const theme of ['dark', 'light'] as const) {
    test(`${name}, ${theme}: is accessible, fits each screen and keeps its figures whole`, async ({ page }) => {
      const ctx = await setupMockSession(page, 'admin');
      await page.goto(url);
      await expect(page.locator(ready)).toBeVisible();
      if (theme === 'light') {
        await page.getByRole('button', { name: 'Switch to light theme' }).click();
        await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
      }
      for (const [width, height] of [[1440, 950], [1024, 768], [390, 844]]) {
        await page.setViewportSize({ width, height });
        await page.waitForTimeout(300);
        const label = `${name} ${theme} ${width}`;
        await assertNoHorizontalOverflow(page, label);
        // A figure that is wider than its column would lie over the next one.
        const cut = await page.locator(`${ready} > *`).evaluateAll(all => all.filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.textContent));
        expect(cut, `${label}: figures wider than their column`).toEqual([]);
        await runAxeCheck(page, label);
        await page.screenshot({ path: path.join(SHOT_DIR, `08-${name}-${theme}-${width}.png`), fullPage: true });
      }
      await page.getByRole('button', { name: next }).or(page.getByRole('tab', { name: next })).first().click();
      await assertNoHorizontalOverflow(page, `${name} ${theme}, after "${next}"`);
      await runAxeCheck(page, `${name} ${theme}, after "${next}"`);
      expect(ctx.getPageErrors()).toEqual([]);
    });
  }
}
