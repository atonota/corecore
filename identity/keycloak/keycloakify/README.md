# Keycloakify iskeleti (giriş teması)

Bu klasör giriş temasının Keycloakify iskeletidir. Ekranlar henüz yazılmadı. Bu işi Keycloakify karar notu (D-17) anlatır.

Karar notu `frappesetup` deposundadır: [0021-keycloakify-login-screens.md](https://github.com/karacaismail/frappesetup/blob/main/backend/docs/decisions/0021-keycloakify-login-screens.md). Bu depodaki `docs/decisions/0021-g43-settings-floor.md` dosyası başka bir karardır.

- `keycloakify` sürümü tam `11.16.4` olur. Başında `^` veya `~` olmaz.
- Tema adı `atonota` kalır.
- Derleme yalnız `all-other-versions` arşivini üretir. Bu arşiv Keycloak 26 içindir.
- Hesap sayfasının "Multi-Page" seçeneği kapalıdır. Arşivde Java sınıfı olmaz (G-152).

## Komutlar

1. `npm ci` komutuyla bağımlılıkları kurun.
2. `npm run build-keycloak-theme` komutuyla arşivi üretin. Maven ve JDK 21 gerekir. Maven yalnız arşivi paketler.
3. `npm test` komutuyla testleri koşun. Arşiv testi önce 2. adımı ister.
4. `npm run audit` komutuyla bilinen açıkları denetleyin. Komut `npm audit` olur. Komut geliştirme bağımlılıklarını da tarar. Arşivi Vite üretir.
