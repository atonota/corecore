# Karar notu 0052: Insights deneme kurulumunda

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

## Kaynak kodu izin incelemesi

Insights v3.52.2 kaynağı şu noktalarda Corecore iznine uyar:

- Satır. `insights/insights/doctype/insights_table_v3/insights_table_v3.py` içindeki `apply_user_permissions` (satır 514-537), site tablosunu `frappe.get_list(..., user=user, run=False)` ile süzer.
  Frappe bu sorguya `access.hooks.query_conditions` koşulunu ekler. Okur yalnız şirket, kullanıcı ve kayıt kuralının izin verdiği satırı görür.
- Alan. Aynı dosyadaki `get_permitted_columns_for_table` (satır 689), `frappe.model.get_permitted_fields` sonucunu kullanır.
  `access.field_level` alanı izin düzeyiyle gizler. Gizli alan sütun listesinde görünmez.

Kaynakta ayrıca şunlar doğrulandı:

| Soru | Sonuç | Kaynak |
| --- | --- | --- |
| `apply_user_permissions` ayarı kapatılabilir mi? | Hayır. Ayar kaldırıldı. Site veritabanında süzgeç her zaman çalışır. | `insights/patches/retire_site_apply_user_permissions.py` satır 1-20, `insights_table_v3.py` satır 210-216 |
| Saklanan tablolar izni atlar mı? | Hayır. Saklanan tablo da aynı `readable` süzgecinden geçer. | `insights_table_v3.py` satır 219-235 |
| Eski `Insights Query` ve `Insights Data Source` türleri duruyor mu? | Hayır. v3.50 v2 türlerini kaldırdı. Uyarlayıcı yalnız v3.52.2 türlerini kabul eder. | `insights/patches/check_legacy_v2_data_before_upgrade.py` satır 7-8, `insights/insights/doctype/` |
| Uyarı başkasının satırını verir mi? | Evet. Uyarı yazarın izniyle çalışır ve satırı her adrese gönderir. Uyarı kapatıldı. | `insights_alert.py` satır 455-470 ve 536-559 |
| Herkese açık pano satır verir mi? | Evet. Herkese açık içerik sahibinin izniyle çalışır. Kapatıldı. | `insights/permission_user.py` satır 8-12, `insights/permissions.py` satır 1057-1058 |
| Dışa aktarma satır verir mi? | Hayır. Dışa aktarma okurun izniyle aynı sorguyu çalıştırır. Konuk yalnız herkese açık içeriği alır, o da kapalıdır. | `insights/api/view.py` satır 314-323 |
| Pano ön izlemesi satır verir mi? | Hayır. Ön izleme yalnız her okurun aynı satırı gördüğü panoda gösterilir. | `insights_dashboard_v3.py` satır 1023-1037, `insights/api/view.py` satır 193-203 |
| Bağlantı deneme ucu `doctype` taşımayan `data_source` sözlüğünü kabul eder mi? | Evet. `test_connection` ve `create_data_source` uçları `make_data_source` ile bellek içi belge kurar. Kayıt denetimi çalışmadan dış bağlantı denenir. Uçlar ve `Site DB` dışındaki her `data_source` değeri kapatıldı. | `insights/api/data_sources.py` satır 161-189 |

Beş yol Corecore iznine uymaz. `platform_core/access/insights_access.py` bu yolları kapatır:

1. Yazılmış SQL. Doğal sorgu, SQL adımı, SQL sütunu ve betik tabloyu doğrudan okur.
   İfade yalnız listelenen işlevleri ve sütunları kullanabilir. `get_backend`, `raw_sql` ve ayrıştırılamayan ifade reddedilir.
   Çözülemeyen `doc`, `docs`, `document`, `operations` ve `config` değeri de reddedilir. Ret her kullanıcı için geçerlidir.
2. "Sahibi adına çalış" seçeneği. Bu grafik sahibinin satırlarını her okura gösterir. Herkese açık grafik bu seçeneği ister.
   İkisi de reddedilir. Herkese açık pano da reddedilir.
3. Başka veri kaynağı. Dış veritabanı ve yüklenen dosya Corecore iznini taşımaz. Tenant sınırını da aşabilir.
   Yalnız adı "Site DB" olan ve bağlantı alanları boş olan sitenin veritabanı veri kaynağı olur.
4. Uyarı. Hiçbir uyarı kaydedilmez.
5. Yazılmış Python. Tablonun içe aktarma öncesi betiği ve içe aktarma işinin betiği yazılmış kodu çalıştırır.
   Betik taşıyan tablo ve her içe aktarma işi reddedilir. Takım tablo kısıtı ifade kuralına uyar.

Bu denetimler kayıtta ve her istekte çalışır. İstekteki `doc`, `docs`, `document` alanları ve iç içe yüklerdeki her Insights belgesi kayıt denetiminden geçer.
Yazma isteğinde kayıtlı belge ile istekteki değişiklik birleştirilerek denetlenir. Eski hatalı kayıt silinebilir ve geçerli duruma düzeltilebilir.
İstek kayıtlı bir sorguyu, grafiği ya da panoyu adıyla çalıştırırsa kayıtlı belge yeniden denetlenir.
Grafiğin sorgusu ve sorgunun okuduğu öteki sorgular da denetlenir.
İşlem türü yalnız v3.52.2 listesinden olabilir. Başka tür reddedilir.
Kurulu Insights sürümü 3.52.2 değilse `/insights` sayfası ve Insights istekleri reddedilir.
Her taşımadan sonra eski içerik kapatılır. SQL taşıyan eski sorgunun adımları temizlenir (`operations: "[]"`, bayraklar `0`).
Grafik sahibi adına çalışmaz, herkese açık pano özel olur, uyarı kapanır ve başka veri kaynağı pasif olur.

