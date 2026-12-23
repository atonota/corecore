import { createHmac, randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { expect, type Page } from '@playwright/test';

// Environment values come from the .env file written by bin/theme-dev.sh.
const envPath = fileURLToPath(new URL('../.env', pathToFileURL(__filename)));
const env = Object.fromEntries(
  readFileSync(envPath, 'utf8')
    .split('\n')
    .filter((line) => line.includes('=') && !line.startsWith('#'))
    .map((line) => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]),
);

export const KC = env.KC_PUBLIC_URL;
export const MAILPIT = `http://127.0.0.1:${env.MAILPIT_UI_PORT}`;
export const REALM = 'theme-test';
/** Address of the account deletion page of the test environment. It comes from the IDENTITY_ACCOUNT_DELETION_URL variable. */
export const ACCOUNT_DELETION_URL: string = env.IDENTITY_ACCOUNT_DELETION_URL ?? '';
/** Brand name of the test environment. It comes from the IDENTITY_BRAND_NAME variable, never from the theme. */
export const BRAND: string = env.IDENTITY_BRAND_NAME ?? '';
/**
 * Login theme of the test realm (AJA-4507). It comes from the IDENTITY_LOGIN_THEME variable.
 * "identity" is the current theme. "atonota" is the new theme of decision note 0021.
 * bin/theme-dev.sh sets it in the test realm. The realms that the tests create get it here.
 */
export const LOGIN_THEME: string = env.IDENTITY_LOGIN_THEME ?? 'identity';
/**
 * Reads a secret test value. The value comes from the environment or from the .env file that
 * bin/theme-dev.sh writes. The repository holds no test secret. The value is never printed.
 */
function requiredSecret(name: string): string {
  const value = process.env[name] ?? env[name];
  if (!value) throw new Error(`${name} is not set. Run bin/theme-dev.sh up first. It writes a random value to test/.env.`);
  return value;
}

/** Password of the made-up test users. Random for each test environment. */
export const PASSWORD = requiredSecret('IDENTITY_TEST_PASSWORD');
/** TOTP secret of the made-up test users. Random for each test environment. */
export const TOTP_SECRET = requiredSecret('IDENTITY_TEST_TOTP_SECRET');

let cachedToken: { value: string; until: number } | undefined;

async function adminToken(): Promise<string> {
  if (cachedToken && cachedToken.until > Date.now()) return cachedToken.value;
  const res = await fetch(`${KC}/realms/master/protocol/openid-connect/token`, {
    method: 'POST',
    body: new URLSearchParams({
      grant_type: 'password',
      client_id: 'admin-cli',
      username: env.KC_BOOTSTRAP_ADMIN_USERNAME,
      password: env.KC_BOOTSTRAP_ADMIN_PASSWORD,
    }),
  });
  if (!res.ok) throw new Error(`Yönetici belirteci alınamadı: ${res.status}`);
  const body = (await res.json()) as { access_token: string };
  cachedToken = { value: body.access_token, until: Date.now() + 30_000 };
  return body.access_token;
}

