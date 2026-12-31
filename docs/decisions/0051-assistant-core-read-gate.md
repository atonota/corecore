# Karar notu 0051: Frappe Assistant Core yalnız okuyan dış kapı olarak

Karar tarihi 29 Aralık 2026 Salı günüdür. Bu not CC-P400 işi içindir.
Proje sahibi uygulamanın eklenmesini 28 Aralık 2026 Pazartesi günü onayladı.
Bu iş Şef'in dışında kalır. Şef'in araçları değişmez.

## Corecore kapısı neden yetmiyor

Corecore'un MCP kapısı `platform_core.api.ai.mcp` ucudur. MCP, yapay zekâ istemcisinin araç çağırdığı protokoldür.
Kapı girişi, çağrı sınırını, kayıt iznini ve "AI Action Log" kaydını zaten sağlar.
Bu kurallar dış uygulama için de yeterlidir. Bu iş onları değiştirmez.

Kapıda eksik olan iki şey vardır:

- Kapı yalnız Corecore'un kendi araçlarını sunar. Frappe Assistant Core (FAC) dış yapay zekâ uygulamaları için hazır bir araç kataloğu taşır. Dış istemciler bu araç adlarını tanır.
- Kapının FAC araçlarını güvenle sunan bir bağlantısı yoktu. FAC'ın kendi ucu bu kuralları karşılamaz. Bu yüzden FAC'ı doğrudan açmak da yetmez.

FAC'ın kendi ucu şu noktalarda Corecore'dan ayrılır:

| Konu | FAC v3.4.1 | Corecore kapısı |
| --- | --- | --- |
| Giriş | API anahtarı ve Frappe OAuth belirteci. Açık istemci kaydı vardır. | Oturum, aracı belirteci ve Keycloak belirteci. API anahtarı reddedilir. |
| Araçlar | Python, SQL ve yazma araçları varsayılan olarak açıktır. | Ham SQL ve kabuk aracı yoktur. Yazma önce öneri açar. |
| Kayıt | FAC kendi denetim günlüğüne yazar. | Her çağrı ve ret "AI Action Log" kaydına girer. |

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| FAC'ın kendi ucunu açmak | Reddedildi. Giriş ve kayıt kuralları farklıdır. |
| FAC kodunu `platform_core` içine kopyalamak | Reddedildi. AGPL lisanslı kod çekirdeğe girmez (O-12). |
| FAC'ın okuma aracını Corecore kapısından sunmak | Seçildi. |

## Çekirdekteki ince bağlantı

- `platform_core/ai/assistant_core_gate.py` kapının kurallarını tutar. Frappe'ye bağlı değildir.
- `platform_core/ai/assistant_core_adapter.py` kuralları siteye bağlar. FAC'a yalnız açık araç kayıt yolundan ulaşır.
- `platform_core/access/assistant_core_records.py` FAC kayıtlarının kuralını tutar. Kayıt kancaları onu kullanır.

Kurallar şunlardır:

1. Dış uygulama yalnız Corecore'un MCP ucunu kullanır. Giriş, yetki ve kayıt kuralları bu yüzden aynıdır.
2. Kapı açıkken yalnız `plt_fac_get_document` aracı görünür. Araç FAC'ın `get_document` aracını kullanıcının kimliğiyle çağırır.
3. FAC'ın yanıtı Corecore'un alan kurallarından yeniden geçer. Kullanıcının okuyamadığı alan ve gizli alan dönmez.
4. Python, SQL ve yazma araçları hiçbir yoldan çağrılamaz. Böyle bir çağrı reddedilir ve kayda geçer.
5. Kapı şu koşulların hepsi sağlanınca açılır:
   - Site ayarında `assistant_core_read_gate` değeri `1`, `"1"` ya da `true` olur. `"0"` gibi başka bir metin kapıyı açmaz.
   - FAC 3.4.1 sürümüdür.
   - FAC'ın okuma aracı dışındaki her aracı kendi ayarında kapalıdır.
6. FAC DocType'larının kaydı isteğin biçiminden bağımsız olarak kapalıdır. Asıl denetim kaydın kendisindedir.
   - `has_permission` kancası okumayı, yazmayı, oluşturmayı ve silmeyi reddeder. `permission_query_conditions` liste okumasını kapatır.
   - Frappe, Administrator için `has_permission` kancasını çalıştırmaz (`frappe/permissions.py:108`). Bu yüzden `doc_events` kancası yazmayı, gönderimi, iptali, ad değişikliğini ve silmeyi ayrıca kapatır. Web isteğindeki Administrator da bu kurala girer.
   - Kurulum, geçiş, yama ve web isteği dışındaki Administrator işi çalışmayı sürdürür. `apply_settings` ve FAC'ın kendi kurulumu bu yolla çalışır.
   - Kapının okuma çağrısı sürerken FAC kendi kayıtlarını yazabilir. Çekirdek bu çağrıdan önce kaydın iznini denetler.
   - Web isteğindeki Administrator FAC kaydını okuyabilir. Frappe bu okumayı kanca çağırmadan açar.
   - Frappe belge kancasında commit'i kapatır (`frappe/database/database.py:1234`), bu yüzden kayıt düzeyindeki ret "AI Action Log" kaydında kalmaz.
