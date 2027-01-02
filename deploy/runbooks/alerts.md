# Uyarı runbook'u

Bu belge her izleme uyarısında ne yapılacağını anlatır. Gereksinim G-113'tür.

## Amaç

İzleme sistemi bir sorun görünce uyarı gönderir. Uyarıyı alan kişi bu belgede uyarının adını bulur. Sonra o bölümdeki adımları uygular.

Uyarı kuralları şu dosyalardadır:

- `deploy/monitoring/prometheus/alerts.rules.json`
- `deploy/monitoring/prometheus/capacity.rules.json`

Dış erişim denetimleri `deploy/monitoring/uptime-checks.json` dosyasındadır. Hata izleme ayarı `deploy/monitoring/error-tracking.json` dosyasındadır.

## Görev sahibi

DevOps sorumlusu bu runbook'un sahibidir. Uyarıları DevOps sorumlusu alır ve çözer.

## Ön koşullar

1. Prometheus, Alertmanager, node_exporter, cAdvisor ve blackbox_exporter kuruludur. Kurulum devir notundadır: `docs/handoff/g113-g114-monitoring-backup.md`.
2. DevOps sorumlusu sunucuya bağlanabilir.
3. Uyarının ortamı ve sunucusu bilinir. Uyarı bu bilgiyi etiketlerinde taşır.
4. Uygulama uyarıları için Prometheus her şirket sitesini ayrı hedef olarak okur. Bu okuma işinin adı `platform` olur. Uç `platform_core.api.observability.get_metrics` adresidir. Prometheus ucu `platform-metrics` servis belirteciyle çağırır. Ayrıntı `contracts/platform_core-observability.openapi.yaml` dosyasındadır.

## Adımlar

Önce uyarının adını aşağıda bulun. Sonra o bölümün adımlarını uygulayın. Hiçbir container'ı nedenini bilmeden yeniden başlatmayın.

### `InstanceDown`

1. Sunucuya bağlanmayı deneyin.
2. Sunucu yanıt vermiyorsa sağlayıcının panelinden durumu okuyun.
3. Sunucu kaybolduysa `deploy/runbooks/disaster-recovery.md` belgesini uygulayın.
4. Yalnız ölçüm aracı durduysa aracın logunu okuyun. Sonra aracı başlatın.

### `UptimeProbeFailed`

1. Hangi denetimin düştüğünü `check` etiketinden okuyun.
2. Sunucuda `status` betiğini çalıştırın. Bütün container'lar sağlıklı olmalıdır.
3. Sorun yeni bir sürümle başladıysa `deploy/runbooks/rollback.md` belgesini uygulayın.

### `CertificateExpiresSoon`

1. Caddy container'ının logunu okuyun. Sertifika yenileme hatasını bulun.
2. Hata DNS kaydındaysa doğru kaydı yazın. Kaydı alan adı sorumlusu GoDaddy'de girer.

### `ContainerRestarting`

1. Container'ın logunu okuyun.
2. Bellek yetmiyorsa `MemoryLow` bölümüne bakın.
3. Sorun yeni bir sürümle başladıysa geri dönüşü düşünün.

### `AvailabilityBudgetBurn`

1. Aylık hedef yüzde 99,5 kullanılabilirliktir. Bu hedef G-113'ün önerisidir.
2. Hangi ortamın etkilendiğini `env` etiketinden okuyun.
3. Aynı anda açık olan `UptimeProbeFailed` uyarısını çözün.

### `DiskSpaceLow`

1. Diskte en çok yer kaplayan klasörleri bulun. Örnek: `du -xh /srv/atonota | sort -h | tail`.
2. Sunucu dışına kopyalanmış eski yedekleri sunucudan silin. Kopyanın sağlam olduğunu önce denetleyin.
3. Kullanılmayan imajları silin. Çalışan sürümün imajına dokunmayın.

### `DiskSpaceCritical`

1. `DiskSpaceLow` adımlarını hemen uygulayın.
2. Yer açılamazsa diski büyütün. Veritabanı disk dolunca yazmayı durdurur.

### `MemoryLow`

1. En çok bellek kullanan container'ı bulun. Örnek: `docker stats --no-stream`.
2. İşçi sayılarını `docs/dagitim/ortamlar.md` belgesindeki hesapla karşılaştırın.

### `BackupMissing`

