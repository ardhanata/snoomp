import { test as setup } from '@playwright/test';
import { ADMIN, MONITORS, VIEWER, ok, push, signIn, signedIn } from './snoomp';

setup('make the data of the tests', async ({ baseURL, browser }) => {
  if (!ADMIN.password) throw new Error('Set UI_TEST_PASSWORD to the password of the administrator.');
  const { api, token } = await signIn(baseURL!, ADMIN);

  // The smoke test of CI leaves one monitor. More than that is a Snoomp that people use.
  const present = (await ok(await api.get('/api/targets'))).filter((m: any) => !m.name.startsWith('UI '));
  if (present.length > 1) throw new Error(`This Snoomp has ${present.length} monitors. The tests need an empty one.`);

  for (const { name, tags, cpu } of Object.values(MONITORS)) {
    const monitor = await ok(await api.post('/api/targets', { data: { name, type: 'push', host: `${tags[0]}.test`, check_interval: 3600, tags, config_json: {} } }));
    await push(api, monitor.id, cpu);
  }

  await ok(await api.post('/api/auth/register', { data: { username: VIEWER.username, password: 'Ui-viewer-1', role: 'viewer' } }));
  const first = await signIn(baseURL!, { ...VIEWER, password: 'Ui-viewer-1' });
  await ok(await first.api.put('/api/auth/me', { data: { password: VIEWER.password, current_password: 'Ui-viewer-1' } }));

  const viewer = await signIn(baseURL!, VIEWER);
  for (const [role, value] of [['admin', token], ['viewer', viewer.token]] as const) {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.goto(baseURL!);
    await page.evaluate(([t, r]) => { localStorage.setItem('snoomp_token', t); localStorage.setItem('snoomp_role', r); }, [value, role]);
    await context.storageState({ path: signedIn(role) });
    await context.close();
  }
});
