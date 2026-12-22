// SPDX-License-Identifier: MIT
// AJA-4511 (decision note D-17, step P7): the email theme moves into the Keycloakify archive.
// The emails stay FreeMarker templates. They are not written in React and they run no script.
// Colours and type values come from the shared design file (design/shared/tokens.json).
// Expected colour names come from decision note docs/decisions/0026-email-templates.md, section 4.1.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const keycloakDir = path.resolve(root, "..");
const repo = path.resolve(root, "..", "..", "..");
const emailDir = path.join(root, "src", "email");
const templatePath = path.join(emailDir, "html", "template.ftl");
const START = "<#-- tokens:start -->";
const END = "<#-- tokens:end -->";

// The emails Keycloak sends with this theme. Each one has an HTML and a plain text template.
const EMAILS = ["email-verification.ftl", "password-reset.ftl", "executeActions.ftl", "magiclink-email.ftl"];

// Local template value and shared token name. Colours follow decision note 0026, section 4.1.
const EXPECTED = {
    pageBg: "color-bg-layout",
    cardBg: "color-bg-panel",
    ink: "color-text",
    quiet: "color-text-quiet",
    linkInk: "color-link",
    buttonBg: "color-primary",
    buttonInk: "color-text",
    brandDot: "color-primary",
    fontStack: "font-ui",
    fontBody: "font-body",
    fontSmall: "font-min",
    fontTitle: "font-h1",
    fontBrand: "font-h3"
};

// Names that must never reach a reader of the email (decision note 0026, section 7).
const FORBIDDEN = /keycloak|patternfly|frappe|mailgun/i;

function listArchive(archivePath) {
    try {
        return execFileSync("unzip", ["-Z1", archivePath], { encoding: "utf8" }).split("\n").filter(Boolean);
    } catch (error) {
        if (error.code !== "ENOENT") throw error;
        return execFileSync("jar", ["tf", archivePath], { encoding: "utf8" }).split("\n").filter(Boolean);
    }
}

