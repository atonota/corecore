// SPDX-License-Identifier: MIT
// AJA-4508 (decision note 0021, P4): the Turkish and English messages of the current theme move to the new theme.
// Keycloak writes server messages (for example "expiredCodeMessage") from the theme's message files.
// Keycloakify builds those files from the first argument of withCustomTranslations in src/login/i18n.ts.
// The build reads that argument without running the code, so it must be a plain literal. This test reads it the same way.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync, readdirSync, mkdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const i18nPath = path.join(root, "src", "login", "i18n.ts");
const oldMessagesDir = path.resolve(root, "..", "themes", "identity", "login", "messages");
const inCi = process.env.GITHUB_ACTIONS === "true";

/** The first argument of withCustomTranslations, read without running the module. */
function customTranslations() {
    assert.ok(existsSync(i18nPath), "src/login/i18n.ts yok");
    const source = readFileSync(i18nPath, "utf8");
    assert.match(source, /i18nBuilder/, "the build finds the file by the word i18nBuilder");
    const file = ts.createSourceFile(i18nPath, source, ts.ScriptTarget.Latest, true);
    let argument;
    const visit = (node) => {
        if (
            !argument &&
            ts.isCallExpression(node) &&
            ts.isPropertyAccessExpression(node.expression) &&
            node.expression.name.text === "withCustomTranslations"
        ) {
            argument = node.arguments[0];
        }
        ts.forEachChild(node, visit);
    };
    visit(file);
    assert.ok(argument, "withCustomTranslations call is missing");
    assert.ok(ts.isObjectLiteralExpression(argument), "the argument must be an object literal");
    const code = ts.transpile(`(${argument.getText()})`);
    return new Function(`return ${code}`)();
}

/** Reads a Java properties file of the old theme. Only the escapes used there are handled. */
function readProperties(file) {
    const result = {};
    for (const raw of readFileSync(file, "utf8").split("\n")) {
        const line = raw.trim();
        if (!line || line.startsWith("#") || line.startsWith("!")) continue;
        const match = line.match(/^((?:\\.|[^=:\\])+?)\s*[=:]\s*(.*)$/);
        assert.ok(match, `unread line: ${line}`);
        const unescape = (s) => s.replace(/\\(.)/g, "$1");
        result[unescape(match[1])] = unescape(match[2]);
    }
    return result;
}

test("Türkçe ve İngilizce iletiler aynı anahtarlara sahiptir", () => {
    const messages = customTranslations();
    assert.deepEqual(Object.keys(messages).sort(), ["en", "tr"]);
    assert.deepEqual(Object.keys(messages.en).sort(), Object.keys(messages.tr).sort());
    for (const lang of ["en", "tr"]) {
        for (const [key, value] of Object.entries(messages[lang])) {
            assert.equal(typeof value, "string", `${lang}.${key}`);
            assert.ok(value.trim(), `${lang}.${key} is empty`);
            assert.doesNotMatch(value, /keycloak|patternfly/i, `${lang}.${key} names the infrastructure`);
        }
    }
});

// The old theme is not in the Keycloak image build, which copies only this folder. In CI the full checkout has it.
const noOldTheme = existsSync(oldMessagesDir) || inCi ? false : "eski tema yok: bu denetim depo kopyasında koşar";

test("eski temanın bütün iletileri yeni temada aynı metinle vardır", { skip: noOldTheme }, () => {
    const messages = customTranslations();
    for (const lang of ["en", "tr"]) {
        const old = readProperties(path.join(oldMessagesDir, `messages_${lang}.properties`));
        assert.ok(Object.keys(old).length > 200, `${lang}: too few old messages`);
        const missing = Object.keys(old).filter((key) => !(key in messages[lang]));
        assert.deepEqual(missing, [], `${lang}: missing keys`);
        for (const [key, value] of Object.entries(old)) {
            assert.equal(messages[lang][key], value, `${lang}.${key}`);
        }
    }
});

// The archive exists after "npm run build-keycloak-theme" (Maven). The CI job builds it before the tests.
const jarPath = path.join(root, "dist_keycloak", "keycloak-theme-atonota.jar");
const noJar = existsSync(jarPath) || inCi ? false : "arşiv yok: önce npm run build-keycloak-theme çalıştırın";

function readFromJar(entry) {
    try {
        return execFileSync("unzip", ["-p", jarPath, entry], { encoding: "utf8" });
    } catch (error) {
        if (error.code !== "ENOENT") throw error;
        const dir = path.join(root, "dist_keycloak", ".messages-check");
        mkdirSync(dir, { recursive: true });
        execFileSync("jar", ["xf", jarPath, entry], { cwd: dir });
        return readFileSync(path.join(dir, entry), "utf8");
    }
}

test("arşivdeki ileti dosyaları yeni iletileri taşır", { skip: noJar }, () => {
    assert.ok(existsSync(jarPath), "dist_keycloak/keycloak-theme-atonota.jar yok");
    const messages = customTranslations();
    for (const lang of ["en", "tr"]) {
        const text = readFromJar(`theme/atonota/login/messages/messages_${lang}.properties`);
        for (const key of ["expiredCodeMessage", "atPageExpiredIntro", "successLogout", "emailVerifiedMessage"]) {
            assert.match(text, new RegExp(`^${key}=`, "m"), `${lang}: ${key} is not in the archive`);
        }
    }
    // The archive still has only one theme and no Java class (G-152). skeleton.test.js checks this too.
    assert.deepEqual(readdirSync(path.join(root, "dist_keycloak")).filter((f) => f.endsWith(".jar")), ["keycloak-theme-atonota.jar"]);
    assert.ok(messages.tr.atPageExpiredIntro);
});
