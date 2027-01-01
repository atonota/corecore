# G-38 ayar katmanları

Bench, birden çok Frappe sitesini çalıştıran ortamdır.
Ortak ayarlar `sites/common_site_config.json` dosyasındadır.
Site ayarları `sites/<site>/site_config.json` dosyasındadır.

| Katman | Ayar | Açıklama |
| --- | --- | --- |
| Ortak bench | `mail_*` | Siteler ortak posta ayarlarını kullanır. |
| Ortak bench | `workers`, `background_workers`, `gunicorn_workers` | Bu değerler bench'in işlem sayısını belirler. |
| Ortak bench | `scheduler_tick_interval` | Zamanlayıcı bench genelinde çalışır. Frappe bu değeri ortak ayardan okur. |
| Ortak bench | `redis_cache`, `redis_queue`, `redis_socketio` | Siteler ortak Redis bağlantılarını kullanır. |
| Ortak bench | `socketio_port`, `webserver_port` | Bu değerler bench'in bağlantı noktalarını belirler. |
| Site | `db_name`, `db_password`, `db_type`, `db_user` | Her site kendi veritabanı ayarlarını tutar. |
| Site | `encryption_key`, `backup_encryption_key`, `keycloak_client_secret`, `sk_*` | Her site kendi gizli değerlerini tutar. |
| Site | `host_name`, `plan_limit` | Her site kendi adresini ve plan sınırını tutar. |
| Site | `data_region` | Her site kendi veri bölgesini tutar. Örneğin `tr` yazılır. Ayrıntı aşağıdadır. |
| Site | `allow_tests`, `developer_mode`, `mute_emails` | Yerel hazırlık betiği bu değerleri siteye yazar. |
| Her iki katman | `db_host`, `pause_scheduler`, `disable_scheduler`, `server_script_enabled` | Site bir değer verirse Frappe o değeri kullanır. |
| Yasak | `allow_cors` | G-119 bu ayarı iki katmanda da yasaklar. |

Frappe, site kurulurken verilen `db_host` değerini site dosyasına yazabilir.
Yerel hazırlık betiği zamanlayıcıyı iki katmanda da kapatır.
Denetim, tablonun dışında kalan ayarları değiştirmez veya reddetmez.

## Veri bölgesi (CC-P270)

`data_region` ayarı kurumun veri bölgesini seçer. Değer kısa bir bölge kodudur. Örneğin `eu`, `us` ya da `tr` yazılır.
Ürün bu ayarı yalnız sitenin kendi `site_config.json` dosyasından okur. Ortak dosyadaki değeri okumaz.

Üç hedef kendi bölgesini bildirir:

- Depolama alanı `file_storage` ayarındaki `region` değeriyle bildirir.
- Model adresi `model_gateway_endpoints` içindeki `region` değeriyle bildirir.
- Yedek hedefi `backup_target` ayarındaki `region` değeriyle bildirir.

Ayar boşsa ürün eskisi gibi çalışır.
Ayar doluysa ürün başka bölgedeki hedefe yazmaz. Bölgesini bildirmeyen hedefe de yazmaz.
`ai_data_regions` ayarı model bölgesini yalnız daraltabilir.

Rusya pazarının kiracısı önce Rusya bölgesine yerleşir (CC-P345). Bölge Yandex Cloud'dadır.
`russia_data_region` ayarı sağlayıcı adını ve bölge kimliğini verir.
Örneğin `{"provider_name": "Yandex Cloud", "provider_region": "ru-central1"}` yazılır.
Ayar eksikse Rus kiracının kaydı durur ve neden yazar.
Bu liste veri bölgesini içermezse ürün hiçbir modeli çağırmaz.
Ayar bölge kodu değilse ürün bütün yazmaları reddeder.

Uyuşmazlıkları görmek için iki yol vardır:

1. Şu komutu çalıştırın: `bench --site <site> check-data-region`.
2. Ya da `platform_core.data_region.region_mismatches` ucunu çağırın.

İki yol da yalnız okur. Hiçbir ayarı değiştirmez.
Komut bir uyuşmazlık bulursa 1 koduyla çıkar.
Uç yalnız “System Manager” rolüne açıktır.

## Denetim

Depo kökünden şu komutu çalıştırın.

```sh
python3 dev/config_layers.py <bench-sites-directory>
```

Betik ortak dosyayı ve alt klasörlerdeki site dosyalarını okur.
Yanlış katmanda bir ayar bulursa 1 koduyla çıkar.
Çıktı dosya adını ve ayar adını gösterir. Ayarın değeri yazılmaz.

## Yerel test

Depo kökünden `dev/bin/verify-config-layers` komutunu çalıştırın.
Komut, yerelde bulunan sabit sürümlü imajı kullanır.
Komut ağ erişimi kapalı, geçici bir ortam açar.
Test iki site ayar dosyası oluşturur.
Test ortak `mail_port` değerini 2525'ten 2526'ya çıkarır.
`bench show-config` iki sitede de yeni değeri göstermelidir.
Test iki site dosyasının aynı kaldığını da doğrular.

## CI denemesi

GitHub CI bu testi her PR'da ve `main` dalında çalıştırır.
Test, `dev-tests` işinin “Bench config layers (G-38)” adımıdır.
Adım önce sabit sürümlü imajı indirir. Sonra `dev/bin/verify-config-layers` komutunu çalıştırır.
`dev/tests/test_ci_workflow.py` bu adımın CI'da kaldığını denetler.

## Kalan borç

Bu test Frappe bench katmanını dener. Press'in ayarı mevcut bench'e göndermesini denemez.
Release Group ayarının `update_config` ile yayılması canlıya eş ortamda denenmelidir.
Adımlar `docs/handoff/g38-config-layers.md` dosyasındadır.
