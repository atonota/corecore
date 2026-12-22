import { defineConfig, devices } from "@playwright/test";

// AJA-6228: screens and states at phone width, served from the Vite dev server with mock contexts.
const port = Number(process.env.PW_PORT ?? 5389);

export default defineConfig({
    testDir: "tests/e2e",
    fullyParallel: true,
    workers: process.env.GITHUB_ACTIONS ? 2 : 4,
    reporter: process.env.GITHUB_ACTIONS ? [["list"], ["html", { open: "never" }]] : "list",
    use: { baseURL: `http://127.0.0.1:${port}` },
    webServer: {
        command: `npx vite --config vite.preview.config.ts --port ${port} --strictPort --host 127.0.0.1`,
        url: `http://127.0.0.1:${port}/dev/preview.html`,
        reuseExistingServer: false,
        timeout: 120_000
    },
    projects: [
        { name: "chromium", use: { ...devices["Desktop Chrome"] } },
        { name: "webkit", use: { ...devices["Desktop Safari"] } }
    ]
});