export async function admin(path: string, init: { method?: string; body?: unknown } = {}, realm = REALM): Promise<Response> {
  return fetch(`${KC}/admin/realms/${realm}${path}`, {
    method: init.method ?? 'GET',
    headers: { authorization: `Bearer ${await adminToken()}`, 'content-type': 'application/json' },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
}

type UserOptions = {
  requiredActions?: string[];
  totp?: boolean;
  webauthn?: boolean;
  locale?: string;
  emailVerified?: boolean;
  /**
   * Marks the user as a customer: grants the realm role "request-account-deletion". An employee does not have it.
   * The role only shows the link to the deletion page. It gives no permission inside Keycloak.
   */
  customer?: boolean;
  /** Realm that gets the user. Default: the test realm. */
  realm?: string;
};

/** Creates a made-up user. The email domain `ornek.test` is a reserved test domain. */
export async function createUser(options: UserOptions = {}): Promise<string> {
  const email = `deneme-${randomUUID().slice(0, 12)}@ornek.test`;
  const credentials: Record<string, unknown>[] = [{ type: 'password', value: PASSWORD, temporary: false }];
  if (options.totp) {
    credentials.push({
      type: 'otp',
      userLabel: 'Telefon',
      secretData: JSON.stringify({ value: TOTP_SECRET }),
      credentialData: JSON.stringify({ subType: 'totp', digits: 6, period: 30, algorithm: 'HmacSHA1', counter: 0 }),
    });
  }
  if (options.webauthn) {
    // A made-up security key record, only for showing the screen. It cannot be used to sign in.
    credentials.push({
      type: 'webauthn',
      userLabel: 'Deneme anahtarı',
      secretData: '{}',
      credentialData: JSON.stringify({
        aaguid: '00000000-0000-0000-0000-000000000000',
        credentialId: Buffer.from(randomUUID()).toString('base64'),
        counter: 0,
        credentialPublicKey: 'pQECAyYgASFYIA',
        attestationStatementFormat: 'none',
        transports: ['usb'],
      }),
    });
  }
  const realm = options.realm ?? REALM;
  const res = await admin('/users', {
    method: 'POST',
    body: {
      username: email,
      email,
      enabled: true,
      emailVerified: options.emailVerified ?? true,
      firstName: 'Deneme',
      lastName: 'Kullanıcı',
      attributes: options.locale ? { locale: [options.locale] } : undefined,
      requiredActions: options.requiredActions ?? [],
      credentials,
    },
  }, realm);
  if (res.status !== 201) throw new Error(`Kullanıcı açılamadı: ${res.status} ${await res.text()}`);
  if (options.customer) await grantCustomerRole(res.headers.get('location')!.split('/').pop()!, realm);
  return email;
}

/** Turns on the security key step in the login flow. Changes only the test realm. */
export async function enableWebAuthnSecondFactor(): Promise<void> {
  const executions = (await (await admin('/authentication/flows/browser/executions')).json()) as {
    id: string;
    providerId?: string;
    requirement: string;
  }[];
  const execution = executions.find((item) => item.providerId === 'webauthn-authenticator');
  if (!execution) throw new Error('webauthn-authenticator adımı bulunamadı');
  if (execution.requirement === 'ALTERNATIVE') return;
  const res = await admin('/authentication/flows/browser/executions', {
    method: 'PUT',
    body: { ...execution, requirement: 'ALTERNATIVE' },
  });
  if (!res.ok) throw new Error(`Akış değişmedi: ${res.status}`);
}

/** RFC 6238 one-time code. The key is plain text (the value in the Keycloak record). */
export function totp(secret: string | Buffer = TOTP_SECRET, at = Date.now()): string {
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(at / 30_000)));
  const digest = createHmac('sha1', secret).update(counter).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  const code = (digest.readUInt32BE(offset) & 0x7fffffff) % 1_000_000;
  return code.toString().padStart(6, '0');
}

export function base32Decode(text: string): Buffer {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  let bits = '';
  for (const char of text.replace(/[\s=]/g, '').toUpperCase()) {
    const index = alphabet.indexOf(char);
    if (index < 0) throw new Error(`Base32 dışı karakter: ${char}`);
    bits += index.toString(2).padStart(5, '0');
  }
  const bytes = bits.match(/.{8}/g) ?? [];
  return Buffer.from(bytes.map((byte) => Number.parseInt(byte, 2)));
}

/** Opens the login screen. The account console client requires PKCE, so a fixed challenge value is given. */
export function loginUrl(locale?: string, realm = REALM, server = KC): string {
  const params = new URLSearchParams({
    client_id: 'account-console',
    redirect_uri: `${server}/realms/${realm}/account/`,
    response_type: 'code',
    scope: 'openid',
    code_challenge: 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM',
    code_challenge_method: 'S256',
  });
  if (locale) params.set('ui_locales', locale);
  return `${server}/realms/${realm}/protocol/openid-connect/auth?${params}`;
}

export async function openLogin(page: Page, locale?: string): Promise<void> {
  await page.goto(loginUrl(locale));
  await expect(page.locator('#at-form-login')).toBeVisible();
}

