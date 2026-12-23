import { expect, test, type Page, type Response } from '@playwright/test';
import { bannedWords, sha256, type Rules } from './banned-words';
import { ensureFeaturesRealm, FEATURES_REALM, loginUrl, screen } from './helpers';

// White label (AJA-5418, AJA-5436). The HTML of three pages must not name the identity server
// product, its version or the stock theme it ships with. The check reads class names, ids, file
// paths, attributes, scripts, comments and the visible text.
//
// The repository is public. So the banned words are stored only as SHA-256 hashes of their lowercase
// form. The clear list stays outside the repository. A failure prints the word masked as "***".
// The scanner lives in banned-words.ts.

/** Opens a screen and keeps the HTML the server sent for the last page load. */
async function openAndKeepHtml(page: Page, name: string, open: (page: Page) => Promise<void>): Promise<string> {
  let last: Response | undefined;
  page.on('response', (response) => {
    if (response.request().isNavigationRequest() && response.frame() === page.mainFrame() && response.status() === 200) {
      last = response;
    }
  });
  await open(page);
  if (!last) throw new Error(`No HTML page arrived for ${name}.`);
  return last.text();
}

test('white label: the check finds banned words and the version, and skips server words and session values', () => {
  // Made-up words stand in for the real ones, so this test names nothing.
  const rules: Rules = { banned: new Set([sha256('zq')]), serverWords: new Set([sha256('zq_lang')]), version: '9.4.1' };
  expect(bannedWords('<form id="zq-form-login" class="ZQ-card">', rules)).toEqual(['***-card', '***-form-login']);
  expect(bannedWords('<link href="/res/zq/style.css">', rules)).toEqual(['***']);
  expect(bannedWords('<a href="?zq_lang=en">English</a>', rules)).toEqual([]);
  // A class name with upper case letters and digits is still checked (ProPR review of PR 202).
  expect(bannedWords('<a class="ZQ-v5-Button2">', rules)).toEqual(['***-v5-button2']);
  expect(bannedWords('<input type="text" name="zq" value="zq-name">', rules)).toEqual(['***', '***-name']);
  // Session values change on every load. They are skipped only in their known places.
  expect(bannedWords('<form action="/a?session_code=zq-Ab3&amp;execution=zq&amp;tab_id=zq_1&amp;client_data=zq">', rules)).toEqual([]);
  expect(bannedWords('<input type="hidden" name="session_code" value="zq-Ab1">', rules)).toEqual([]);
  expect(bannedWords('checkAuthSession(\n  "zq+Ab1/zq"\n); const args = { challenge : "zq-Xy9" };', rules)).toEqual([]);
  expect(bannedWords('<p>zqx and xzq</p>', rules)).toEqual([]);
  expect(bannedWords('<p>Version 9.4.1</p>', rules)).toEqual(['server version']);
  expect(bannedWords('<p>Version 9.4</p>', rules)).toEqual(['server version']);
  expect(bannedWords('<p>19.4.1 and 9.41 and 29.4</p>', rules)).toEqual([]);
});

const pages: { title: string; open: (page: Page) => Promise<void> }[] = [
  { title: 'sign-in page', open: (page) => screen('sign-in').open(page) },
  {
    // The sign-in page with a sign-in service. The stock macro of the service buttons writes its own markup.
    title: 'sign-in page with a sign-in service',
    open: async (page) => {
      await ensureFeaturesRealm();
      await page.goto(loginUrl(undefined, FEATURES_REALM));
      await expect(page.locator('#social-sample-idp')).toBeVisible();
    },
  },
  { title: 'password reset page', open: (page) => screen('password-reset').open(page) },
  { title: 'sign-out confirmation page', open: (page) => screen('sign-out-confirm').open(page) },
];

for (const { title, open } of pages) {
  test(`white label: the ${title} names no server product, version or stock theme`, async ({ page }) => {
    // Dark mode adds a class with a script. The page is checked in dark mode for that reason.
    await page.emulateMedia({ colorScheme: 'dark' });
    const sent = await openAndKeepHtml(page, title, open);
    expect(bannedWords(sent), 'banned words in the HTML the server sent').toEqual([]);
    await page.waitForLoadState('load');
    expect(bannedWords(await page.content()), 'banned words in the page after its scripts ran').toEqual([]);
  });
}
