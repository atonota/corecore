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

### Üç adım

1. Birinci adım kimlik bağını ve silme kaydını kilitler. Hesabı kapatır. API anahtarını, API gizlisini ve parolayı siler. Kaydı “Disabled” durumunda yazar ve commit eder. Sonra oturumları 100'lük sayfalarla kapatır.
2. İkinci adım aynı satırları yeniden kilitler. Kişisel veriyi anonim yapar. Kullanıcının adını `deleted-user-<16 onaltılık karakter>@deleted.invalid` yapar. Kimlik bağını siler, böylece ham `sub` gider. Aynı işlemde kaydın durumunu “Renamed” yapar.
3. Arka plandaki görev, kayıtların `owner` ve `modified_by` alanlarındaki eski adresi değiştirir.
   Görev bitince eski adresi silme kaydından da kaldırır. Kaydın durumunu “Anonymized” yapar.

İkinci adım yarıda kalırsa sistem değişiklikleri geri alır. Kayıt “Disabled” durumunda kalır.
İkinci adım bittiyse yeni istek yalnız üçüncü adımı tekrarlar.
Sistem adımı silme kaydından okur. Böylece aynı adresi alan yeni kişinin hesabına dokunmaz.
Sistem kayıtlar güncellenene kadar eski adresi başka bir hesaba vermez.
Görev sürüyorsa site yarım saniye sonra HTTP 409 ve `AnonymizationPending` döner.
Görev başarısız olursa ilk istek kuyruktaki hata kaydını temizler ve HTTP 500 döner.
Sonraki istek görevi yeniden başlatır.
Frappe 16.56 ile 16.61 arasında bu güncelleme ad değişirken biter.
Bu sürümlerde ayrı görev gerekmez.

Yayına alma sırasında önce `identity-sync`, sonra kiracı uygulaması güncellenir. Eski `identity-sync` sürümü `AnonymizationPending` yanıtını tanımaz ve beş denemesini tüketir. Geçişten önce `Disabled` durumundaki eski kayıtlar `platform_core.identity.anonymization.inspect_disabled_deletions` işleviyle denetlenir. Kimlik bağı duran eski kayıtta ilk deneme kullanıcı alanını bağdan doldurur. Kimlik bağı silinmiş ama kullanıcı alanı dolu kayıtta ikinci adım o adresi başka kimlik almadıysa tamamlanır. İkisi de eksik olan kayıt `stuck` olarak raporlanır.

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

### Geçmiş verisinin biçim denetimi

Bu bölüm 3 Aralık 2026 Perşembe günü eklendi (AJA-6786).

Frappe, bir kaydın geçmişini “Version” kaydının `data` alanında tutar. Bu veri bozuk olabilir. Örneğin `added` alanı liste yerine `1` olur.

Kod, verinin biçimine tek yerde karar verir. Bu yer `_well_formed` işlevidir. Doğru biçim şudur:

- `changed` bir listedir. Her öğesi `[alan, eski değer, yeni değer]` biçimindedir.
- `added` ve `removed` birer listedir. Her öğesi `[tablo, satır]` biçimindedir. Satır bir sözlüktür.
- `row_changed` bir listedir. Her öğesi `[tablo, sıra, satır adı, değişiklik listesi]` biçimindedir.
- Alan adı ve tablo adı metindir. Satır adı liste ya da sözlük değildir.
- Bu dört alanın her biri eksik olabilir.
- Eski ve yeni değer her türden olabilir. Metin olmayan değer kimsenin adı değildir. Böyle bir değer veriyi bozuk yapmaz.

Bozuk verinin iki sonucu vardır. Sonucu, kaydın nasıl bulunduğu belirler.

1. Kod kaydı yalnız kişinin görünen adıyla bulduysa bozuk veriyi atlar. Silme sürer. Örneğin ad başka bir kaydın notunda geçer.
2. Kod kaydı kişinin kayıt kimliğiyle ya da bağlantıyla bulduysa silmeyi durdurur. Hata iletisi onarılacak “Version” kaydının kimliğini taşır.

