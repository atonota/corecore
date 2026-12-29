# Karar notu 0050: Insights deneme kurulumunda

Karar tarihi 29 Aralık 2026 Salı günüdür. Bu not CC-P434 işi içindir.
Proje sahibi uygulamanın eklenmesini 28 Aralık 2026 Pazartesi günü onayladı.

## İhtiyaç

Insights, kullanıcının kod yazmadan pano kurduğu uygulamadır.
Corecore bugün rapor ucu ve grafik blokları sunar. Kullanıcının kendi panosunu kurma aracı yoktur.
Hazır işlev önceliği Frappe Report, Insights Query ve Dashboard sırasıdır.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| Kendi pano kurucumuzu yazmak | Reddedildi. Görev ikinci sorgu motorunu yasaklar. |
| Insights kodunu `platform_core` içine kopyalamak | Reddedildi. AGPL lisanslı kod çekirdeğe girmez (O-12). |
| Insights'ı ayrı uygulama olarak sabit sürümle kurmak | Seçildi. |

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| Insights | v3.52.2 | `92b117a039cf0fbb075f3c39661140f4d83474dc` | https://github.com/frappe/insights | AGPL-3.0 |

- Insights v3.52.2, Frappe için `>=15.0.0,<18.0.0` ister. İmajdaki Frappe 16.68.0 sürümüdür.
- Sürümler `deploy/images/tenant-trial.Dockerfile`, `dev/Dockerfile.tenant` ve `deploy/parity/release.env` dosyalarında aynıdır.
- Tenant imajında olmayan Python paketleri özetleriyle `deploy/images/tenant-trial-requirements.lock.txt` dosyasındadır.
  Bunlar `pandas`, `ibis-framework`, `SQLAlchemy`, `clickhouse-connect`, `psycopg`, `python-telegram-bot` ve alt paketleridir.
- Paket listesi `frappe/erpnext:v16.64.1` imajının kayıtlı paketleriyle karşılaştırılarak çıkarıldı.
- Insights `pandas~=2.3.3` ister. Raven her pandas sürümünü kabul eder. Bu yüzden kilitte `pandas==2.3.3` vardır.
- Raven ve Insights bağımlılıkları taban imaja karşı birlikte çözüldü. Öteki sürümler değişmedi.

## İzin kanıtı

Insights v3.52.2 kaynağı şu noktalarda Corecore iznine uyar:

- Satır. `insights/insights/doctype/insights_table_v3/insights_table_v3.py` içindeki `get_permission_query`, site tablosunu `frappe.get_list(..., user=user, run=False)` ile okur.
  Frappe bu sorguya `access.hooks.query_conditions` koşulunu ekler. Okur yalnız şirket, kullanıcı ve kayıt kuralının izin verdiği satırı görür.
- Alan. Aynı dosyadaki `get_permitted_columns_for_table`, `frappe.model.get_permitted_fields` sonucunu kullanır.
  `access.field_level` alanı izin düzeyiyle gizler. Gizli alan sütun listesinde görünmez.

Üç yol Corecore iznine uymaz. `platform_core/access/insights_access.py` bu yolları kapatır:

1. Yazılmış SQL. Doğal sorgu, SQL adımı, SQL sütunu, betik ve `.sql` çağıran ifade tabloyu doğrudan okur.
   Bunları taşıyan her istek ve her kayıt reddedilir. Ret her kullanıcı için geçerlidir.
2. "Sahibi adına çalış" seçeneği. Bu grafik sahibinin satırlarını her okura gösterir. Herkese açık grafik bu seçeneği ister.
   İkisi de reddedilir. Herkese açık pano da reddedilir.
3. Başka veri kaynağı. Dış veritabanı ve yüklenen dosya Corecore iznini taşımaz. Tenant sınırını da aşabilir.
   Yalnız sitenin veritabanı ("Site DB") veri kaynağı olur.

## Aynı oturum

Üyeler Website User hesabıdır (G-16). Insights rolleri kurulumda masaüstü erişimi taşır.
`apply_settings` kurulumdan ve her taşımadan sonra bu erişimi kaldırır.
`website_user_method_checks` kancası etkin üyeye Insights yöntemlerini açar. Panel oturumu `/insights` sayfasında da geçer.

## Sınır

- Insights kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- Canlı tenant imajı Insights taşımaz. Kodu yalnız geliştirme ve deneme imajları taşır.
- Uygulamayı yalnız deneme ortamı (`deploy/parity`) siteye kurar.
- Müşteri sitesine kurulmadan önce bir avukat AGPL-3.0 lisansını incelemelidir.
- `platform_core` Insights'ı zorunlu istemez. Insights kurulu değilse kancalar hiçbir şey yapmaz.

## Bakım

Yeni Insights sürümü gelince izin kanıtındaki iki işlevi yeniden okuyun.
Sonra üç dosyadaki sürümü ve paket kilidini birlikte değiştirin.

## Geri dönüş

Insights satırlarını Dockerfile dosyalarından ve `parity.py` listesinden çıkarın.
Kurulu deneme sitesinde `bench --site <site> uninstall-app insights` komutunu çalıştırın.
