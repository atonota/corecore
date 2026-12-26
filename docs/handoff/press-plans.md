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

Press boyut sınırlarını siteye yalnız bir koşulla gönderir. `cpu_time_per_day` sıfırdan büyük olmalıdır. Bu kural Press'in `get_plan_config` işlevindedir.

## İşlem süresi: deneme değeri

İşlem süresi, bir sitenin günde kullanabileceği işlemci süresidir. Alanın adı `cpu_time_per_day` olur.

Bu bölümdeki her değer bir deneme değeridir. Değerleri Business Owner 2 Aralık 2026 Çarşamba günü seçti. İş kayıtları AJA-5842, AJA-5852 ve AJA-5916 numaralarıdır.

| Plan | Kayıt adı | Deneme değeri | Press'e yazılan değer |
| --- | --- | --- | --- |
| Deneme | `press-tr-trial` | Günde 2 saat | 2 |
| Başlangıç | `press-tr-starter` | Günde 4 saat | 4 |
| Büyüme | `press-tr-growth` | Günde 8 saat | 8 |
| Kurumsal | `press-tr-enterprise` | Günde 16 saat | 16 |

Değerler `plans.py` dosyasındaki `CPU_HOURS_PER_DAY` değişkenindedir.

### Birim

Press bu alanı saat olarak okur. Kanıt Press v0.154.1 kaynağıdır. Commit kodu `7a4384d5` olur.

- `site_plan.json` dosyasında alan `Float` türündedir. Etiketi "CPU Time Per Day" olur. Etikette birim yazmaz.
- `site_plan.py` dosyasındaki `get_plan_config` işlevi değeri 3600 ile çarpar. Sonuç saniyedir.
- İşlev bu saniyeyi 86400 saniyelik pencereye yazar. 86400 saniye bir gündür.

Örneğin Başlangıç planında değer 4 olur. Site günde 14400 saniye işlemci süresi kullanabilir.

### Gerekçe

- Değer sıfırdan büyük olmalıdır. Press boyut sınırlarını ancak o zaman siteye gönderir.
- Değerler plan büyüdükçe iki katına çıkar. Böylece testler planlar arasındaki farkı görür.
- Değerler bol tutuldu. MVP testleri sınıra takılıp yarıda kalmamalıdır.
- Bu değerler ölçüme dayanmaz. Bu değerler satış sözü değildir.
- Gerçek değer, gerçek prod sunucuları Press'e eklenince ölçülür. Bu ölçüm MVP sonrası bir iştir.

### Gerçek değer MVP sonrası ölçülür

Bugünkü sunucuda yalnız MVP testleri yapılır. Gerçek değer MVP sonrası ölçülür. Ölçümü DevOps sorumlusu gerçek prod sunucularında yapar. Ölçülen değer `CPU_HOURS_PER_DAY` değişkenine yazılır.

Var olan plan kaydı kendiliğinden değişmez. `sync_plans` işlevi yalnız eksik planı oluşturur. Yeni değer var olan plana yeni bir plan kaydıyla girer.

### Eksik sınır uyarısı

Dört planın üç sınırı da doludur. Bu yüzden eksik sınır uyarısı artık çıkmaz.

Uyarı kodu yerinde durur. Biri bir sınırı boş bırakırsa o plan yine uyarı verir. Uyarı metninde "missing limits" yazar. Boş alan Press'e yazılmaz. Uyarı üç alanı sayar:

- `max_database_usage`
- `max_storage_usage`
- `cpu_time_per_day`

Uyarı Press'teki kayıtlı planı okur. Kayıt yoksa uyarı plan verisini okur. Önceki bir sürüm planı sınırsız kurmuş olabilir. `sync_plans` bu kaydı değiştirmez. Bu yüzden o plan her migrate sırasında uyarı verir. Press boş sayı alanını 0 diye saklar. Uyarı 0 değerini de eksik sayar.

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

## Başka para birimiyle fatura (CC-P337)

Proje sahibi bu kuralı 26 Aralık 2026 Cumartesi günü koydu. Türk lirası ve ruble dışındaki faturalar ECB kurunu kullanır. ECB, Avrupa Merkez Bankası demektir.

ECB her kuru bir avro karşılığı olarak yayımlar. Sistem ECB günlük dosyasındaki bütün para birimlerini kaydeder. Kayıtlar `PTR ECB Rate` kaydındadır.

Kurları yalnız bir yönetici elle günceller. Bunun iki yolu vardır:

1. `bench --site <site> update-ecb-rates` komutu.
2. `press_tr.ecb_rates.refresh_rates` HTTP ucu.

Zamanlanmış iş yoktur.

Fatura taslaktan çıkınca sistem ilgili bankanın geçerli kurunu faturaya yazar. Kur 7 günden eskiyse sistem faturayı kesmez. İşi `ecb_rates.set_invoice_ecb_rate` işlevi yapar. Alanlar şunlardır:

- `ecb_rate`
- `ecb_rate_date`
- `ecb_rate_source`
- `ecb_first_invoice`

Kur, tarih ve kaynak sonradan değişmez. Biri bunları değiştirmeye çalışırsa sistem kaydı reddeder.

İade ve abonelik değişikliği ilk faturanın kurunu kullanır. Bu faturayı oluşturan kod `ecb_first_invoice` alanına ilk faturanın adını yazar.

### Ruble faturası (CC-P343)

Rusya Merkez Bankası (CBR) günlük ruble kurunu yayımlar. Sistem bir avronun ruble karşılığını kullanır. Günün kuru kayıtlıysa sistem bu kuru alır. Kayıt yoksa sistem bankadan o günün bültenini ister. Geçerli yanıt gelmezse sistem faturayı kesmez. Kullanıcı hata mesajında nedeni görür.

Yönetici ruble kurunu iki yolla güncelleyebilir.

1. Yönetici `bench --site <site> update-cbr-rate` komutunu çalıştırabilir.
2. Yönetici `POST /api/method/press_tr.ecb_rates.refresh_rates` adresine `{"currency":"RUB"}` gönderebilir.

### Türk lirası faturası

Türk lirası faturasına ECB kuru yazılmaz. Bu faturalarda TCMB kuralı aynen sürer. Dolar ve lira dışındaki faturaya Türk lirası kuru yazılmaz. Bu faturaların toplamı dolar değildir.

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
