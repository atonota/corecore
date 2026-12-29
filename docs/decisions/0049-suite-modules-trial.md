# Karar notu 0049: Suite ürünleri corecore'un modülleri olarak

Not 29 Aralık 2026 Salı günü yazıldı. Durumu taslaktır.
Proje sahibi Suite ürünlerinin corecore'un modülleri olmasını istedi.
Sahibin sözü şudur: “suite'i corecore içerisinde çalışacak bir yapı kur. suite ürünleri, corecore modülleri olmalı”.

## İhtiyaç

Suite tek bir Frappe uygulamasıdır. Kendi girişini, kişilerini ve ana sayfasını getirir.
corecore'da girişi idpass doğrular. Kişileri ve yetkileri corecore yönetir.
Suite kendi güncellemelerini almaya da devam etmelidir.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| corecore'u Suite kurulumuna eklemek | Reddedildi. Proje sahibi ana sistemin corecore olmasını istedi. |
| Suite kodunu `platform_core` içine kopyalamak | Reddedildi. AGPL lisanslı kod çekirdeğe girmez (O-12). |
| Suite'i ayrı uygulama olarak kurmak ve araya küçük bir modül koymak | Seçildi. |

## Sürüm ve kaynak

| Parça | Git kaydı | Lisans |
| --- | --- | --- |
| Suite | `66a0209221d1eaee26042cdaadda8d26ff3a6f1a` | AGPL-3.0 |
| Frappe 17 parçaları | `bf9b89cdc325c546b08fba12b5ff0ba2cd2447f6` | MIT |

Suite'in hazır sayfa paketi kendi GitHub yayınından gelir. Derleme paketin özetini denetler.

## Sınır

- Canlı kiracı imajı Suite'i taşımaz. Suite yalnız `deploy/images/suite-trial.Dockerfile` imajındadır.
- `platform_core`, Suite'i ve `suite_modules` uygulamasını istemez.
- Müşteri sitesine kurulmadan önce bir avukat AGPL-3.0 lisansını incelemelidir.

## Proje sahibinin karar vereceği konular

1. **`suite_modules` lisansı.** Uygulama Suite kodunu aynı süreçte çağırır. Öneri, `press_tr` gibi AGPL-3.0 olmasıdır (O-8). Karar gelene kadar uygulamada lisans dosyası yoktur.
2. **M-4 kuralı.** Kural Frappe kodunun değiştirilmemesini ister. Bu imaj Frappe 16'ya Frappe 17'den parça ekler. Suite, Frappe 16'nın bir sürümüyle kendiliğinden çalışınca bu adım kalkar.

## Bilinen eksikler

- Görüntülü görüşme için ayrı bir sunucu gerekir. Bu sunucu kurulmadı.
- Posta ekleri Drive içinde görünmez.
- Suite'in Python bağımlılıkları özet listesiyle kilitlenmedi.
- Posta için Stalwart ve Mailroom ayrıca kurulur. Bu imaj onları taşımaz.

## Bakım

1. `SUITE_COMMIT` ve `SUITE_ASSETS_SHA256` değerlerini birlikte değiştirin.
2. İmajı derleyin. Uymayan yama derlemeyi durdurur.
3. Deneme sitesinde `bench --site <site> migrate` komutunu çalıştırın.

## Geri dönüş

Önce `bench --site <site> uninstall-app suite` komutunu çalıştırın.
Sonra `suite_modules` için aynı komutu çalıştırın. Ardından siteyi kiracı imajıyla açın.
Panelde ofis araçları bölümü o zaman görünmez. Bu geri dönüş henüz denenmedi.
