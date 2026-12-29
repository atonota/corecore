# Karar notu 0048: Helpdesk ve Telephony deneme kurulumunda

Karar tarihi 28 Aralık 2026 Pazartesi günüdür. Bu not CC-P385 işi içindir.
Proje sahibi Helpdesk'in dahil olmasına 27 Aralık 2026 Pazar günü karar verdi.
Proje sahibi uygulamanın eklenmesini 28 Aralık 2026 Pazartesi günü onayladı.

## İhtiyaç

Destek kodu (`platform_core/customer_support.py`) Helpdesk'in `HD Ticket` kaydını kullanır.
Helpdesk kiracı imajında yoktu. Bu yüzden destek uçları gerçek Helpdesk ile sınanamıyordu.
Helpdesk, Telephony uygulamasını zorunlu ister.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| Kendi destek kaydı türümüzü yazmak | Reddedildi. Görev yeni kayıt türünü yasaklar. Hazır işlev önceliği Helpdesk'tir. |
| Helpdesk kodunu `platform_core` içine kopyalamak | Reddedildi. AGPL lisanslı kod çekirdeğe girmez (O-12). |
| Helpdesk'i ve Telephony'yi ayrı uygulama olarak sabit sürümle kurmak | Seçildi. |

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| Helpdesk | v16.4.0 | `251c77ee432d943c5bba371a517c7b3c858e8346` | https://github.com/frappe/helpdesk | AGPL-3.0 |
| Telephony | 0.0.1 (`develop` dalı) | `ce3eed5283b4145c4d9fd9e79f3fc24aff0a5896` | https://github.com/frappe/telephony | AGPL-3.0 |

- Helpdesk v16.4.0, Frappe için `>=16.68.0,<17.0.0` ister. İmajdaki Frappe 16.68.0 sürümüdür.
- Helpdesk'in `develop` dalı Frappe 17 ister. Bu yüzden o dal kullanılmaz.
- Telephony'nin etiketli sürümü yoktur. Bu yüzden Git kaydı sabitlenir.
- Sürümler `deploy/images/tenant-trial.Dockerfile`, `dev/Dockerfile.tenant` ve `deploy/parity/release.env` dosyalarında aynıdır.
- Python bağımlılıkları (`textblob`, `twilio`, `bleach` ve alt paketleri) özetleriyle `deploy/images/tenant-trial-requirements.lock.txt` dosyasındadır.
- WhatsApp uygulaması isteğe bağlıdır. Kurulmaz.

## Sınır

- İki uygulamanın kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- Canlı kiracı imajı bu iki uygulamayı taşımaz. Kodu yalnız geliştirme ve deneme imajları taşır.
- Uygulamaları yalnız deneme ortamı (`deploy/parity`) siteye kurar.
- Müşteri sitesine kurulmadan önce bir avukat AGPL-3.0 lisansını incelemelidir.
- `platform_core` Helpdesk'i zorunlu istemez. Helpdesk kurulu değilse site açılır.
  Destek uçları o zaman HTTP 503 ve `SupportUnavailableError` döndürür.

## Bakım

Yeni Helpdesk sürümü gelince Frappe sürüm aralığını denetleyin.
Sonra üç dosyadaki sürümü birlikte değiştirin. Güvenlik uyarıları `dev/security/advisories/sources.json` kaynağından izlenir.

## Geri dönüş

İki uygulamanın satırlarını Dockerfile dosyalarından ve `parity.py` listesinden çıkarın.
Kurulu deneme sitesinde önce `bench --site <site> uninstall-app helpdesk` komutunu çalıştırın.
Sonra `telephony` için aynı komutu çalıştırın.
Destek uçları o zaman HTTP 503 döndürür. Site açılmaya devam eder.
