# Karar notu 0013: kiracı sitesinde hesap silme

Platform kimlik ekibi bu kararı 22 Kasım 2026 Pazar günü yazdı. Orkestratör kararı birleştirme sırasında inceler.

## İhtiyaç

Müşteri kendi hesabını silebilir (Proje kaydı O-27). Hesap silme akışını identity-sync yürütür. Akışın 4. adımı kiracı sitesindeki kullanıcıyı kapatır. Aynı adım kişiyi gösteren alanları anonim yapar. İş kayıtları silinmez.

Uç `platform_core.api.identity.anonymize_user` olur. Yalnız `azp=identity-sync` servis belirteci çağırabilir. Kurallar `docs/sozlesmeler.md` 7. bölümdeki anonim yapma kurallarıdır.

## Frappe 16'nın hazır yolu neden kullanılmıyor

Frappe 16'da “Personal Data Deletion Request” adlı bir DocType var. Kaynak dosya `frappe/website/doctype/personal_data_deletion_request/personal_data_deletion_request.py` yolundadır.

- Kayıt açılınca kullanıcıya onay e-postası gider (satır 67).
- Bir “System Manager” onay verir (satır 118).
- İş uzun kuyruğa gönderilir (satır 132).
- Otomatik işleme `scheduler_events` kancasıyla çalışır (`frappe/hooks.py:282`). Proje zamanlanmış iş kurmaz.
- Motor bazı tablolarda tam adı bütün satırlarda arar ve değiştirir (satır 317). Aynı adı taşıyan başka bir kişinin yorumu da değişebilir. Bağımsız inceleme bunu engelleyici buldu.

Bu yüzden ne kaydın yaşam döngüsü ne de motor kullanılır. Kapsam yine Frappe'nin `user_data_fields` kancasından türer. Böylece her uygulama kendi kişi alanlarını kendisi bildirir.

## Seçim

### Silme kaydı

Yeni DocType “Platform Identity Deletion” silme kaydını tutar. Kayıt ham kimliği tutmaz. Kaydın adı `(iss, sub)` çiftinin HMAC-SHA256 özetidir. Anahtar `kimlik_deletion_hmac_key` site ayarıdır. Anahtar yoksa kimlik değiştiren uçlar 503 döner.

Silme kaydı ortak adların özetini de tutar. Ortak ad, silinen kişinin başka bir kayıtla paylaştığı görünen addır. Kayıt adın kendisini tutmaz. Kayıt adın aynı anahtarla alınmış HMAC-SHA256 özetini tutar. Sonraki bir silme bu özeti okur ve adı yine ortak sayar (AJA-6071).

`provision`, `set_enabled` ve `change_email` önce bu kaydı denetler. Silinmiş kimlik 410 alır. Giriş de aynı kaydı denetler ve 403 döner.

### İki adım

1. Birinci adım kimlik bağını ve silme kaydını kilitler. Hesabı kapatır. API anahtarını, API gizlisini ve parolayı siler. Kaydı “Disabled” durumunda yazar ve commit eder. Sonra oturumları 100'lük sayfalarla kapatır.
2. İkinci adım aynı satırları yeniden kilitler. Kişisel veriyi anonim yapar. Kullanıcının adını `deleted-user-<16 onaltılık karakter>@deleted.invalid` yapar. Kimlik bağını siler, böylece ham `sub` gider. Kaydı “Anonymized” yapar.

İki adım da tekrar güvenlidir. İkinci adım yarıda keserse değişiklikleri geri alınır. Kayıt “Disabled” kalır ve yeni istek işi bitirir.

### Kilit sırası

Her yerde önce kimlik bağı, sonra silme kaydı kilitlenir. Giriş de aynı kilidi alır. Frappe oturum kaydını ekleyince commit eder (`frappe/sessions.py:301`). Bu yüzden giriş kilidi bundan sonra yeniden alır ve denetimi yineler. Silme araya girdiyse giriş kendi oturumunu kapatır.

### Kapsam

- Kapsam `user_data_fields` kancasından ve sözleşmedeki ek kayıtlardan türer. Kod `identity/anonymization_scope.py` dosyasındadır.
- Yalnız kullanıcıya bağlı satırlar değişir. Tam ad yalnız kullanıcının kendi satırlarında değişir.
- Bir “Contact” kaydı, bütün e-posta satırları kişinin adresiyse kişinindir. Başka bir adres varsa kayıt ortaktır. Bir iş kaydına bağlanan kişi kaydı da ortaktır. Ortak kayıttan yalnız kişinin e-posta satırı silinir.
- Bir “Address” kaydı, bütün bağları kişinin kendi “User” veya “Contact” kayıtlarına gidiyorsa kişinindir. Ortak adreste yalnız kişinin e-postası boşalır.
- Yalnız kişisel dosya silinir. Kişisel dosya, “User” kaydına ya da kişinin kendi “Contact” kaydına bağlı dosyadır. İş kaydına bağlı dosya kalır.
- E-posta alanlarında yalnız tam adres değişir. Adres listeleri tek tek ayrıştırılır.

### Ad eşleşmesi

Bu bölüm 3 Aralık 2026 Perşembe günü eklendi (AJA-6587).

