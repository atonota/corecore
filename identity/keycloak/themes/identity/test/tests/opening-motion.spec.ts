import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { screen, screens } from './helpers';

// AJA-1293. A script adds the dark theme class after the first paint. WebKit does not wait for this script.
// If the colour transition also runs on load, colours are first painted in the light theme and stay faded for 200 ms.
// This file checks that colours have their final value on load and that transitions run only on interaction.

const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'];

/** Lists the CSS transitions running now. Returns them with element and property names. */
const runningTransitions = (page: Page) =>
  page.evaluate(() =>
    document
      .getAnimations()
      .filter((animation) => animation.constructor.name === 'CSSTransition')
      .map((animation) => {
        const target = (animation.effect as KeyframeEffect | null)?.target as Element | null;
        const property = (animation as unknown as { transitionProperty: string }).transitionProperty;
        return `${target?.tagName.toLowerCase()}#${target?.id}.${String(target?.className).slice(0, 40)} ${property}`;
      }),
  );

/** Transition duration of the primary button. It returns to the central token (200 ms) once the page has loaded. */
const primaryDuration = (page: Page) =>
  page.locator('#at-login').evaluate((element) => getComputedStyle(element).transitionDuration);

/** These screens are reached only by address. The user submits no form. No transition may run on load on these screens. */
const openedOnly = new Set(['sign-in', 'register', 'password-reset']);

for (const scheme of ['dark', 'light'] as const) {
  for (const item of scheme === 'dark' ? screens : [screen('sign-in')]) {
    test(`${item.name}: açılışta renk geçişi yok, axe beklemeden temiz (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await item.open(page);
      if (scheme === 'dark') await expect(page.locator('html')).toHaveClass(/at-theme-dark/);
      // Deliberately no wait. Colours must have their final value as soon as the page opens.
      // On screens that submit a form, the user's action starts the transition. That transition is correct and is not counted here.
      if (openedOnly.has(item.name)) expect(await runningTransitions(page), 'açılışta çalışan geçiş').toEqual([]);
      const results = await new AxeBuilder({ page }).withTags(tags).analyze();
      const summary = results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(' ')).join(' | ')}`);
      expect(summary).toEqual([]);
    });
  }
}

for (const selector of ['#at-forgot-password', '#authenticateWebAuthnButton']) {
  test(`açılıştan sonra ${selector} hover geçişi iki yönde 200 ms tokenıyla çalışır (koyu)`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: 'dark' });
    await screen('sign-in').open(page);
    await expect(page.locator('html')).toHaveClass(/at-theme-dark/);
    await expect.poll(() => primaryDuration(page), 'açılış bitince geçiş açılır').toBe('0.2s, 0.2s, 0.2s');
    const target = page.locator(selector);
    const transitionsOn = () =>
      target.evaluate((element) =>
        element
          .getAnimations()
          .filter((animation) => animation.constructor.name === 'CSSTransition')
          .map((animation) => (animation.effect as KeyframeEffect).getTiming().duration),
      );
    await target.hover();
    expect(await transitionsOn(), 'üzerine gelince').toContain(200);
    // A transition reversed halfway gets a shorter duration. So the test first waits for the first transition to end.
    await target.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)));
    await page.mouse.move(0, 0);
    expect(await transitionsOn(), 'üzerinden ayrılınca').toContain(200);
  });
}

test('açılıştan sonra odak ve hover kurallarının geçişi merkezi tokendadır', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  await screen('sign-in').open(page);
  await expect.poll(() => primaryDuration(page)).toBe('0.2s, 0.2s, 0.2s');
  const durations = await page.evaluate(() =>
    ['#at-login', '.at-c-form-control:has(#username)', '#at-forgot-password'].map((selector) => {
      const element = document.querySelector(selector);
      return `${selector} ${element ? getComputedStyle(element).transitionDuration : 'yok'}`;
    }),
  );
  expect(durations).toEqual(['#at-login 0.2s, 0.2s, 0.2s', '.at-c-form-control:has(#username) 0.2s', '#at-forgot-password 0.2s']);
});

test('azaltılmış hareket tercihinde açılıştan sonra da hover geçişi çalışmaz', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await screen('sign-in').open(page);
  await page.waitForLoadState('load');
  // The test waits two frames for page-load mode to end. After that the duration must still be zero.
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.locator('#at-forgot-password').hover();
  expect(await runningTransitions(page)).toEqual([]);
  expect(Number.parseFloat(await primaryDuration(page))).toBe(0);
});
