# Özellik kapısı devri

G-35, G-106 ve G-127 bu çalışmanın kapsamındadır.

## Kurulum

1. Press adresini kiracı ayarındaki `press_subscription_url` alanına yazın.
2. Press'in eklediği `sk_<app>` alanını kullanın.
3. Uygulama ayarını `platform_subscriptions` altında uygulama adıyla açın.
4. `permission_doctype` alanına uygulamanın ana kayıt türünü yazın.
5. Kiracı yöneticisinin seçimini `enabled` alanına yazın.
6. Press plan adını `plans` altında anahtar olarak kullanın.
7. Planın özelliklerini `features` listesine yazın.
8. Yazmayı kapatan planlarda `read_only` alanını `true` yapın.
9. Uygulamanın kayıt türlerini `doctypes` alanına yazın. Her kayıt türünün karşısına özelliğin adını yazın.

Örnek ayar şöyledir:

```json
{
  "platform_subscriptions": {
    "hrms_tr": {
      "enabled": true,
      "permission_doctype": "Leave Application",
      "trial_plan": "deneme",
      "doctypes": {"Leave Application": "leave"},
      "plans": {
        "deneme": {"features": ["leave"]},
        "standart": {"features": ["leave"]},
        "ucretsiz": {"features": ["leave"], "read_only": true}
      }
    }
  }
}
```

Plan adları örnektir. Gerçek plan adlarını Press kaydından alın.

## Site açılışında ücretsiz plan (CC-165)

Ücretsiz plan, ödeme istemeyen plandır.
Uygulama ayarına `free_plan` alanını ekleyin.
Alana `plans` altındaki ücretsiz planın adını yazın.
Site kurulunca sistem `assign_free_plan` işlevini çalıştırır.
İşlev bu planı site ayarındaki `platform_plan_assignments` alanına yazar.
Her uygulama yalnız bir ücretsiz plan alır.

İşlev iki durumda hiçbir şey yazmaz:

- Sitede Press abonelik anahtarı (`sk_<app>`) varsa Press'in planı geçerli kalır.
- Sitede bu uygulamanın atanmış planı varsa o plan korunur.

`plans` içinde olmayan bir ad yazılırsa işlev planı atamaz.

Press, ön ödemeli denemenin bitişini `subscription.expiry` alanına yazar.
Saat dilimi yoksa kod, kiracı sitesinin saat dilimini kullanır.
Press ve kiracı saat dilimini eşleştirin.
Deneme planının adını `trial_plan` alanına yazın.
Böylece deneme bitişi yeni planı etkilemez.
Press yanıtı site adı içermeyebilir.
Bu durumda Press'in siteye yazdığı uygulama anahtarı kullanılır.
Deneme ayarındaki anahtar da aynı uygulamaya ait olmalıdır.
Press uygulama için bitiş vermiyorsa `trial_ends_at` alanına Unix saniyesi yazın.
Bu sayı, UTC ile 1 Ocak 1970'ten beri geçen saniyedir.

## Plan yükseltme olayı

CC-168 bu bölümün kapsamındadır.

1. Press yeni planı `platform_plan_events.<app>` alanına yazar.
2. Alanda `plan` ve `version` değerleri bulunur. `version` 1 veya daha büyük bir tam sayıdır.
3. Press sonra site önbelleğini temizler.
4. Sunucu olayın sürümünü son uygulanan sürümle karşılaştırır.
5. Sürüm daha büyükse sunucu yetenek önbelleğini yeni planla yeniler.
6. Yeni özellik aynı oturumda açılır. Kullanıcının yeniden girmesi gerekmez.

Örnek ayar şöyledir:

```json
{"platform_plan_events": {"hrms_tr": {"plan": "standart", "version": 7}}}
```

Sürüm aynıysa ya da daha küçükse sunucu olayı uygulamaz.
Böylece geç gelen eski olay paketi geri döndürmez.
Önbellek süresi bitince sunucu planı yine Press'ten okur.

