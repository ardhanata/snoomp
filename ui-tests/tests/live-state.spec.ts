import { examine, expect, open, signedIn, test } from './snoomp';

test.use({ storageState: signedIn('admin') });

test('the top bar follows the live connection', async ({ page }) => {
  let down = true;
  await page.routeWebSocket(/\/api\/ws\?/, socket => {
    if (down) socket.close();
    else socket.connectToServer();
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, '/', '.fleet-timeline');

  const state = page.locator('nav.top-navbar').getByRole('status');
  await expect(state.getByText('Offline', { exact: true })).toBeVisible();
  await expect(state).toContainText('The data can be out of date.');
  await expect(state).toHaveAttribute('title', /Snoomp tries to connect again/);
  await examine(page);

  down = false;
  // The wait between two attempts doubles, up to 30 seconds.
  await expect(state).toHaveText('Live', { timeout: 35_000 });
  await expect(state).not.toHaveAttribute('title');
});
