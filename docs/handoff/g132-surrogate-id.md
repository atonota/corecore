# G-132 vekil kimlik: birinci parça

Bu not AJA-109 işinin birinci parçasını anlatır.
G-132 durumu `in-progress` kalır. Okuma ucu ikinci parçadadır.
Dalın adı `pc/g132-surrogate-id` olur.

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

## Testler

Test dosyası `apps/platform_core/platform_core/tests/test_record_identity.py` dosyasıdır.
Dosyada 25 test vardır. Test verileri uydurmadır.
Testler koddan önce yazıldı ve 25 testin hepsi düştü.
Düşme nedeni alanın ve modülün olmamasıydı.
Kod yazıldıktan sonra 25 testin hepsi geçti.

Testler `frappe.client` yazma işlevlerini süreç içinde çağırır.
Gerçek HTTP isteğiyle yazma denemesi `not_run` durumundadır.

## Sonraki işler

1. Geliştirici, okuma ucunu yazar.
   - Sözleşme `contracts/platform_core-record-identity.openapi.yaml` dosyasıdır.
   - Bu dosya şimdilik yalnız kimliğin biçimini tanımlar.
   - Uygunluk kapısı, kodu olmayan ucu sözleşmede kabul etmez.
   - Bu yüzden geliştirici uç yolunu sözleşmeye kodla birlikte ekler.
2. Geliştirici, okuma ucunu gerçek HTTP isteğiyle dener.
3. Geliştirici, O kararını proje kaydına yazar.

HTTP testleri dört isteği karşılaştırmalıdır.
İstekler yetkili kullanıcıdan, yetkisiz kullanıcıdan ve oturumsuz tarayıcıdan gelir.
Dördüncü istek olmayan kimliği arar.
Son üç istek aynı bulunamadı yanıtını almalıdır.

## Doğrulanan Frappe davranışı

Kaynak, test imajındaki Frappe 16.56.0 ve ERPNext 16.55.0 kurulumundan okundu.

| Dosya ve satır | Doğrulanan davranış |
| --- | --- |
| `frappe/model/document.py:3853` | `copy_doc` kopyalanmayan alanları da kopyalar. Bu yüzden yeni kodu `before_insert` kancası verir. |
| `frappe/model/document.py:1675` | `before_validate` kancası doğrulama atlanınca da çalışır. Bu yüzden koruma bu kancadadır. |
| `frappe/custom/doctype/custom_field/custom_field.py:303` | `create_custom_field` var olan alanı yeniden yazmaz. |
| `frappe/database/mariadb/schema.py:85` | Frappe tekil alan için tekil indeks kurar. |
| `erpnext/setup/doctype/employee/employee.py:116` | Employee adı adlandırma serisinden gelir. |

## Kapsam dışında kalan ekran işleri

Bu işlerin sahibi ön yüz ekibidir.

1. Ekran, kişisel adlı kayıtların adresinde vekil kimliği kullanır.
2. Link filtreleri vekil kimliği taşır.
3. Uçtan uca test, bütün adreslerde kişisel veri desenlerini arar.

Giriş yönlendirmesini denetleyen `is_safe_redirect` işlevi değişmedi.
Bu kararın gerekçesi AJA-81 mimar görüşüdür.

Gerçek okurla denenmedi.
