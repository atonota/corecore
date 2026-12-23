import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { expect, test, type APIRequestContext, type Browser, type Page } from '@playwright/test';
import { localUrl, required } from './local';
import { previewMobileToken } from './mobile-fixture';
import { postMobile } from './mobile-request';
import { bearer, fixtureEmail, requestPressDeletion, resource, signIn, sites, tokenClaims } from './press-session';

const fullPreview = process.env.E2E_FULL_BROWSER_FIXTURES === '1';

const LOGGED_USER = '/api/method/frappe.auth.get_logged_user';
const PRESS_ACCOUNT = '/api/method/press.api.account.get';
const CALLBACK = '/api/method/sign_in.complete';
const IDLE_MS = 60 * 60 * 1000;

async function loggedUser(request: APIRequestContext) {
  const response = await request.get(sites().tenant + LOGGED_USER, { maxRedirects: 0 });
  if ([401, 403].includes(response.status())) return 'Guest';
  expect(response.status()).toBe(200);
  return (await response.json()).message;
}

function mobilePull(token: string, installation: string) {
  return postMobile(sites().tenant + '/api/method/', 'pull', token, installation);
}

async function lifecycleMobile(browser: Browser, request: APIRequestContext, scenario: 'DELETE' | 'REVOKE') {
  if (!fullPreview) {
    return { access: required(`E2E_${scenario}_MOBILE_TOKEN`), installation: required(`E2E_${scenario}_INSTALLATION`),
      refresh: scenario === 'REVOKE' ? required('E2E_REVOKE_MOBILE_REFRESH_TOKEN') : '' };
  }
  const tokens = await previewMobileToken(browser, request, required(`E2E_${scenario}_EMAIL`), required(`E2E_${scenario}_PASSWORD`));
  const installation = randomUUID();
  const registered = await postMobile(sites().tenant + '/api/method/', 'register', tokens.access, installation);
  expect(registered.status, 'preview mobile installation').toBe(200);
  return { ...tokens, installation };
}

function keycloakUser(request: APIRequestContext, subject: string, suffix = '') {
  return request.get(sites().identity + '/admin/realms/platform/users/' + encodeURIComponent(subject) + suffix, {
    headers: bearer(required('E2E_LIFECYCLE_KEYCLOAK_READER_TOKEN')), maxRedirects: 0,
  });
}

