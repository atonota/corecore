// AJA-6228: every screen and state is readable at phone width without page overflow.
import { expect, test } from "@playwright/test";

const screens = [
    "login",
    "register",
    "reset",
    "update-password",
    "otp",
    "grant",
    "reauth",
    "totp-setup",
    "reset-otp",
    "recovery-codes-config",
    "recovery-code-input",
    "select-authenticator",
    "webauthn-authenticate",
    "webauthn-register",
    "webauthn-error",
    "passkey-login",
    "idp-link-confirm",
    "idp-link-override",
    "idp-link-email",
    "idp-review-profile",
    "link-idp-action",
    "terms",
    "update-profile",
    "select-organization"
];
const states = ["empty", "error", "loading", "success"];
const widths = [320, 360, 375, 390, 768, 1280];
// AJA-4508: pages that only inform or offer links. They have one state. The sign-out page also has a loading state.
const pages: Array<[string, string[]]> = [
    ["verify-email", ["empty"]],
    ["page-expired", ["empty"]],
    ["logout", ["empty", "loading"]],
    ["error", ["empty"]],
    ["info", ["empty"]]
];

const cases: Array<[string, string]> = [
    ...screens.flatMap((name) => states.map((state): [string, string] => [name, state])),
    ...pages.flatMap(([name, list]) => list.map((state): [string, string] => [name, state]))
];

for (const width of widths) {
    for (const [name, state] of cases) {
        {
            test(`${name} ${state} ${width}`, async ({ page }) => {
                await page.setViewportSize({ width, height: 800 });
                await page.goto(`/dev/preview.html?screen=${name}&state=${state}`);
                await expect(page.locator("h1")).toBeVisible();
                await page.evaluate(() => document.fonts.ready);
                const result = await page.evaluate(() => {
                    const doc = document.documentElement;
                    let smallest = Infinity;
                    let family = "";
                    for (const el of document.querySelectorAll("body *")) {
                        const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent!.trim());
                        if (!own || !(el as HTMLElement).offsetParent) continue;
                        const style = getComputedStyle(el);
                        smallest = Math.min(smallest, parseFloat(style.fontSize));
                        if (!family) family = style.fontFamily;
                    }
                    return { overflow: doc.scrollWidth - doc.clientWidth, smallest, family };
                });
                expect(result.overflow, "yatay taşma").toBeLessThanOrEqual(0);
                expect(result.smallest, "en küçük yazı").toBeGreaterThanOrEqual(14);
                expect(result.family).toMatch(/Outfit/);
            });
        }
    }
}

test("320 klavye: odak tek alt çizgidir, halka yoktur", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 800 });
    await page.goto("/dev/preview.html?screen=login&state=empty");
    await page.keyboard.press("Tab");
    const focused = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement;
        const s = getComputedStyle(el);
        return { label: el.getAttribute("autocomplete"), outline: s.outlineStyle, shadow: s.boxShadow };
    });
    expect(focused.label).toBe("username");
    expect(focused.outline).toBe("none");
    expect(focused.shadow).not.toBe("none");
});
