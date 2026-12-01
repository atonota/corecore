import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { KC, screen } from './helpers';

// White label rule (AJA-5435). The browser shows every address that a sign-in page loads.
// The addresses carry the theme name, the folder of the shared files and the file names.
// No address may name the server product, a vendor or the old brand.
// The plain names are not in the repository. dev/white_label/name-digests.json holds only
// SHA-256 digests of the lowercase names. dev/tests/test_identity_theme_names.py reads the same file.

type Digests = { part: { length: number; sha256: string }[]; word: string[] };

const digestFile = fileURLToPath(new URL('../../../../../../dev/white_label/name-digests.json', import.meta.url));
const digests = JSON.parse(readFileSync(digestFile, 'utf8')) as Digests;
const sha256 = (text: string) => createHash('sha256').update(text, 'utf8').digest('hex');

const parts = new Map<number, Set<string>>();
for (const entry of digests.part) {
  if (!parts.has(entry.length)) parts.set(entry.length, new Set());
  parts.get(entry.length)!.add(entry.sha256);
}
const words = new Set(digests.word);

/** Returns the places in the text that match a digest. A place is an offset, never a name. */
function bannedHits(text: string): string[] {
  const lowered = text.toLowerCase();
  const hits: string[] = [];
  for (const [length, set] of parts) {
    for (let start = 0; start + length <= lowered.length; start += 1) {
      if (set.has(sha256(lowered.slice(start, start + length)))) hits.push(`part at ${start}, length ${length}`);
    }
  }
  for (const match of lowered.matchAll(/[a-z0-9]+/g)) {
    if (words.has(sha256(match[0]))) hits.push(`word at ${match.index}, length ${match[0].length}`);
  }
  return hits;
}

test('the address scanner finds a digest inside a longer word and as a whole word', () => {
  expect(digests.part.length).toBeGreaterThan(0);
  expect(digests.word.length).toBeGreaterThan(0);
  for (const value of [...digests.part.map((entry) => entry.sha256), ...digests.word]) expect(value).toMatch(/^[0-9a-f]{64}$/);
});

// Screens that load the shared files: the sign-in page, the forms and the passkey page.
for (const name of ['sign-in', 'register', 'password-reset', 'passkey-register']) {
  test(`${name}: every address the page loads is free of banned names`, async ({ page }) => {
    const server = new URL(KC).origin;
    const addresses = new Set<string>();
    page.on('request', (request) => {
      const url = new URL(request.url());
      // Only the path of the server's own addresses is checked. The query holds test values such as the redirect address.
      if (url.origin === server) addresses.add(url.pathname);
    });
    // A neutral address must still deliver the file. A missing shared file changes the look of the page.
    const failed: string[] = [];
    page.on('response', (response) => {
      const url = new URL(response.url());
      if (url.origin === server && url.pathname.startsWith('/resources/') && response.status() >= 400) failed.push(`${response.status()} ${url.pathname}`);
    });
    await screen(name).open(page);
    await page.waitForLoadState('networkidle');
    const resources = [...addresses].filter((path) => path.startsWith('/resources/'));
    expect(resources.length, 'the page loads theme files').toBeGreaterThan(2);
    expect(resources.some((path) => path.includes('/common/')), 'the page loads the shared files').toBe(true);
    const hits = [...addresses].flatMap((path) => bannedHits(path).map((hit) => `${hit} in an address of ${path.length} characters`));
    expect(hits).toEqual([]);
    expect(failed, 'theme files that did not load').toEqual([]);
  });
}
