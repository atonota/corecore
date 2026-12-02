# Giriş sayfası tarayıcı testleri

Bu testler kiracının `/login` sayfasını Chromium ve WebKit ile sınar. Firefox proje kuralı gereği yoktur.

Ön koşullar:

1. Site `kimlik_yalniz_keycloak=1` ayarıyla çalışır.
2. Site ana bilgisayardan `http://tenant1.localhost:8661` adresinden açılır. Colima'da port tüneli gerekir: `PANE_PORT=8660 dev/bin/tunnel open 8661`.
3. Test paketleri ve tarayıcılar kuruludur. Kurulum adımları aşağıdadır.
4. Bench `--noreload` ile çalışır. Kod veya ayar değişince bu işin Bench sürecini yeniden başlatın.

WebKit bağlantıya Tab ile değil, Alt+Tab ile gider. Safari'nin varsayılanı budur. Test bu yüzden WebKit'te Alt+Tab kullanır.

## Kurulum

Paketler `e2e/package.json` dosyasından gelir. Paketleri depo kökünden kurun.

```bash
npm ci --prefix e2e
```

Tarayıcılar bilgisayarda yoksa onları bir kez kurun.

```bash
e2e/node_modules/.bin/playwright install chromium webkit
```

## Çalıştırma

Testi depo kökünden çalıştırın. `NODE_PATH` değişkeni Node'a `e2e/node_modules` klasörünü gösterir.

```bash
NODE_PATH="$PWD/e2e/node_modules" e2e/node_modules/.bin/playwright test -c apps/platform_core/platform_core/identity/tests/e2e/playwright.config.ts
```

Başka adres için `IDENTITY_E2E_BASE_URL` değişkenini verin.

Parola formu testi `login-password.spec.ts` yalnız kapı kapalıyken çalışır. Kapı açıksa test atlanır. Bu testi `kimlik_yalniz_keycloak=0` ayarıyla ayrıca çalıştırın.

## Tür denetimi

Tür denetimi iki ek paket ister. Bu paketler `e2e/package.json` dosyasında yazmaz.

1. Depo kökünden ek paketleri kurun. `--no-save` seçeneği paket dosyalarını değiştirmez.

```bash
npm install --prefix e2e --no-save typescript@5.9.3 @types/node@24.10.1
```

2. Tür denetimini depo kökünden çalıştırın.

```bash
e2e/node_modules/.bin/tsc --noEmit --strict --skipLibCheck --module NodeNext --target ES2022 --baseUrl e2e/node_modules --typeRoots e2e/node_modules/@types --types node apps/platform_core/platform_core/identity/tests/e2e/*.ts
```