1. `deploy/runbooks/backup.md` belgesinin adımlarıyla elle yedek alın.
2. Düzenli yedek neden çalışmadı, sunucu logundan bulun.

### `OffsiteBackupMissing`

1. Yedek betiğinin `rclone` çıktısını okuyun.
2. Object Storage erişimini denetleyin. Erişim bilgisini hiçbir yere yazmayın.

### `BackupMetricAbsent`

İzleme sistemi yerel yedeğin başarı zamanını alamıyor.

1. Uyarıdaki ortamın son yedek kaydını inceleyin.
2. `ATONOTA_TEXTFILE_COLLECTOR_DIR` ayarının gösterdiği klasörü açın.
3. Ortama ait `backup_<env>.prom` dosyasını bulun.
4. Ölçümleri toplayan `node_exporter` hizmetinin dosyayı okuyabildiğini doğrulayın.

### `OffsiteBackupMetricAbsent`

İzleme sistemi dış kopyanın doğrulama zamanını alamıyor.

1. Uyarıdaki ortamın `rclone copy` çıktısını inceleyin.
2. `rclone check` komutunun başarılı olduğunu doğrulayın.
3. Ölçüm klasöründe `offsite_backup_<env>.prom` dosyasını arayın.
4. Dosya yoksa `ATONOTA_TEXTFILE_COLLECTOR_DIR` ayarını kontrol edin.

### `IdentityBackupMissing`

Kimlik yedeğinin başarı zamanı yok veya 26 saatten eski.

1. `identity-backup` betiğinin son çalışma kaydını inceleyin.
2. Şifreleme ve dış kopya doğrulama sonuçlarını kontrol edin.
3. Ölçüm klasöründe `identity_backup_<env>.prom` dosyasının içeriğini kontrol edin.

### `BinlogBackupStalled`

1. `deploy/remote/binlog-backup` çıktısını okuyun.
2. `tenant-db` ikili günlük durumunu ve şifreleme anahtarını denetleyin.
3. Object Storage erişimini denetleyin. Erişim bilgisini hiçbir yere yazmayın.
4. Sorunu giderdikten sonra `deploy/remote/binlog-backup` komutunu çalıştırın.

### `DiskWillFillSoon`

1. Diskin dolma hızını grafikte okuyun.
2. Eski yedekleri temizleyin ya da disk büyütmeyi planlayın.

### `CpuSaturated`

1. En çok işlemci kullanan container'ı bulun.
2. Çekirdek payları doğrulanmadı. Ölçümü `docs/dagitim/ortamlar.md` belgesine yazın.

### `CompanyLatencyHigh`

Bu uyarı bir şirket sitesinin yavaş yanıt verdiğini söyler. p95, isteklerin yüzde 95'inin bittiği süredir.

1. Uyarının `instance` etiketinden şirket sitesini bulun.
2. Aynı sitede `CompanyErrorRateHigh` uyarısı da var mı, bakın.
3. Veritabanı ve Redis container'larının işlemci ve bellek kullanımını okuyun.
4. Son sürümden sonra başladıysa sürüm notunu okuyun.

### `CompanyErrorRateHigh`

1. Uyarının `instance` etiketinden şirket sitesini bulun.
2. Sitenin hata günlüğünü okuyun. Hata kaydında kişisel veri varsa bu veriyi hiçbir yere kopyalamayın.
3. Hatalar son sürümle başladıysa `deploy/runbooks/rollback.md` belgesini uygulayın.

### `QueueJobWaitingTooLong`

1. Uyarının `queue` etiketinden kuyruğu bulun.
2. O kuyruğun worker container'ı çalışıyor mu, bakın.
3. Worker çalışıyorsa günlüğünde takılan işi arayın.

### `QueueBacklogLarge`

1. Uyarının `queue` etiketinden kuyruğu bulun.
2. Bekleyen işlerin sayısı artıyor mu, grafikte okuyun.
3. Worker sayısı yetmiyorsa ölçümü `docs/dagitim/ortamlar.md` belgesine yazın.

### `SiteSetupFailed`

1. Ölçüm hiçbir takım adı taşımaz. Bu yüzden önce Press masaüstünü açın.
2. "PTR Site Setup Request" listesini açın.
3. Durumu "Failed" olan son kayıtları bulun.
4. Hatanın nedenini "Error Log" kaydında okuyun.
5. Sorun Press'in kendi işindeyse "Agent Job" kaydını okuyun.

