// SPDX-License-Identifier: MIT
import { existsSync } from 'node:fs';
import { expect, test } from '@playwright/test';
import { openLogin } from './helpers';
import {
  LANGUAGES,
  LONG_TEXT_FACTOR,
  expectNoCutButtons,
  expectNoSidewaysOverflow,
  findCutButtons,
  lengthenLabels,
} from './long-text';

// CC-P311: the sign-in screen is checked in English and in Turkish.
// The picture comparison uses the stored references in reference/compare/<platform>/<project>/.
// A missing reference skips only the comparison step. UPDATE_REFERENCES=1 with
// --update-snapshots=missing writes it. Each new reference needs a separate review.

const signInTitle = { en: 'Sign in', tr: 'Giriş yap' } as const;

for (const language of LANGUAGES) {
  test.describe(`[${language.code}]`, () => {
    test.use({ locale: language.browserLocale });

    test(`CC-P311-A giriş ekranı ${language.code} dilinde açılır, taşmaz ve görüntüsü değişmez`, async ({ page }, info) => {
      await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
      await openLogin(page);
      await page.evaluate(() => document.fonts.ready);
      await expect(page.locator('html')).toHaveAttribute('lang', language.code);
      await expect(page.locator('#at-login')).toHaveText(signInTitle[language.code]);
      await expectNoSidewaysOverflow(page);
      await expectNoCutButtons(page);

      const file = `sign-in-${language.code}-light.png`;
      const stored = existsSync(info.snapshotPath(file, { kind: 'screenshot' }));
      test.skip(!stored && !process.env.UPDATE_REFERENCES, `Bu proje için görsel referans yok: ${file}`);
      await page.addStyleTag({ content: '* { caret-color: transparent !important; }' });
      await expect(page).toHaveScreenshot(file, { fullPage: true, animations: 'disabled' });
    });

    test(`CC-P311-B uzun metinde kesilen düğme ${language.code} dilinde adıyla yakalanır`, async ({ page }) => {
      await openLogin(page);
      const expansion = await lengthenLabels(page);
      expect(expansion.after, 'etiketler yüzde 40 uzadı').toBeGreaterThanOrEqual(expansion.before * LONG_TEXT_FACTOR);
      // The real theme keeps every button whole with the longer text.
      await expectNoCutButtons(page);

      // The trial cuts the sign-in button on purpose: a fixed width, one line and hidden overflow.
      await page.addStyleTag({
        content: '#at-login { inline-size: 4rem !important; min-inline-size: 0 !important; white-space: nowrap !important; overflow: hidden !important; }',
      });
      const cut = await findCutButtons(page);
      expect(cut, 'kesilen düğmenin adı').toEqual([expect.stringContaining(`"${signInTitle[language.code]}" (button#at-login)`)]);

      // The shared check fails, and its message names the button.
      const failure = await expectNoCutButtons(page).then(
        () => undefined,
        (error: unknown) => (error instanceof Error ? error.message : String(error)),
      );
      expect(failure, 'denetim düşer').toBeDefined();
      expect(failure).toContain(`"${signInTitle[language.code]}"`);
    });
  });
}
