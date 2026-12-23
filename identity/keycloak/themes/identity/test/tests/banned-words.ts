// SPDX-License-Identifier: MIT
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';

// Scanner for banned words (AJA-5418, AJA-5436). white-label.spec.ts and server-trace.spec.ts use it.
// The repository is public. So the banned words are stored only as SHA-256 hashes of their lowercase
// form. A finding prints the word masked as "***".
// Rules with an empty version skip the version check. Style sheets use that, because numbers like
// "26.8px" are not a version.

export const sha256 = (text: string): string => createHash('sha256').update(text).digest('hex');

/**
 * Hashes of banned words: the product name, its short form, the stock theme, the short form of the
 * stock theme, its icon font and the vendor of both.
 */
export const BANNED = new Set([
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
export const SERVER_WORDS = new Set(['406d1fae05168e732b4e7d8b3dd9a7536e28af4cad087fe549520a3689de6466']);

/** Version of the identity server image. It is read from the first pinned FROM line of the test image. */
const SERVER_VERSION = (() => {
  const dockerfile = readFileSync(fileURLToPath(new URL('../Dockerfile', pathToFileURL(__filename))), 'utf8');
  const match = /^FROM\s+\S+:(\d+\.\d+\.\d+)@sha256:/m.exec(dockerfile);
  if (!match) throw new Error('The test image has no pinned server version.');
  return match[1];
})();

export type Rules = { banned: Set<string>; serverWords: Set<string>; version: string };
export const RULES: Rules = { banned: BANNED, serverWords: SERVER_WORDS, version: SERVER_VERSION };

/** Address parameters whose values the server creates anew for every page load. */
const SESSION_PARAMETERS = ['session_code', 'execution', 'tab_id', 'client_data'];

/**
 * Values that change on every page load are removed first. Only these known places are removed:
 * 1. the session parameters in addresses,
 * 2. the value of hidden form fields,
 * 3. the session hash and the passkey challenge in the page scripts.
 * A class name, an id or a file name is never removed, even with upper case letters and digits.
 */
function withoutSessionValues(html: string): string {
  return html
    .replace(new RegExp(`([?&;](?:${SESSION_PARAMETERS.join('|')})=)[^&"'\\s<>]*`, 'g'), '$1')
    .replace(/<input\b[^>]*\btype="hidden"[^>]*>/g, (tag) => tag.replace(/\bvalue="[^"]*"/g, 'value=""'))
    .replace(/(checkAuthSession\(\s*)"[^"]*"/g, '$1""')
    .replace(/(\bchallenge\s*:\s*)"[^"]*"/g, '$1""');
}

/** Returns the banned words found in the HTML, masked. An empty list means the page is clean. */
export function bannedWords(html: string, rules: Rules = RULES): string[] {
  const found = new Set<string>();
  const text = withoutSessionValues(html).toLowerCase();
  // A word is a run of letters and digits. "-" and "_" join parts into one word, as in class names.
  for (const word of text.match(/[a-z0-9]+(?:[_-]+[a-z0-9]+)*/g) ?? []) {
    if (rules.serverWords.has(sha256(word))) continue;
    const parts = word.split(/[_-]+/);
    if (parts.some((part) => rules.banned.has(sha256(part)))) {
      found.add(parts.map((part) => (rules.banned.has(sha256(part)) ? '***' : part)).join('-'));
    }
  }
  if (!rules.version) return [...found].sort();
  const [major, minor] = rules.version.split('.');
  if (new RegExp(`(?<![\\d.])${major}\\.${minor}(?:\\.\\d+)?(?![\\d.])`).test(text)) found.add('server version');
  return [...found].sort();
}
