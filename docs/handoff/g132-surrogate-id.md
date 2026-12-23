# G-132 vekil kimlik: backend parçası

Bu not AJA-109 işinin backend parçasını anlatır.
Birinci parça vekil kimliği üretir ve saklar. İkinci parça okuma ucunu ekler.
G-132 durumu `in-progress` kalır. Ekran işleri bu notun sonundadır.
Dalın adı `pc/g132-surrogate-id` olur.
Kararın gerekçesi proje kaydındaki O-82 kararıdır.

## Vekil kimlik nedir

Bazı kayıtların adı kişisel veridir. Örneğin User kaydının adı e-postadır.
Vekil kimlik, bu kayda verilen rastgele ve kalıcı bir koddur.
Bağlantılar kayıt adı yerine bu kodu taşır.

Kod `rid_` ile başlar. Sonra `a` ile `p` arasında 32 harf gelir.
Kodda rakam ve `@` işareti yoktur.
Bu yüzden kod e-postaya, telefona, TCKN'ye ve VKN'ye benzemez.

## Yapılan iş

Kod `apps/platform_core/platform_core/record_identity.py` dosyasındadır.

- Alanın adı `custom_plt_surrogate_id` olur. Alan User, Contact ve Employee türüne eklenir.
- Alan salt okunurdur. Veritabanında alanın tekil indeksi vardır.
- Sistem kodu Python `secrets` modülüyle üretir. Kod 128 rastgele bit taşır.
- Yeni kayıt açılınca sistem kayda yeni kod verir.
- Çağıran bir kod gönderirse sistem gönderilen kodu kullanmaz.
- Kayıt kopyalanınca kopya yeni kod alır.
- Kayıt kaydedilince ya da yeniden adlandırılınca kod aynı kalır.
- Biri kodu değiştirmek isterse sistem kaydı reddeder.
- Kayıt alan gönderilmeden kaydedilirse sistem eski kodu korur.
- Koruma `before_validate` olayında çalışır. Sunucu kodu `db_set` ya da doğrudan SQL kullanırsa bu koruma çalışmaz. İstemci bu yolu kullanamaz.

## Yama

Yamanın adı `platform_core.patches.backfill_record_identity` olur.
Yama `patches.txt` dosyasında kayıtlıdır.
Yama alanı kurar ve kodu olmayan kayıtlara kod verir.
Yama ikinci kez çalışınca hiçbir kod değişmez.
Yama kaydın değişme tarihini değiştirmez.

Aynı iş kurulumdan ve her `migrate` komutundan sonra da çalışır.
Örneğin ERPNext sonradan kurulursa Employee alanı sonraki `migrate` ile gelir.

## Employee türü olmayan site

Employee türü ERPNext ile gelir.
`platform_core` kodu ERPNext'i ve HRMS'i içe aktarmaz.
Sitede Employee türü yoksa sistem Employee adımını atlar ve hata vermez.

## Okuma ucu

Ekran, vekil kimlikten kaydın adını bu uçla bulur.

- Ucun adresi `/api/method/platform_core.api.record_identity.resolve_record` adresidir.
- Uç yalnız GET isteğini kabul eder. Uç kayıt değiştirmez.
- İstek `doctype` ve `surrogate_id` değerlerini taşır.
- `doctype` değeri `User`, `Contact` ya da `Employee` olur.
- Sözleşme `contracts/platform_core-record-identity.openapi.yaml` dosyasıdır.
- Kod `apps/platform_core/platform_core/api/record_identity.py` dosyasındadır.

Uç, oturumdaki kullanıcının o kayıttaki okuma iznini denetler.
Denetimi Frappe'nin izin sistemi yapar.

Kullanıcının izni varsa yanıt 200 olur. Yanıt üç alan taşır:

| Alan | Anlamı |
| --- | --- |
| `doctype` | Kaydın belge türü |
| `name` | Kaydın adı |
| `surrogate_id` | Kaydın vekil kimliği |

Kayıt adı kişisel veri olabilir. Örneğin User kaydının adı e-postadır.
Ekran bu adı adrese yazmaz. Ekran adı yalnız veri isteğinde kullanır.

Öteki her durumda yanıt 404 olur. Bu durumlar şunlardır:

