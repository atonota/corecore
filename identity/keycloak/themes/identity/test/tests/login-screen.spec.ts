import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { BRAND, createUser, openLogin, screens, submitPassword } from './helpers';

// The login screen follows the approved draft (AJA-1125). Draft: AJA-880, version 3, section "main-giris".

const themeRoot = fileURLToPath(new URL('../../', pathToFileURL(__filename)));
const loginCss = readFileSync(`${themeRoot}login/resources/css/identity.css`, 'utf8');
const interactionCss = readFileSync(`${themeRoot}login/resources/css/identity-interaction.css`, 'utf8');
const repoRoot = fileURLToPath(new URL('../../../../../../', pathToFileURL(__filename)));

const GENERIC = 'E-posta ya da parola yanlış.';
const EMPTY_EMAIL = 'E-posta alanı boş. E-posta adresinizi yazın.';
const EMPTY_PASSWORD = 'Parola alanı boş. Parolanızı yazın.';

/** Fills the two fields with the given text. An empty string leaves the field empty. The values are never printed. */
async function fillFields(page: Page, email: string, password: string) {
  await page.waitForLoadState('load');
  await page.locator('#username').fill(email);
  await page.locator('#password').fill(password);
}

test('@matrix sign-in: the screen has one main region and every visible text is inside it', async ({ page }) => {
  await openLogin(page);
  await expect(page.locator('main')).toHaveCount(1);
  await expect(page.getByRole('main')).toHaveCount(1);
  const outside = await page.evaluate(() => {
    const found: string[] = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const element = node.parentElement;
      if (!element || !node.textContent?.trim()) continue;
      if (element.closest('script, style, noscript, main')) continue;
      if (!element.checkVisibility()) continue;
      found.push(node.textContent.trim().slice(0, 40));
    }
    return found;
  });
  expect(outside, 'visible text outside main').toEqual([]);
});

test('sign-in: brand mark and brand name sit at the top of the card', async ({ page }) => {
  await openLogin(page);
  const main = page.getByRole('main');
  const brand = main.locator('.at-brand');
  await expect(brand).toHaveCount(1);
  await expect(brand.locator('.at-brand__name')).toHaveText(BRAND);
  // The mark shows the first letter of the brand name. The letter comes from the variable, never from the theme.
  const mark = brand.locator('.at-brand__mark');
  await expect(mark).toHaveAttribute('aria-hidden', 'true');
  await expect(mark).toHaveText(BRAND.slice(0, 1).toUpperCase());
  const order = await page.evaluate(() => {
    const brandBox = document.querySelector('.at-brand')!;
    const title = document.querySelector('#at-page-title')!;
    return Boolean(brandBox.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING);
  });
  expect(order, 'brand comes before the page title').toBe(true);
});

test('sign-in: the forgot-password link comes after the sign-in button, as in the draft', async ({ page }) => {
  await openLogin(page);
  const link = page.getByRole('link', { name: 'Parolamı unuttum' });
  await expect(link).toHaveCount(1);
  const after = await page.evaluate(() => {
    const button = document.querySelector('#at-login')!;
    const forgot = document.querySelector('#at-forgot-password')!;
    return Boolean(button.compareDocumentPosition(forgot) & Node.DOCUMENT_POSITION_FOLLOWING);
  });
  expect(after).toBe(true);
});

test('sign-in: light theme uses the draft colours and #00aacc is never a text colour', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await openLogin(page);
  const button = page.locator('#at-login');
  await expect(button).toHaveCSS('background-color', 'rgb(0, 170, 204)');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(244, 245, 247)');
  await expect(page.getByRole('main')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  const cyanText = await page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>('body *')]
      .filter((element) => element.checkVisibility() && [...element.childNodes].some((n) => n.nodeType === 3 && n.textContent?.trim()))
      .filter((element) => getComputedStyle(element).color === 'rgb(0, 170, 204)')
      .map((element) => `${element.tagName}#${element.id}.${element.className}`),
  );
  expect(cyanText).toEqual([]);
});