export async function submitPassword(page: Page, email: string, password = PASSWORD): Promise<void> {
  const username = page.locator('#username');
  const secret = page.locator('#password');
  // While the page loads, it moves focus to the first field. Text typed in that moment can land in the
  // wrong field. So the test waits for the "load" event and submits only when both fields hold the
  // right text. The check never prints the values.
  await expect(username).toBeVisible({ timeout: 20_000 });
  await page.waitForLoadState('load');
  await expect(async () => {
    await username.fill(email);
    await secret.fill(password);
    expect((await username.inputValue()) === email, 'the email field holds the email').toBe(true);
    expect((await secret.inputValue()) === password, 'the password field holds the password').toBe(true);
  }).toPass({ timeout: 20_000 });
  await page.locator('#at-login').click();
}

export type Screen = { name: string; open: (page: Page) => Promise<void> };

/** Screens in the task scope: login, registration, password reset, TOTP and passkey. */
export const screens: Screen[] = [
  { name: 'sign-in', open: (page) => openLogin(page) },
  {
    name: 'sign-in-error',
    open: async (page) => {
      await openLogin(page);
      await submitPassword(page, 'yok@ornek.test', 'yanlis-parola');
      await expect(page.locator('#input-error-username')).toBeVisible();
    },
  },
  {
    // Both fields are empty. Each field names its own empty state (AJA-1125).
    name: 'sign-in-empty',
    open: async (page) => {
      await openLogin(page);
      await page.waitForLoadState('load');
      await page.locator('#at-login').click();
      await expect(page.locator('#input-error-username')).toBeVisible();
      await expect(page.locator('#input-error-password')).toBeVisible();
    },
  },
  {
    name: 'register',
    open: async (page) => {
      await openLogin(page);
      await page.locator('#at-registration a').click();
      await expect(page.locator('#kc-register-form')).toBeVisible();
    },
  },
  {
    name: 'register-error',
    open: async (page) => {
      await openLogin(page);
      await page.locator('#at-registration a').click();
      await page.locator('#kc-register-form [type=submit]').click();
      await expect(page.locator('#input-error-email')).toBeVisible();
    },
  },
  {
    name: 'password-reset',
    open: async (page) => {
      await openLogin(page);
      await page.locator('a[href*="reset-credentials"]').click();
      await expect(page.locator('#at-reset-password-form')).toBeVisible();
    },
  },
  {
    name: 'password-update',
    open: async (page) => {
      const email = await createUser({ requiredActions: ['UPDATE_PASSWORD'] });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#kc-passwd-update-form')).toBeVisible();
    },
  },
  {
    name: 'totp-setup',
    open: async (page) => {
      const email = await createUser({ requiredActions: ['CONFIGURE_TOTP'] });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#kc-totp-settings-form')).toBeVisible();
    },
  },
  {
    name: 'totp-sign-in',
    open: async (page) => {
      const email = await createUser({ totp: true });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#kc-otp-login-form')).toBeVisible();
    },
  },
  {
    name: 'passkey-register',
    open: async (page) => {
      const email = await createUser({ requiredActions: ['webauthn-register-passwordless'] });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#registerWebAuthn')).toBeVisible();
    },
  },
  {
    name: 'passkey-sign-in',
    open: async (page) => {
      await enableWebAuthnSecondFactor();
      const email = await createUser({ webauthn: true });
      await openLogin(page);
      await submitPassword(page, email);
      // The sign-in page has its own passkey button with the same id (Keycloak's passkeys.ftl).
      // WebKit can send the form after the click has returned, so that button is still on screen here.
      // The step waits for the passkey page itself and for its "load" event (AJA-5908).
      await expect(page.locator('body[data-page-id="login-webauthn-authenticate"]')).toBeAttached({ timeout: 20_000 });
      await page.waitForLoadState('load');
      await expect(page.locator('#authenticateWebAuthnButton')).toBeVisible();
    },
  },
  {
    // The user has both an authenticator app and a security key. The "try another way" link (`doTryAnotherWay`) opens the option list.
    name: 'sign-in-method',
    open: async (page) => {
      await enableWebAuthnSecondFactor();
      const email = await createUser({ totp: true, webauthn: true });
      await openLogin(page);
      await submitPassword(page, email);
      await page.locator('#try-another-way').click();
      await expect(page.locator('.at-choice').first()).toBeVisible();
    },
  },
  {
    name: 'email-verification',
    open: async (page) => {
      const email = await createUser({ requiredActions: ['VERIFY_EMAIL'], emailVerified: false });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#at-resend')).toBeVisible();
    },
  },
  {
    name: 'passkey-error',
    open: async (page) => {
      // The browser key window cannot open in a test. The refusal is simulated here.
      await page.addInitScript(() => {
        const reject = () => Promise.reject(new DOMException('Deneme reddi', 'NotAllowedError'));
        Object.defineProperty(navigator, 'credentials', { value: { create: reject, get: reject } });
      });
      const email = await createUser({ requiredActions: ['webauthn-register-passwordless'] });
      await openLogin(page);
      await submitPassword(page, email);
      // The page script binds the button after it loads. A click that comes earlier does nothing,
      // so the click is repeated until the error form arrives.
      const errorForm = page.locator('#kc-error-credential-form');
      await expect(async () => {
        if ((await errorForm.count()) === 0) await page.locator('#registerWebAuthn').click({ timeout: 2_000 }).catch(() => undefined);
        await expect(errorForm).toBeAttached({ timeout: 2_000 });
      }).toPass({ timeout: 30_000 });
    },
  },
  // Screens added for the technical debt "some theme screens are not tested".
  {
    name: 'update-profile',
    open: async (page) => {
      const email = await createUser({ requiredActions: ['UPDATE_PROFILE'] });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#kc-update-profile-form')).toBeVisible({ timeout: 20_000 });
    },
  },
  {
    name: 'recovery-codes-setup',
    open: async (page) => {
      const email = await createUser({ requiredActions: ['CONFIGURE_RECOVERY_AUTHN_CODES'] });
      await openLogin(page);
      await submitPassword(page, email);
      await expect(page.locator('#kc-recovery-codes-settings-form')).toBeVisible({ timeout: 20_000 });
    },
  },
  {
    name: 'delete-credential',
    open: async (page) => {
      // The account console sends the user here to remove a sign-in method. The user must prove the identity first.
      const email = await createUser({ totp: true });
      const [user] = (await (await admin(`/users?exact=true&email=${encodeURIComponent(email)}`)).json()) as { id: string }[];
      const credentials = (await (await admin(`/users/${user.id}/credentials`)).json()) as { id: string; type: string }[];
      const otp = credentials.find((credential) => credential.type === 'otp')!;
      await page.goto(`${loginUrl()}&kc_action=${encodeURIComponent(`delete_credential:${otp.id}`)}`);
      await submitPassword(page, email);
      await expect(page.locator('#otp')).toBeVisible({ timeout: 20_000 });
      await page.locator('#otp').fill(totp());
      await page.locator('#at-login').click();
      await expect(page.locator('#kc-accept')).toBeVisible({ timeout: 20_000 });
    },
  },
  {
    name: 'sign-out-confirm',
    open: async (page) => {
      await page.goto(`${KC}/realms/${REALM}/protocol/openid-connect/logout`);
      await expect(page.locator('#at-logout')).toBeVisible({ timeout: 20_000 });
    },
  },
  {
    name: 'signed-out',
    open: async (page) => {
      await page.goto(`${KC}/realms/${REALM}/protocol/openid-connect/logout`);
      await page.locator('#at-logout').click();
      await expect(page.locator('#kc-info-message')).toBeVisible({ timeout: 20_000 });
    },
  },
  {
    name: 'error',
    open: async (page) => {
      // An application that Keycloak does not know. This is what a broken sign-in link looks like.
      await page.goto(`${KC}/realms/${REALM}/protocol/openid-connect/auth?client_id=unknown-application&response_type=code`);
      await expect(page.locator('#kc-error-message')).toBeVisible({ timeout: 20_000 });
    },
  },
  {
    name: 'page-expired',
    open: async (page) => {
      const email = await createUser({ totp: true });
      await openLogin(page);
      const firstStep = (await page.locator('#at-form-login').getAttribute('action'))!;
      await submitPassword(page, email);
      await expect(page.locator('#otp')).toBeVisible({ timeout: 20_000 });
      // The address of the first step is now out of date. A restored tab or an old link opens it like this.
      await page.goto(firstStep);
      await expect(page.locator('#loginRestartLink')).toBeVisible({ timeout: 20_000 });
    },
  },
];

