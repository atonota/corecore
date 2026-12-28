import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';

const viewports = [
  { name: '320 px', width: 320, height: 640 },
  { name: 'short phone 320x480', width: 320, height: 480 },
  { name: 'short phone 320x568', width: 320, height: 568 },
  { name: 'short landscape 568x320', width: 568, height: 320 },
  { name: '360 px', width: 360, height: 800 },
  { name: '375 px', width: 375, height: 812 },
  { name: '390 px', width: 390, height: 844 },
  { name: 'phone landscape', width: 667, height: 375 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'desktop', width: 1440, height: 900 },
];

const wcagAA = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const forbiddenPhrases = [
  'not installed',
  'the panel files are not installed',
  'kurulmamış',
  'panelin dosyaları bu siteye kurulmamış',
  'panel_manifest_path',
  'atonota_panel_manifest',
  'permission denied',
  'no such file',
  'traceback',
];

function credentials() {
  const username = process.env.PANEL_TEST_USERNAME;
  const password = process.env.PANEL_TEST_PASSWORD;
  if (!username || !password) {
    throw new Error('Set PANEL_TEST_USERNAME and PANEL_TEST_PASSWORD for the isolated test site.');
  }
  return { username, password };
}

let cachedAuthCookies: Awaited<ReturnType<BrowserContext['cookies']>> | null = null;

async function signInSession(target: BrowserContext | Page) {
  const context = 'context' in target ? target.context() : target;
  if (cachedAuthCookies) {
    await context.addCookies(cachedAuthCookies);
    return;
  }
  const { username, password } = credentials();
  const login = await context.request.post('/api/method/login', {
    form: { usr: username, pwd: password },
  });
  expect(login.status()).toBe(200);
  cachedAuthCookies = await context.cookies();
}

async function openPanel(page: Page, language = 'en', route = '/panel') {
  await signInSession(page);
  const separator = route.includes('?') ? '&' : '?';
  const response = await page.goto(`${route}${separator}_lang=${language}`);
  expect(response?.status()).toBe(200);
  await expect(page).toHaveURL(/\/panel/);
  await page.evaluate(() => document.fonts.ready);
}

function switchContainerManifest(mode: 'setup' | 'teardown' | 'missing' | 'unreadable' | 'invalid' | 'valid') {
  const container = process.env.PANEL_TEST_CONTAINER;
  const manifestFile = process.env.PANEL_TEST_MANIFEST_FILE ?? '/tmp/cc-p402-panel-manifest.json';
  const siteName = process.env.PANEL_TEST_SITE ?? 'test-shell.localhost';
  if (!container) return false;
  const dockerContext = process.env.PANEL_TEST_DOCKER_CONTEXT ?? 'colima-factory';
  const validJson = JSON.stringify({
    'index.html': {
      file: 'assets/index-ccP402.js',
      isEntry: true,
      css: ['assets/index-ccP402.css'],
    },
  });
  let shellCommand = `rm -f ${manifestFile}`;
  if (mode === 'setup' || mode === 'teardown') {
    const configScript = [
      'import json, os, time',
      'from pathlib import Path',
      `cfg_path = Path("sites/${siteName}/site_config.json")`,
      'cfg = json.loads(cfg_path.read_text())',
      mode === 'teardown'
        ? 'cfg.pop("panel_manifest_path", None)'
        : `cfg["panel_manifest_path"] = ${JSON.stringify(manifestFile)}`,
      'cfg_path.write_text(json.dumps(cfg, indent=2) + "\\n")',
      'now = time.time() + 2',
      'os.utime(cfg_path, (now, now))',
    ].join('\n');
    shellCommand = `rm -f ${manifestFile}\nenv/bin/python -c '${configScript}'\nbench --site ${siteName} clear-cache`;
  } else if (mode === 'unreadable') {
    shellCommand = `rm -f ${manifestFile} && printf '{}' > ${manifestFile} && chmod 000 ${manifestFile}`;
  } else if (mode === 'invalid') {
    shellCommand = `rm -f ${manifestFile} && printf '{invalid-json' > ${manifestFile} && chmod 644 ${manifestFile}`;
  } else if (mode === 'valid') {
    shellCommand = `rm -f ${manifestFile} && cat <<'EOF' > ${manifestFile}\n${validJson}\nEOF\nchmod 644 ${manifestFile}`;
  }
  execFileSync('docker', ['--context', dockerContext, 'exec', container, 'sh', '-eu', '-c', shellCommand], {
    stdio: 'pipe',
  });
  return true;
}