### `SiteSetupStalled`

1. "PTR Site Setup Request" listesini açın.
2. Durumu "Processing" olan en eski kaydı bulun.
3. Kaydın son adımını "Last Step" alanında okuyun.
4. Adım "Site Ordered" ise Press'te sitenin "Agent Job" kaydını okuyun.
5. Kurulum durduysa aynı istek numarasıyla yeniden deneyin. Yeniden deneme yeni site açmaz.

### `SiteSetupMetricsMissing`

1. Prometheus hedef sayfasında Press ölçüm hedefinin hatasını okuyun.
2. Hata 403 ise ölçüm belirtecini denetleyin. Belirteç "press-metrics" istemcisinden gelmelidir.
3. Press site ayarında `press_metrics_user` değerini denetleyin. Kullanıcı etkin bir "Website User" olmalıdır.

### `IdentitySyncDeadLetterBacklog`

1. Operatör istemcisiyle `GET /v1/dead-letters` ucundan bekleyen olayların durumunu (`failed` ya da `unknown`) ve hata adımlarını okuyun.
2. Hata metni `AnonymizationPending` ise kiracı sitesinde hesap silmenin arka plan güncellemesi sürüyordur. Zamanlayıcı olmadığı için iş yeni bir `/v1/events` olayı ya da yeni silme isteği gelene kadar `unknown` durumunda bekler.
3. Hata veren Press ya da kiracı hedefinin ve kiracıdaki `long` kuyruk işçisinin ayakta olduğunu denetleyin.
4. Hedef düzeldikten veya güncelleme bittikten sonra `replay-dead-letters` önizlemesini alın. `AnonymizationPending` kayıtları için onaylı `replay-dead-letters --include-unknown` akışını çalıştırın.

### `IdentitySyncDeadLetterStale`

1. `IdentitySyncDeadLetterBacklog` adımlarıyla en eski açık olayı, durumunu ve hata metnini inceleyin.
2. Kayıt `unknown` durumundaysa ve `AnonymizationPending` taşıyorsa kiracı sitesinde "PLT Identity Deletion" kaydının durumuna (`Renamed` ya da `Anonymized`), `long` kuyruk işçisine ve "Error Log" kayıtlarına bakın.
3. Başka bir `unknown` kayıtta önce hedef sitede yazmanın tamamlanıp tamamlanmadığını doğrulayın.
4. Hedefi doğruladıktan sonra onaylı `replay-dead-letters --include-unknown` ya da `reconcile` akışıyla kuyruğu temizleyin. Kiracıdaki iş kaybolduysa bu yeniden işletme işi tekrar başlatır.

### `PendingPaymentsTooMany`

1. Ölçüm hiçbir takım ya da ödeme adı taşımaz. Bu yüzden önce Press masaüstünü açın.
2. "PTR Iyzico Payment Record" listesini açın.
3. Durumu "Pending" olan en eski kayıtları bulun.
4. Sistem yöneticisi `press_tr.api.billing.reconcile_payments` ucunu çalıştırsın. Uç bekleyen ödemeleri iyzico ile karşılaştırır (CC-P205).
5. Ödeme sonra da "Pending" kalırsa müşteri formu bırakmış olabilir. Bu ödeme yeni bir istekle yeniden başlar.
6. Uyarı sık ve yanlış geliyorsa Press site ayarını değiştirin. `press_pending_payment_alert_minutes` bekleme süresidir. Varsayılan değer 60 dakikadır. `press_pending_payment_alert_count` eşiktir. Varsayılan değer 0 ödemedir.

### `PendingPaymentMetricsMissing`

1. Prometheus hedef sayfasında Press ödeme ölçümü hedefinin hatasını okuyun.
2. Hata 403 ise ölçüm belirtecini denetleyin. Belirteç "press-metrics" istemcisinden gelmelidir.
3. Press site ayarında `press_metrics_user` değerini denetleyin. Kullanıcı etkin bir "Website User" olmalıdır.

## Doğrulama

1. Uyarı izleme sisteminde kapanmalıdır.
2. Sorun bir sürümden geldiyse çözümü göreve yazın.
3. Uyarı yanlış alarm verdiyse eşiği kural dosyasında değiştirin. Değişiklik testten geçmelidir.
