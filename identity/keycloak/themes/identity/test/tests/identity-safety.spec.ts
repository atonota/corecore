import { randomUUID } from 'node:crypto';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { focusDiff } from './focus-diff';
import { BRAND, openLogin, screen, submitPassword } from './helpers';

// G-80, G-132 and G-145: real Keycloak pages, with made-up inputs only.
// Application routes, saved filters and print previews belong to atonota-web.

async function tabTo(page: Page, target: Locator, browserName: string): Promise<void> {
  const key = browserName === 'webkit' ? 'Alt+Tab' : 'Tab';
  for (let step = 0; step < 20; step += 1) {
    await page.keyboard.press(key);
    if (await target.evaluate((element) => element === document.activeElement)) break;
  }
  await expect(target).toBeFocused();
}

async function expectReadablePage(page: Page): Promise<void> {
  // An empty brand would make the next check pass on any page.
  expect(BRAND, 'IDENTITY_BRAND_NAME is set in test/.env').not.toBe('');
  await expect(page.locator('.at-brand')).toContainText(BRAND);
  const metrics = await page.evaluate(() => {
    const smallText: string[] = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      const element = node.parentElement;
      if (!node.textContent?.trim() || !element || element.closest('script, style')) continue;
      const style = getComputedStyle(element);
      const range = document.createRange();
      range.selectNodeContents(node);
      if (!range.getClientRects().length || style.visibility === 'hidden') continue;
      if (Number.parseFloat(style.fontSize) < 14) smallText.push(element.tagName);
    }
    for (const element of document.querySelectorAll('input, button, textarea')) {
      if (element.getClientRects().length && Number.parseFloat(getComputedStyle(element).fontSize) < 14) {
        smallText.push(element.tagName);
      }
    }
    return {
      width: window.innerWidth,
      pageWidth: document.documentElement.scrollWidth,
      smallText,
    };
  });
  expect(metrics.pageWidth, 'the page must not scroll horizontally').toBeLessThanOrEqual(metrics.width);
  expect(metrics.smallText, 'visible text must be at least 14 CSS px').toEqual([]);
}

async function expectPrivateAddresses(page: Page, navigations: string[], values: string[]): Promise<void> {
  const addresses = await page.locator('a[href], form[action]').evaluateAll((elements) =>
    elements.map((element) => element.getAttribute('href') ?? element.getAttribute('action') ?? ''),
  );
  expect(navigations.length, 'submitting the form must navigate').toBeGreaterThan(0);
  for (const address of [...navigations, page.url(), ...addresses]) {
    // Decode twice to catch both ordinary query encoding and an encoded nested redirect.
    // A bare "%" makes decodeURIComponent throw. Keep the last text that decoded cleanly.
    let decoded = address;
    for (let pass = 0; pass < 2; pass += 1) {
      try {
        decoded = decodeURIComponent(decoded.replace(/\+/g, ' '));
      } catch {
        break;
      }
    }
    for (const value of values) {
      expect(decoded.includes(value), 'personal input must not appear in a browser address or link').toBe(false);
    }
  }
}

test('G-80: keyboard opens and leaves the Turkish recovery screen without a focus ring', async ({ page, browser, browserName }, testInfo) => {
  await openLogin(page, 'tr');
  await testInfo.attach('environment', {
    body: JSON.stringify({
      browser: browserName,
      version: browser.version(),
      platform: process.platform,
      architecture: process.arch,
      viewport: page.viewportSize(),
      input: 'keyboard',
    }),
    contentType: 'application/json',
  });
  await expectReadablePage(page);
  const forgot = page.getByRole('link', { name: 'Parolamı unuttum', exact: true });
  await tabTo(page, forgot, browserName);
  await expect(page.locator('html')).toHaveAttribute('data-at-focus', 'keyboard');
  await expect(forgot).toHaveCSS('outline-width', '0px');
  await expect(forgot).toHaveCSS('box-shadow', 'none');
  await expect(forgot).toHaveCSS('text-decoration-line', 'underline');
  await expect.poll(() => forgot.evaluate((element) => Number.parseFloat(getComputedStyle(element).textDecorationThickness))).toBeGreaterThanOrEqual(2);
  await testInfo.attach('sign-in-keyboard', { body: await page.screenshot(), contentType: 'image/png' });
  await page.keyboard.press('Enter');
  await expect(page.locator('#at-reset-password-form')).toBeVisible();
  await expect(page.locator('#at-page-title')).toHaveText('Parolanızı sıfırlayın');
  await expect(page.getByRole('button', { name: 'Gönderin', exact: true })).toBeVisible();
  await expectReadablePage(page);
  const back = page.getByRole('link', { name: 'Giriş ekranına dönün', exact: true });
  await tabTo(page, back, browserName);
  await back.evaluate((element) => element.scrollIntoView({ block: 'center' }));
  await expect(page.locator('html')).toHaveAttribute('data-at-focus', 'keyboard');
  await expect(back).toHaveCSS('outline-width', '0px');
  // The back link is styled as a secondary button (.at-c-button), so keyboard focus draws the bottom bar.
  const { diff, rect } = await focusDiff(page, back);
  expect(diff.count, 'visible keyboard focus bar').toBeGreaterThanOrEqual(24);
  expect(diff.contrast, 'focus bar contrast').toBeGreaterThanOrEqual(3);
  expect(diff.minY, 'no focus line on the top edge').toBeGreaterThanOrEqual(rect.top + rect.height / 2);
  expect(diff.minX, 'no focus line on the left edge').toBeGreaterThanOrEqual(Math.floor(rect.left));
  expect(diff.maxX, 'no focus line on the right edge').toBeLessThanOrEqual(Math.ceil(rect.left + rect.width));
  expect(diff.maxY - diff.minY, 'focus indicator is a flat bottom bar').toBeLessThanOrEqual(6);
  await testInfo.attach('password-reset-keyboard', { body: await page.screenshot(), contentType: 'image/png' });
  await page.keyboard.press('Enter');
  await expect(page.locator('#at-form-login')).toBeVisible();
});