async function edgeStyles(element: Locator) {
  return element.evaluate((node) => {
    const computed = (target: Element, pseudo?: string) => {
      const css = getComputedStyle(target, pseudo);
      return { outline: css.outlineStyle, shadow: css.boxShadow, border: css.border };
    };
    const edges = [];
    for (let target: Element | null = node; target; target = target.parentElement) {
      edges.push(computed(target), computed(target, '::before'), computed(target, '::after'));
    }
    return edges;
  });
}

function tabKey(browserName: string, reverse = false) {
  // WebKit follows macOS link navigation preferences. Option+Tab includes links.
  return [reverse ? 'Shift' : '', browserName === 'webkit' ? 'Alt' : '', 'Tab'].filter(Boolean).join('+');
}

async function underlineWidth(element: Locator) {
  return await element.evaluate((node) => {
    const line = getComputedStyle(node).textDecorationLine;
    if (!line.includes('underline')) return 0;
    return parseFloat(getComputedStyle(node).textDecorationThickness) || 0;
  });
}

async function expectNoRing(element: Locator, initialEdges: Awaited<ReturnType<typeof edgeStyles>>) {
  const edges = await edgeStyles(element);
  expect(edges).toEqual(initialEdges);
  for (const edge of edges) {
    expect(edge.outline).toBe('none');
    expect(edge.shadow).toBe('none');
  }
}

async function expectKeyboardIndicator(
  element: Locator,
  initialEdges: Awaited<ReturnType<typeof edgeStyles>>,
  restingWidth: number,
) {
  await expect(element).toBeFocused();
  await expect(element).toBeInViewport();
  await expect(element).toHaveCSS('clip-path', 'none');
  await expect(element).toHaveCSS('text-decoration-line', 'underline');
  expect(await underlineWidth(element)).toBeGreaterThanOrEqual(Math.max(3, restingWidth + 2));
  await expectNoRing(element, initialEdges);
}

async function expectLayout(page: Page) {
  const layout = await page.evaluate(() => {
    const text = Array.from(document.querySelectorAll<HTMLElement>('body *')).filter(
      (node) =>
        node.checkVisibility() &&
        Array.from(node.childNodes).some((child) => child.nodeType === Node.TEXT_NODE && child.textContent?.trim()),
    );
    const bodyLead = document.querySelector<HTMLElement>('.panel-startup__lead');
    return {
      viewport: document.documentElement.clientWidth,
      pageWidth: document.documentElement.scrollWidth,
      bodySize: bodyLead && bodyLead.checkVisibility() ? parseFloat(getComputedStyle(bodyLead).fontSize) : 16,
      text: text.map((node) => {
        const css = getComputedStyle(node);
        return {
          size: parseFloat(css.fontSize),
          family: css.fontFamily.split(',')[0].replaceAll('"', '').replaceAll("'", '').trim(),
        };
      }),
      loadedOutfit: Array.from(document.fonts).some(
        (font) => font.family.replaceAll('"', '').replaceAll("'", '') === 'Outfit' && font.status === 'loaded',
      ),
    };
  });
  expect(layout.pageWidth).toBeLessThanOrEqual(layout.viewport);
  expect(layout.text.length).toBeGreaterThan(0);
  expect(layout.loadedOutfit).toBe(true);
  expect(layout.bodySize).toBeGreaterThanOrEqual(16);
  for (const text of layout.text) {
    expect(text.size).toBeGreaterThanOrEqual(14);
    expect(text.family).toBe('Outfit');
  }
}