- Kod, bir alanın kişinin adını taşıdığına tek yerde karar verir. Bu yer `_names_person` işlevidir.
- Alan değeri kişinin adıyla tam aynıysa alan kişinin adını taşır.
- Birleşik alan, adın başka metinle yan yana durduğu alandır. Örneğin “Activity Cost” başlığı “Example A for Design” biçimindedir.
- Uygulama birleşik alanı kancada `composed_fields` anahtarıyla bildirir. Anahtar alan adını ayırıcıya bağlar. Örnek: `{"title": " for "}`.
- Birleşik alanda değer “ad, sonra ayırıcı” ile başlıyorsa alan kişinin adını taşır. O zaman değerin tamamı `[REDACTED]` olur.
- Kod adı metnin içinde serbestçe aramaz. Örneğin “Ali” silinince “Ali Veli for Design” başlığı kalır.
- Bir değer iki bilinen adla başlayabilir. O zaman uzun ad geçerlidir. Örneğin “A for B for C” başlığı “A for B” adlı kişinindir.
- İki kişinin adı aynıysa ad ortaktır. Ortak ad hiçbir silmede temizlenmez. Silinmiş kişinin ortak adı özetten okunur.
- Harf büyüklüğü farklı olan ad eşleşmez. Kısaltma ve fazla boşluk da eşleşmez.
- Ayırıcısı kancada olmayan birleşik alan temizlenmez.
- ERPNext başlığı çeviri işleviyle üretir. Sitenin dili “ for ” metnini değiştirirse yeni ayırıcı kancaya ayrıca yazılmalıdır.
- “Activity Cost” kayıt adı sayaçla üretilir (`PROJ-ACC-.#####`). Kayıt adında kişinin adı geçmez.

Şu kurallar 3 Aralık 2026 Perşembe günü eklendi (AJA-6641).

- Kişinin görünen adı kendi kayıt kimliğiyle aynı olabilir. Örneğin ikisi de “SYN-001” olur.
- Ad kopyası alanında kişinin doğrulanmış bütün adları geçerlidir. Kayıt kimliği de bu adlardan biridir.
- Örneğin “SYN-001 for Design” başlığı güncel alanda ve geçmişte `[REDACTED]` olur.
- Kayıt kimliği başka bir çalışanın görünen adıysa kimlik doğrulanmış ad sayılmaz. O zaman değer korunur.
- Bağlantı alanındaki kayıt kimliği geçmişte kalır. Sonraki silme, kaydın eski sahibini bu satırdan okur.
- Bağlantı alanında yalnız görünen ad temizlenir. Kayıt kimliği temizlenmez.
- Bağlantılar başlık gösteriyorsa Frappe geçmişe kimliği değil başlığı yazar. Kod o zaman bağlantı satırındaki kişi tarafını temizler.

### Temizlenecek kaydın seçimi

Bu bölüm 3 Aralık 2026 Perşembe günü eklendi (AJA-6717).

Ad kopyası taşıyan kayıt iki türdür. Birincisi ana kayıttır. Örneğin bir izin kaydı ana kayıttır. İkincisi alt tablo satırıdır. Örneğin bordro kaydındaki çalışan satırı alt tablo satırıdır.

Kod, temizlenecek kaydı dört yoldan bulur. Dört yol iki tür için de geçerlidir.

1. Kaydın güncel bağlantısı kişiyi gösterir.
2. Kaydın geçmişinde kişiye giden ya da kişiden gelen bir bağlantı değişikliği vardır.
3. Kaydın geçmişinde yalnız ad kopyası değişikliği vardır. Değişikliğin bir tarafı kişinin adını taşır.
4. Kaydın geçmişi kişiyi hiç göstermez. Kişinin adı yalnız güncel ad kopyası alanında durur.

- Üçüncü yol şu durumu kapatır. Bir kayıt başka çalışana geçer ama bağlantı değişikliği geçmişe yazılmaz. Biri eski adı sonra düzeltir. Geçmişte yalnız `employee_name` ya da `title` değişikliği kalır.
- Dördüncü yol şu durumu kapatır. Kayıt türü geçmiş tutmaz ya da bağlantı geçmiş yazılmadan değişmiştir.
- Üçüncü ve dördüncü yolda kod yalnız kişinin doğrulanmış adlarını arar. Karar yine `_names_person` işlevindedir.
- Bu yollarda yalnız kişinin adını taşıyan alan ve geçmiş tarafı `[REDACTED]` olur. Yeni çalışanın bağlantısı ve adı kalır.
- Başka çalışanın da taşıdığı ad bu yollarda da korunur. Harf büyüklüğü farklı olan ad da korunur.
- Dördüncü yol her ad kopyası alanını kişinin adlarıyla arar. Birleşik alanda “ad, sonra ayırıcı” ile başlayan değeri arar.
- Kod üçüncü yolla bulduğu kaydın bütün geçmişini okur. Bu geçmişte bozuk bir kayıt varsa silme durur.
- Kişinin adını yalnız bir notta taşıyan bozuk geçmiş kaydı silmeyi yine durdurmaz.

### Modül sınırı

- Her uygulama kişi alanlarını `user_data_fields` kancasına yazar.
- Kimlik modülü yeni iş tablolarını bu kanca üzerinden öğrenir.
- `_ownership` işlevi kişisel ve ortak kayıtları ayırır.
- `test_anonymization` ve `test_python_rules` bu ayrımı sınar.

## Bilinen sınırlar ve geri dönüş

- Kişi alanı taşıyan her yeni DocType `user_data_fields` kancasına girmelidir. Girmezse alan anonim olmaz.
- Telefon kurulumları bu uçla kapanmaz. Onları `platform_core.api.mobile.revoke_user_installations` ucu kapatır.
- `kimlik_deletion_hmac_key` değeri sonradan değişirse eski kayıtlar okunamaz.
- Dördüncü yol ad kopyası alanlarını dizin olmadan arar. Büyük tabloda bu arama yavaş olabilir. Hız ölçümü bu kararın dışındadır.
- Kişinin kayıt kimliği başka bir çalışanın görünen adı olabilir. O zaman kod, kişiden ayrılmış ana kaydı kimlikle aramaz. Bu durum AJA-6717 işinde değişmedi.
- Geri dönüş gerekirse ekip ucu kaldırır. Ekip silme adımını elle yürütür.