- İstek oturumsuzdur.
- Kullanıcının o kayıtta okuma izni yoktur.
- Belge türü kapsam dışındadır. Örneğin `ToDo` böyledir.
- Kimliğin biçimi bozuktur.
- Bu kimliği taşıyan kayıt yoktur.

Oturumu olan kullanıcı için 404 gövdesi her durumda aynıdır:

```json
{"message": {"error": {"code": "not_found", "message": "Record not found."}}}
```

`message` metni isteğin diline çevrilir. Ekran `code` alanına bakar.

Oturumsuz istek platformun kısa misafir gövdesini alır (AJA-5431). Bu gövde her oturumsuz istekte aynıdır:

```json
{"error": "The requested item was not found."}
```
Aynı kullanıcı için var olan ve olmayan kimliğin yanıtı aynıdır.
Durum kodu, gövde ve başlıklar aynıdır.
404 yanıtı kayıt adını ve istenen kimliği taşımaz.

Tarayıcı geçersiz bir oturum çerezi gönderebilir.
Bu durumda Frappe isteği oturumsuz sayar ve yanıt yine 404 olur.
Frappe bu yanıta `session_expired` alanını ekler. Alanın değeri 1 olur.

Sınır, kullanıcı başına 60 saniyede 240 istektir.
Kullanıcı sınırı aşarsa yanıt 429 olur.
Oturumsuz istekte sınır adres başına sayılır.

Frappe iki isteği uca ulaşmadan yanıtlar:

- İstek geçersiz bir `Authorization` başlığı taşırsa yanıt 401 olur.
- İstek GET değilse yanıt 403 olur.

Bu iki yanıt ve 429 yanıtı istenen kayda bağlı değildir.
Bu yanıtlar kayıt adını taşımaz.

İstek metin olmayan bir değer gönderebilir. Örneğin JSON gövdesinde liste gönderebilir.
Bu durumda da yanıt 404 olur.

Panel kullanıcısı bu ucu çağırabilir.
Uç, `hooks.py` dosyasındaki `website_user_allowed_methods` listesindedir.

## Testler

Kimlik testleri `apps/platform_core/platform_core/tests/test_record_identity.py` dosyasındadır.
Dosyada önce 25 test vardı. AJA-109 devamında 2 test eklendi. Şimdi 27 test vardır. Test verileri uydurmadır.
Testler koddan önce yazıldı ve 25 testin hepsi düştü.
Düşme nedeni alanın ve modülün olmamasıydı.
Kod yazıldıktan sonra 25 testin hepsi geçti.

Bu testler `frappe.client` yazma işlevlerini süreç içinde çağırır.
Gerçek HTTP isteğiyle yazma denemesi `not_run` durumundadır.

Okuma ucunun testleri `apps/platform_core/platform_core/api/test_record_identity.py` dosyasındadır.
Dosyada 15 test vardır. Önce 11 test yazıldı ve 11 testin hepsi düştü.
Düşme nedeni ucun olmamasıydı. Uç yazıldıktan sonra 11 testin hepsi geçti.
Bağımsız inceleme dört eksik gösterdi. Bu yüzden 4 test daha yazıldı.
Bu 4 testin 3'ü düzeltmeden önce düştü. Dördüncü test baştan geçti.
Dördüncü test, rol izniyle okuyan kullanıcının kaydı bulduğunu dener.
Düzeltmeden sonra 15 testin hepsi geçti.

Bu testler isteği Frappe'nin gerçek HTTP giriş yolundan gönderir.
Testler üç durumu dener: izinli kullanıcı, izinsiz kullanıcı ve oturumsuz istek.
Testler durum kodunu ve alan adlarını sözleşme dosyasından okur.
Bir test, var olan ve olmayan kimliğin yanıtını karşılaştırır.
Test durum kodunu, gövdeyi ve başlıkları karşılaştırır. Test iki başlığı dışarıda tutar: `Date` ve `Server-Timing`.
Bu iki başlık her istekte değişir. `Server-Timing` başlığı isteğin süresini yazar (G-149).
Başlık oturumsuz yanıta eklenmez (AJA-5942).
Oturumlu kullanıcı süre farkından bir kodun var olduğunu tahmin edebilir.
Kod 128 rastgele bit taşıdığı için kullanıcı kodu tahmin edemez.
Güvenlik incelemesi bu riski düşük buldu ve ek değişiklik istemedi.