async function expectNoUnverifiedCauseOrLeak(page: Page, secretPathFragment?: string) {
  const visibleCopy = (await page.locator('body').innerText()).toLowerCase();
  for (const phrase of forbiddenPhrases) {
    expect(visibleCopy).not.toContain(phrase);
  }
  if (secretPathFragment) {
    expect(visibleCopy).not.toContain(secretPathFragment.toLowerCase());
  }
}

test.beforeAll(() => {
  switchContainerManifest('setup');
});

test.afterAll(() => {
  switchContainerManifest('teardown');
});

for (const { name, width, height } of viewports) {
  test.describe(name, () => {
    test.use({ viewport: { width, height } });

    test('fits the viewport, uses Outfit and passes automated WCAG AA rules', async ({ page, browserName }, testInfo) => {
      await openPanel(page, 'tr');
      await expectLayout(page);
      await expectNoUnverifiedCauseOrLeak(page);
      const axeOutcome = await new AxeBuilder({ page }).withTags(wcagAA).analyze();
      expect(axeOutcome.violations).toEqual([]);
      await expect(page.getByRole('link', { name: 'Tekrar deneyin' })).toBeVisible();
      await expect(page.getByRole('link', { name: 'Sitenin ana sayfasına gidin' })).toBeVisible();
      if (width === 320 && height === 640) {
        await page.screenshot({ path: testInfo.outputPath(`panel-320-${browserName}.png`) });
      }
      if (width === 1440 && height === 900) {
        await page.screenshot({ path: testInfo.outputPath(`panel-desktop-${browserName}.png`) });
      }
    });

    test('shows a non-enclosing indicator across Tab, arrow keys, window return and reduced motion', async ({
      page,
      browserName,
    }, testInfo) => {
      await openPanel(page);
      const root = page.locator('html');
      for (const key of ['Escape', 'ArrowDown', 'ArrowUp', 'A']) {
        await page.keyboard.press(key);
        await expect(root).not.toHaveAttribute('data-keyboard-focus', '');
      }
      const skip = page.getByRole('link', { name: 'Skip to main content' });
      const retry = page.getByRole('link', { name: 'Try again' });
      const home = page.getByRole('link', { name: 'Go to site home' });
      await expect(skip).toHaveCount(1);
      await expect(retry).toHaveCount(1);
      await expect(home).toHaveCount(1);

      const main = page.getByRole('main');
      const heading = main.getByRole('heading', { level: 1 });
      const mainEdges = await edgeStyles(main);
      const skipEdges = await edgeStyles(skip);
      const retryEdges = await edgeStyles(retry);
      const homeEdges = await edgeStyles(home);
      const skipResting = await underlineWidth(skip);
      const retryResting = await underlineWidth(retry);
      const homeResting = await underlineWidth(home);
      if (width === 320 && height === 640) {
        await home.screenshot({ path: testInfo.outputPath('home-resting.png') });
      }

      await page.keyboard.press(tabKey(browserName));
      await expectKeyboardIndicator(skip, skipEdges, skipResting);
      await page.keyboard.press(tabKey(browserName));
      await expectKeyboardIndicator(retry, retryEdges, retryResting);
      await page.keyboard.press('ArrowRight');
      await expectKeyboardIndicator(home, homeEdges, homeResting);
      await page.keyboard.press('ArrowLeft');
      await expectKeyboardIndicator(retry, retryEdges, retryResting);

      // Window blur and focus return preserve the visible keyboard indicator without an enclosing ring.
      await page.evaluate(() => {
        window.dispatchEvent(new Event('blur'));
        window.dispatchEvent(new Event('focus'));
      });
      await expectKeyboardIndicator(retry, retryEdges, retryResting);

      await page.keyboard.press(tabKey(browserName));
      await expectKeyboardIndicator(home, homeEdges, homeResting);
      if (width === 320 && height === 640) {
        await home.screenshot({ path: testInfo.outputPath('home-focused.png') });
      }
      await page.keyboard.press(tabKey(browserName, true));
      await expectKeyboardIndicator(retry, retryEdges, retryResting);
      await page.keyboard.press(tabKey(browserName, true));
      await expectKeyboardIndicator(skip, skipEdges, skipResting);

      await page.emulateMedia({ reducedMotion: 'reduce' });
      expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true);
      await expectKeyboardIndicator(skip, skipEdges, skipResting);
      await page.keyboard.press(tabKey(browserName));
      await expectKeyboardIndicator(retry, retryEdges, retryResting);
      const motion = await page.evaluate(() => {
        const hasTime = (durations: string) => durations.split(',').some((duration) => parseFloat(duration) > 0);
        return {
          running: document.getAnimations().length,
          configured: Array.from(document.querySelectorAll('body, body *')).some((node) => {
            const css = getComputedStyle(node);
            return (
              (css.animationName !== 'none' && hasTime(css.animationDuration)) ||
              hasTime(css.transitionDuration) ||
              css.scrollBehavior === 'smooth'
            );
          }),
        };
      });
      expect(motion).toEqual({ running: 0, configured: false });

      await page.keyboard.press(tabKey(browserName, true));
      await expectKeyboardIndicator(skip, skipEdges, skipResting);
      await expectLayout(page);
      if (width === 320 && height === 640) {
        await page.screenshot({ path: testInfo.outputPath(`panel-320-keyboard-${browserName}.png`) });
      }
      await page.keyboard.press('Enter');
      await expect(main).toBeFocused();
      await expectNoRing(main, mainEdges);
      await expect(heading).toBeInViewport();
      await expect(heading).toHaveCSS('clip-path', 'none');
      await expect(heading).toHaveCSS('text-decoration-line', 'underline');
      expect(await underlineWidth(heading)).toBeGreaterThanOrEqual(3);
      await expect(root).toHaveAttribute('data-keyboard-focus', '');
      await page.mouse.down();
      await page.mouse.up();
      await expect(root).not.toHaveAttribute('data-keyboard-focus', '');
      await skip.focus();
      await expect(skip).toBeFocused();
      await expectNoRing(skip, skipEdges);
      expect(await skip.getAttribute('tabindex')).toBeNull();
      expect(await retry.getAttribute('tabindex')).toBeNull();
      expect(await home.getAttribute('tabindex')).toBeNull();
    });
  });
}