/** FreeMarker comments never reach the email. Everything else does. */
function withoutComments(text) {
    return text.replace(/<#--[\s\S]*?-->/g, "");
}

/** Every line of a message file that is not a comment: these lines are sent. */
function messageValues(text) {
    return text
        .split("\n")
        .filter((line) => line.trim() && !line.trimStart().startsWith("#"))
        .join("\n");
}

function tokenSection() {
    const text = readFileSync(templatePath, "utf8");
    const start = text.indexOf(START);
    const end = text.indexOf(END);
    assert.ok(start >= 0 && end > start, "template.ftl has no generated token section");
    return { section: text.slice(start, end), rest: text.slice(0, start) + text.slice(end) };
}

function templateFiles() {
    const files = [];
    for (const kind of ["html", "text"]) {
        for (const file of readdirSync(path.join(emailDir, kind))) files.push(path.join(emailDir, kind, file));
    }
    return files;
}

test("e-posta teması Keycloakify kaynağında yerel FTL teması olarak durur", () => {
    const properties = readFileSync(path.join(emailDir, "theme.properties"), "utf8");
    assert.match(properties, /^parent=base$/m);
    assert.match(properties, /^locales=tr,en$/m);
    for (const email of EMAILS) {
        assert.ok(existsSync(path.join(emailDir, "html", email)), `html/${email} yok`);
        assert.ok(existsSync(path.join(emailDir, "text", email)), `text/${email} yok`);
    }
    for (const lang of ["tr", "en"]) {
        assert.ok(existsSync(path.join(emailDir, "messages", `messages_${lang}.properties`)), `messages_${lang} yok`);
    }
});

test("e-posta React ile yazılmaz ve betik çalıştırmaz", () => {
    const names = readdirSync(emailDir, { recursive: true }).map(String);
    assert.deepEqual(names.filter((name) => /\.(tsx?|jsx?|mjs)$/.test(name)), [], "e-posta klasöründe betik dosyası");
    for (const file of templateFiles()) {
        const text = withoutComments(readFileSync(file, "utf8"));
        assert.doesNotMatch(text, /<script\b/i, `${path.basename(file)}: script etiketi`);
        assert.doesNotMatch(text, /\son[a-z]+\s*=/i, `${path.basename(file)}: olay özniteliği`);
        assert.doesNotMatch(text, /javascript:/i, `${path.basename(file)}: javascript adresi`);
    }
});

test("eski e-posta klasörü kalmaz, tek kaynak vardır", () => {
    assert.equal(existsSync(path.join(keycloakDir, "themes", "identity", "email")), false, "themes/identity/email hâlâ var");
});

// The Keycloak image build copies only identity/keycloak, so the shared design folder is not there.
// A CI job works on a full checkout, so the test never skips there: a missing folder fails it.
const sharedDir = path.join(repo, "design", "shared");
const noShared =
    existsSync(sharedDir) || process.env.GITHUB_ACTIONS === "true" ? false : "design/shared yok: bu denetim depo kopyasında koşar";

test("e-posta renkleri ve yazı değerleri panelin değerleriyle aynıdır", { skip: noShared }, () => {
    const tokens = JSON.parse(readFileSync(path.join(sharedDir, "tokens.json"), "utf8")).light;
    const { section } = tokenSection();
    const values = new Map([...section.matchAll(/^\s*(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*$/gm)].map((m) => [m[1], m[2]]));
    for (const [name, key] of Object.entries(EXPECTED)) {
        assert.ok(key in tokens, `ortak dosyada ${key} yok`);
        assert.equal(values.get(name), tokens[key], `${name} değeri ${key} değeri olmalı`);
    }
});

test("e-posta token bölümü ortak dosyadan üretilir ve günceldir", { skip: noShared }, () => {
    const targets = JSON.parse(readFileSync(path.join(sharedDir, "targets.json"), "utf8")).targets;
    const target = targets.find((t) => t.file === "identity/keycloak/keycloakify/src/email/html/template.ftl");
    assert.ok(target, "targets.json e-posta hedefi yok");
    assert.equal(target.format, "ftl");
    assert.deepEqual(target.map, EXPECTED);
    execFileSync("node", [path.join(sharedDir, "build-css.mjs"), "--check"], { stdio: "pipe" });
});

test("şablonlarda token bölümü dışında sabit renk ya da yazı tipi yok", () => {
    const { rest } = tokenSection();
    const bodies = [withoutComments(rest)];
    for (const file of templateFiles()) {
        if (file !== templatePath) bodies.push(withoutComments(readFileSync(file, "utf8")));
    }
    for (const body of bodies) {
        assert.doesNotMatch(body, /#[0-9a-fA-F]{3,8}\b/, "sabit hex renk");
        assert.doesNotMatch(body, /\b(rgb|rgba|hsl|hsla|oklch)\(/, "sabit renk işlevi");
        assert.doesNotMatch(body, /font-family:(?!\$\{fontStack\})/, "sabit yazı tipi");
        assert.doesNotMatch(body, /font-size:(?!\$\{font(Body|Small|Title|Brand)\})/, "sabit yazı boyutu");
    }
});

test("e-postada altyapı izi yok", () => {
    for (const file of templateFiles()) {
        const text = withoutComments(readFileSync(file, "utf8"));
        assert.doesNotMatch(text, FORBIDDEN, `${path.relative(emailDir, file)}: altyapı adı`);
    }
    for (const file of readdirSync(path.join(emailDir, "messages"))) {
        const text = messageValues(readFileSync(path.join(emailDir, "messages", file), "utf8"));
        assert.doesNotMatch(text, FORBIDDEN, `messages/${file}: altyapı adı`);
    }
    assert.doesNotMatch(messageValues(readFileSync(path.join(emailDir, "theme.properties"), "utf8")), FORBIDDEN);
});

test("tema arşivi e-posta temasını taşır", () => {
    const jar = path.join(root, "dist_keycloak", "keycloak-theme-atonota.jar");
    if (!existsSync(jar)) assert.fail("dist_keycloak altında arşiv yok. Önce npm run build-keycloak-theme çalıştırın.");
    const entries = new Set(listArchive(jar));
    const expected = ["theme.properties", "html/template.ftl", "messages/messages_tr.properties", "messages/messages_en.properties"];
    for (const email of EMAILS) expected.push(`html/${email}`, `text/${email}`);
    for (const file of expected) {
        assert.ok(entries.has(`theme/atonota/email/${file}`), `arşivde theme/atonota/email/${file} yok`);
    }
});
