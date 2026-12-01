# Keycloakify iskeleti (giriş teması)

Bu klasör giriş temasının Keycloakify iskeletidir. Ekranlar henüz yazılmadı. Karar notu 0021 bu işi anlatır.

- `keycloakify` sürümü tam `11.16.4` olur. Başında `^` veya `~` olmaz.
- Tema adı `atonota` kalır.
- Derleme yalnız `all-other-versions` arşivini üretir. Bu arşiv Keycloak 26 içindir.
- Hesap sayfasının "Multi-Page" seçeneği kapalıdır. Arşivde Java sınıfı olmaz (G-152).

## Komutlar

1. `npm ci` komutuyla bağımlılıkları kurun.
2. `npm run build-keycloak-theme` komutuyla arşivi üretin. Maven ve JDK 21 gerekir. Maven yalnız arşivi paketler.
3. `npm test` komutuyla testleri koşun. Arşiv testi önce 2. adımı ister.
4. `npm run audit` komutuyla bilinen açıkları denetleyin. Komut `npm audit` olur. Komut geliştirme bağımlılıklarını da tarar. Arşivi Vite üretir.