export const screen = (name: string): Screen => {
  const found = screens.find((item) => item.name === name);
  if (!found) throw new Error(`Ekran yok: ${name}`);
  return found;
};

/** Realm role that marks a customer. The account console provider shows the deletion link only to this role. */
export const CUSTOMER_ROLE = 'request-account-deletion';

async function grantCustomerRole(userId: string, realm = REALM): Promise<void> {
  // The role is created on first use. A second create answers 409, which is fine.
  const created = await admin('/roles', { method: 'POST', body: { name: CUSTOMER_ROLE, description: 'May ask for the deletion of the own account' } }, realm);
  if (!created.ok && created.status !== 409) throw new Error(`Could not create ${CUSTOMER_ROLE}: ${created.status}`);
  const role = await (await admin(`/roles/${CUSTOMER_ROLE}`, {}, realm)).json();
  const res = await admin(`/users/${userId}/role-mappings/realm`, { method: 'POST', body: [role] }, realm);
  if (!res.ok) throw new Error(`Could not grant ${CUSTOMER_ROLE}: ${res.status}`);
}

/**
 * Grants Keycloak's own "delete-account" role of the "account" client.
 * The product grants this role to nobody. Tests use it to prove that it does not show the deletion link.
 */
export async function grantStockDeleteRole(email: string): Promise<void> {
  const [user] = (await (await admin(`/users?exact=true&email=${encodeURIComponent(email)}`)).json()) as { id: string }[];
  const [client] = (await (await admin('/clients?clientId=account')).json()) as { id: string }[];
  const role = await (await admin(`/clients/${client.id}/roles/delete-account`)).json();
  const res = await admin(`/users/${user.id}/role-mappings/clients/${client.id}`, { method: 'POST', body: [role] });
  if (!res.ok) throw new Error(`Could not grant delete-account: ${res.status}`);
}

