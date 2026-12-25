import { ADMIN, expect, ok, test } from './snoomp';

test('a wrong password is refused, the correct one opens the Cockpit, and sign out closes it', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('Username').fill(ADMIN.username);
  await page.locator('#login-password').fill('not-the-password');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('alert')).toBeVisible();

  await page.locator('#login-password').fill(ADMIN.password);
  await page.keyboard.press('Enter');
  await expect(page.locator('.fleet-timeline').first()).toBeVisible();

  await page.getByRole('button', { name: 'User account menu' }).click();
  await page.getByRole('button', { name: /sign out|log ?out/i }).click();
  await expect(page.getByRole('heading', { name: 'Sign in to Snoomp' })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('snoomp_token'))).toBeNull();
});

test('forgot password, and a reset link that is not valid', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Forgot password?' }).click();
  await expect(page.getByRole('heading', { name: 'Reset your password' })).toBeVisible();
  await page.goto('/reset-password?token=wrong');
  await expect(page.getByText('The reset link is not valid. Request a new link.').first()).toBeVisible();
});

test('a temporary password must be replaced at the first sign-in', async ({ page, admin }) => {
  const user = await ok(await admin.post('/api/auth/register', { data: { username: 'ui-new', password: 'Temporary-1', role: 'editor' } }));
  await page.goto('/');
  await page.getByLabel('Username').fill('ui-new');
  await page.locator('#login-password').fill('Temporary-1');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Choose a new password' })).toBeVisible();
  await page.locator('#reset-new-password').fill('My-own-123');
  await page.locator('#reset-confirm-password').fill('My-own-124');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('alert')).toContainText('The two passwords are different.');
  await page.locator('#reset-confirm-password').fill('My-own-123');
  await page.keyboard.press('Enter');
  await expect(page.locator('.fleet-timeline').first()).toBeVisible();
  await ok(await admin.delete(`/api/auth/users/${user.id}`));
});
