# Panel browser tests

Use an isolated Frappe site named `test-shell.localhost` with `platform_core`
installed. Run `bench build --app platform_core` to publish the panel assets.
The build hook removes generated panel source maps. Serve the site through a loopback port. Set `PANEL_TEST_URL` to that origin and
provide a synthetic account through `PANEL_TEST_USERNAME` and
`PANEL_TEST_PASSWORD`.

The packages come from `e2e/package.json`. Install them from the repository root.

```sh
npm ci --prefix e2e
```

Install the browser engines once if this computer does not have them.

```sh
e2e/node_modules/.bin/playwright install chromium webkit
```

Run the suite from the repository root. `NODE_PATH` points Node to `e2e/node_modules`.

```sh
NODE_PATH="$PWD/e2e/node_modules" e2e/node_modules/.bin/playwright test --config apps/platform_core/platform_core/shell/browser_tests/playwright.config.ts
```

The suite runs Chromium and WebKit. It saves screenshots under
`.pane/scratch/panel-browser-results` unless `PANEL_TEST_OUTPUT` is set.
The axe checks cover automated WCAG 2.2 AA rules.

The WebKit keyboard tests use Option+Tab to reach links with macOS's default
link-navigation preference. Chromium uses Tab.