/** Reads the current state of Keycloak's "delete_account" required action. Nothing in the tests changes it in the test realm. */
export async function keycloakDeleteActionEnabled(realm = REALM): Promise<boolean> {
  return ((await (await admin('/authentication/required-actions/delete_account', {}, realm)).json()) as { enabled: boolean }).enabled;
}

/**
 * A second realm that is set up wrongly on purpose: Keycloak's "delete_account" action is switched on.
 * It is created from the realm file of the test realm. The test realm itself is never changed, so its own setting stays
 * exactly as the realm file installed it and a wrong start setting cannot be hidden.
 */
export const MISCONFIGURED_REALM = 'theme-test-delete-action-on';

/** Creates the wrongly configured realm when it does not exist yet and switches the delete action on in it. */
export async function ensureMisconfiguredRealm(): Promise<void> {
  if (!(await admin('', {}, MISCONFIGURED_REALM)).ok) {
    // The realm file of the test realm is the source, so both realms start with the same settings.
    const source = JSON.parse(readFileSync(new URL('../realm/theme-test-realm.json', pathToFileURL(__filename)), 'utf8')) as Record<string, unknown>;
    const created = await fetch(`${KC}/admin/realms`, {
      method: 'POST',
      headers: { authorization: `Bearer ${await adminToken()}`, 'content-type': 'application/json' },
      body: JSON.stringify({ ...source, realm: MISCONFIGURED_REALM, loginTheme: LOGIN_THEME }),
    });
    // Another worker may have created the realm a moment ago. That answers 409. The realm must exist afterwards.
    if (!created.ok && created.status !== 409) throw new Error(`Could not create ${MISCONFIGURED_REALM}: ${created.status} ${await created.text()}`);
    if (!(await admin('', {}, MISCONFIGURED_REALM)).ok) throw new Error(`${MISCONFIGURED_REALM} does not exist after its creation`);
  }
  const path = '/authentication/required-actions/delete_account';
  const action = (await (await admin(path, {}, MISCONFIGURED_REALM)).json()) as { enabled: boolean };
  if (!action.enabled) {
    const res = await admin(path, { method: 'PUT', body: { ...action, enabled: true } }, MISCONFIGURED_REALM);
    if (!res.ok) throw new Error(`Could not switch delete_account on in ${MISCONFIGURED_REALM}: ${res.status}`);
  }
}