test('allows the forced-colors outline only in keyboard mode', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'Forced-colors emulation is checked in Chromium.');
  await page.emulateMedia({ forcedColors: 'active' });
  await openPanel(page);
  const skip = page.getByRole('link', { name: 'Skip to main content' });
  const retry = page.getByRole('link', { name: 'Try again' });
  await retry.focus();
  await expect(retry).toHaveCSS('outline-style', 'none');
  await page.keyboard.press(tabKey(browserName, true));
  await expect(skip).toBeFocused();
  await expect(skip).toHaveCSS('outline-style', 'solid');
  await expect(skip).toHaveCSS('outline-width', '2px');
  await expect(skip).toHaveCSS('text-decoration-thickness', '1px');
  await page.mouse.down();
  await page.mouse.up();
  await skip.focus();
  await expect(skip).toBeFocused();
  await expect(skip).toHaveCSS('outline-style', 'none');
});

test('reveals the focused skip link and recovery links when the focus script cannot run', async ({
  page,
  browserName,
}) => {
  let blocked = 0;
  await page.route(/\/(?:focus\.js|panel-focus\.bundle\.[^/]+\.js)$/, (route) => {
    blocked += 1;
    return route.abort();
  });
  await openPanel(page);
  expect(blocked).toBeGreaterThan(0);
  await expectLayout(page);
  const skip = page.getByRole('link', { name: 'Skip to main content' });
  const retry = page.getByRole('link', { name: 'Try again' });
  const home = page.getByRole('link', { name: 'Go to site home' });
  const skipEdges = await edgeStyles(skip);
  const retryEdges = await edgeStyles(retry);
  const homeEdges = await edgeStyles(home);
  const skipResting = await underlineWidth(skip);
  const retryResting = await underlineWidth(retry);
  const homeResting = await underlineWidth(home);

  await expect(skip).not.toHaveCSS('clip-path', 'none');
  await page.keyboard.press(tabKey(browserName));
  await expectKeyboardIndicator(skip, skipEdges, skipResting);
  await page.keyboard.press(tabKey(browserName));
  await expectKeyboardIndicator(retry, retryEdges, retryResting);
  await page.keyboard.press(tabKey(browserName));
  await expectKeyboardIndicator(home, homeEdges, homeResting);
  await expect(page.locator('html')).not.toHaveAttribute('data-keyboard-focus', '');
  await expect(page.locator('html')).not.toHaveAttribute('data-panel-js', '');
});

