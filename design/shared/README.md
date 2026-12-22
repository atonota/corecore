# Ortak tasarım değerleri

Panel ve giriş ekranları aynı tasarım değerlerini kullanır. Örneğin vurgu rengi, yazı tipi ve odak kalınlığı aynıdır. Karar AJA-4517 karar notundadır. İş AJA-4518 kaydıdır.

## Dosyalar

| Dosya | Görevi |
| --- | --- |
| `tokens.json` | Panel dosyasının birebir kopyası. Elle değiştirmeyin. |
| `SOURCE.json` | Kopyanın geldiği panel commit'i ve SHA-256 özeti. |
| `sync.mjs` | Kopyayı panel deposundan alır. `--check` kopyayı denetler. |
| `build-css.mjs` | CSS dosyalarındaki ve e-posta şablonundaki token bölümünü kopyadan yazar. `--check` bölümü denetler. |
| `targets.json` | Hedef CSS dosyaları, seçiciler ve yerel değişken adları. |

Ana dosya panel deposundadır. Depo `atonota/corecore-web` deposudur. Yol `design/shared/tokens.json` yoludur.

## Değer değişince

1. Değeri panel deposunda değiştirin. Panel deposunda `npm run tokens:shared` komutunu çalıştırın.
2. Panel PR'ı birleşsin.
3. Bu depoda kopyayı alın: `node design/shared/sync.mjs --source ../frontend`.
   Betik yalnız panelin `main` dalındaki commit'i kabul eder. Kaynak klasörde önce `git fetch` çalıştırın.
4. Token bölümlerini yazın: `node design/shared/build-css.mjs`.
5. Değişen dosyaları aynı PR'a koyun.

## Hedefler

Betik altı dosyanın token bölümünü yazar:

- Keycloak giriş teması: `identity/keycloak/themes/identity/login/resources/css/identity.css`
- Yeni giriş ekranları: `identity/keycloak/keycloakify/src/login/idpass.css`
- Keycloak hesap teması: `identity/keycloak/themes/identity/account/resources/css/identity-account.css`
- Frappe giriş sayfası: `apps/platform_core/platform_core/public/identity/login.css`
- Frappe paneli: `apps/platform_core/platform_core/public/panel/panel.bundle.css`
- E-posta şablonu: `identity/keycloak/keycloakify/src/email/html/template.ftl`

Betik yalnız `/* tokens:start */` ile `/* tokens:end */` arasını yazar. Dosyanın geri kalanı değişmez.

Keycloak temalarında her adın başına `at-` gelir. Örneğin `color-primary` adı `--at-color-primary` olur. Frappe dosyaları bugünkü adlarını korur. Ad eşleme tablosu `targets.json` dosyasındadır. Örneğin `--fs-accent` değişkeni `primary-bg` değerini alır.

Yazı boyutları kopyada px olarak durur. Betik `rem` listesindeki adları rem'e çevirir. 1rem 16px sayılır. Böylece kullanıcının tarayıcı yazı boyutu korunur.

E-posta şablonu ayrı bir biçim kullanır. Hedefte `"format": "ftl"` yazar.

- Bölüm `<#-- tokens:start -->` ile `<#-- tokens:end -->` arasında durur.
- Betik bölüme tek bir FreeMarker `assign` bloğu yazar. FreeMarker, e-posta şablonunun dilidir.
- Betik yalnız açık temanın değerlerini yazar. E-postanın koyu teması yoktur.
- Değerler px olarak kalır. Birçok e-posta programı `rem` birimini doğru çizmez.

## Denetim

- `dev/tests/test_shared_design_tokens.py` testi iki betiği `--check` ile çalıştırır. CI bu testi her PR'da koşar.
- Test aynı değeri iki tarafta ölçer. Örneğin vurgu rengi iki tarafta `#00aacc` değeridir.
- Tema testleri de aynı denetimi yapar: `login-screen.spec.ts` ve `account.spec.ts`.

Tema Java kodu içermez. Yazı tipi Outfit'tir. Yazı tipi dosyaları kendi sunucumuzdan gelir.