/** Returns true when a user with this email still exists in the test realm. */
export async function userExists(email: string, realm = REALM): Promise<boolean> {
  const users = (await (await admin(`/users?exact=true&email=${encodeURIComponent(email)}`, {}, realm)).json()) as unknown[];
  return users.length > 0;
}

/** Ends every session of the user on the server, as an expired or revoked session would. The browser keeps its cookies. */
export async function endSessions(email: string, realm = REALM): Promise<void> {
  const [user] = (await (await admin(`/users?exact=true&email=${encodeURIComponent(email)}`, {}, realm)).json()) as { id: string }[];
  const res = await admin(`/users/${user.id}/logout`, { method: 'POST' }, realm);
  if (!res.ok) throw new Error(`Could not end the sessions: ${res.status}`);
}

/**
 * Realm for the account console screens that the test realm keeps off: linked accounts, groups,
 * organizations and a multi-value select field. Those features add menu items to every console page,
 * so they live in their own realm. The test realm and its reference images stay as they are.
 */
export const FEATURES_REALM = 'theme-test-features';

type FeaturesFile = {
  realm: Record<string, unknown>;
  organizations: { alias: string }[];
  userProfileAttributes: { name: string }[];
};

const readJson = <T>(path: string): T => JSON.parse(readFileSync(new URL(path, pathToFileURL(__filename)), 'utf8')) as T;

/** Finds an organization of the features realm by its alias. The search parameter of the API matches names, not aliases. */
async function findOrganization(alias: string, realm = FEATURES_REALM): Promise<{ id: string } | undefined> {
  const all = (await (await admin('/organizations?first=0&max=100&briefRepresentation=true', {}, realm)).json()) as { id: string; alias: string }[];
  return all.find((item) => item.alias === alias);
}

/**
 * Runs one setup step that several workers may run at the same moment.
 * Only one worker wins. Keycloak answers the others with 409 or, when two requests overlap, with 500.
 * So the answer of a failed request is not trusted. The step counts as done when `done` finds the result on the server.
 * A caller that lost waits a little and looks again, because the winner may still be writing.
 */
async function settle(what: string, done: () => Promise<boolean>, attempt: () => Promise<Response>): Promise<void> {
  let last = 'no request was sent';
  for (let round = 1; round <= 10; round += 1) {
    if (await done()) return;
    const res = await attempt();
    if (res.ok) return;
    last = `${res.status} ${await res.text()}`;
    await new Promise((resolve) => setTimeout(resolve, 300 * round));
  }
  if (await done()) return;
  throw new Error(`Could not ${what}: ${last}`);
}

/**
 * Creates the features realm from the test realm file and realm/theme-features.json when it does not exist yet.
 * Every worker calls this when it starts. On a fresh environment four workers call it at the same moment.
 */