Testte izni kayıt paylaşımı verir. Okuyan kullanıcı üç kaydı paylaşımla okur.
Öteki kullanıcının hiçbir izni yoktur.
Üçüncü bir kullanıcı kaydı rol izniyle okur. Bu kullanıcıyla kayıt paylaşılmaz.

## Doğrulanan Frappe davranışı

Kaynak, test imajındaki Frappe 16.56.0 ve ERPNext 16.55.0 kurulumundan okundu.

| Dosya ve satır | Doğrulanan davranış |
| --- | --- |
| `frappe/model/document.py:3853` | `copy_doc` kopyalanmayan alanları da kopyalar. Bu yüzden yeni kodu `before_insert` kancası verir. |
| `frappe/model/document.py:1675` | `before_validate` kancası doğrulama atlanınca da çalışır. Bu yüzden koruma bu kancadadır. |
| `frappe/custom/doctype/custom_field/custom_field.py:303` | `create_custom_field` var olan alanı yeniden yazmaz. |
| `frappe/database/mariadb/schema.py:85` | Frappe tekil alan için tekil indeks kurar. |
| `erpnext/setup/doctype/employee/employee.py:116` | Employee adı adlandırma serisinden gelir. |
| `frappe/__init__.py:489` | Frappe, oturumsuz isteğe açık olmayan uçta 403 yanıtı verir. Bu yüzden uç oturumsuz isteğe açıktır ve 404 yanıtını kendi verir. |
| `frappe/sessions.py:346` | Frappe geçersiz oturum çerezini oturumsuz sayar ve yanıta `session_expired` alanını ekler. |
| `frappe/utils/response.py:150` | Frappe durum kodunu yanıttaki `http_status_code` değerinden alır. |
| `frappe/rate_limiter.py:152` | İstek sınırı oturumlu kullanıcıda kullanıcı başına, oturumsuz istekte adres başına sayılır. |
| `frappe/permissions.py:179` | Rol izni olmayan kullanıcı, kendisiyle paylaşılan kaydı okuyabilir. Testteki izin bu yolla verilir. |

## Kapsam dışında kalan ekran işleri

Bu işler `metafrappe/frontend` deposundadır. Bu işlerin sahibi ön yüz ekibidir.
Backend bu işleri kodlamaz. Bu not işleri ön yüz ekibi için korur.

1. Panel adresinde kişisel adlı kayıtlar için vekil kimlik kullanılır. Örnek: `/app/user/<vekil-kimlik>`.
2. Link filtre değerleri de vekil kimliği taşır.
3. Filtreli derin bağlantı aynı ekranı yeniden açar.
4. Kayıt yönlendirmesi (301) yalnız oturumlu istekte yapılır. Kullanıcının okuma izni de olmalıdır.
5. Giriş sonrası dönüş yolunu tarayıcı getirir. Backend bu yolu aynen geri verir. Yolda e-posta varsa sorun yolu üreten ekrandadır.
6. Uçtan uca test bütün adresleri toplar. Bu adreslerde e-posta, telefon, TCKN ve VKN deseni olmamalıdır.

Ekran, vekil kimlikten kaydın adını yukarıdaki okuma ucuyla bulur.

Giriş yönlendirmesini denetleyen `is_safe_redirect` işlevi değişmedi.
Bu kararın gerekçesi AJA-81 mimar görüşüdür.

Gerçek okurla denenmedi.

## Ana dala taşıma notu

Bu iş önce PR #289 ile açıldı. PR #289 dalındaki bir commit mesajı ad denetimine takıldı. Bu yüzden iş 22 Aralık 2026 Salı günü yeni dala taşındı.

Taşımada üç değişiklik yapıldı:

1. Yeni dosyalara lisans başlığı eklendi. Başlık `# SPDX-License-Identifier: MIT` satırıdır.
2. Eski kayıt kaydedilirken kimlik yalnız veritabanında boşsa yazılır. Sonra belge veritabanındaki değeri alır. Böylece yamanın aynı anda verdiği kimlik ezilmez.
3. Oturumsuz isteğin 404 gövdesi sözleşmeye eklendi. Bu gövdeyi ana daldaki misafir hata süzgeci üretir.
