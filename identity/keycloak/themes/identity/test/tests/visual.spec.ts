import { mkdirSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { expect, test } from '@playwright/test';
import { screens } from './helpers';
import { LANGUAGES } from './long-text';

// Produces screenshots for independent review. It does not compare.
// Runs only with VISUAL=1: VISUAL=1 npx playwright test visual
// Pictures are made in English and in Turkish (CC-P311). Turkish pictures keep their old file names.
// English pictures get "-en" in the name, for example sign-in-en-light.png.
const out = fileURLToPath(new URL('../reference/', pathToFileURL(__filename)));

for (const language of LANGUAGES) {
  test.describe(`[${language.code}]`, () => {
    test.use({ locale: language.browserLocale });
    const suffix = language.code === 'tr' ? '' : `-${language.code}`;
    for (const scheme of ['light', 'dark'] as const) {
      for (const item of screens) {
        test(`görüntü: ${item.name} (${scheme})`, async ({ page }, info) => {
          test.skip(!process.env.VISUAL, 'Görüntü üretimi yalnız VISUAL=1 ile koşar');
          await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
          await item.open(page);
          await expect(page.locator('html')).toHaveAttribute('lang', language.code);
          await page.evaluate(() => document.fonts.ready);
          await page.addStyleTag({ content: '* { caret-color: transparent !important; }' });
          // A password never shows in a picture. Every password field is empty when the picture is taken.
          const filled = await page.locator('input[type=password], input[name*=password i]').evaluateAll(
            (fields) => fields.filter((field) => (field as HTMLInputElement).value !== '').length,
          );
          expect(filled, 'filled password field in a picture').toBe(0);
          const dir = `${out}${info.project.name}`;
          mkdirSync(dir, { recursive: true });
          await page.screenshot({ path: `${dir}/${item.name}${suffix}-${scheme}.png`, fullPage: true });
        });
      }
    }
  });
}
