// AJA-4521: Keycloakify iskelet testleri. Kaynak: karar notu 0021, G-152.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const kok = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const paket = JSON.parse(readFileSync(path.join(kok, "package.json"), "utf8"));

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
    assert.equal(paket.dependencies.keycloakify, "11.16.4");
    for (const grup of ["dependencies", "devDependencies"]) {
        for (const [ad, surum] of Object.entries(paket[grup] ?? {})) {
            assert.match(surum, /^\d+\.\d+\.\d+$/, `${ad} sürümü sabit değil: ${surum}`);
        }
    }
});

test("tema adı atonota kalır", () => {
    const yapi = readFileSync(path.join(kok, "vite.config.ts"), "utf8");
    assert.match(yapi, /themeName:\s*"atonota"/);
});

test("yalnız all-other-versions arşivi üretilir", () => {
    const yapi = readFileSync(path.join(kok, "vite.config.ts"), "utf8");
    assert.match(yapi, /keycloakVersionTargets/);
    assert.match(yapi, /"22-to-25":\s*false/);
    assert.match(yapi, /"all-other-versions":\s*"keycloak-theme-atonota\.jar"/);
});

test("hesap sayfası Multi-Page seçeneği kapalıdır", () => {
    const yapi = readFileSync(path.join(kok, "vite.config.ts"), "utf8");
    assert.match(yapi, /accountThemeImplementation:\s*"none"/);
    assert.doesNotMatch(yapi, /accountThemeImplementation:\s*"Multi-Page"/);
});

test("derleme çıktısı .jar arşivinde .class dosyası yok (G-152)", (t) => {
    const dizin = path.join(kok, "dist_keycloak");
    const jarlar = existsSync(dizin) ? readdirSync(dizin).filter((a) => a.endsWith(".jar")) : [];
    if (jarlar.length === 0) {
        assert.fail("dist_keycloak altında .jar yok. Önce npm run build-keycloak-theme çalıştırın.");
    }
    assert.deepEqual(jarlar, ["keycloak-theme-atonota.jar"], "yalnız tek arşiv çıkmalı");
    for (const jar of jarlar) {
        const entries = listArchive(path.join(dizin, jar));
        assert.ok(entries.length > 0, "arşiv boş");
        const siniflar = entries.filter((g) => g.endsWith(".class"));
        assert.deepEqual(siniflar, [], `.class dosyası bulundu: ${siniflar.join(", ")}`);
    }
});