test('sign-in: card width and title size come from the tokens', async ({ page }) => {
  await openLogin(page);
  await expect(page.locator('#at-page-title')).toHaveCSS('font-size', '26px');
  const width = await page.getByRole('main').evaluate((element) => element.getBoundingClientRect().width);
  expect(width).toBeLessThanOrEqual(420.5);
});

test.describe('touch profile', () => {
  test.use({ hasTouch: true, isMobile: false });
  test('the forgot-password link is at least 48px high with a coarse pointer', async ({ page, browserName }) => {
    test.skip(browserName !== 'chromium', 'any-pointer emulation is only reliable in Chromium');
    await openLogin(page);
    expect(await page.evaluate(() => matchMedia('(any-pointer: coarse)').matches)).toBe(true);
    const box = await page.getByRole('link', { name: 'Parolamı unuttum' }).boundingBox();
    expect(box!.height).toBeGreaterThanOrEqual(48);
  });
});

test.describe('empty fields', () => {
  test('only the email is empty: the screen says so under the email field', async ({ page }) => {
    await openLogin(page);
    await fillFields(page, '', 'bir-parola-degil');
    await page.locator('#at-login').click();
    const email = page.locator('#username');
    await expect(page.locator('#input-error-username')).toHaveText(EMPTY_EMAIL);
    await expect(email).toHaveAttribute('aria-invalid', 'true');
    await expect(email).toHaveAccessibleDescription(EMPTY_EMAIL);
    await expect(email).toBeFocused();
    await expect(page.locator('#input-error-password')).toHaveCount(0);
    await expect(page.getByText(GENERIC)).toHaveCount(0);
  });

  test('only the password is empty: the screen says so under the password field', async ({ page }) => {
    await openLogin(page);
    await fillFields(page, 'biri@ornek.test', '');
    await page.locator('#at-login').click();
    const password = page.locator('#password');
    await expect(page.locator('#input-error-password')).toHaveText(EMPTY_PASSWORD);
    await expect(password).toHaveAttribute('aria-invalid', 'true');
    await expect(password).toHaveAccessibleDescription(EMPTY_PASSWORD);
    await expect(password).toBeFocused();
    await expect(page.locator('#input-error-username')).toHaveCount(0);
    await expect(page.getByText(GENERIC)).toHaveCount(0);
  });

  test('both are empty: two errors appear, each under its own field', async ({ page }) => {
    await openLogin(page);
    await fillFields(page, '', '');
    await page.locator('#at-login').click();
    await expect(page.locator('#input-error-username')).toHaveText(EMPTY_EMAIL);
    await expect(page.locator('#input-error-password')).toHaveText(EMPTY_PASSWORD);
    await expect(page.locator('#username')).toBeFocused();
    await expect(page.getByText(GENERIC)).toHaveCount(0);
    // Each error sits below its own field.
    const below = await page.evaluate(() =>
      (['username', 'password'] as const).every((name) => {
        const field = document.getElementById(name)!.getBoundingClientRect();
        const error = document.getElementById(`input-error-${name}`)!.getBoundingClientRect();
        return error.top >= field.bottom - 0.5;
      }),
    );
    expect(below).toBe(true);
  });

  test('the error goes away when the field is filled and the form is sent again', async ({ page }) => {
    const email = await createUser();
    await openLogin(page);
    await fillFields(page, '', '');
    await page.locator('#at-login').click();
    await expect(page.locator('#input-error-username')).toBeVisible();
    await submitPassword(page, email);
    await expect(page).toHaveURL(/\/account/);
  });

  test.describe('without JavaScript', () => {
    test.use({ javaScriptEnabled: false });
    test('an empty email is named by the server, not reported as a wrong password', async ({ page }) => {
      await openLogin(page);
      await page.locator('#at-login').click();
      await expect(page.locator('#input-error-username')).toHaveText(EMPTY_EMAIL);
      await expect(page.getByText(GENERIC)).toHaveCount(0);
    });
  });

  test('a filled but wrong sign-in keeps the general message', async ({ page }) => {
    await openLogin(page);
    await submitPassword(page, 'yok@ornek.test', 'yanlis-parola');
    await expect(page.locator('#input-error-username')).toHaveText(GENERIC);
  });
});

