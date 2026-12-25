import { test as teardown } from '@playwright/test';
import { ADMIN, VIEWER, ok, signIn } from './snoomp';

teardown('delete the data of the tests', async ({ baseURL }) => {
  const { api } = await signIn(baseURL!, ADMIN);
  for (const monitor of await ok(await api.get('/api/targets'))) {
    if (monitor.name.startsWith('UI ')) await ok(await api.delete(`/api/targets/${monitor.id}`));
  }
  for (const page of await ok(await api.get('/api/status-pages/'))) {
    if (page.name.startsWith('UI ')) await ok(await api.delete(`/api/status-pages/${page.id}`));
  }
  const users = await ok(await api.get('/api/auth/users'));
  const viewer = users.find((u: any) => u.username === VIEWER.username);
  if (viewer) await ok(await api.delete(`/api/auth/users/${viewer.id}`));
});
