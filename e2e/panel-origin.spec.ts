import { expect, test, type Page } from '@playwright/test';
import { account, localUrl, required } from './local';

// G-75: the panel is served on the tenant site's own address, the same origin as its www pages.
// CSRF and the host-bound session cookie depend on it (G-45, G-119).

async function signIn(page: Page, site: string, identity: string) {
  const response = await page.request.post(`${site}/api/method/platform_core.api.auth.get_login_url`, {
    data: { redirect_to: '/panel' }, maxRedirects: 0,
  });
  expect(response.status()).toBe(200);
  const { login_url } = (await response.json()).message;
  expect(new URL(login_url).origin).toBe(identity);
  await page.goto(login_url);
  await page.locator('#username').fill(account);
  await page.locator('#password').fill(required('E2E_KEYCLOAK_PASSWORD'));
  await page.locator('#at-login').click();
  await expect.poll(() => new URL(page.url()).origin).toBe(site);
}

test('the panel opens on the tenant site own address', async ({ page }) => {
  const site = localUrl('tenant1.localhost', 1);
  const identity = localUrl('identity.localhost', 0);
  const foreignRequests: string[] = [];
  await page.route('**/*', async (route) => {
    const origin = new URL(route.request().url()).origin;
    if (origin === site || origin === identity) await route.continue();
    else {
      foreignRequests.push(route.request().url());
      await route.abort();
    }
  });

  await signIn(page, site, identity);

  for (const path of ['/panel', '/panel/settings/users']) {
    const panelRequests: string[] = [];
    const listener = (request: { url(): string }) => panelRequests.push(request.url());
    page.on('request', listener);
    const response = await page.goto(`${site}${path}`);
    await page.waitForLoadState('load');
    page.off('request', listener);

    // The tenant site answers itself. It does not send the browser to another host or to the login page.
    expect(response?.status()).toBe(200);
    expect(new URL(page.url()).origin).toBe(site);
    expect(new URL(page.url()).pathname).toBe(path);
    expect(response?.headers()['cache-control']).toBe('private, no-store');
    expect(await page.locator('meta[name="csrf-token"]').getAttribute('content')).toMatch(/\S/);

    // Every file of the panel page comes from the same origin.
    expect(panelRequests.length).toBeGreaterThan(0);
    for (const url of panelRequests) expect(new URL(url).origin).toBe(site);
  }
  expect(foreignRequests).toEqual([]);
});