test('dark theme preserves >= 4.5:1 button contrast across resting, hover and active states and passes WCAG AA', async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await openPanel(page, 'tr');
  await expectLayout(page);
  const axeDark = await new AxeBuilder({ page }).withTags(wcagAA).analyze();
  expect(axeDark.violations).toEqual([]);

  const retry = page.getByRole('link', { name: 'Tekrar deneyin' });
  const measureContrast = async () =>
    retry.evaluate((node) => {
      const parseRgba = (raw: string): [number, number, number, number] => {
        const numbers = raw.match(/[\d.]+/g)?.map(Number) ?? [0, 0, 0, 1];
        return [numbers[0] ?? 0, numbers[1] ?? 0, numbers[2] ?? 0, numbers[3] ?? 1];
      };
      const blend = (fg: [number, number, number, number], bg: [number, number, number, number]) => {
        const alpha = fg[3];
        return [
          fg[0] * alpha + bg[0] * (1 - alpha),
          fg[1] * alpha + bg[1] * (1 - alpha),
          fg[2] * alpha + bg[2] * (1 - alpha),
          1,
        ] as [number, number, number, number];
      };
      const luminance = (rgb: [number, number, number, number]) => {
        const channel = (c: number) => {
          const s = c / 255;
          return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
        };
        return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2]);
      };
      const css = getComputedStyle(node);
      const bg = parseRgba(css.backgroundColor);
      const fg = blend(parseRgba(css.color), bg);
      const l1 = Math.max(luminance(fg), luminance(bg));
      const l2 = Math.min(luminance(fg), luminance(bg));
      return (l1 + 0.05) / (l2 + 0.05);
    });

  expect(await measureContrast()).toBeGreaterThanOrEqual(4.5);
  await retry.hover();
  expect(await measureContrast()).toBeGreaterThanOrEqual(4.5);
  const box = await retry.boundingBox();
  if (!box) throw new Error('Expected retry button bounding box.');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  expect(await measureContrast()).toBeGreaterThanOrEqual(4.5);
  await page.mouse.up();
});

test('serves versioned panel assets without publishing source maps', async ({ page }) => {
  await openPanel(page);
  const styles = page.locator('link[rel=stylesheet]');
  const script = page.locator('script[src]');
  await expect(styles).toHaveAttribute('href', /panel\.bundle\.[\w-]+\.css$/);
  await expect(script).toHaveAttribute('src', /panel-focus\.bundle\.[\w-]+\.js$/);
  for (const assetPath of [await styles.getAttribute('href'), await script.getAttribute('src')]) {
    if (!assetPath) throw new Error('Expected a versioned asset path.');
    expect((await page.request.get(assetPath)).status()).toBe(200);
    expect((await page.request.get(assetPath + '.map')).status()).toBe(404);
  }
});

test('fits larger user text and CSS zoom in a short viewport', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 480 });
  await openPanel(page, 'tr');
  for (const scale of ['125%', '200%']) {
    await page.locator('html').evaluate((node, size) => {
      node.style.fontSize = size;
    }, scale);
    await expect(page.locator('html')).toHaveCSS('font-size', scale === '125%' ? '20px' : '32px');
    await expectLayout(page);
  }
  await page.locator('html').evaluate((node) => {
    node.style.fontSize = '';
    node.style.zoom = '200%';
  });
  await expect(page.locator('html')).toHaveCSS('zoom', '2');
  await expectLayout(page);
});

