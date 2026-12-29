# Karar notu 0049: Suite ürünleri corecore'un modülleri olarak

Not 29 Aralık 2026 Salı günü yazıldı. Proje sahibi lisansı ve M-4 istisnasını aynı gün karara bağladı.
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

## Lisans

Lisans kararı 29 Aralık 2026 Salı günü verildi. Proje sahibi kararı ajana bıraktı.

- `apps/suite_modules` AGPL-3.0 lisanslıdır. Uygulama Suite kodunu aynı süreçte çağırır (O-8).
- Deponun öteki kodu MIT lisansında kalır.
- MIT lisanslı kod, Suite'ten ya da bu modülden kod kopyalamaz.
- Suite'ten satır taşıyan yamalar `apps/suite_modules/suite-patches` klasöründedir.

## M-4 istisnası

M-4 kuralı Frappe kodunun değiştirilmemesini ister. Bu imaj Frappe 16'ya Frappe 17'den parça ekler.
Proje sahibi 29 Aralık 2026 Salı günü bu imaj için istisna verdi.
Proje sahibi aynı gün istisnayı genişletti. Suite imajını gerçek müşteriler de kullanabilir.
İstisna yalnız Suite imajını kapsar. Canlı kiracı imajında Frappe kodu değişmez.
Bu karar hizmeti herkese açma ya da PR birleştirme onayı değildir.

Parçaları `deploy/images/add_frappe_parts.py` ekler. Frappe 17 kodu MIT lisanslıdır.
En büyük parça `frappe.storage` paketidir. Beklenen satır yerinde yoksa betik durur.
Betik Frappe'nin zamanlanmış listesine de Frappe 17'den iki temizlik satırı ekler.
Suite, Frappe 16'nın bir sürümüyle kendiliğinden çalışınca bu adım kalkar.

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
