# Corecore Suite bağlayıcısı

`corecore_suite`, corecore modüllerini kurulu Frappe Suite ile buluşturan ayrı Frappe uygulamasıdır (SU-03).
Frappe Suite'in teknik adı `suite` olur. Desteklenen sürüm `>=0.1.0,<0.2.0`, lisansı AGPL-3.0'dır.

## Kurulum sınırı

- Bağlayıcı yalnız `frappe` ve `platform_core` ister. Çekirdek bu uygulamayı ve Suite'i istemez.
- Bağlayıcı Suite kodunu kopyalamaz ve içe aktarmaz. Yalnız kurulu uygulama listesini ve `suite.__version__` değerini okur.
- Bağlayıcı kendi kaydını tutmaz. Kaldırıldığında silinecek veri kalmaz.

## Durum

Site, `corecore_suite` uygulamasını `sdk_enabled_apps` listesine ekler.
Yönetici `platform_core.api.app_modules.call_action` ucunu `corecore_suite.suite_connector` ve `suite_status` ile çağırır.
Yanıt `available`, `reason`, `installed_version` ve `supported_range` alanlarını verir.
Suite kurulu değilse `reason` değeri `suite_not_installed` olur. Sürüm desteklenmiyorsa `suite_version_unsupported` olur.
Bağlayıcı kurulu değilse `provider_for("suite_status", ">=0.1.0,<1.0.0")` seçimi `no_provider` nedeniyle kapalı kalır.
Yalnız `System Manager` rolü durumu okur. Üye ve misafir reddedilir.

## Test

```bash
python3.14 -B -m unittest discover -s apps/corecore_suite/tests -v
```

Gerçek Suite kurulumu bu testte yoktur. Kurulum ayrı deneme sitesinde sınanmalıdır.