test.describe('touch input', () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 480 } });
  test('touchstart closes visual keyboard mode without blurring', async ({ page, browserName }) => {
    await openPanel(page);
    const root = page.locator('html');
    const skip = page.getByRole('link', { name: 'Skip to main content' });
    await page.keyboard.press(tabKey(browserName));
    await expect(skip).toBeFocused();
    await expect(root).toHaveAttribute('data-keyboard-focus', '');
    await skip.dispatchEvent('touchstart');
    await expect(skip).toBeFocused();
    await expect(root).not.toHaveAttribute('data-keyboard-focus', '');
    await page.keyboard.press(tabKey(browserName));
    await expect(root).toHaveAttribute('data-keyboard-focus', '');
    await page.touchscreen.tap(1, 1);
    await expect(root).not.toHaveAttribute('data-keyboard-focus', '');
  });
});

test.describe('CC-P402 manifest and entry recovery journeys', () => {
  test.afterEach(() => {
    switchContainerManifest('missing');
  });

  test('CC-P402-A hides unverified causes, file paths and error details for missing, unreadable and invalid manifests', async ({
    page,
  }) => {
    const canSwitch = switchContainerManifest('missing');
    test.skip(!canSwitch, 'Set PANEL_TEST_CONTAINER to toggle missing, unreadable and invalid manifests.');
    const manifestName = (process.env.PANEL_TEST_MANIFEST_FILE ?? '/tmp/cc-p402-panel-manifest.json')
      .split('/')
      .pop();

    for (const mode of ['missing', 'unreadable', 'invalid'] as const) {
      switchContainerManifest(mode);
      await page.setViewportSize({ width: 320, height: 640 });
      await openPanel(page, 'tr', '/panel/invoices/INV-402?tab=lines');
      await expectLayout(page);
      await expectNoUnverifiedCauseOrLeak(page, manifestName);
      await expect(page.locator('#panel-startup')).toHaveAttribute('data-panel-state', 'error');
      await expect(page.getByText('Yönetim paneli şu anda açılamadı.')).toBeVisible();
      const retry = page.getByRole('link', { name: 'Tekrar deneyin' });
      const home = page.getByRole('link', { name: 'Sitenin ana sayfasına gidin' });
      await expect(retry).toHaveAttribute('href', /\/panel\/invoices\/INV-402\?tab=lines/);
      await expect(home).toHaveAttribute('href', '/');
      const axeOutcome = await new AxeBuilder({ page }).withTags(wcagAA).analyze();
      expect(axeOutcome.violations).toEqual([]);
    }
  });

  test('CC-P402-B and CC-P402-C recover from a blocked entry script via keyboard without reload loops and remove fallback when ready', async ({
    page,
    browser,
    browserName,
  }, testInfo) => {
    const canSwitch = switchContainerManifest('valid');
    test.skip(!canSwitch, 'Set PANEL_TEST_CONTAINER to test valid manifest entry recovery.');

    let blockEntry = true;
    let entryRequests = 0;
    let panelDocumentRequests = 0;

    page.on('request', (request) => {
      if (request.isNavigationRequest() && new URL(request.url()).pathname.startsWith('/panel/')) {
        panelDocumentRequests += 1;
      }
    });

    await page.route('**/panel/assets/index-ccP402.css', (route) =>
      route.fulfill({ status: 200, contentType: 'text/css', body: '' }),
    );
    await page.route('**/panel/assets/index-ccP402.js', async (route) => {
      entryRequests += 1;
      if (blockEntry) {
        await route.abort();
        return;
      }
      const syntheticApp = [
        'const host = document.getElementById("root");',
        'window.__ccP402MountCount = (window.__ccP402MountCount || 0) + 1;',
        'if (host) {',
        '  const shell = document.createElement("main");',
        '  shell.id = "mounted-panel-shell";',
        '  const heading = document.createElement("h1");',
        '  heading.textContent = "Yönetim paneli hazır";',
        '  shell.appendChild(heading);',
        '  host.replaceChildren(shell);',
        '}',
      ].join('\n');
      await route.fulfill({ status: 200, contentType: 'application/javascript', body: syntheticApp });
    });

    await page.setViewportSize({ width: 320, height: 640 });
    await signInSession(page);
    const deepRoute = '/panel/orders/ORD-402?tab=items&_lang=tr#totals';
    await page.goto(deepRoute);
    await page.evaluate(() => document.fonts.ready);

    // CC-P402-B: blocked entry script does not leave a blank screen and does not enter a reload loop.
    await expect(page.locator('#panel-startup')).toHaveAttribute('data-panel-state', 'error');
    const statusRegion = page.locator('#panel-status');
    await expect(statusRegion).toHaveAttribute('role', 'status');
    await expect(statusRegion).toHaveAttribute('aria-live', 'polite');
    await expect(page.getByText('Yönetim paneli şu anda açılamadı.')).toBeVisible();
    await expectNoUnverifiedCauseOrLeak(page, 'index-ccP402.js');
    await expectLayout(page);
    const axeBlocked = await new AxeBuilder({ page }).withTags(wcagAA).analyze();
    expect(axeBlocked.violations).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath(`cc-p402-b-blocked-320-${browserName}.png`) });

    expect(panelDocumentRequests).toBe(1);
    expect(entryRequests).toBe(1);
    await page.waitForTimeout(600);
    expect(panelDocumentRequests).toBe(1);
    expect(entryRequests).toBe(1);

    // Modifier clicks (Ctrl+Click / Meta+Click) are not hijacked by the retry listener.
    const retry = page.getByRole('link', { name: 'Tekrar deneyin' });
    await expect(retry).toHaveAttribute('href', /#totals$/);
    const modifierPreventedByControl = await retry.evaluate((node) => {
      let preventedOnControl = false;
      const stopAtWindow = (windowEvent: MouseEvent) => {
        preventedOnControl = windowEvent.defaultPrevented;
        windowEvent.preventDefault();
      };
      window.addEventListener('click', stopAtWindow, { once: true });
      const ctrlClick = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ctrlKey: true });
      node.dispatchEvent(ctrlClick);
      return preventedOnControl;
    });
    expect(modifierPreventedByControl).toBe(false);
    expect(panelDocumentRequests).toBe(1);

    // Keyboard navigation reaches Retry with a visible non-enclosing underline indicator.
    const retryEdges = await edgeStyles(retry);
    const retryResting = await underlineWidth(retry);
    await page.keyboard.press(tabKey(browserName));
    await page.keyboard.press(tabKey(browserName));
    await expectKeyboardIndicator(retry, retryEdges, retryResting);

    // CC-P402-C: restore script access and retry via keyboard; original URL stays intact and fallback is removed.
    blockEntry = false;
    await Promise.all([
      page.waitForNavigation({ waitUntil: 'load' }),
      page.keyboard.press('Enter'),
    ]);
    await expect(page.locator('#mounted-panel-shell')).toBeVisible();
    await expect(page.locator('#panel-startup')).toHaveCount(0);
    expect(new URL(page.url()).pathname).toBe('/panel/orders/ORD-402');
    expect(new URL(page.url()).search).toBe('?tab=items&_lang=tr');
    expect(new URL(page.url()).hash).toBe('#totals');
    expect(await page.evaluate(() => (window as unknown as { __ccP402MountCount?: number }).__ccP402MountCount)).toBe(1);
    expect(panelDocumentRequests).toBe(2);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: testInfo.outputPath(`cc-p402-c-recovered-desktop-${browserName}.png`) });

    // CC-P402-C (JavaScript disabled): separate guidance is shown without leaving the loading block visible.
    await expectNoScriptGuidance(browser, browserName, deepRoute);
  });

  test('never flashes JavaScript-off notice when JavaScript is enabled and hides startup shell if focus script fails', async ({
    page,
  }) => {
    const canSwitch = switchContainerManifest('valid');
    test.skip(!canSwitch, 'Set PANEL_TEST_CONTAINER to test valid manifest startup isolation.');

    await page.route(/\/(?:focus\.js|panel-focus\.bundle\.[^/]+\.js)$/, (route) => route.abort());
    await page.route('**/panel/assets/index-ccP402.css', (route) =>
      route.fulfill({ status: 200, contentType: 'text/css', body: '' }),
    );
    let releaseEntry: (() => void) | null = null;
    const entryGate = new Promise<void>((resolve) => {
      releaseEntry = resolve;
    });
    await page.route('**/panel/assets/index-ccP402.js', async (route) => {
      await entryGate;
      const syntheticApp = [
        'const host = document.getElementById("root");',
        'if (host) {',
        '  const shell = document.createElement("main");',
        '  shell.id = "mounted-without-focus-script";',
        '  shell.textContent = "Yönetim paneli hazır";',
        '  host.replaceChildren(shell);',
        '}',
      ].join('\n');
      await route.fulfill({ status: 200, contentType: 'application/javascript', body: syntheticApp });
    });

    await signInSession(page);
    await page.goto('/panel?_lang=tr', { waitUntil: 'commit' });
    await expect(page.locator('[data-panel-loading]')).toBeVisible();
    await expect(page.locator('.panel-noscript')).toHaveCount(0);
    expect((await page.locator('body').innerText()).toLowerCase()).not.toContain('javascript kapalı');

    releaseEntry?.();
    await expect(page.locator('#mounted-without-focus-script')).toBeVisible();
    await expect(page.locator('#panel-startup')).toBeHidden();
  });
});