- Birinci sonuç `_histories_mentioning` işlevindedir. İkinci sonuç aynı işlevin `strict` yolunda ve `_history_changes` işlevindedir.
- Geçmişi okuyan öteki işlevler veriyi bu iki işlevden alır. Bu yüzden hiçbir yolda ham Python hatası çıkmaz.
- Adla bulunan kaydı okuyan üç işlev kendi başına da güvenlidir. Bu işlevler bozuk veride kimseyi bulmaz. İşlevler `_changes_link`, `_changes_name_copy` ve `_rows_linked_in_history` işlevleridir.
- Bağlantıyla bulunan kayıtta kod bütün veriyi denetler. Kodun okumadığı bir alan bozuksa silme yine durur.
- Kişinin kendi kaydında kod önce eski adları toplar (`_history_names`). Bu adımda bozuk veri atlanır. Metin olmayan eski ya da yeni ad da atlanır.
- Sonraki adım aynı kayıtları yeniden okur (`_redact_version_fields`). Bozuk veri silmeyi bu adımda onarım iletisiyle durdurur.
- Kod atladığı bozuk veriyi değiştirmez.

### Birleşik alanın bugünkü sahibi

Bu bölüm 3 Aralık 2026 Perşembe günü eklendi (AJA-6786).

Silinen kişinin adı, başka bir çalışanın adıyla başlayabilir. Örneğin silinen kişinin adı “Alpha for Design” olur. Öteki çalışanın adı “Alpha” olur. O zaman “Alpha for Design” başlığı iki anlama gelir:

- Silinen kişinin adıdır.
- “Alpha” adlı çalışanın “Design” faaliyeti için geçerli başlığıdır.

Kural şudur:

- Kod önce kaydın bağlantısına bakar. Bağlantı başka bir kaydı gösteriyorsa o kayıt değerin sahibi olabilir.
- Birleşik alandaki değer “sahibin adı, sonra ayırıcı” ile başlıyorsa değer sahibindir. Kod değeri korur.
- Sahibin adı iki değerdir: sahibin kayıt kimliği ve sahibin bugünkü görünen adı.
- Bu kural tam eşleşmeden ve uzun ad kuralından önce gelir.
- Kural yalnız birleşik alanda çalışır. Düz ad alanında tam eşleşme yine temizlenir. Örneğin `employee_name` alanındaki “Alpha for Design” değeri `[REDACTED]` olur.
- Kural kişiye bağlı kaydı değiştirmez. Kişiye bağlı kayıtta ad kopyası alanları yine temizlenir.

Kod geçmişte de aynı soruyu sorar: bağlantı o anda kimi gösteriyordu?

- Kod bir kaydın geçmişini yeniden eskiye doğru okur. Başlangıçta sahip, kaydın bugünkü bağlantısıdır.
- Bir geçmiş kaydı bağlantıyı değiştiriyorsa eski taraf önceki sahiptir. Yeni taraf sonraki sahiptir.
- Değişikliğin eski değeri önceki sahiple, yeni değeri sonraki sahiple denetlenir.
- Alt tabloda eklenen ve silinen satır kendi bağlantısını taşır. Kod sahibi bu bağlantıdan okur.
- Alt tabloda değişen satırın sahibi satırın bugünkü bağlantısından başlar. Silinen satırın sahibi silme kaydından başlar.
- Bağlantının kişiyi gösterdiği dönem değişmedi. O dönemin seçili alanları yine temizlenir.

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
- Bağlantı değişikliği geçmişe yazılmamış olabilir. O zaman kod eski dönemin sahibini bilemez ve bugünkü sahibi kullanır.
- Kod sahibin bugünkü görünen adını kullanır. Sahibin adı sonradan değiştiyse eski adıyla başlayan değer sahibin sayılmaz.
- Silinen kişinin adı bugünkü sahibin adıyla başlıyorsa, sahibe geçmiş kayıttaki eski birleşik değer de korunur. Örneğin “Alpha for Design for Review” değeri “Alpha” adlı sahibin geçerli başlığı gibi okunur. Kod iki durumu ayıramaz. Kod bu durumda yaşayan çalışanın verisini korur.
- Bozuk bir “Version” kaydı silmeyi durdurursa yönetici o kaydı onarır. Sonra silme isteği yeniden gönderilir.
- Geri dönüş gerekirse ekip ucu kaldırır. Ekip silme adımını elle yürütür.