## Uygulama bağlantısı

- Arayüz, `platform_core.subscription.feature_decision` adresini girişten sonra çağırır.
- Sunucu, bu çağrıda seçilen kayıt türünün okuma iznini denetler.
- Sunucu işlemi, `require_feature(app, feature)` kapısını çağırır.
- Frappe API işlevinde `@frappe.whitelist` satırını kapının üstüne koyun.
- Kayıt olaylarında kapı kendiliğinden çalışır. Kapının adı `guard_document` işlevidir.
- Kapı, `doctypes` ayarındaki kayıt türlerinde ekleme, kaydetme, onay, iptal ve yeniden adlandırma işlemini denetler.
- Kapı silmeyi denetlemez. Saklama süresi işi ve kişisel veri silme hakkı salt okunur uygulamada da çalışır.
- Kapı `bench migrate`, kurulum ve yama sırasında çalışmaz.
- `doctypes` ayarı olmayan uygulamada kayıt kapısı çalışmaz. Ayar site ayar dosyasındadır. Kiracı bu ayarı değiştiremez.

## Okuma ve yazma izinleri

Deneme süresi biterse sunucu yazmayı kapatır. Gerekçe alanında `trial_ended` değeri görünür.
Plan yalnız okumaya izin verirse gerekçe `plan` olur.
Bu iki durumda plandaki özellikler okunabilir. Yazma isteği 403 döner.

Abonelik askıya alınırsa sunucu okumayı ve yazmayı kapatır.
Gerekçe `suspended` olur. Eski plan erişim vermez.
Dışa aktarma için oturumu ve kayıt iznini ayrıca denetleyin.

Arayüz tek çağrıda `operations` alanını okur. Alan okuma, yazma ve dışa aktarma kararını birlikte verir.
`operations.read` açık ve `operations.write` kapalıysa arayüz yükseltme çağrısını gösterir.
- Mevcut veriyi okuyan işlevde `operation="read"` kullanın.
- Dışa aktarma işlevinde `operation="export"` kullanın.
- Dışa aktarma işlevindeki kayıt izinlerini koruyun.

## Deneme sunucusunda doğrulama

1. İki deneme sitesine farklı planlar bağlayın.
2. Her sitede dönen planı Press kaydıyla karşılaştırın.
3. Press'te üst plandan alt plana geçin.
4. 60 saniye sonra özellik kararını yeniden okuyun.
5. Deneme süresini bitirin ve yazmanın kapandığını doğrulayın. Okuma açık kalmalıdır.
6. Aboneliği askıya alın ve yazma isteği gönderin.
7. Sunucunun 403 döndürdüğünü doğrulayın. Okuma isteğinin de reddedildiğini doğrulayın.
8. Yetkili hesapla veri dışa aktarın.
9. Yetkisiz hesabın aynı veriyi alamadığını doğrulayın.

Press yalnız ERPNext ve HRMS için güncelleme çağrısı gönderir.
Diğer uygulamalar planı en geç 60 saniye sonra yeniden okur.
Güvenilir sunucu kodu `subscription_update_hook()` ile önbelleği temizleyebilir.
DocType değişikliği kayda geçince aynı temizleme çalışır.

Yerel ortamda Press 0.7.0 ve Frappe 16.56.0 kaynakları incelendi.

- `press/api/developer/marketplace.py:14` abonelik anahtarını denetler.
- `press/api/developer/marketplace.py:37` yanıt alanlarını seçer.
- `press/api/developer/__init__.py:4` geçersiz anahtar için 401 tanımlar.
- `press/press/doctype/site/site.py:1030` uygulama anahtarını kiracı sitesine yazar.
- `frappe/exceptions.py:41` izin hatası için 403 tanımlar.
- `frappe/utils/redis_wrapper.py:52` geçici kaydı siteye göre ayırır.

Gerçek Press denemesi için ayrı bir deneme sunucusu gerekir.