test.describe('Press account deletion', () => {
  test.skip(() => process.env.E2E_CHROMIUM_UNAVAILABLE === '1', 'Chromium could not launch.');
  test.skip(() => process.env.E2E_ACCOUNT_DELETION !== '1',
    'Requires the Press deletion page, identity-sync deletion workflow and dedicated synthetic fixtures.');

  test('customer self-deletion closes Press, tenant and mobile access', async ({ browser, page, request }) => {
    test.setTimeout(120_000);
    const { tenant, press } = sites();
    const email = fixtureEmail('E2E_DELETE_EMAIL', 'delete');
    const subject = required('E2E_DELETE_SUBJECT');
    const tenantReader = required('E2E_DELETE_TENANT_READER_COOKIE');
    const pressReader = required('E2E_DELETE_PRESS_READER_COOKIE');
    const pressKey = required('E2E_DELETE_PRESS_AUTHORIZATION');
    const { access: mobileToken, installation } = await lifecycleMobile(browser, request, 'DELETE');
    expect(tokenClaims(mobileToken).sub === subject).toBe(true);
    const readUser = (origin: string, cookie: string, name = email) =>
      resource(request, origin, cookie, 'User', name);
    const pressAccess = () => request.get(press + PRESS_ACCOUNT, {
      headers: { Authorization: pressKey, Cookie: 'sid=Guest' }, maxRedirects: 0,
    });
    const business = {
      doctype: required('E2E_DELETE_RECORD_DOCTYPE'),
      name: required('E2E_DELETE_RECORD_NAME'),
      field: required('E2E_DELETE_RECORD_PERSON_FIELD'),
      anonymous: required('E2E_DELETE_RECORD_ANONYMOUS_VALUE'),
    };
    const readBusinessValue = async () =>
      (await resource(request, tenant, tenantReader, business.doctype, business.name))[business.field];

    const account = await keycloakUser(request, subject);
    expect(account.status()).toBe(200);
    const user = await account.json();
    expect(user.email === email && user.enabled === true).toBe(true);
    expect((await readUser(tenant, tenantReader)).enabled).toBe(1);
    expect((await readUser(press, pressReader)).enabled).toBe(1);
    const pressSession = await pressAccess();
    expect(pressSession.status()).toBe(200);
    expect((await pressSession.json()).message?.user?.name === email).toBe(true);
    expect((await mobilePull(mobileToken, installation)).status).toBe(200);
    const before = await readBusinessValue();
    const anonymous = JSON.parse(business.anonymous);
    expect(before).not.toEqual(anonymous);

    const password = required('E2E_DELETE_PASSWORD');
    expect(await requestPressDeletion(page, email, password)).toMatchObject({ submitted: true });

    await expect.poll(async () => (await keycloakUser(request, subject)).status(), { timeout: 60_000 }).toBe(404);
    const pressAnonymous = required('E2E_DELETE_PRESS_ANONYMOUS_USER');
    const tenantAnonymous = required('E2E_DELETE_TENANT_ANONYMOUS_USER');
    expect((await readUser(press, pressReader, pressAnonymous)).enabled).toBe(0);
    expect((await readUser(tenant, tenantReader, tenantAnonymous)).enabled).toBe(0);
    for (const [origin, cookie] of [[press, pressReader], [tenant, tenantReader]]) {
      const previous = await request.get(origin + '/api/resource/User/' + encodeURIComponent(email), {
        headers: { Cookie: cookie }, maxRedirects: 0,
      });
      expect(previous.status()).toBe(404);
    }
    expect([401, 403]).toContain((await pressAccess()).status());
    expect([401, 403]).toContain((await mobilePull(mobileToken, installation)).status);
    expect(await readBusinessValue()).toEqual(anonymous);
  });
});

test('administrator revocation also terminates the Keycloak mobile session', async ({ browser, request }) => {
  test.skip(process.env.E2E_MOBILE_SESSION_REVOKE !== '1',
    'Requires mobile bearer authentication, the administrator approval tool and identity-sync session revocation.');
  test.setTimeout(90_000);
  const { identity, tenant } = sites();
  const subject = required('E2E_REVOKE_SUBJECT');
  const { access: token, installation, refresh: refreshToken } = await lifecycleMobile(browser, request, 'REVOKE');
  const { sid, sub, preferred_username } = tokenClaims(token);
  expect(typeof sid === 'string' && sid.length > 0 && sub === subject
    && /^e2e-revoke-[a-z0-9-]+@example\.test$/.test(preferred_username)).toBe(true);

  const sessions = async () => {
    const response = await keycloakUser(request, subject, '/sessions');
    expect(response.status()).toBe(200);
    const rows: { id: string }[] = await response.json();
    return rows.some(({ id }) => id === sid);
  };
  const refresh = (refreshToken: string) => request.post(identity + '/realms/platform/protocol/openid-connect/token', {
    form: { grant_type: 'refresh_token', client_id: required('E2E_MOBILE_CLIENT_ID'), refresh_token: refreshToken },
    maxRedirects: 0,
  });
  expect(await sessions()).toBe(true);
  expect((await mobilePull(token, installation)).status).toBe(200);
  const rotated = await refresh(refreshToken);
  expect(rotated.status()).toBe(200);
  const next = (await rotated.json()).refresh_token;
  expect(typeof next).toBe('string');

  const method = tenant + '/api/method/platform_core.api.ai.';
  const headers = {
    Cookie: required('E2E_REVOKE_ADMIN_COOKIE'),
    'X-Frappe-CSRF-Token': required('E2E_REVOKE_ADMIN_CSRF'),
    'Mcp-Conversation-Id': randomUUID(),
  };
  const proposal = await request.post(method + 'mcp', {
    headers, maxRedirects: 0, data: {
      jsonrpc: '2.0', id: randomUUID(), method: 'tools/call',
      params: { name: 'plt_revoke_mobile_installation', arguments: { installation_id: installation } },
    },
  });
  expect(proposal.status()).toBe(200);
  const result = (await proposal.json()).result;
  expect(result.isError).toBe(false);
  const { proposal_id, status } = result.structuredContent;
  expect(status).toBe('approval_required');
  expect(await sessions()).toBe(true);

  const preview = await request.get(method + 'get_proposal', { headers, params: { proposal_id }, maxRedirects: 0 });
  expect(preview.status()).toBe(200);
  const { digest } = (await preview.json()).message;
  const approved = await request.post(method + 'approve_proposal', {
    headers, data: { proposal_id, digest }, maxRedirects: 0,
  });
  expect(approved.status()).toBe(200);
  expect((await approved.json()).message.executed).toBe(true);
  await expect.poll(sessions, { timeout: 30_000 }).toBe(false);
  expect([401, 403]).toContain((await mobilePull(token, installation)).status);
  const denied = await refresh(next);
  expect(denied.status()).toBe(400);
  expect((await denied.json()).error).toBe('invalid_grant');
});