export async function ensureFeaturesRealm(realm = FEATURES_REALM): Promise<void> {
  const features = readJson<FeaturesFile>('../realm/theme-features.json');
  await settle(
    `create ${realm}`,
    async () => (await admin('', {}, realm)).ok,
    async () => {
      const base = readJson<Record<string, unknown>>('../realm/theme-test-realm.json');
      return fetch(`${KC}/admin/realms`, {
        method: 'POST',
        headers: { authorization: `Bearer ${await adminToken()}`, 'content-type': 'application/json' },
        // Keycloak replaces ${...} placeholders only when it imports a realm file at start. This realm is created
        // through the API, so the brand name and the login theme are filled in here.
        body: JSON.stringify({ ...base, ...features.realm, realm, displayName: BRAND, loginTheme: LOGIN_THEME }),
      });
    },
  );
  for (const organization of features.organizations) {
    await settle(
      `create the organization ${organization.alias}`,
      async () => (await findOrganization(organization.alias, realm)) !== undefined,
      () => admin('/organizations', { method: 'POST', body: organization }, realm),
    );
  }
  type Profile = { attributes: { name: string }[] };
  let profile: Profile = { attributes: [] };
  let missing: FeaturesFile['userProfileAttributes'] = [];
  await settle(
    'update the user profile',
    async () => {
      profile = (await (await admin('/users/profile', {}, realm)).json()) as Profile;
      missing = features.userProfileAttributes.filter((attribute) => !profile.attributes.some((item) => item.name === attribute.name));
      return missing.length === 0;
    },
    () => admin('/users/profile', { method: 'PUT', body: { ...profile, attributes: [...profile.attributes, ...missing] } }, realm),
  );
}

/**
 * Creates a sample user in the features realm. The user is a member of the sample group and the sample
 * organization and may see the groups page. The user has no linked account.
 */
export async function createFeaturesUser(): Promise<string> {
  const email = await createUser({ realm: FEATURES_REALM });
  const [user] = (await (await admin(`/users?exact=true&email=${encodeURIComponent(email)}`, {}, FEATURES_REALM)).json()) as { id: string }[];
  const [group] = (await (await admin('/groups?search=Örnek%20alt%20ekip&exact=true&briefRepresentation=true', {}, FEATURES_REALM)).json()) as {
    id: string;
    subGroups?: { id: string; name: string }[];
  }[];
  const sub = group?.subGroups?.find((item) => item.name === 'Örnek alt ekip');
  if (!sub) throw new Error('The sample subgroup is missing');
  const joined = await admin(`/users/${user.id}/groups/${sub.id}`, { method: 'PUT' }, FEATURES_REALM);
  if (!joined.ok) throw new Error(`Could not join the group: ${joined.status}`);
  // The groups page needs the "view-groups" role of the "account" client.
  const [account] = (await (await admin('/clients?clientId=account', {}, FEATURES_REALM)).json()) as { id: string }[];
  const role = await (await admin(`/clients/${account.id}/roles/view-groups`, {}, FEATURES_REALM)).json();
  const granted = await admin(`/users/${user.id}/role-mappings/clients/${account.id}`, { method: 'POST', body: [role] }, FEATURES_REALM);
  if (!granted.ok) throw new Error(`Could not grant view-groups: ${granted.status}`);
  const organization = await findOrganization('sample-org');
  if (!organization) throw new Error('The sample organization is missing');
  const member = await admin(`/organizations/${organization.id}/members`, { method: 'POST', body: user.id }, FEATURES_REALM);
  if (!member.ok) throw new Error(`Could not join the organization: ${member.status} ${await member.text()}`);
  return email;
}

/**
 * Signs in on the features realm. With organizations on, Keycloak asks for the email first and for the
 * password on a second screen. The values are never printed.
 */
export async function submitFeaturesSignIn(page: Page, email: string, password = PASSWORD): Promise<void> {
  const username = page.locator('#username');
  await expect(username).toBeVisible({ timeout: 20_000 });
  await page.waitForLoadState('load');
  await expect(async () => {
    await username.fill(email);
    expect((await username.inputValue()) === email, 'the email field holds the email').toBe(true);
  }).toPass({ timeout: 20_000 });
  await page.locator('#at-login').click();
  const secret = page.locator('#password');
  await expect(secret).toBeVisible({ timeout: 20_000 });
  await page.waitForLoadState('load');
  await expect(async () => {
    await secret.fill(password);
    expect((await secret.inputValue()) === password, 'the password field holds the password').toBe(true);
  }).toPass({ timeout: 20_000 });
  await page.locator('#at-login').click();
}
