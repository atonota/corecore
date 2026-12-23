// E2E_TARGET_DOMAIN selects the server under test. Without it the tests use the local stack.
// With it every `<name>.localhost` host becomes `https://<name>.<E2E_TARGET_DOMAIN>`.
// Addresses on 127.0.0.1 are local helper services and stay on PANE_PORT.
const TARGET_DOMAIN = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/;

function targetDomain(): string | undefined {
  const domain = process.env.E2E_TARGET_DOMAIN ?? '';
  if (domain === '') return undefined;
  if (!TARGET_DOMAIN.test(domain)) {
    throw new Error('E2E_TARGET_DOMAIN must be a lowercase host name such as staging.example.test.');
  }
  return domain;
}

export function localUrl(host: string, offset: number): string {
  const domain = targetDomain();
  if (domain && host.endsWith('.localhost')) {
    return `https://${host.slice(0, -'.localhost'.length)}.${domain}`;
  }
  const setting = process.env.PANE_PORT ?? '';
  const port = Number(setting);
  if (!/^[1-9][0-9]{3,4}$/.test(setting) || port > 65526) {
    throw new Error('PANE_PORT must be an integer from 1000 to 65526.');
  }
  return `http://${host}:${port + offset}`;
}

export function required(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`Missing test setting: ${name}`);
  return value;
}

export const account = 'e2e-user@example.test';
