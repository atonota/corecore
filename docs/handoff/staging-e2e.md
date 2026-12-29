# Hazırlık sunucusunda uçtan uca sınama

Bu not bütün yığının hazırlık sunucusunda birlikte sınanmasını anlatır. Not 23 Kasım 2026 Pazartesi günü yazıldı. Not 28 Kasım 2026 Cumartesi günü bu depoya taşındı. Bilgiler aynı gün `main` dalıyla karşılaştırıldı.

## Kapsam

- Bu not denetim raporunun 5. bölümündeki 19. işi kapsar.
- Bu iş [proje kaydındaki](../../PROJECT-RECORD.md) bir teknik borcu kapatır. Borç şudur: identity-sync canlı Keycloak, Press ve kiracı ile denenmedi.
- Bu not G-151 gereksiniminin sınama kanıtını da verir. G-151 her yükseltme için rc ortamında uçtan uca kanıt ister.

Hazırlık sunucusu, üretimden önce yığını denediğimiz sunucudur. Ortamlar belgesi dört ortam tanımlar: alpha, beta, rc ve prod. Bu not hazırlık sınaması için rc ortamını önerir. Ortam seçimini DevOps sorumlusu onaylar.

## Görev sahibi

- Görev sahibi DevOps sorumlusudur.
- integration-e2e işi testleri sunucuya uyarlar.
- DNS kayıtlarını alan adı sorumlusu uygular.

## Adımlar

1. DevOps sorumlusu Hetzner'de hazırlık sunucusunu kurar. Bu, denetim raporundaki 14. iştir.
2. DevOps sorumlusu DNS kayıtlarının türünü, adını ve değerini yazar. Örneğin `id.atonota.net` kaydı bu listededir.
3. Alan adı sorumlusu bu kayıtları GoDaddy'de uygular.
4. DevOps sorumlusu kayıtların sunucuya ulaştığını doğrular.
5. DevOps sorumlusu TLS sertifikasını alır.
6. DevOps sorumlusu Keycloak, Press, bir kiracı ve identity-sync servisini kurar.
7. integration-e2e işi `E2E_TARGET_DOMAIN` ayarına hazırlık sunucusunun alan adını yazar.
8. integration-e2e işi testleri yalnız örnek hesaplarla çalıştırır. Hesap adresleri `example.test` ile biter.
9. integration-e2e işi giriş, çıkış, kullanıcı eşitleme ve Press girişi akışlarını dener.
10. integration-e2e işi sonucu ve komutları bir kanıt dosyasına yazar.
11. DevOps sorumlusu bu borcun kapanış kararını proje kaydına yazdırır.

## Sunucu hedefi

Testler artık hazırlık sunucusunda da çalışabilir.
Hedefi `E2E_TARGET_DOMAIN` ayarı seçer. Ayarı okuyan kod `e2e/local.ts` dosyasındadır.

- Ayar boşsa testler yerel yığında çalışır. Adres `http://<ad>.localhost:<port>` olur.
- Ayar doluysa `<ad>.localhost` adresi `https://<ad>.<alan adı>` olur.
- Örneğin `E2E_TARGET_DOMAIN=staging.example.test` ise `tenant1.localhost` adresi `https://tenant1.staging.example.test` olur.
- `127.0.0.1` adresindeki yardımcı servisler yerelde kalır.
- Ayar küçük harfli bir alan adı değilse test hemen durur.

Kullanım `e2e/README.md` dosyasının “Hazırlık sunucusunda çalıştırma” bölümündedir.
Yerel koruma kalkmadı. İnceleme hesabı komutu yerel olmayan adreste hâlâ durur.
Bu yüzden 7. adımın kod işi bitti. Bu açık kayıt 27 Aralık 2026 Pazar günü kapandı (CC-P237).
Sunucuda gerçek koşu yapılmadı. Koşunun sonucu `not_run` durumundadır.

## Bağımlılıklar

- Hazırlık sunucusu kurulmuş olmalı. Bu, 14. iştir.
- DNS kayıtları uygulanmış ve doğrulanmış olmalı. Bunlar 15., 16. ve 17. işlerdir.
- Press sunucu kurma akışı hazırlıkta denenmiş olmalı. Bu, 18. iştir.
- Sunucuya gerçek kişi verisi girecekse veri güvencesi kapanmış olmalı. Ayrıntı [data-assurance-gate.md](data-assurance-gate.md) dosyasındadır.

## Doğrulama

1. Yerel kapı önce geçmeli. integration-e2e işi depo kökünde `e2e/stack up` ile yerel yığını açar.
2. Hazırlık koşusunda her akış `pass` ya da `fail` sonucuyla yazılır.
3. Koşulmayan akış `not_run` diye yazılır.
4. DevOps sorumlusu sağlık denetimini çalıştırır: `deploy/bin/health rc <paket klasörü>`.

## Kabul ölçütü

- Keycloak, Press, kiracı ve identity-sync hazırlık sunucusunda birlikte sınandı.
- Giriş, çıkış, kullanıcı eşitleme ve Press girişi geçti.
- Kanıt dosyasında komutlar, tarih ve sonuçlar var.
- Kanıt dosyasında parola ve token yok.
- Borç proje kaydının teknik borç tablosundan çıktı.
