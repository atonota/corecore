// AJA-4521: Keycloakify skeleton tests. Kaynak: frappesetup deposundaki 0021-keycloakify-login-screens.md karar notu (D-17), G-152.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const pkg = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8"));

// Without unzip (the Maven image has none) the JDK jar tool lists the archive.
function listArchive(archivePath) {
    try {
        return execFileSync("unzip", ["-Z1", archivePath], { encoding: "utf8" }).split("\n").filter(Boolean);
    } catch (error) {
        if (error.code !== "ENOENT") throw error;
        return execFileSync("jar", ["tf", archivePath], { encoding: "utf8" }).split("\n").filter(Boolean);
    }
}

test("keycloakify sürümü tam 11.16.4 olur", () => {
    assert.equal(pkg.dependencies.keycloakify, "11.16.4");
    for (const group of ["dependencies", "devDependencies"]) {
        for (const [name, version] of Object.entries(pkg[group] ?? {})) {
            assert.match(version, /^\d+\.\d+\.\d+$/, `${name} version is not pinned: ${version}`);
        }
    }
});

test("audit komutu dev bağımlılıkları dahil tüm ağacı tarar", () => {
    assert.equal(pkg.scripts.audit, "npm audit");
    assert.doesNotMatch(pkg.scripts.audit, /--omit|--production|--only/);
});

test("en düşük Node sürümü derleme araçlarının sınırıyla aynıdır", () => {
    // vite 8.4.0, @vitejs/plugin-react 6.3.0 and rolldown 1.3.4 need Node >=22.12.0.
    assert.equal(pkg.engines.node, ">=22.12.0");
    const lock = JSON.parse(readFileSync(path.join(root, "package-lock.json"), "utf8"));
    assert.equal(lock.packages[""].engines.node, ">=22.12.0");
});

test("tema adı atonota kalır", () => {
    const config = readFileSync(path.join(root, "vite.config.ts"), "utf8");
    assert.match(config, /themeName:\s*"atonota"/);
});

test("yalnız all-other-versions arşivi üretilir", () => {
    const config = readFileSync(path.join(root, "vite.config.ts"), "utf8");
    assert.match(config, /keycloakVersionTargets/);
    assert.match(config, /"22-to-25":\s*false/);
    assert.match(config, /"all-other-versions":\s*"keycloak-theme-atonota\.jar"/);
});

test("hesap sayfası Multi-Page seçeneği kapalıdır", () => {
    const config = readFileSync(path.join(root, "vite.config.ts"), "utf8");
    assert.match(config, /accountThemeImplementation:\s*"none"/);
    assert.doesNotMatch(config, /accountThemeImplementation:\s*"Multi-Page"/);
});

test("giriş noktası Keycloak bağlamını tema bileşenine verir", () => {
    const entry = readFileSync(path.join(root, "src", "main.tsx"), "utf8");
    assert.match(entry, /import\s*\{\s*KcPage\s*\}\s*from\s*"\.\/kc\.gen"/);
    assert.match(entry, /<KcPage\s+kcContext=\{window\.kcContext\}\s*\/>/);
    assert.doesNotMatch(entry, /<StrictMode\s*\/>/, "the entry point must not render an empty shell");
});

test("derleme çıktısı .jar arşivinde .class dosyası yok (G-152)", (t) => {
    const distDir = path.join(root, "dist_keycloak");
    const jars = existsSync(distDir) ? readdirSync(distDir).filter((f) => f.endsWith(".jar")) : [];
    if (jars.length === 0) {
        assert.fail("dist_keycloak altında .jar yok. Önce npm run build-keycloak-theme çalıştırın.");
    }
    assert.deepEqual(jars, ["keycloak-theme-atonota.jar"], "yalnız tek arşiv çıkmalı");
    for (const jar of jars) {
        const entries = listArchive(path.join(distDir, jar));
        assert.ok(entries.length > 0, "arşiv boş");
        const classes = entries.filter((e) => e.endsWith(".class"));
        assert.deepEqual(classes, [], `.class dosyası bulundu: ${classes.join(", ")}`);
    }
});