Etkin üyeliği olmayan kişi ve konuk `/insights` sayfasına ve Insights'a hiçbir yoldan ulaşamaz.
İstek kancası, kayıt kancaları (`has_permission`, liste koşulu) ve kayıt denetimi bu kişiyi reddeder.

## Doğrulama durumu

Yukarıdaki izin incelemesi Insights v3.52.2 kaynak koduna ve yalıtılmış `test_cc_p434.py` testlerine dayanır (`pass`).
Gerçek Insights ve MariaDB üzerinde yazılan `test_cc_p434_site.py` testi ile iki kullanıcılı `cc-p434` deneme sitesi denemesi bu ortamda `not_run` durumundadır.
Neden: derleme ve test ortamında `bench`, MariaDB ve Docker kurulu değildir. Canlı site çıktısı deneme sitesinde çalıştırılana kadar kanıtlanmış sayılmaz.

## Yazılmış kodu çalıştıran yerler

Insights v3.52.2 kaynağında `exec_with_return` ve `safe_exec` çağıran her yer aşağıdadır. Test dosyaları listede yoktur.

| Yer | Çalışan kod | Nasıl kapandı |
| --- | --- | --- |
| `insights_table_v3.py` satır 65-72, `validate` | Tablonun `before_import_script` alanı | `GuardedInsightsTable.validate`, Insights `validate` yönteminden önce reddeder. |
| `data_warehouse.py` satır 935-941, arka plan aktarımı | Aynı alan, veritabanından okunur | Her aktarım betikten önce `InsightsDataSourcev3.get_ibis_table` çağırır (`data_warehouse.py` satır 679 ve 924). `GuardedInsightsDataSource.get_ibis_table` ve `import_to_warehouse` kayıtlı betik varsa reddeder. `close_saved_content` kayıtlı betiği boşaltır. |
| `insights_table_import_job.py` satır 183-209, `_run_script` | İşin `script` alanı | Kayıt, `enqueue` ve `bulk_enqueue` reddedilir. Eski işler kapanır ve betikleri boşalır. `execute_table_import_job`, betikten önce `get_api_client` çağırır. REST kaynağı kapalı olduğu için bu yöntem her zaman reddeder. |
| `insights_team.py` satır 62-74 ve 388-394 | Takımın tablo kısıtı | `GuardedInsightsTeam.validate`, kısıtı ifade kuralıyla önce denetler. Kısıt yalnız `Site DB` dışındaki kaynakta çalışır. O kaynaklar kapalıdır. |
| `ibis_utils.py` satır 1734, `evaluate_expression` | Sorgu ifadesi | İfade kuralı her istekte ve kayıtta çalışır. |
| `ibis_utils.py` satır 2258, `get_code_results` | `code` adımı | `code` adımı reddedilir. |
| `ibis/utils.py` satır 557, `validate_types` | `validate_expression` ucuna gelen ifade | İstek koruması `expression` alanını ifade kuralıyla denetler. |

Frappe `doc_events` işleyicisini belgenin kendi `validate` yönteminden sonra çağırır (`frappe/model/document.py`).
Bu yüzden sekiz Insights türünün `validate` yöntemi `extend_doctype_class` ile genişletilir. Denetim `super()` çağrısından önce çalışır.
Sayı adı yalnız denetlenen türlerde reddedilir. Davet ve tablo bağlantısı gibi otomatik sayı adlı türler etkilenmez.

Deneme imajı Insights kurulunca `insights_guard_names.py` betiğini çalıştırır.
Betik ezilen her yöntemin adını, whitelist kaydını ve HTTP yöntemini sabitlenen sürümün gerçek sınıfıyla karşılaştırır. Fark varsa derleme durur.

## Aynı oturum

Üyeler Website User hesabıdır (G-16). Insights rolleri kurulumda masaüstü erişimi taşır.
`apply_settings` kurulumdan ve her taşımadan sonra bu erişimi kaldırır.
`website_user_method_checks` kancası etkin üyeye Insights yöntemlerini açar.
Genel kayıt yöntemi yalnız yöntemin okuduğu alan ve formdaki bütün türler Insights türü ise açılır. Panel oturumu `/insights` sayfasında da geçer.

## Sınır

- Insights kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- Canlı tenant imajı Insights taşımaz. Kodu yalnız geliştirme ve deneme imajları taşır.
- Uygulamayı yalnız deneme ortamı (`deploy/parity`) siteye kurar.
- Müşteri sitesine kurulmadan önce bir avukat AGPL-3.0 lisansını incelemelidir.
- `platform_core` Insights'ı zorunlu istemez. Insights kurulu değilse kancalar hiçbir şey yapmaz.

## Bakım

Yeni Insights sürümü gelince kaynak kodu izin incelemesindeki iki işlevi yeniden okuyun.
Sonra üç dosyadaki sürümü, `insights_access.INSIGHTS_VERSION` değerini ve paket kilidini birlikte değiştirin.

## Geri dönüş

Insights satırlarını Dockerfile dosyalarından ve `parity.py` listesinden çıkarın.
Kurulu deneme sitesinde `bench --site <site> uninstall-app insights` komutunu çalıştırın.
