// AJA-6228: style rules for the sign-in screens. Written before the style file.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(root, "..", "..", "..");
const cssPath = path.join(root, "src", "login", "idpass.css");

function css() {
    assert.ok(existsSync(cssPath), "src/login/idpass.css yok");
    return readFileSync(cssPath, "utf8");
}

/** The CSS after the generated token section, without comments. */
function rules() {
    const text = css();
    const end = text.indexOf("/* tokens:end */");
    assert.ok(end > 0, "token bölümü yok");
    return text.slice(end).replace(/\/\*[\s\S]*?\*\//g, "");
}

// The Keycloak image build copies only this folder, so the shared design folder is not there.
// The check then runs from the repository: the "login-screens" CI job and dev/tests/test_shared_design_tokens.py.
// A CI job works on a full checkout, so the test never skips there: a missing folder fails it.
const sharedDir = path.join(repo, "design", "shared");
const noShared =
    existsSync(sharedDir) || process.env.GITHUB_ACTIONS === "true" ? false : "design/shared yok: bu denetim depo kopyasında koşar";

test("token bölümü ortak dosyadan üretilir ve günceldir", { skip: noShared }, () => {
    const targets = JSON.parse(readFileSync(path.join(repo, "design", "shared", "targets.json"), "utf8")).targets;
    assert.ok(targets.some((t) => t.file === "identity/keycloak/keycloakify/src/login/idpass.css"), "targets.json hedefi yok");
    execFileSync("node", [path.join(repo, "design", "shared", "build-css.mjs"), "--check"], { stdio: "pipe" });
});

/** The rules without the forced-colours block. That block keeps the system outline (owner decision of 15 October 2026). */
function normalRules() {
    const body = rules();
    const forced = body.match(/@media\s*\(forced-colors:\s*active\)\s*\{[\s\S]*?\n\}/)?.[0] ?? "";
    return body.replace(forced, "");
}

test("kurallarda sabit renk ya da piksel değeri yok", () => {
    const body = normalRules();
    assert.doesNotMatch(body, /#[0-9a-fA-F]{3,8}\b/, "sabit hex renk");
    assert.doesNotMatch(body, /\b(rgb|rgba|hsl|hsla|oklch)\(/, "sabit renk işlevi");
    // 0 is allowed. Any other px value must come from a token.
    assert.doesNotMatch(body, /(?<![\w-])[1-9]\d*(\.\d+)?px\b/, "sabit piksel değeri");
});

test("yazı tipi ve yazı boyutları tokendan gelir", () => {
    const body = rules();
    assert.match(body, /font-family:\s*var\(--at-font-ui\)/);
    for (const m of body.matchAll(/font-size:\s*([^;]+);/g)) {
        assert.match(m[1].trim(), /^var\(--at-font-(body|h1|h2|h3)\)$/, `font-size: ${m[1]}`);
    }
});

test("çevreleyen odak halkası yok, odak tek alt çizgidir", () => {
    const body = rules();
    const forced = body.match(/@media\s*\(forced-colors:\s*active\)\s*\{[\s\S]*?\n\}/)?.[0] ?? "";
    const normal = body.replace(forced, "");
    assert.doesNotMatch(normal, /outline\s*:(?!\s*(none|0)\b)/, "normal temada outline");
    assert.match(normal, /:focus-visible[^{]*\{[^}]*box-shadow:\s*var\(--at-focus-bar\)/);
    assert.match(forced, /outline:\s*2px solid CanvasText/);
    assert.doesNotMatch(normal, /:focus-within[^{]*\{[^}]*(outline|border|box-shadow)/);
});

test("yuvarlak kutuda renkli kenar çizgisi yok, hareket yok", () => {
    const body = rules();
    assert.doesNotMatch(body, /border-(left|right|inline-start|inline-end|top|bottom|block-start|block-end)\s*:/);
    assert.doesNotMatch(body, /@keyframes|animation\s*:/);
});

test("altyapı yazılımının sınıfları kullanılmaz", () => {
    const body = rules();
    assert.doesNotMatch(body, /\.(pf-|kc[A-Z])/);
    assert.doesNotMatch(css(), /keycloak|patternfly/i);
});
