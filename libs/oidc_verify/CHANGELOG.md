# oidc_verify sürüm notları

Bu dosya `oidc_verify` kitaplığının sürüm notlarını tutar.
Sürüm numarası `pyproject.toml` dosyasındadır.
Yeni sürüm bu dosyanın başına yazılır.

Sürüm numarası üç parçalıdır. Örneğin `1.4.2` yazılır.

- Uyumsuz değişiklikte büyük sürüm artar. Örneğin `1.4.2` sürümü `2.0.0` olur.
- Yeni özellikte orta sürüm artar. Örneğin `1.4.2` sürümü `1.5.0` olur.
- Hata düzeltmesinde küçük sürüm artar. Örneğin `1.4.2` sürümü `1.4.3` olur.
- Uyumsuz değişiklik "### Uyumsuz değişiklikler" başlığına yazılır.
- Sürüm `1.0.0` olmadan önce uyumsuz değişiklikte orta sürüm artar.

`dev/bin/package-release-check` komutu bu kuralları denetler.

## 0.1.0

Bu sürüm henüz hiçbir paket deposunda yayımlanmadı.

### Eklenenler

- Keycloak erişim belirtecini, kimlik belirtecini ve çıkış belirtecini doğrulayan işlevler eklendi.
- Anahtar listesini önbellekte tutan `JwksCache` sınıfı eklendi.
