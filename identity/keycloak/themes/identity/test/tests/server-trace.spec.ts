// SPDX-License-Identifier: MIT
import { expect, test, type Page } from '@playwright/test';
import { bannedWords, RULES, sha256, type Rules } from './banned-words';
import { LOGIN_THEME, loginUrl, PASSWORD } from './helpers';

// Server trace (AJA-4507, step P3 of decision note 0021). A person who looks at a sign-in screen must
// not recognise the identity server. The test reads what the screen shows and loads:
//   1. the class names and ids of every element (for example the classes of the stock component kit),
//   2. the address and the rules of every style sheet the page uses,
//   3. the address of every file the page loads,
//   4. the visible text, the page title and the text of labels, hints and pictures.
// The banned words are the hashed list of white-label.spec.ts (banned-words.ts). The clear names are
// not in this public repository. A finding prints the word masked as "***".
//
// The current theme still fails this test. The new theme of decision note 0021 must pass it.
// Run it against the new theme: IDENTITY_LOGIN_THEME=atonota bin/theme-dev.sh up

/** Rules for style sheets. Numbers like "26.8px" in a style sheet are not a version. */
const STYLE_RULES: Rules = { ...RULES, version: '' };

/** Everything the screen shows and loads. Each list holds the text of one kind of place. */
type Trace = { names: string[]; styleUrls: string[]; styleRules: string[]; fileUrls: string[]; text: string[] };

/** Removes the comments of a style sheet. A comment is not shown and carries license notes. */
const withoutComments = (css: string): string => css.replace(/\/\*[\s\S]*?\*\//g, '');

/** Reads the trace of the open page. The address bar and the session values of forms are not part of it. */
async function traceOf(page: Page, fileUrls: string[]): Promise<Trace> {
  await page.waitForLoadState('load');
  await page.evaluate(() => document.fonts.ready);
  const shown = await page.evaluate(() => {
    const names: string[] = [];
    for (const element of document.querySelectorAll('*')) {
      if (element.id) names.push(`#${element.id}`);
      for (const name of element.classList) names.push(`.${name}`);
    }
    const styleUrls: string[] = [];
    const styleRules: string[] = [];
    for (const sheet of document.styleSheets) {
      if (sheet.href) styleUrls.push(sheet.href);
      try {
        styleRules.push([...sheet.cssRules].map((rule) => rule.cssText).join('\n'));
      } catch {
        // A sheet from another address hides its rules. Its address is still checked.
      }
    }
    const text = [document.title, document.body.innerText];
    for (const element of document.querySelectorAll('[placeholder], [alt], [title], [aria-label]')) {
      for (const attribute of ['placeholder', 'alt', 'title', 'aria-label']) {
        const value = element.getAttribute(attribute);
        if (value) text.push(value);
      }
    }
    return { names, styleUrls, styleRules, text };
  });
  // Session values in the address of a file change on every load and are random. They are removed.
  const files = fileUrls.map((url) => url.replace(/([?&](?:session_code|execution|tab_id|client_data)=)[^&]*/g, '$1'));
  return { ...shown, fileUrls: files };
}

/** Returns the findings of a trace as "<place>: <masked word>" lines. An empty list means a clean screen. */
function findings(trace: Trace): string[] {
  const found: string[] = [];
  const scan = (place: string, values: string[], rules: Rules = RULES) => {
    for (const word of new Set(values.flatMap((value) => bannedWords(value, rules)))) found.push(`${place}: ${word}`);
  };
  scan('class or id', trace.names, STYLE_RULES);
  scan('style sheet address', trace.styleUrls, STYLE_RULES);
  scan('style sheet rule', trace.styleRules.map(withoutComments), STYLE_RULES);
  scan('file address', trace.fileUrls, STYLE_RULES);
  scan('visible text', trace.text);
  return found.sort();
}

test('server trace: the check finds a banned word in each place and passes a clean screen', () => {
  // Made-up words stand in for the real ones, so this test names nothing.
  const rules: Rules = { banned: new Set([sha256('zq')]), serverWords: new Set(), version: '9.4.1' };
  const clean: Trace = { names: ['.at-card', '#username'], styleUrls: [], styleRules: ['.at-card { color: red; }'], fileUrls: [], text: ['Sign in'] };
  const scan = (trace: Trace) => {
    const found: string[] = [];
    for (const [place, values] of Object.entries(trace)) {
      for (const value of values as string[]) {
        const text = place === 'styleRules' ? withoutComments(value) : value;
        for (const word of bannedWords(text, place === 'text' ? rules : { ...rules, version: '' })) found.push(`${place}: ${word}`);
      }
    }
    return found;
  };
  expect(scan(clean)).toEqual([]);
  expect(scan({ ...clean, names: ['.zq-v5-c-button'] })).toEqual(['names: ***-v5-c-button']);
  expect(scan({ ...clean, styleUrls: ['http://x/resources/zq/style.css'] })).toEqual(['styleUrls: ***']);
  expect(scan({ ...clean, styleRules: ['.zq-c-card { padding: 9.4px; }'] })).toEqual(['styleRules: ***-c-card']);
  expect(scan({ ...clean, styleRules: ['/* zq license */ .at-card { padding: 9.4px; }'] })).toEqual([]);
  expect(scan({ ...clean, fileUrls: ['http://x/zq.js'] })).toEqual(['fileUrls: ***']);
  expect(scan({ ...clean, text: ['Powered by ZQ 9.4.1'] })).toEqual(['text: ***', 'text: server version']);
});

/** The sign-in form of either theme. */
const usernameField = (page: Page) => page.locator('input[name="username"]');

async function openSignIn(page: Page): Promise<void> {
  await page.goto(loginUrl());
  await expect(usernameField(page)).toBeVisible();
}

const screens: { title: string; open: (page: Page) => Promise<void> }[] = [
  { title: 'sign-in screen', open: openSignIn },
  {
    title: 'sign-in screen with an error',
    open: async (page) => {
      await openSignIn(page);
      await page.waitForLoadState('load');
      await usernameField(page).fill('nobody@example.test');
      await page.locator('input[name="password"]').fill(`${PASSWORD}-wrong`);
      await Promise.all([page.waitForURL(/login-actions\/authenticate/), page.locator('input[name="password"]').press('Enter')]);
      await expect(usernameField(page)).toBeVisible();
    },
  },
  {
    title: 'registration screen',
    open: async (page) => {
      await openSignIn(page);
      await page.locator('a[href*="login-actions/registration"]').first().click();
      await expect(page.locator('input[name="email"]')).toBeVisible();
    },
  },
  {
    title: 'password reset screen',
    open: async (page) => {
      await openSignIn(page);
      await page.locator('a[href*="reset-credentials"]').first().click();
      await expect(usernameField(page)).toBeVisible();
    },
  },
];

for (const { title, open } of screens) {
  test(`server trace: the ${title} shows no sign of the identity server (theme ${LOGIN_THEME})`, async ({ page }) => {
    const fileUrls: string[] = [];
    // The page address is the address bar, not a file of the screen. The server writes it.
    page.on('request', (request) => {
      if (request.resourceType() !== 'document') fileUrls.push(request.url());
    });
    // Dark mode adds a class with a script. The screen is checked in dark mode for that reason.
    await page.emulateMedia({ colorScheme: 'dark' });
    await open(page);
    const trace = await traceOf(page, fileUrls);
    expect(trace.names.length, 'the screen has elements').toBeGreaterThan(0);
    expect(findings(trace), 'signs of the identity server on the screen').toEqual([]);
  });
}
