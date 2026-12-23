import assert from 'node:assert/strict';
import { test } from 'node:test';
import { localUrl } from '../local.ts';

test('the local origin accepts the same port format and bounds as the shell runner', (context) => {
  const previous = process.env.PANE_PORT;
  context.after(() => {
    if (previous === undefined) delete process.env.PANE_PORT;
    else process.env.PANE_PORT = previous;
  });

  for (const port of ['1e4', '0x1000', ' 43820 ', '04382', '65527']) {
    process.env.PANE_PORT = port;
    assert.throws(() => localUrl('tenant1.localhost', 1), /PANE_PORT/, port);
  }
  process.env.PANE_PORT = '65526';
  assert.equal(localUrl('tenant1.localhost', 1), 'http://tenant1.localhost:65527');
});

const SETTINGS = ['PANE_PORT', 'E2E_TARGET_DOMAIN'];

function restoreSettingsAfter(context: { after: (fn: () => void) => void }) {
  const previous = SETTINGS.map((name) => [name, process.env[name]] as const);
  context.after(() => {
    for (const [name, value] of previous) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  });
}

function useSettings(settings: Record<string, string | undefined>) {
  for (const [name, value] of Object.entries(settings)) {
    if (value === undefined) delete process.env[name];
    else process.env[name] = value;
  }
}

test('without E2E_TARGET_DOMAIN every address stays on the local stack', (context) => {
  restoreSettingsAfter(context);
  for (const domain of [undefined, '']) {
    useSettings({ PANE_PORT: '43820', E2E_TARGET_DOMAIN: domain });
    assert.equal(localUrl('tenant1.localhost', 1), 'http://tenant1.localhost:43821');
    assert.equal(localUrl('identity.localhost', 0), 'http://identity.localhost:43820');
    assert.equal(localUrl('127.0.0.1', 5), 'http://127.0.0.1:43825');
  }
});

test('E2E_TARGET_DOMAIN moves the stack hosts to the staging server over HTTPS', (context) => {
  restoreSettingsAfter(context);
  useSettings({ PANE_PORT: undefined, E2E_TARGET_DOMAIN: 'staging.example.test' });
  assert.equal(localUrl('tenant1.localhost', 1), 'https://tenant1.staging.example.test');
  assert.equal(localUrl('identity.localhost', 0), 'https://identity.staging.example.test');
  assert.equal(localUrl('press.localhost', 3), 'https://press.staging.example.test');
});

test('E2E_TARGET_DOMAIN keeps the local helper services on 127.0.0.1', (context) => {
  restoreSettingsAfter(context);
  useSettings({ PANE_PORT: '43820', E2E_TARGET_DOMAIN: 'staging.example.test' });
  assert.equal(localUrl('127.0.0.1', 7), 'http://127.0.0.1:43827');
});

test('E2E_TARGET_DOMAIN accepts only a bare host name', (context) => {
  restoreSettingsAfter(context);
  for (const domain of [
    'https://staging.example.test',
    'staging.example.test:8443',
    'staging.example.test/path',
    'user@staging.example.test',
    'Staging.Example.Test',
    '.staging.example.test',
    'staging..example.test',
    'staging.example.test.',
    'staging',
    ' staging.example.test',
  ]) {
    useSettings({ PANE_PORT: '43820', E2E_TARGET_DOMAIN: domain });
    assert.throws(() => localUrl('tenant1.localhost', 1), /E2E_TARGET_DOMAIN/, domain);
  }
});
