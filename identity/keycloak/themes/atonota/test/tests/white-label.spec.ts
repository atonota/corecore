import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page, type Response } from '@playwright/test';
import { screen } from './helpers';

// White label (AJA-5418, AJA-5436). The HTML of three pages must not name the identity server
// product, its version or the stock theme it ships with. The check reads class names, ids, file
// paths, attributes, scripts, comments and the visible text.
//
// The repository is public. So the banned words are stored only as SHA-256 hashes of their lowercase
// form. The clear list stays outside the repository. A failure prints the word masked as "***".

const sha256 = (text: string): string => createHash('sha256').update(text).digest('hex');

/**
 * Hashes of banned words: the product name, its short form, the stock theme, the short form of the
 * stock theme, its icon font and the vendor of both.
 */
const BANNED = new Set([
  'd63f4a0cdaab52726d1ce895e4ac8c3507049e617b0a97d0a0af508bdad34a8d',
  'ad9cdbefb70da610b07dcc613934052a0996f5c0da58a2d9632ec966361de506',
  '9e25c94027c02c812bd8d7f36e81b17e8204ef7e8d0eb4c09f43575b563589f2',
  '5ec291abdd1e7317f5335b8c223738ed14ef426ac6aa445bb61ef85d11d8a853',
  '8714b380319051541d4e10ff5b2e681a59b6bfd6abc8efe25c25ca48275e8bd9',
  '7d3b5c83009fadf734c06eeecd7fbe256c69f71c8ba0429e4d7ad5f54b2e4097',
]);

/**
 * Hashes of whole words that the server writes itself. The theme cannot change them.
 * 1. The query parameter that selects the language. The server builds the language links
 *    (locale.supported[].url) and reads only this parameter name.
 */
const SERVER_WORDS = new Set(['406d1fae05168e732b4e7d8b3dd9a7536e28af4cad087fe549520a3689de6466']);

/** Version of the identity server image. It is read from the first pinned FROM line of the test image. */
const SERVER_VERSION = (() => {
  const dockerfile = readFileSync(fileURLToPath(new URL('../Dockerfile', import.meta.url)), 'utf8');
  const match = /^FROM\s+\S+:(\d+\.\d+\.\d+)@sha256:/m.exec(dockerfile);
  if (!match) throw new Error('The test image has no pinned server version.');
  return match[1];
})();

type Rules = { banned: Set<string>; serverWords: Set<string>; version: string };
const RULES: Rules = { banned: BANNED, serverWords: SERVER_WORDS, version: SERVER_VERSION };

/**
 * Random values (session codes, challenges, encoded client data) are removed first. A random value is
 * a run of 16 or more characters with upper case, lower case and digits. Class names and ids are lower
 * case or have no digit, so they stay.
 */
function withoutRandomValues(html: string): string {
  return html.replace(/[A-Za-z0-9+_-]{16,}/g, (run) => (/[a-z]/.test(run) && /[A-Z]/.test(run) && /\d/.test(run) ? ' ' : run));
}

/** Returns the banned words found in the HTML, masked. An empty list means the page is clean. */
function bannedWords(html: string, rules: Rules = RULES): string[] {
  const found = new Set<string>();
  const text = withoutRandomValues(html).toLowerCase();
  // A word is a run of letters and digits. "-" and "_" join parts into one word, as in class names.
  for (const word of text.match(/[a-z0-9]+(?:[_-]+[a-z0-9]+)*/g) ?? []) {
    if (rules.serverWords.has(sha256(word))) continue;
    const parts = word.split(/[_-]+/);
    if (parts.some((part) => rules.banned.has(sha256(part)))) {
      found.add(parts.map((part) => (rules.banned.has(sha256(part)) ? '***' : part)).join('-'));
    }
  }
  const [major, minor] = rules.version.split('.');
  if (new RegExp(`(?<![\\d.])${major}\\.${minor}(?:\\.\\d+)?(?![\\d.])`).test(text)) found.add('server version');
  return [...found].sort();
}

/** Opens a screen and keeps the HTML the server sent for the last page load. */
async function openAndKeepHtml(page: Page, name: string): Promise<string> {
  let last: Response | undefined;
  page.on('response', (response) => {
    if (response.request().isNavigationRequest() && response.frame() === page.mainFrame() && response.status() === 200) {
      last = response;
    }
  });
  await screen(name).open(page);
  if (!last) throw new Error(`No HTML page arrived for ${name}.`);
  return last.text();
}

test('white label: the check finds banned words and the version, and skips server words and random values', () => {
  // Made-up words stand in for the real ones, so this test names nothing.
  const rules: Rules = { banned: new Set([sha256('zq')]), serverWords: new Set([sha256('zq_lang')]), version: '9.4.1' };
  expect(bannedWords('<form id="zq-form-login" class="ZQ-card">', rules)).toEqual(['***-card', '***-form-login']);
  expect(bannedWords('<link href="/res/zq/style.css">', rules)).toEqual(['***']);
  expect(bannedWords('<a href="?zq_lang=en">English</a>', rules)).toEqual([]);
  expect(bannedWords('<a href="?code=Ab3dEf6hIj9kLm2nOpzq">x</a>', rules)).toEqual([]);
  expect(bannedWords('<p>zqx and xzq</p>', rules)).toEqual([]);
  expect(bannedWords('<p>Version 9.4.1</p>', rules)).toEqual(['server version']);
  expect(bannedWords('<p>Version 9.4</p>', rules)).toEqual(['server version']);
  expect(bannedWords('<p>19.4.1 and 9.41 and 9.4.1.2</p>', rules)).toEqual([]);
});

const pages = [
  { name: 'sign-in', title: 'sign-in page' },
  { name: 'password-reset', title: 'password reset page' },
  { name: 'sign-out-confirm', title: 'sign-out confirmation page' },
];

for (const { name, title } of pages) {
  test(`white label: the ${title} names no server product, version or stock theme`, async ({ page }) => {
    // Dark mode adds a class with a script. The page is checked in dark mode for that reason.
    await page.emulateMedia({ colorScheme: 'dark' });
    const sent = await openAndKeepHtml(page, name);
    expect(bannedWords(sent), 'banned words in the HTML the server sent').toEqual([]);
    await page.waitForLoadState('load');
    expect(bannedWords(await page.content()), 'banned words in the page after its scripts ran').toEqual([]);
  });
}
