# Plan sınırlarını ve fatura kurunu doğrulayın

Bu not G-9 ve G-10 gereksinimi içindir. İş kaydı AJA-3453 numarasıdır. Kur çekme parçası daha önce PR #129 ile geldi.

Bütün plan değerleri `apps/press_tr/press_tr/plans.py` dosyasındadır. Bir değer değişirse yalnız bu dosyayı değiştirin.

## Planlar

Proje sahibi fiyatları 24 Kasım 2026 Salı günü verdi.

| Plan | Kayıt adı | Fiyat |
| --- | --- | --- |
| Başlangıç | `press-tr-starter` | Aylık 400 dolar |
| Büyüme | `press-tr-growth` | Aylık 750 dolar |
| Kurumsal | `press-tr-enterprise` | Fiyat yazılmaz |
| Deneme | `press-tr-trial` | 14 gün ücretsiz |

Fiyatlar dolar olarak saklanır. Türk lirası fiyatı saklanmaz. Sistem bu fiyatı günlük kurdan hesaplar. Hesabı `exchange_rates.to_try` işlevi yapar.

Kurumsal plan müşteri listesinde görünmez. Bu planı yalnız "System Manager" rolü atar.

## Plan sınırları

Proje sahibi sınırları 24 Kasım 2026 Salı günü verdi. Sınır hem dosya alanı hem veritabanı içindir.

| Plan | Dosya alanı | Veritabanı | Press'e yazılan değer |
| --- | --- | --- | --- |
| Başlangıç | 5 GB | 5 GB | 5120 MiB |
| Büyüme | 10 GB | 10 GB | 10240 MiB |
| Kurumsal | 20 GB | 20 GB | 20480 MiB |
| Deneme | 1 GB | 1 GB | 1024 MiB |

Press bu iki alanı MiB birimiyle saklar. Alanların adı `max_storage_usage` ve `max_database_usage` olur. 1 GB 1024 MiB sayılır.

İşlem süresi alanının adı `cpu_time_per_day` olur. Bu alan boş kalır. Boş alan Press'e yazılmaz. DevOps sorumlusu onaylayınca alan yazılır.

Bu yüzden her plan bir uyarı verir. Uyarı metninde "missing limits: cpu_time_per_day" yazar. Uyarı üç alanı sayar:

- `max_database_usage`
- `max_storage_usage`
- `cpu_time_per_day`

Press boyut sınırlarını siteye yalnız bir koşulla gönderir. `cpu_time_per_day` sıfırdan büyük olmalıdır. Bu kural Press'in `get_plan_config` işlevindedir. İşlem süresi yazılana kadar boyut sınırları sitede uygulanmaz.

## Yedek takvimi

Takvim `BACKUP_SCHEDULE` değişkenindedir. Bütün planlar aynı takvimi kullanır.

| Yedek türü | Ne zaman alınır | Kaç yedek saklanır |
| --- | --- | --- |
| Anlık | İstenince | Son 1 yedek |
| Günlük | Her gün | Son 1 yedek |
| Haftada iki | Çarşamba ve cumartesi | Son 2 yedek |
| İki haftada bir | İki haftada bir | Son 1 yedek |
| Aylık | Her ay | Son 1 yedek |
| Üç ayda bir | Üç ayda bir | Son 1 yedek |
| Altı ayda bir | Altı ayda bir | Son 1 yedek |
| Yıllık | Her yıl | Son 1 yedek |

Bu iş takvimi yalnız veri olarak tutar. Yedeği alan iş G-5 gereksinimindedir.

## Roller ve uygulamalar

Her planda dört rol vardır. Rollerin sayı sınırı yoktur. Rol adları `TENANT_ROLES` değişkenindedir.

| Rol | Kodda kullanılan ad |
| --- | --- |
| Kiracı yöneticisi | `Tenant Admin` |
| Kiracı yöneticisi yardımcısı | `Tenant Admin Assistant` |
| Bayi yöneticisi | `Reseller Admin` |
| Bayi yöneticisi yardımcısı | `Reseller Admin Assistant` |

Uygulama sayısında sınır yoktur. Özel uygulama yalnız Kurumsal planda açıktır. Bu kural Press'in `private_benches` alanına yazılır. Kurumsal planda alan 1 olur. Diğer planlarda alan 0 olur.

## Fatura kuru

Fatura taslaktan çıkınca sistem kuru faturaya yazar. Kur o günün en yeni kurudur. İşi `exchange_rates.set_invoice_rate` işlevi yapar. Alanlar şunlardır:

- `try_exchange_rate`
- `try_exchange_rate_date`
- `try_exchange_rate_source`
- `try_total`

Alanları `invoice_schema.sync_invoice_fields` işlevi kurar. Bu işlev kurulumda ve her güncellemede çalışır. Alanlar salt okunurdur.

Taslak faturada kur yoktur. Biri taslağa elle kur yazarsa sistem bu kuru siler.

Kur yazıldıktan sonra değişmez. Biri kuru değiştirmeye çalışırsa sistem kaydı reddeder. Lira toplamı faturanın dolar toplamından ve bu sabit kurdan hesaplanır.

Hiç kur yoksa sistem faturayı engellemez. Sistem bir hata kaydı yazar. Fatura kursuz kalır.

## Bu işte bağlanmayan parçalar

`plans.py` işlevleri henüz `hooks.py` dosyasına bağlı değildir. Bağlanacak satırlar şunlardır:

1. `sync_plans` işlevi kurulumda ve güncellemede çalışır.
2. `set_trial_end_date` işlevi yeni sitede deneme bitiş gününü yazar.
3. `reject_operator_plan` işlevi müşterinin Kurumsal plan seçmesini engeller.

Bu satırlar başka işlere bağlıdır. Örneğin G-8 temizliği bu depoda henüz yoktur. Fiyat değişikliği kodu da PR #53 içindedir. Bu satırları bağlama kararını PO verir.

Panelde lira fiyatı gösterimi de yoktur. `public_plans` işlevi yalnız veriyi hazırlar.

## Ayrı deneme sitesinde yapılacaklar

1. Dalı ayrı bir Press deneme sitesine kurun.
2. `bench --site <test-site> migrate` komutunu çalıştırın.
3. Invoice kaydında dört kur alanının oluştuğunu doğrulayın.
4. `bench --site <test-site> execute press_tr.exchange_rates.update_rate` komutunu bir kez çalıştırın.
5. Bir faturayı taslaktan çıkarın.
6. Faturada kur alanlarının dolduğunu doğrulayın.

Bu denemeler yapılmadı. Testler yalnız sahte `frappe` ile koştu. Testler gerçek ağa çıkmadı. Canlı sunucuya ve canlı veriye dokunulmadı.