const personalInputs = [
  { kind: 'email', value: `privacy-${randomUUID()}@example.test` },
  // Not assignable: after the trunk 0, a Turkish national number never starts with 0.
  { kind: 'phone', value: '00001234567' },
  // Deliberately invalid identity number, never a real person's data.
  { kind: 'identity-number', value: '10000000000' },
];

for (const input of personalInputs) {
  for (const flow of ['sign-in', 'password-reset'] as const) {
    test(`G-132: ${flow} keeps the ${input.kind} out of navigation and form addresses`, async ({ page }) => {
      const navigations: string[] = [];
      page.on('request', (request) => {
        if (request.isNavigationRequest()) navigations.push(request.url());
      });
      let beforeSubmit: number;
      if (flow === 'sign-in') {
        await openLogin(page);
        beforeSubmit = navigations.length;
        await submitPassword(page, input.value);
        await expect(page.locator('#input-error-username')).toBeVisible();
        await expect(page.locator('#username')).toHaveValue(input.value);
      } else {
        await screen('password-reset').open(page);
        await page.locator('#username').fill(input.value);
        beforeSubmit = navigations.length;
        await page.getByRole('button', { name: 'Gönderin', exact: true }).click();
        await expect(page.locator('.at-c-alert')).toContainText('Bu adres kayıtlıysa size bir e-posta gönderdik.');
      }
      // Opening the screen already navigates, so only requests after the submit prove the form was sent.
      // The input is typed after the screen opens, so earlier navigations cannot carry it.
      await expectPrivateAddresses(page, navigations.slice(beforeSubmit), [input.value]);
    });
  }
}

const maliciousInputs = [
  { kind: 'script', value: '\"><script>window.__identityXss=1</script><input value="' },
  { kind: 'svg-handler', value: '\"><svg onload="window.__identityXss=2"></svg><input value="' },
  { kind: 'image-handler', value: '\"><img src=x onerror="window.__identityXss=3"><input value="' },
];

for (const input of maliciousInputs) {
  test(`G-145: ${input.kind} is escaped in the failed sign-in response`, async ({ page }) => {
    await openLogin(page);
    const responsePromise = page.waitForResponse((response) =>
      response.request().isNavigationRequest() && response.request().method() === 'POST',
    );
    await submitPassword(page, input.value);
    const response = await responsePromise;
    await expect(page.locator('#input-error-username')).toBeVisible();
    await expect(page.locator('#username')).toHaveValue(input.value);
    const html = await response.text();
    expect(html).not.toContain(input.value);
    // The response echoes the input only in the username field. The escaped text must be there.
    const usernameFields = html.match(/<input\b[^>]*\bid="username"[^>]*>/g) ?? [];
    expect(usernameFields, 'one username field in the response').toHaveLength(1);
    const field = usernameFields[0];
    expect(field).toContain('window.__identityXss');
    expect(field).toContain('&lt;');
    expect(field).not.toMatch(/<(script|svg|img)\b/i);
    expect(await page.locator('script, svg[onload], img[onerror]').evaluateAll((elements) =>
      elements.some((element) => element.outerHTML.includes('__identityXss')),
    ), 'the payload must not become an executable DOM node').toBe(false);
    expect(await page.evaluate(() => Reflect.get(window, '__identityXss'))).toBeUndefined();
  });
}