test('the shared design tokens are generated from the shared copy (AJA-4518)', () => {
  // The panel repository owns design/shared/tokens.json. This repository keeps a byte-for-byte copy.
  // build-css.mjs writes the token section from the copy; --check fails if the section was edited by hand.
  const shared = `${repoRoot}design/shared/`;
  const copy = readFileSync(`${shared}tokens.json`);
  const record = JSON.parse(readFileSync(`${shared}SOURCE.json`, 'utf8')) as { sha256: string };
  expect(createHash('sha256').update(copy).digest('hex'), 'SOURCE.json digest').toBe(record.sha256);
  execFileSync(process.execPath, [`${shared}build-css.mjs`, '--check'], { cwd: repoRoot, stdio: 'pipe' });

  // The same value on both sides: the panel value in the copy and the value in the theme.
  const tokens = JSON.parse(copy.toString('utf8')) as { light: Record<string, string>; dark: Record<string, string> };
  const block = loginCss.slice(loginCss.indexOf('/* tokens:start */'), loginCss.indexOf('/* tokens:end */'));
  const light = block.slice(0, block.indexOf(':root.at-theme-dark'));
  const dark = block.slice(block.indexOf(':root.at-theme-dark'));
  const value = (part: string, name: string) => new RegExp(`${name}:\\s*([^;]+);`).exec(part)?.[1].trim();
  expect(tokens.light['color-primary']).toBe('#00aacc');
  expect(tokens.light['focus-indicator-size']).toBe('2px');
  expect(tokens.light['font-ui']).toMatch(/^'Outfit Variable', Outfit,/);
  for (const name of ['color-primary', 'color-link', 'color-error', 'focus-indicator-size', 'focus-indicator-color', 'font-ui', 'radius', 'hit-target']) {
    expect(value(light, `--at-${name}`), name).toBe(tokens.light[name]);
  }
  for (const name of ['color-link', 'color-error', 'primary-bg', 'color-bg-layout']) {
    expect(value(dark, `--at-${name}`), `dark ${name}`).toBe(tokens.dark[name]);
  }
  // No rule outside the token block writes a fixed colour.
  const rules = (loginCss.slice(loginCss.indexOf('/* tokens:end */')) + interactionCss).replace(/\/\*[\s\S]*?\*\//g, '');
  expect(rules.match(/#[0-9a-fA-F]{3,8}\b|rgba?\(/g) ?? [], 'fixed colour in a rule').toEqual([]);
});

// The approved draft uses the "sign in" phrase named in the test title below. The theme uses it on every screen (orchestrator answer, AJA-1125).
// Sign-out texts such as `doLogout`, `signOut` and `logoutScopeThisText` ("session stays open") stay as they are.
const SIGN_IN_OLD = /oturum a[çc](?!ık)/i;

test('the Turkish texts of the login theme say "giriş yap", never "oturum aç"', () => {
  const files = [`${themeRoot}login/messages/messages_tr.properties`, ...['login.ftl', 'template.ftl'].map((f) => `${themeRoot}login/${f}`)];
  const hits: string[] = [];
  for (const file of files) {
    readFileSync(file, 'utf8')
      .split('\n')
      .forEach((line, index) => {
        if (!line.trim().startsWith('#') && SIGN_IN_OLD.test(line)) hits.push(`${file.replace(themeRoot, '')}:${index + 1}: ${line.trim()}`);
      });
  }
  expect(hits).toEqual([]);
});

test('sign-in: the title is "Giriş yapın" and the button is "Giriş yap"', async ({ page }) => {
  await openLogin(page, 'tr');
  await expect(page.locator('#at-page-title')).toHaveText('Giriş yapın');
  await expect(page.locator('#at-login')).toHaveText('Giriş yap');
  await expect(page.locator('body')).not.toContainText(SIGN_IN_OLD);
});

for (const item of screens) {
  test(`${item.name}: the screen never says "oturum aç"`, async ({ page }) => {
    await item.open(page);
    await expect(page.locator('body')).not.toContainText(SIGN_IN_OLD);
  });
}