7. FAC'ın kendi HTTP girişleri her kullanıcıya 404 döner. Bu istek koruması ilk kapıdır. Bunlar MCP ucu, istemci kaydı, sohbet sayfası (`/copilot` ve `/copilot.html`) ve keşif belgeleridir.
   - Koruma bütün istek değerlerine bakar. `upload_file` ya da `make_mapped_doc` başka bir yöntemin adını taşıyabilir. Bir değer `frappe_assistant_core.` ile başlarsa istek kapanır.
   - Koruma `override_whitelisted_methods` hedefini de çözer. Yalnız belirteç yöntemi geçer.
   - Yol ya da isteğin herhangi bir metni bir FAC DocType adıysa istek kapanır. `Bulk Update` kaydının `document_type` alanı bu yoldan kapanır.
   - Belgeyi kayda çeviren yöntem DocType'ı çözülemeyen bir belge alırsa istek kapanır. `insert_many`, `bulk_update`, `savedocs` ve `run_doc_method` bu yöntemlerdendir.
   - Koruma başka isteklerin biçimini tahmin etmez. Toplu etiket ekleme, baskı önizlemesi ve rapor anteti geçer. Tanınmayan biçim kayıt düzeyindeki denetime kalır.
   - v1 yöntem adı Frappe'de olduğu gibi ilk eğik çizgide biter. Koruma adı aynı biçimde keser.
   - Canlı sitede ayar sabittir ve kapalıdır. Dağıtım denetimi açık değeri bildirir.
8. FAC kurulunca ve her güncellemeden sonra `apply_settings` okuma aracı dışındaki FAC araçlarını kapatır.

Biri FAC ayarından bir Python, SQL ya da yazma aracını yeniden açarsa kapı kendiliğinden kapanır.

## Sürüm ve kaynak

| Uygulama | Sürüm | Git kaydı | Kaynak | Lisans |
| --- | --- | --- | --- | --- |
| Frappe Assistant Core | v3.4.1 | `635f7d304776aeb45358964329f0e852cbcb899e` | https://github.com/buildswithpaul/Frappe_Assistant_Core | AGPL-3.0 |

Davranış bu kaydın kaynağıyla doğrulandı:

- `frappe_assistant_core/api/fac_endpoint.py` içindeki `_authenticate_mcp_request` yalnız API anahtarını ve Frappe OAuth belirtecini kabul eder.
- `frappe_assistant_core/core/tool_registry.py` ayar satırı olmayan aracı açık sayar. `execute_tool` aracı çalıştırmadan önce ayarı denetler.
- `frappe_assistant_core/plugins/core/tools/get_document.py` yanıtı `data` alanında döndürür.

## Sınır

- FAC kodu değiştirilmez ve kendi uygulamalarımıza kopyalanmaz.
- `platform_core` FAC'ı zorunlu istemez. FAC kurulu değilse kapı kapalı kalır. Koruma ve kurulum adımı da hiçbir şey değiştirmez.
- FAC'ı yalnız deneme ortamı kurar. Canlı kiracı imajı FAC'ı taşımaz.
- Müşteriye açmadan önce bir avukat AGPL-3.0 lisansına bakmalıdır.
- FAC'ın kendi zamanlanmış işleri vardır. Bu bağlantı yeni zamanlanmış iş eklemez.
- FAC, Frappe'nin OAuth belirteç yöntemini kendi koduna yönlendirir. Bu yöntem kapatılmaz, çünkü Raven telefon uygulaması onu kullanır.

## Deneme durumu

- Kurallar `ai/tests/test_cc_p400.py` dosyasında sahte FAC ve sahte dış istemciyle sınandı.
- `ai/tests/test_cc_p400_mcp.py` aynı iki durumu gerçek MCP ucundan sınar. Bu dosya Frappe bench ister.
- "cc-p400" deneme sitesi bu işte açılmadı. Ortamda container yoktu.
- Deneme imajına FAC kurulumu bu işte yapılmadı. FAC'ın Python bağımlılıkları büyüktür. Kurulum kilit dosyasıyla ayrıca sınanmalıdır.

## Geri dönüş

Site ayarında `assistant_core_read_gate` değerini kapatın. Araç hemen kaybolur.
FAC kurulu deneme sitesinde `bench --site <site> uninstall-app frappe_assistant_core` komutunu çalıştırın.
Çekirdekteki bağlantı FAC yokken hiçbir şeyi değiştirmez.