async function keycloakStillSignedIn(page: Page) {
  const { identity, tenant } = sites();
  const redirect = fullPreview ? new URL(required('E2E_MOBILE_REDIRECT_URI')) : new URL(tenant + CALLBACK);
  const client = fullPreview ? required('E2E_SSO_PROBE_CLIENT') : 'site-tenant1';
  const state = randomUUID();
  const challenge = createHash('sha256').update(randomBytes(32).toString('base64url')).digest('base64url');
  const url = new URL(identity + '/realms/platform/protocol/openid-connect/auth');
  url.search = new URLSearchParams({
    client_id: client, response_type: 'code', scope: 'openid', state, prompt: 'none',
    redirect_uri: redirect.href, code_challenge: challenge, code_challenge_method: 'S256',
  }).toString();
  const response = await page.request.get(url.href, { maxRedirects: 0 });
  const location = response.headers().location;
  if (!location) return false;
  const callback = new URL(location, identity);
  // Do not follow the callback. The Keycloak probe must not touch the tenant session.
  return callback.origin === redirect.origin && callback.pathname === redirect.pathname
    && callback.searchParams.get('state') === state && callback.searchParams.has('code');
}

test.describe('Employee idle session', () => {
  test.skip(() => process.env.E2E_CHROMIUM_UNAVAILABLE === '1', 'Chromium could not launch.');
  test.skip(() => process.env.E2E_EMPLOYEE_IDLE !== '1',
      'Requires the employee one-hour idle configuration and the tenant forced re-authentication flow.');

  test('employee must authenticate again after one hour idle despite live Keycloak SSO', async ({ page }) => {
    test.setTimeout(IDLE_MS + 180_000);
    const email = fixtureEmail('E2E_EMPLOYEE_EMAIL', 'employee');
    const password = required('E2E_EMPLOYEE_PASSWORD');
    await signIn(page, email, password);
    await expect.poll(() => loggedUser(page.request)).toBe(email);
    expect(await keycloakStillSignedIn(page)).toBe(true);
    const started = Date.now();
    await new Promise((resolve) => setTimeout(resolve, 55 * 60 * 1000));
    expect(await keycloakStillSignedIn(page)).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, started + IDLE_MS + 2000 - Date.now())));
    expect(await keycloakStillSignedIn(page)).toBe(true);

    await expect.poll(() => loggedUser(page.request)).toBe('Guest');
    await signIn(page, email, password);
    await expect.poll(() => loggedUser(page.request)).toBe(email);
  });
});