async function expectNoScriptGuidance(browser: Browser, browserName: string, route: string) {
  const siteHeader = process.env.PANEL_TEST_SITE ?? 'test-shell.localhost';
  const noJsContext = await browser.newContext({
    javaScriptEnabled: false,
    viewport: { width: 320, height: 640 },
    extraHTTPHeaders: { 'X-Frappe-Site-Name': siteHeader },
  });
  try {
    await signInSession(noJsContext);
    const noJsPage = await noJsContext.newPage();
    const reply = await noJsPage.goto(route);
    expect(reply?.status()).toBe(200);
    const noScriptCard = noJsPage.locator('.panel-noscript');
    await expect(noScriptCard).toBeVisible();
    await expect(noScriptCard.locator('h2')).toHaveText('JavaScript kapalı');
    await expect(noScriptCard.locator('.panel-startup__lead')).toHaveText("Paneli kullanmak için JavaScript'i açın.");
    await expect(noJsPage.locator('#panel-status')).toBeHidden();
    await expect(noJsPage.locator('[data-panel-loading]')).toBeHidden();
    const noJsSkip = noJsPage.locator('.skip-link');
    const noJsRetry = noScriptCard.locator('.panel-startup__button');
    const noJsHome = noScriptCard.locator('.panel-startup__home');
    await expect(noJsRetry).toHaveAttribute('href', /\/panel\/orders\/ORD-402\?tab=items&_lang=tr/);
    await expect(noJsHome).toHaveAttribute('href', '/');

    const skipEdges = await edgeStyles(noJsSkip);
    const retryEdges = await edgeStyles(noJsRetry);
    const homeEdges = await edgeStyles(noJsHome);
    const skipResting = await underlineWidth(noJsSkip);
    const retryResting = await underlineWidth(noJsRetry);
    const homeResting = await underlineWidth(noJsHome);
    await noJsPage.keyboard.press(tabKey(browserName));
    await expectKeyboardIndicator(noJsSkip, skipEdges, skipResting);
    await noJsPage.keyboard.press(tabKey(browserName));
    await expectKeyboardIndicator(noJsRetry, retryEdges, retryResting);
    await noJsPage.keyboard.press(tabKey(browserName));
    await expectKeyboardIndicator(noJsHome, homeEdges, homeResting);
  } finally {
    await noJsContext.close();
  }
}
