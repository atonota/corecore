// SPDX-License-Identifier: MIT
import { expect, type Page } from '@playwright/test';

/**
 * Long text trial (CC-P311). Translations are often longer than the source text.
 * The trial makes every visible label on the page longer, then checks that no button is cut off.
 */

/** Languages of the overflow and picture tests. The browser asks for the language with Accept-Language. */
export const LANGUAGES = [
  { code: 'en', browserLocale: 'en-US' },
  { code: 'tr', browserLocale: 'tr-TR' },
] as const;

/** The trial makes each label this much longer: 1.4 means 40 percent. */
export const LONG_TEXT_FACTOR = 1.4;

/** Elements that count as a button for the trial. */
export const BUTTON_SELECTOR =
  'button, input[type=submit], input[type=button], input[type=reset], a[class*="c-button"], [role=button]';

/** Attribute that keeps the original name of a button, so a failure names the button the user knows. */
const NAME_ATTRIBUTE = 'data-long-text-name';

export type Expansion = { before: number; after: number };

/**
 * Makes every visible label on the page 40 percent longer. The added part repeats the label's own words,
 * so the text can still wrap between words. Codes, secrets and preformatted text stay unchanged.
 */
export async function lengthenLabels(page: Page, factor = LONG_TEXT_FACTOR): Promise<Expansion> {
  return page.evaluate(
    ({ factor, buttonSelector, nameAttribute }) => {
      const nameOf = (element: Element) => {
        const value = element instanceof HTMLInputElement ? element.value : '';
        return (element.getAttribute('aria-label') || element.textContent || value || '').replace(/\s+/g, ' ').trim();
      };
      for (const button of document.querySelectorAll(buttonSelector)) {
        if (!button.hasAttribute(nameAttribute)) button.setAttribute(nameAttribute, nameOf(button));
      }
      const longer = (text: string) => {
        const core = text.trim();
        // One space and the filler together add this many characters.
        const fillerLength = Math.max(1, Math.ceil(core.length * factor) - core.length - 1);
        let filler = '';
        while (filler.length < fillerLength) filler += `${filler ? ' ' : ''}${core}`;
        filler = filler.slice(0, fillerLength);
        // The filler never ends with a space, so it keeps its full length after trimming.
        if (filler.endsWith(' ')) filler = `${filler.slice(0, -1)}${core[0]}`;
        // The added part starts with a space, so the browser can break the line before it.
        return text.replace(core, `${core} ${filler}`);
      };
      let before = 0;
      let after = 0;
      const skip = 'script, style, noscript, pre, code, kbd, samp, #kc-totp-secret-key, #kc-recovery-codes-list';
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const nodes: Text[] = [];
      while (walker.nextNode()) nodes.push(walker.currentNode as Text);
      for (const node of nodes) {
        const element = node.parentElement;
        if (!element || element.closest(skip) || !node.data.trim()) continue;
        if (!element.checkVisibility()) continue;
        before += node.data.trim().length;
        node.data = longer(node.data);
        after += node.data.trim().length;
      }
      for (const input of document.querySelectorAll<HTMLInputElement>('input[type=submit], input[type=button], input[type=reset]')) {
        if (!input.value.trim() || !input.checkVisibility()) continue;
        before += input.value.trim().length;
        input.value = longer(input.value);
        after += input.value.trim().length;
      }
      return { before, after };
    },
    { factor, buttonSelector: BUTTON_SELECTOR, nameAttribute: NAME_ATTRIBUTE },
  );
}

/**
 * Lists every visible button whose text is cut off or runs out of its box, out of a clipping parent
 * or out of the screen. Each entry starts with the button's name in quotes.
 */
export async function findCutButtons(page: Page): Promise<string[]> {
  await page.evaluate(() => document.fonts.ready);
  return page.evaluate(
    ({ buttonSelector, nameAttribute }) => {
      const found: string[] = [];
      const tolerance = 1;
      for (const button of document.querySelectorAll<HTMLElement>(buttonSelector)) {
        if (!button.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
        const box = button.getBoundingClientRect();
        if (box.width === 0 || box.height === 0) continue;
        const value = button instanceof HTMLInputElement ? button.value : '';
        const name =
          button.getAttribute(nameAttribute) ||
          (button.getAttribute('aria-label') || button.textContent || value || '').replace(/\s+/g, ' ').trim();
        const id = `${button.tagName.toLowerCase()}${button.id ? `#${button.id}` : ''}`;
        const problems: string[] = [];

        // The content is wider or taller than the button itself.
        if (button.scrollWidth > button.clientWidth + tolerance) problems.push('the text is wider than the button');
        if (button.scrollHeight > button.clientHeight + tolerance) problems.push('the text is taller than the button');

        // Every line of the text stays inside the button.
        const range = document.createRange();
        range.selectNodeContents(button);
        for (const line of range.getClientRects()) {
          if (line.width === 0) continue;
          if (
            line.left < box.left - tolerance ||
            line.right > box.right + tolerance ||
            line.top < box.top - tolerance ||
            line.bottom > box.bottom + tolerance
          ) {
            problems.push('the text runs out of the button');
            break;
          }
        }

        // A parent that hides its overflow does not cut the button.
        for (let parent = button.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
          const style = getComputedStyle(parent);
          if (!/hidden|clip/.test(`${style.overflowX} ${style.overflowY}`)) continue;
          const outer = parent.getBoundingClientRect();
          if (
            box.left < outer.left - tolerance ||
            box.right > outer.right + tolerance ||
            box.top < outer.top - tolerance ||
            box.bottom > outer.bottom + tolerance
          ) {
            problems.push(`a parent (${parent.tagName.toLowerCase()}${parent.id ? `#${parent.id}` : ''}) cuts the button`);
            break;
          }
        }

        // The button stays on the screen sideways.
        if (box.left < -tolerance || box.right > document.documentElement.clientWidth + tolerance) {
          problems.push('the button runs out of the screen');
        }

        if (problems.length) found.push(`"${name}" (${id}): ${[...new Set(problems)].join(', ')}`);
      }
      return found;
    },
    { buttonSelector: BUTTON_SELECTOR, nameAttribute: NAME_ATTRIBUTE },
  );
}

/** Fails the test when a button is cut off. The failure message names every such button. */
export async function expectNoCutButtons(page: Page): Promise<void> {
  const cut = await findCutButtons(page);
  expect(cut, `Kesilen ya da taşan düğme: ${cut.join('; ')}`).toEqual([]);
}

/** Fails the test when the page is wider than the screen. */
export async function expectNoSidewaysOverflow(page: Page): Promise<void> {
  const size = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }));
  expect(size.scroll, 'yatay taşma').toBeLessThanOrEqual(size.client);
}
