# Karar notu 0053: Frappe Suite yalnız deneme imajında

Karar tarihi 30 Aralık 2026 Çarşamba günüdür. Bu not CC-P399 işi içindir.
Proje sahibi Suite'in yalnız deneme ortamında kurulmasına karar verdi.

## İhtiyaç

Suite; dosya, belge (Writer), tablo, sunum, çizim, toplantı, e-posta ve takvim ürünlerini birleştirir.
CC-P399 işinde Corecore kaydına bağlı bir Writer belgesi aynı oturumla açılır ve AI yalnız onaylı taslak sunar.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| Kendi belge düzenleyicimizi yazmak | Reddedildi. Hazır işlev önceliği Suite Writer'dır. |
| Suite kodunu `platform_core` içine kopyalamak | Reddedildi. AGPL-3.0 lisanslı kod çekirdeğe girmez (O-12). |
| Suite'i ayrı uygulama olarak yalnız deneme imajında kurmak | Seçildi. |

## Sürüm ve kaynak

| Uygulama | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- |
| Frappe Suite | `66a0209221d1eaee26042cdaadda8d26ff3a6f1a` | https://github.com/frappe/suite | AGPL-3.0 |

- Suite, Frappe için `>=16.62.0,<18.0.0` ister. İmajdaki Frappe 16.68.0 sürümüdür.
- Sabit Git kaydı `deploy/images/tenant-trial.Dockerfile`, `dev/Dockerfile.tenant` ve `deploy/parity/release.env` dosyalarında aynıdır.
- Lisans, kaynak, Git kaydı, değişiklik durumu ve müşteriye açmadan önceki lisans incelemesi `deploy/parity/source_inventory.json` dosyasındadır. `parity.py build` eksik satırda durur (SU-13).
- Python bağımlılıkları özetleriyle `deploy/images/tenant-trial-requirements.lock.txt` dosyasındadır.
- JavaScript bağımlılıkları `pnpm install --frozen-lockfile` ile Suite'in kendi kilit dosyasından kurulur.

## Sınır

- Suite yalnız deneme ortamında kurulur. `deploy/bin/build-release` canlı imajı yalnız `deploy/images/tenant.Dockerfile` dosyasından derler.
- Canlı imajda Suite ve Suite paketleri yoktur.
- Suite kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- Suite Sheets'in kendi model çağrısı (`suite.sheets.api.ai_assist`, `Sheets AI Settings` anahtarı) Raven'deki gibi kapalı tutulur; model çağrıları yalnız model geçidinden geçer (`platform_core.setup.suite_model`).
- `platform_core` Suite'i zorunlu istemez. Suite kurulu değilse site açılır ve `writer_draft_document` AI aracı listede görünmez.

## Bakım ve geri dönüş

Yeni bir Suite kaydına geçerken Frappe sürüm aralığını denetleyin. Üç dosyadaki Git kaydını ve kilit dosyasını birlikte güncelleyin.
Kaldırmak için Suite satırlarını `tenant-trial.Dockerfile`, `dev/Dockerfile.tenant`, `release.env` ve `parity.py` dosyalarından çıkarın. Kurulu deneme sitesinde `bench --site <site> uninstall-app suite` komutunu çalıştırın.
