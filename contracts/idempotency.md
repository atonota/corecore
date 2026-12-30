# İş anahtarı sözleşmesi ve uç listesi

Bu belge A ve B takımının ortak sözleşmesidir. Kaynak iş AJA-1749, üst iş AJA-1730'dur.

İş anahtarı bir isteğin kimliğidir. Aynı istek iki kez gelirse sunucu işi bir kez yapar. Kullanıcı tek sonuç görür.

İlgili gereksinimler G-125, SA-6, SA-8 ve SA-11'dir.

## Ne zaman geçerli

Bu sözleşme kalıcı etkisi olan her uç için geçerlidir. Örneğin plan satın alma, kredi yükleme, davet ve destek kaydı böyledir.

Şu durumlar bu sözleşmenin konusudur:

- Kullanıcı düğmeye iki kez basar.
- İkinci sekme aynı işi yeniden gönderir.
- İstek sunucuya ulaşmaz. İstemci isteği yeniden gönderir.
- Sunucu işi yapar ama yanıt yolda kaybolur.
- Eski bir yanıt yenisinden sonra gelir.
- Ödeme sağlayıcısı aynı bildirimi iki kez gönderir.

İş anahtarı dilden bağımsızdır. Arayüz dili değişse de anahtar aynı kalır.

## Eylem türleri

Uç listesindeki her uç şu yedi türden birini taşır.

| Tür | Anlamı | Tekrar edilirse |
| --- | --- | --- |
| okuma | Uç yalnız okur. | Bir şey değişmez. |
| yeni kayıt | Uç yeni bir kayıt açar. | İş anahtarı ikinci kaydı önler. |
| hedef durum | Uç kaydı belli bir duruma getirir. | Kayıt zaten o durumdaysa sonuç aynıdır. |
| artış | Uç bir sayıya ekler. Örneğin bakiyeye kredi ekler. | İş anahtarı ikinci eklemeyi önler. |
| sürümlü düzenleme | Uç var olan kaydın alanlarını değiştirir. | Sürüm koşulu eski bilgiyle yazmayı önler. |
| toplu işlem | Uç çok satırı tek istekte işler. | Her satırın ayrı anahtarı vardır. |
| uzun iş | Uç işi kuyruğa koyar ve hemen döner. | Aynı anahtar ikinci işi kuyruğa koymaz. |

## 1. Anahtarın adı ve biçimi

İstemci anahtarı `Idempotency-Key` başlığında gönderir.

Anahtar küçük harfli bir UUID 4 değeridir. UUID, rastgele üretilen 36 karakterlik bir kimliktir. Örneğin `3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b` bir anahtardır.

Anahtar gerektiren bir uca başlık gelmeyebilir. Bu durumda sunucu 400 kodu ve `IdempotencyKeyMissingError` hatası döner. Biçim yanlışsa da aynı hata döner.

İstemci anahtarı şu kurallarla üretir:

1. İstemci anahtarı kullanıcının ilk basışında üretir.
2. İstemci anahtarı tarayıcının kalıcı deposuna yazar. Depo adı `localStorage`'dır.
3. Depodaki ad kurumu, eylemi ve formu birlikte içerir. Örneğin `idempotency-key:<team>:plan-checkout:<plan>` bir addır.
4. İkinci sekme aynı adı okur. Böylece iki sekme aynı anahtarı gönderir.
5. İstemci ağ hatasında ve zaman aşımında aynı anahtarı yeniden gönderir.
6. İstemci kesin sonuç gelince anahtarı depodan siler.
7. İstemci anahtarın yanına üretim zamanını yazar.
8. Anahtar 23 saatten eskiyse istemci isteği kendiliğinden yeniden göndermez. Önce ilgili listeyi yeniden yükler. Kullanıcı sonucu orada görür.
9. İstek sürerken düğme kapalı kalır. Düğmede `Processing` yazar. Türkçesi "İşleniyor" olur.

Anahtarın içinde kişisel bilgi olmaz. Anahtar yalnız rastgele bir değerdir.

## 2. Anahtarın kapsamı

Anahtar üç şeyle birlikte geçerlidir: kurum, hesap ve uç.

- Press'te kurum, ekiptir. Sunucu ekibi `get_current_team()` ile alır. Bu çağrı `X-Press-Team` başlığını okur ve kullanıcının o ekibin üyesi olduğunu denetler.
- Müşteri sitesinde kurum, sitenin kendisidir. Anahtar tablosu o sitenin veritabanında durur.
- Sunucu istek gövdesindeki kurum bilgisini kapsam için kullanmaz.
- Hesap, isteği gönderen kullanıcıdır.
- Uç, çağrılan yöntemin tam adıdır. Örneğin `press_tr.api.billing.start_plan_checkout` bir uçtur.

Aynı anahtar başka bir kurumda başka bir anahtar sayılır. Sunucu başka kurumun sonucunu hiçbir zaman döndürmez. Örneğin kullanıcı kurum değiştirdi. Eski kurumun anahtarı yeni kurumda eski sonucu getirmez.

Sunucu yetkiyi her istekte yeniden denetler. Bu kural tekrar istekleri için de geçerlidir. Kullanıcının yetkisi gittiyse tekrar isteği 403 kodu alır. Sunucu eski sonucu göstermez.

## 3. Saklama süresi

Sunucu anahtar kaydını 24 saat saklar. Süre iş bittiği andan başlar.

Süresi dolan kaydı temizleme işi siler. Bu işi hiçbir zamanlanmış iş çalıştırmaz. “System Manager” rolündeki kişi işi elle başlatır (CC-P221). Kişi `platform_core.idempotency.api.purge_expired_keys` ucuna POST isteği gönderir. Uç silinen kayıt sayısını `removed` alanında döner. Bu rolü olmayan kişi 403 yanıtı alır. Ucun ayrıntısı `platform_core-idempotency.openapi.yaml` dosyasındadır.

Süresi dolan anahtar bilinmeyen anahtar sayılır. Bu yüzden ödeme uçları yalnız bu kayda güvenmez. Ödeme kaydında `idempotency_key` adlı bir sütun vardır. Bu sütun kurumla birlikte tekildir ve kalıcıdır. Ayrıntı 8. ve 9. bölümdedir.

Anahtar kaydında şu alanlar vardır:

- kurum, hesap ve uç,
- anahtar,
- istek gövdesinin özeti,
- durum: `processing` ya da `done`,
- kilit bitiş zamanı,
- yanıt kodu,
- sonuç kaydının türü ve adı,
- bitiş zamanı.

İstek gövdesinin özeti SHA-256 ile hesaplanır. Sunucu önce gövdeyi sıralı anahtarlarla JSON yapar. `cmd` ve `csrf_token` alanları özete girmez.

Anahtar kaydında yanıt gövdesi saklanmaz. Sunucu yanıtı sonuç kaydından yeniden üretir. Böylece kayıtta gizli bilgi ve kişisel veri birikmez.

Kurum, hesap, uç ve anahtar birlikte tekil dizindir. Veritabanı aynı dörtlüden ikinci satırı kabul etmez.

## 4. Aynı anahtar ve aynı içerik

Sunucu işi ikinci kez yapmaz. İlk isteğin sonucunu döner.

- Yanıt kodu ilk yanıtın kodudur.
- Yanıt aynı sonuç kaydını gösterir.
- Yanıtta `Idempotent-Replayed: true` başlığı vardır.
- Yeni kayıt açılmaz. Yeni tahsilat yapılmaz. Yeni bildirim gitmez.

İlk istek hata ile bitmiş olabilir. Bu durumda sunucu anahtar kaydını siler. Tekrar isteği işi baştan yapar. Ödeme uçlarında baştan yapmanın kuralı 8. bölümdedir.

## 5. Aynı anahtar ve başka içerik

Sunucu isteği reddeder. Yanıt kodu 422, hata adı `IdempotencyKeyReusedError` olur.

Bu hata istemci hatasıdır. Kullanıcı yanlış bir şey yapmamıştır. Arayüz bu durumda bir uyarı gösterir. Uyarının metni 13. bölümdedir.

İstemci bu hatadan sonra yeni bir anahtar üretir.

## 6. İlk istek sürerken gelen istek

Sunucu anahtar kaydını işten önce yazar ve hemen kalıcı yapar. Bu, kısa ve ayrı bir veritabanı işlemidir. Veritabanı işlemi, ya hepsi ya hiçbiri kaydedilen değişiklik grubudur.

Sunucu şu sırayla çalışır:

1. Sunucu anahtar kaydını `processing` durumuyla yazar. Kilit bitiş zamanı şimdiden 120 saniye sonradır.
2. Sunucu bu kaydı hemen kalıcı yapar (`frappe.db.commit()`).
3. Sunucu işi yapar.
4. Sunucu işin son yazımıyla aynı veritabanı işleminde kaydı `done` yapar. Sonuç kaydının adını da yazar.
5. İş hata verirse sunucu anahtar kaydını siler.

İkinci istek aynı tekil dizine yazmaya çalışır. Veritabanı `frappe.DuplicateEntryError` hatası verir. Sunucu bu hatadan sonra kaydı kilitleyerek yeniden okur (`for_update=True`). Böylece veritabanının eski görüntüsünü değil, son halini okur. Sonra şu kurallar geçerlidir:

1. Kayıt `done` ve özet aynıysa sunucu 4. bölümdeki gibi ilk sonucu döner.
2. Özet farklıysa sunucu 5. bölümdeki hatayı döner.
3. Kayıt `processing` ve kilit süresi dolmadıysa sunucu 409 kodu döner. Hata adı `IdempotencyInProgressError` olur. Yanıtta `Retry-After: 2` başlığı vardır.
4. Kayıt `processing` ve kilit süresi dolduysa ilk istek yarıda kalmıştır. Sunucu kaydı tek bir güncellemeyle devralır. Güncellemenin koşulu kilit süresinin dolmuş olmasıdır. Sonra işi baştan yapar.

Veritabanı kilit beklemesi zaman aşımına düşebilir. Kilitlenme de olabilir. Sunucu bu iki durumu da `IdempotencyInProgressError` hatasına çevirir. Bu çeviri kendiliğinden olmaz. Ortak katman bunu açıkça yapar.

İstemci 409 yanıtında 2 saniye bekler. Sonra aynı anahtarla yeniden sorar. Arayüz `Processing` yazısını göstermeye devam eder.

Bildirim ve e-posta yalnız iş kalıcı olunca gider. Sunucu bunun için `frappe.db.after_commit.add(...)` kullanır. Kuyruğa konan işler için `frappe.enqueue(..., enqueue_after_commit=True)` kullanılır. Böylece geri alınan bir iş bildirim göndermez.

## 7. Sürüm koşulu

Var olan bir kaydı değiştiren uç sürüm koşulu alır.

- Alanın adı `version`'dır. İstemci bu alanı istek gövdesinde gönderir.
- Değer, kaydın `modified` alanıdır. İstemci bu değeri kaydı okurken alır.
- Sunucu kaydı kilitler. Sonra `version` değerini kaydın şimdiki `modified` değeriyle karşılaştırır.
- Değerler farklıysa sunucu hiçbir şey değiştirmez. Yanıt kodu 409, hata adı `VersionConflictError` olur.

`VersionConflictError` yeni bir sınıftır. Ortak katman bu sınıfı tanımlar. Sınıf Frappe'nin `TimestampMismatchError` sınıfından türer. Sınıfın `http_status_code` değeri 409'dur.

Sınıf `platform_core/version_check.py` dosyasındadır. Aynı dosyada iki yardımcı vardır:

- `check_version` kilitli kaydın sürümünü denetler.
- `update_with_version` kaydı kilitler, yazma yetkisini ve sürümü denetler, sonra kaydeder.

Kabul edilen düzenlemenin yanıtında kaydın yeni sürümü vardır. Yanıtın alanları `name` ve `version` olur.

Ret yanıtında `conflict` adlı bir alan vardır. İstemci çakışmayı bu alanla gösterir. Alanın içinde şunlar vardır:

- `code` alanı hata adını taşır. Değeri `VersionConflictError` olur.
- `doctype` alanı kaydın türünü, `name` alanı kaydın adını taşır.
- `current_version` alanı kaydın son sürümünü taşır.

Yanıtta kaydın alanları yoktur. İstemci kaydın son halini okuma ucuyla yükler.


Kullanıcı şunu görür:

1. Arayüz bir uyarı gösterir. Uyarı, kaydın başkası tarafından değiştiğini söyler. Uyarının metni 13. bölümdedir.
2. Arayüz kaydın son halini yükler.
3. Arayüz kullanıcının yazdıklarını silmez. Kullanıcının yazdıkları formda kalır.
4. Kullanıcı farkı görür ve yeniden kaydeder.

Eski yanıt geç gelebilir. İstemci her yanıtta gelen `modified` değerine bakar. Ekrandaki değerden eski bir yanıtı ekrana yazmaz.

## 8. Sağlayıcı bildirimi: iyzico

Bu bölüm G-125 ve SA-6'ya dayanır. Testler yalnız sahte sunucu ya da iyzico sandbox ortamında koşar. Sandbox, gerçek para kullanmayan deneme ortamıdır.

iyzico üç kimlik kullanır.

| Kimlik | Kim üretir | Ne işe yarar |
| --- | --- | --- |
| `conversationId` | Bizim sunucumuz | Ödeme kaydımızın adıdır. Bir ödeme isteği bir kayıttır. |
| `token` | iyzico | Ödeme formunun kimliğidir. Bir ödeme kaydının bir `token` değeri olur. |
| `iyziReferenceCode` | iyzico | Bildirimin kimliğidir. Aynı bildirim aynı kodla gelir. |

Akış şöyledir:

1. Kullanıcı ödeme düğmesine basar. İstemci `Idempotency-Key` gönderir.
2. Sunucu bir "PTR Iyzico Payment Record" açar. Kaydın adı `conversationId` olur. Anahtar kaydın `idempotency_key` sütununa girer.
3. Sunucu ödeme kaydını iyzico'yu çağırmadan önce kalıcı yapar. Dış çağrı açık bir veritabanı işleminin içinde yapılmaz.
4. Sunucu iyzico'dan formu ister. Gelen `token` değerini aynı kayda yazar.
5. Aynı anahtarla ikinci istek gelebilir. Sunucu ödeme kaydını `idempotency_key` ile bulur. Yeni kayıt açmaz.
6. Kayıtta `token` varsa sunucu aynı formu döner.
7. Kayıtta `token` yoksa ilk çağrının yanıtı kaybolmuştur. Sunucu formu aynı `conversationId` ile yeniden ister.
   - iyzico'dan formu aynı anda yalnız bir istek ister. Bu isteğe "form hakkı" denir.
   - Sunucu form hakkını tek bir koşullu UPDATE komutuyla verir. Komut yalnız `token` boşsa ve hak süresi geçmişse çalışır.
   - Hakkı alamayan istek 409 kodu ve `CheckoutInProgressError` hatası alır. İstemci biraz sonra aynı anahtarla yeniden dener.
   - `token` değerini yalnız hakkı tutan istek yazar. Başka bir istek kayıtlı `token` değerini değiştiremez.
   - iyzico çağrısı hata verirse sunucu hakkı hemen bırakır. Yarıda kalan bir isteğin hakkı 60 saniye sonra biter.
8. iyzico bildirimi `billing.payment_notice` adresine gönderir. Bu ad `press_tr.api.billing.iyzico_webhook` ucunun açık adıdır (AJA-5545). Uç oturum istemez. Sunucu önce ham gövdenin imzasını denetler. İmza yanlışsa 401 kodu döner.
9. Sunucu bildirimi "PTR Iyzico Webhook Log" kaydına yazar. `iyziReferenceCode` bu kayıtta tekildir. Kayıtta `processed` adlı bir alan vardır.
10. Aynı `iyziReferenceCode` ikinci kez gelebilir. Kayıt `processed` ise sunucu 200 kodu döner ve işi yinelemez. Kayıt `processed` değilse sunucu işi yeniden dener.
11. Sunucu ödeme kaydını `token` ile bulur. `conversationId` uyuşmazsa bildirimi reddeder.
12. Sunucu ödemenin durumunu iyzico'dan kendisi sorar.
13. Sunucu ödeme kaydını kilitler. Kayıt zaten "SUCCESS" ise başka bir şey yapmaz.
14. Durum "SUCCESS" ise sunucu tek geçişi yapar. Krediyi ekler ve ödenmiş faturayı açar. Makbuz e-postasının kuyruk kaydını da aynı veritabanı işleminde yazar.
15. Sunucu `processed` alanını geçişle aynı veritabanı işleminde işaretler. Geçiş hata verirse bildirim işlenmemiş kalır.
16. Geçiş kaydedildikten sonra sunucu Press'in fatura işini kuyruğa ekler (CC-38). İşin adı `press.press.doctype.team.team.enqueue_finalize_unpaid_for_team` olur. Bu iş ekibin "Unpaid" durumdaki abonelik faturalarını kapatır. Yeni kredi borcu öder. Press sonra bir sonraki dönemin faturasını açar.
17. iyzico "FAILURE" derse sunucu ödeme kaydını "Failed" yapar. Kredi eklenmez ve fatura işi kuyruğa girmez. Abonelik ve ödenmiş dönemler değişmez.
18. Kullanıcı başarısız ödemeden sonra yeniden deneyebilir. İstemci yeni denemede yeni bir `Idempotency-Key` gönderir. Sunucu yeni bir ödeme kaydı açar. Başarısız kayıt ayrı kalır.

Kullanıcının dönüş adresi ve iyzico bildirimi aynı anda gelebilir. İkisi de aynı geçiş kodunu çağırır. Kayıt kilidi geçişi bir kez yaptırır.

Yanıt kaybolabilir ya da iş sonucu gelmeyebilir. Bu durumda mutabakat işi ödemeyi iyzico'dan sorar. Mutabakat, iki taraftaki kaydı karşılaştırıp eşitlemektir. Mutabakat da aynı geçiş kodunu kullanır.

Mutabakatı Sistem Yöneticisi elle başlatır (CC-P205). Zamanlanmış iş mutabakatı çalıştırmaz. İşlemin HTTP ucu `press_tr.api.billing.reconcile_payments` olur. İşlem şu adımları izler:

1. Sunucu "Pending" durumdaki ödeme kayıtlarını bulur. Kaydın formu olmalıdır. Kayıt verilen dakikadan eski olmalıdır. Varsayılan süre 30 dakikadır.
2. Sunucu her kaydı `settle_payment` ile iyzico'ya sorar. Geçiş bildirimdeki gibi bir kez olur.
3. Sunucu işlenmemiş bildirimleri okur. Bildirim bir ödemeyi anar ama başka bir form `token` değeri taşıyabilir. Sunucu bu formu iyzico'ya sorar.
4. iyzico bu formun da ödendiğini söylerse sunucu ikinci ödemeyi ayrı bir kayıtta tutar. Kaydın durumu "Review" olur. Kaydın `duplicate_of` alanı ilk ödeme kaydını gösterir. İkinci ödeme kredi ya da plan dönemi vermez.
5. Sunucu her Sistem Yöneticisine bir "Notification Log" uyarısı yazar. Sistem Yöneticisi ikinci ödemeyi iade eder.
6. Sunucu bir rapor döner. Raporda eşlenen, başarısız, bekleyen ve incelenecek kayıtlar ayrı listelerde yer alır.

Mutabakat ikinci kez çalışırsa hiçbir kaydı değiştirmez.

7. adımda iyzico ikinci bir form açabilir. Kullanıcı ilk formu hiç görmediği için iki ödeme beklenmez. Yine de aynı `conversationId` için ikinci başarılı ödeme gelebilir. Bu durumda sunucu ikinci ödemeyi geçişe almaz. Mutabakat ikinci ödemeyi "Review" durumuna alır. Sonra G-125'teki telafi çalışır. Telafi, iade ve destek kaydıdır.

Ödeme alınır ama kurulum başarısız olabilir. Bu durumda G-125'teki telafi adımları çalışır. Aynı uygulama için ikinci etkinleştirme reddedilir.

Ödeme bir plan için de yapılabilir (CC-17). Bu durumda şu kurallar geçerlidir:

1. Ödeme formu planı açan istekle açılır. Plan, iyzico sepetindeki tek üründür.
2. Yalnız internetten satılan ücretli plan ödenebilir. Kurumsal plan ve deneme planı ödenemez.
3. Aynı `Idempotency-Key` başka bir planla gelirse sunucu 422 kodu döner.
4. Sunucu iyzico yanıtındaki tutarı, para birimini, sepeti ve planı ödeme kaydıyla karşılaştırır.
5. Biri uyuşmazsa ödeme "Review" durumuna geçer. Takım plan dönemi almaz.
6. Hepsi uyarsa sunucu bir "PTR Subscription Period" kaydı yazar. Bu kayıt takımı, planı ve bir aylık dönemi tutar.
7. Sunucu bu kaydı ödemenin geçişiyle aynı veritabanı işleminde yazar. Plan ödemesi kredi eklemez.
8. Dönem kaydı her ödeme kaydı ve her iyzico `paymentId` için tekildir. Aynı ödeme ikinci dönem vermez.
9. Sunucu dönem kaydını yazınca takımın kullanım hakkını bu kayıttan yeniden okur (CC-P174). Hak, ödenen planı ve son ödenen günü göstermelidir.
10. Hak açılınca sunucu "Planınız etkin" e-postasını sıraya koyar. Bu e-posta haktan önce gitmez.
11. Hak açılamazsa sunucu bütün işlemi geri alır. Ödeme "Pending" durumunda açık kalır. Sunucu hatayı "Error Log" kaydına yazar. Sonra 503 kodu döner. Bildirim yeniden gelince sunucu geçişi yeniden dener.
12. Kiracı sitesi erişim kararını `press_tr.renewal.get_subscription_info` ucundan alır. Bugünü kapsayan ödenmiş dönem varsa uç planı ve son günü bu dönemden döner.

Takım sahibi ya da takım yöneticisi plan ödemesini `press_tr.api.billing.start_plan_checkout` ucuyla başlatır (CC-P173). Bu uç şu kurallara uyar:

1. Sunucu takımı oturumdan alır. İstek gövdesindeki takım bilgisini kullanmaz.
2. Sunucu fiyatı planın "Site Plan" kaydındaki `price_try` alanından alır. İstekteki tutarı kullanmaz.
3. Plan kaydı kapalıysa ya da fiyatı yoksa sunucu 422 kodu döner.
4. Aynı anahtarla gelen ikinci istek aynı formu alır. Sunucu ilk isteğin fiyatını korur. Plan fiyatı arada değişse de ikinci ödeme kaydı açılmaz.
5. Dönüş adresi panelin adresinde olmalıdır. Başka bir adres 422 kodu alır.
6. Kart bilgisini iyzico'nun kendi sayfası alır. Sunucu kart bilgisini almaz ve saklamaz.
7. İstek `market` ve `method` alanlarını taşır (CC-P290). Yöntem o pazarda açık olmalıdır.
8. Yöntem kapalıysa sunucu kayıt yazmaz. Sunucu 422 kodu döner. Yanıttaki `payment_error.code` değeri `PaymentMethodClosed` olur.
9. Pazar kapalıysa da sunucu 422 kodu döner. Bu durumda kod `PaymentMarketClosed` olur.
10. Eski panel iki alanı da göndermez. Bu durumda sunucu `TR` pazarını ve `card` yöntemini kullanır.
11. Her ödeme sağlayıcısı sözleşme metinlerinin onayını ister (CC-P214). Onay yoksa kayıt yazılmaz ve ödeme başlamaz.

Açık yöntemleri `press_tr/config/payment_methods.json` dosyası belirler. Her yöntem bir sağlayıcı adı taşır. Sağlayıcı ödemeyi başlatır ve ödemenin durumunu bildirir. İlk sağlayıcı iyzico'dur. `payment_providers` site ayarı bir sağlayıcı adına başka bir sınıf bağlayabilir. Örneğin deneme sitesi iyzico yerine sahte sağlayıcıyı kullanır. Sahte sağlayıcı yalnız `allow_tests` ayarı açık sitede çalışır.

Sağlayıcı başarılı ödemeyi bildirince sunucu sağlayıcıya ödemenin durumunu yeniden sorar. Sunucu kullanım hakkını bir kez yazar. Aynı bildirim ikinci kez gelirse ikinci dönem ve ikinci e-posta oluşmaz.

Türkiye dışındaki pazarlarda ödemeyi Paddle alır (CC-P357). Paddle kayıtlı satıcıdır. Kayıtlı satıcı, vergiyi hesaplayan, ödeyen ve faturayı kesen şirkettir. Türkiye'de iyzico, Rusya'da YooKassa kalır. Kurallar şunlardır:

1. `payment_methods.json` dosyasındaki `other_markets` listesi, adı yazılmayan her iki harfli ülke kodunda geçerlidir. Bu listede Paddle'ın `card` yöntemi vardır.
   `RU` pazarı YooKassa'nındır. YooKassa sağlayıcısı henüz hazır değildir. Bu yüzden `RU` listesi boştur ve pazar `PaymentMarketClosed` yanıtı alır.
2. Pazarı ekibin ülkesi belirler. İstekteki pazar ekibin ülke kodundan farklıysa sunucu 422 kodu döner. Yanıttaki kod `PaymentMarketMismatch` olur. Ülkesi kayıtlı olmayan ekip yalnız `TR` pazarında öder.
3. Sunucu Paddle ödemesinde planın ABD doları fiyatını kullanır. Fiyatı vergisiz gönderir.
4. Paddle alıcının ülkesine göre KDV, GST ya da ABD satış vergisini ekler. Sunucu kendi vergi hesabını yapmaz ve fatura yazmaz.
5. Sunucu ödeme kaydını Paddle'a sormadan önce yazar. Kayıttaki sağlayıcı adı `paddle` olur.
6. Aynı anahtarla gelen ikinci istek aynı Paddle sayfasını alır. Paddle'a ikinci istek gitmez.
7. Kart bilgisini Paddle'ın kendi ödeme sayfası alır. Sunucu kart bilgisini almaz ve saklamaz.
8. Paddle bildirimi `billing.paddle_notice` adresine gönderir. Bu ad `press_tr.api.billing.paddle_webhook` ucunun açık adıdır.
9. Sunucu önce `Paddle-Signature` başlığını denetler. İmza yanlışsa ya da 300 saniyeden eskiyse 401 kodu döner.
10. Bildirim başka bir ödemeyi anıyorsa sunucu 422 kodu döner.
11. Sunucu işlemin durumunu Paddle'a kendisi sorar. Kullanım hakkını CC-P174 kuralıyla açar.
12. Ödeme bitmişse aynı bildirim yeniden işlenmez. İkinci dönem ve ikinci e-posta oluşmaz.
13. Paddle sayfasında indirim kodu kullanılırsa tutar plan fiyatını tutmaz. Bu durumda ödeme "Review" durumuna geçer ve plan açılmaz.
14. Paddle ücreti ya da günün kuru bilinmiyorsa sunucu bu alanları boş değerle yazmaz. Plan yine açılır. Eksik alan ayrıca hata kaydına yazılır.

Takım sahibi ya da takım yöneticisi bir pazarın açık yöntemlerini `press_tr.api.billing.list_payment_methods` ucuyla okur. Bu uç bir şey değiştirmez.

Takım sahibi ya da takım yöneticisi ödemenin son durumunu `press_tr.api.billing.get_checkout_status` ucuyla okur. Bu uç bir şey değiştirmez. Başka bir takımın ödemesi bilinmeyen ödeme gibi 404 kodu alır.

Ödeme formu varsayılan olarak kart saklama seçeneğiyle açılır (CC-P206). Müşteri kartı saklamayı seçip ödemeyi tamamladığında sunucu `cardUserKey` ve `cardToken` değerlerini `PTR Iyzico Stored Card` kaydına yazar ve takımın `payment_mode` alanını `Card` yapar. Kart numarası ve güvenlik kodu hiçbir zaman alınmaz ve saklanmaz. Takım sahibi ya da takım yöneticisi saklı kartları `press_tr.api.billing.list_stored_cards` ile listeler ve `press_tr.api.billing.delete_stored_card` ile hem iyzico'dan hem yerel kayıttan kaldırır.

Ödeme formu kartın taksit seçeneklerini gösterir (CC-P209). Takım sahibi ya da takım yöneticisi `press_tr.api.billing.get_installment_options` ucunu çağırır. İstek planı ve kartın ilk altı hanesini taşır. Sunucu kart numarasının tamamını reddeder. Sunucu tutarı istemciden almaz. Tutar `Site Plan` kaydından gelir. Yanıtta her taksit sayısı için toplam tutar ve aylık tutar vardır. iyzico hata verirse sunucu yalnız tek çekim seçeneğini döndürür. Sunucu hatayı “Error Log” kaydına yazar. Bu uç kayıt değiştirmez.

SA-11 gereği fatura alanları geçişte bir kez yazılır. Bu alanlar `transaction_amount`, `transaction_net`, `transaction_fee`, `exchange_rate` ve `amount_paid` alanlarıdır. Tekrar bildirimi bu alanları yeniden yazmaz.

## 9. Banka havalesi

Bu bölüm SA-8'e dayanır.

Operatör havaleyi `press_tr.api.ops.record_bank_transfer` ile kaydeder. Bu uçta tekillik anahtarı banka referansıdır.

- Uç bu iş için `bank_account` alanını da alır. Bu alan paranın geldiği banka hesabımızdır. SA-8'deki imzaya bu alan eklenir.
- Sunucu referansın baştaki ve sondaki boşluğunu siler. Harfleri büyük harfe çevirir.
- Banka hesabı ve referans birlikte tekildir. Tekil dizin veritabanında durur. İki ayrı banka aynı referansı üretebilir. Bu yüzden referans tek başına tekil değildir.
- Aynı hesap ve referans tekrar gelebilir. Kurum, tutar ve para birimi aynıysa sunucu ilk kaydı döner. Bakiye ikinci kez artmaz.
- Bu üç bilgiden biri farklı olabilir. Bu durumda sunucu 422 kodu ve `BankReferenceConflictError` hatası döner.
- Operatör bu hatada dekontu yeniden inceler.

Bu uçta `Idempotency-Key` başlığı ayrıca gerekmez. Banka referansı bu işi görür.

### Fatura iadesi

Bu bölüm CC-P204, G-19, G-20 ve SA-23 kalemlerine dayanır.

Operatör ödenmiş faturayı `press_tr.api.ops.refund_invoice` ile iade eder. Operatör, “Press Ops Billing” rolü olan kayıtlı kişidir.

1. Operatör isteği `Idempotency-Key` başlığıyla gönderir.
2. Sunucu fatura için “SUCCESS” durumundaki iyzico ödemesini bulur.
3. Sunucu iyzico'dan ödenen kalemin `paymentTransactionId` değerini alır.
4. Sunucu bir “PTR Iyzico Refund” kaydı açar. Kaydın durumu “Pending” olur. Kayıt iyzico çağrısından önce kalıcı yapılır.
5. Sunucu iyzico'ya bir iade isteği gönderir. İstekte `paymentTransactionId` ve tutar bulunur.
6. iyzico iadeyi onaylarsa sunucu faturayı “Refunded” yapar. Sunucu eksi tutarlı bir bakiye hareketi de yazar. Bu iki yazma aynı veritabanı işlemindedir.
7. iyzico iadeyi reddederse kayıt “Failed” olur. Fatura ve bakiye değişmez. Hata “Error Log” kaydına yazılır.

İade tam ya da kısmi olabilir. Tutar boş gelirse sunucu ödenen tutarın kalanını iade eder. Onaylanan ve süren iadelerin toplamı ödenen tutarı aşamaz.

Aynı anahtar ikinci kez gelirse sunucu iyzico'ya yeni istek göndermez. Sonuç şöyledir:

- İlk iade onaylandıysa sunucu ilk sonucu döner.
- İlk iade sürüyorsa sunucu 409 kodu ve `IdempotencyInProgressError` hatası döner.
- İlk iade reddedildiyse sunucu `RefundDeclinedError` hatasını yeniden döner. Operatör yeni denemede yeni anahtar üretir.
- Anahtar başka fatura ya da başka tutarla gelirse sunucu 422 kodu ve `IdempotencyKeyReusedError` hatası döner.

iyzico yanıtı kaybolabilir. Bu durumda kayıt “Pending” kalır ve hata “Error Log” kaydına yazılır. Operatör iyzico panelinden sonucu denetler. Sunucu aynı iade için ikinci istek göndermez.

### Stopaj belgesiyle fatura kapatma

Bu bölüm CC-P328 kalemine dayanır.

Bazı müşteriler faturadan vergi keser. Bu kesintiye stopaj denir. Müşteri eksik tutarı havaleyle öder. Kalan tutar için stopaj belgesi gönderir.

1. Operatör önce havaleyi `press_tr.api.ops.record_bank_transfer` ile kaydeder.
2. Operatör sonra `press_tr.api.ops.settle_withholding` ucunu çağırır. Aynı iş `bench settle-withholding` komutuyla da yapılır.
3. Sunucu banka açıklamasından takımın ödenmemiş faturasını bulur. Büyük ve küçük harf, boşluk ve Türkçe harf farkı eşleşmeyi bozmaz.
4. Havale tutarı ile belge tutarının toplamı fatura tutarına eşit olmalıdır. Toplam tutmazsa sunucu isteği reddeder. Yanıt farkı yazar.
5. Sunucu belge numarasını, tutarını ve dosyasını “PTR Withholding Certificate” kaydına yazar.
6. Sunucu havale kredisini eksi tutarlı bir bakiye hareketiyle faturaya kullanır. Sonra faturayı “Paid” yapar.

İş anahtarı havale kaydıdır. Bir havale tek faturayı kapatır. Aynı istek ikinci kez gelirse sunucu ilk sonucu döner. Başka bilgiyle gelirse sunucu 422 kodu ve `WithholdingConflictError` hatası döner. Stopaj oranını mali müşavir belirler. Sunucu oranı denetlemez.

## 10. Uç listesi

Tablodaki sütunların anlamı şöyledir:

- "Tür" sütunu yedi türden birini yazar.
- "Ödeme" sütunu ucun para hareketi yapıp yapmadığını yazar.
- "İş anahtarı" sütunu tekillik anahtarının gerekip gerekmediğini yazar. Sağlayıcı ve banka uçlarında anahtar 8. ve 9. bölümdeki kimliktir.
- "Sürüm koşulu" sütunu `version` alanının gerekip gerekmediğini yazar.
- "Durum" sütunu ucun depoda olup olmadığını yazar. "var" uç bugün çalışan kodda vardır demektir. Bu kod Press ya da bizim uygulamalarımız olabilir. "planlanan" uç henüz yazılmadı demektir.

Planlanan uçların adları öneridir. Uygulayan ekip adı değiştirirse bu tabloyu da aynı commit'te değiştirir.

| Kullanıcı işi | Uç | Tür | Ödeme | İş anahtarı | Sürüm koşulu | Durum |
| --- | --- | --- | --- | --- | --- | --- |
| Plan satın alma: planları görme | `press.api.site.get_plans` | okuma | hayır | gerekmez | gerekmez | var |
| Plan satın alma: ödemeyi başlatma | `press_tr.api.billing.start_plan_checkout` | yeni kayıt | evet | gerekir | gerekmez | var |
| Plan satın alma: ödeme durumunu görme | `press_tr.api.billing.get_checkout_status` | okuma | hayır | gerekmez | gerekmez | var |
| Plan satın alma: saklı kartları görme | `press_tr.api.billing.list_stored_cards` | okuma | hayır | gerekmez | gerekmez | var |
| Plan satın alma: saklı kartı silme | `press_tr.api.billing.delete_stored_card` | hedef durum | hayır | gerekmez | gerekmez | var |
| Destek: açık istekleri görme | `press_tr.api.support_requests.list_open_requests` | okuma | hayır | gerekmez | gerekmez | var |
| Panel: hizmet duyurularını görme | `press_tr.api.announcements.list_service_announcements` | okuma | hayır | gerekmez | gerekmez | var |
| Yönetim: müşteri arama | `press_tr.api.ops.search_customers` | okuma | hayır | gerekmez | gerekmez | var |
| Yönetim: müşteri özeti | `press_tr.api.ops.customer_overview` | okuma | hayır | gerekmez | gerekmez | var |
| Yönetim: müşteri bakiyesi ve açık faturalar | `press_tr.api.ops.customer_billing` | okuma | hayır | gerekmez | gerekmez | var |
| Yönetim: bekleyen banka transferleri | `press_tr.api.ops.list_pending_transfers` | okuma | hayır | gerekmez | gerekmez | var |
| Plan satın alma: taksit seçeneklerini görme | `press_tr.api.billing.get_installment_options` | okuma | hayır | gerekmez | gerekmez | var |
| Plan satın alma: ödeme yöntemlerini görme | `press_tr.api.billing.list_payment_methods` | okuma | hayır | gerekmez | gerekmez | var |
| Plan satın alma: kurulumu yeniden deneme | `press_tr.api.billing.retry_installation` | uzun iş | hayır | gerekir | gerekmez | planlanan |
| Plan satın alma: planı değiştirme | `press.api.site.change_plan` | hedef durum | hayır | gerekmez | gerekmez | var |
| Kredi yükleme: kartla yükleme | `press_tr.api.billing.create_iyzico_checkout_form` | yeni kayıt | evet | gerekir | gerekmez | planlanan |
| Kredi yükleme: panelden ödeme başlatma | `platform_core.api.billing.start_payment` | yeni kayıt | evet | gerekir | gerekmez | var |
| Kredi yükleme: iyzico bildirimi | `press_tr.api.billing.iyzico_webhook` | hedef durum | evet | gerekir | gerekmez | var |
| Plan satın alma: Paddle bildirimi | `press_tr.api.billing.paddle_webhook` | hedef durum | evet | gerekir | gerekmez | var |
| Kredi yükleme: havale kaydı | `press_tr.api.ops.record_bank_transfer` | artış | evet | gerekir | gerekmez | var |
| Ödenmiş fatura: operasyon sitesinde belge açma | `press_tr_finance.api.invoice.create_fc_invoice` | yeni kayıt | hayır | gerekir | gerekmez | var |
| Fatura iadesi: operatör iadesi | `press_tr.api.ops.refund_invoice` | yeni kayıt | evet | gerekir | gerekmez | var |
| Stopaj: belgeyle fatura kapatma | `press_tr.api.ops.settle_withholding` | hedef durum | evet | gerekir | gerekmez | var |
| Şirket sitesi: siteyi kurma | `press_tr.api.site_setup.request_company_site` | yeni kayıt | hayır | gerekir | gerekmez | var |
| Şirket sitesi: kurulum adımlarını görme | `press_tr.api.site_setup.company_site_progress` | okuma | hayır | gerekmez | gerekmez | var |
| Kullanıcı daveti: davet gönderme | `press_tr.api.team.invite` | yeni kayıt | hayır | gerekir | gerekmez | planlanan |
| Kullanıcı daveti: daveti geri alma | `press_tr.api.team.cancel_invitation` | hedef durum | hayır | gerekmez | gerekmez | planlanan |
| Kullanıcı daveti: üyeyi çıkarma | `press_tr.api.identity.remove_team_member` | hedef durum | hayır | gerekmez | gerekmez | var |
| Kurum kapanışı: erişimi durdurma | `press_tr.api.identity.close_organization` | hedef durum | hayır | gerekmez | gerekmez | var |
| Destek kaydı: kayıt açma | `platform_core.api.support.create_ticket` | yeni kayıt | hayır | gerekir | gerekmez | var |
| Destek kaydı: yanıt yazma | `platform_core.api.support.add_reply` | yeni kayıt | hayır | gerekir | gerekmez | var |
| Destek kaydı: dosya parçası yükleme | `platform_core.api.support.upload_attachment_chunk` | yeni kayıt | hayır | gerekir | gerekmez | var |
| Destek kaydı: kaydı düzenleme | `platform_core.api.support.update_ticket` | sürümlü düzenleme | hayır | gerekmez | gerekir | var |
| Destek kaydı: kayıtları görme | `platform_core.api.support.list_tickets` | okuma | hayır | gerekmez | gerekmez | var |
| Toplu işlem: satırları içe alma | `platform_core.api.bulk.start_import` | toplu işlem | hayır | gerekir | gerekmez | var |
| Toplu işlem: hatalı satırları yeniden deneme | `platform_core.api.bulk.retry_failed_rows` | toplu işlem | hayır | gerekir | gerekmez | var |

Press `create-fc-invoice` adını çağırır. Operasyon sitesi bu adı `press_tr_finance.api.invoice.create_fc_invoice` işlevine bağlar. Bu uçta iş anahtarı Press fatura adıdır. Ayrıntı `contracts/press_tr_finance-events.md` belgesindedir.

İzin uçları hedef durum türündedir. Yine de sürüm koşulu alırlar. Kullanıcı eski bilgiyle karar vermemelidir.

`platform_core.api.billing.start_payment` ucu ortak iş anahtarı katmanını kullanır (CC-P359). Uç bir ödeme niyeti açar. Ödeme niyeti, kart formuna verilen bekleyen ödemedir. Sonuç kaydı "PLT Payment Start" kaydıdır. Kayıt, kart formunun gizli anahtarını şifreli bir parola alanında tutar. Tekrar gelen istek yeni ödeme niyeti açmaz. Sunucu ilk yanıtı bu kayıttan yeniden üretir. Kaydı yalnız onu açan kullanıcı okur.

## 11. Toplu işlem ve dosya parçası

Toplu işlemde her satırın kendi anahtarı vardır. Satır anahtarı, işin anahtarı ile satır numarasından oluşur.

Örnek şöyledir. 100 satırlık bir işte 3 satır hata verdi. Sunucu 97 satırın sonucunu saklar. Yeniden deneme yalnız 3 hatalı satırı işler. 97 sonuç değişmez.

Bir dosyanın satırları içe alınırken satır anahtarı dosyadan türer. Anahtar `<dosya anahtarı>:<satır numarası>` biçimindedir. Satır numarası 1'den başlar ve dosyadaki sırayı izler. Örneğin `notlar.csv:2` ikinci satırın anahtarıdır. Bu işi `platform_core.idempotency.file_import` modülündeki `FileRowImport` sınıfı yapar.

Sunucu her satırın sonucunu oluşan kayıtla birlikte saklar. İş yarıda kesilirse biten satırların sonucu kalır. Sunucu kesintide işin kilidini bırakır. İstemci aynı anahtarla yeniden gönderince sunucu yalnız eksik satırları işler. Örneğin 3 satırlık iş 1. satırdan sonra kesildi. Yeniden denemede sunucu 2. ve 3. satırı işler. Toplam 3 kayıt oluşur.

Biten dosya aynı anahtarla yeniden gelirse sunucu yeni kayıt açmaz. Yanıt ilk sonuçları gösterir.

Dosya parçasında anahtar üç bilgiden oluşur: dosyanın anahtarı, parçanın sırası ve parçanın SHA-256 özeti. Aynı parça iki kez gelirse sunucu bir kez yazar. Parçalar birleşince tek bir ek oluşur.

Toplu işler işlem yerlerini şirkete göre paylaşır (CC-23). İşlem yeri, aynı anda çalışan bir arka plan işidir. Varsayılan olarak iki işlem yeri vardır. Her şirket aynı anda en çok bir yer kullanır. Site ayarı `bulk_job_slots` yer sayısını değiştirir. Site ayarı `bulk_job_company_limit` şirket sınırını değiştirir.

Kuyruk işleri geliş sırasıyla tutar. Bir yer boşalınca sınırı dolmamış şirketin en eski işi başlar. Örneğin A şirketi sınırdadır. B şirketinin işi boş yerde hemen başlar. A şirketinin ikinci işi sırada bekler. A şirketinin ilk işi bitince ikinci iş başlar.

## 12. Uzun iş

Uzun iş ucu işi kuyruğa koyar. Sunucu 202 kodu ve işin adını döner.

İşin adı anahtardan türer. Sunucu adı kurum, hesap, uç ve anahtardan SHA-256 ile üretir. Ad anahtar kaydına da yazılır.

Sunucu `frappe.enqueue` çağrısında `job_id` ve `deduplicate=True` kullanır. Bu ayar yalnız iş kuyrukta beklerken ya da çalışırken ikinci işi önler. İş bittikten sonra aynı ad yeniden kuyruğa girebilir. Bu yüzden asıl koruma anahtar kaydıdır.

Tekrar isteğinde sunucu 202 yanıtını anahtar kaydından üretir. `frappe.enqueue` çağrısının dönüş değerine bakmaz. Bu çağrı işi atladığında `None` döner.

İstemci işin durumunu bir okuma ucuyla sorar.

## 13. Hata özeti

Kullanıcıya görünen metnin kaynağı İngilizcedir. Türkçesi çeviri dosyasına girer.

| Durum | Kod | Hata adı | Kaynak metin | Türkçesi |
| --- | --- | --- | --- | --- |
| Anahtar yok ya da biçimi yanlış | 400 | `IdempotencyKeyMissingError` | `Something went wrong. Reload the page.` | "Bir sorun oldu. Sayfayı yenileyin." |
| Aynı anahtar, aynı içerik | ilk kod | yok | İlk sonuç gösterilir. | İlk sonuç gösterilir. |
| Aynı anahtar, başka içerik | 422 | `IdempotencyKeyReusedError` | `This action was sent with different details. Reload the page and try again.` | "Bu işlem başka bilgilerle gönderilmiş. Sayfayı yenileyin ve yeniden deneyin." |
| İlk istek sürüyor | 409 | `IdempotencyInProgressError` | `Processing` | "İşleniyor" |
| Kayıt başkası tarafından değişti | 409 | `VersionConflictError` | `This record changed after you opened it.` | "Bu kayıt siz açtıktan sonra değişti." |
| Banka referansı başka işte kullanıldı | 422 | `BankReferenceConflictError` | `This bank reference is already used.` | "Bu banka referansı zaten kullanılmış." |
| iyzico iadeyi reddetti | 422 | `RefundDeclinedError` | `iyzico declined the refund.` | "iyzico iadeyi reddetti." |
| İade ödenen tutarı aşıyor | 422 | `RefundExceedsPaidError` | `The refund cannot be larger than the paid amount that is left.` | "İade, ödenen tutarın kalanından büyük olamaz." |
| Havale ve stopaj toplamı faturayı tutmuyor | 422 | `WithholdingTotalMismatchError` | `The transfer and the certificate do not add up to the invoice amount. Difference: {0} {1}.` | "Havale ve belge fatura tutarını tutmuyor. Fark: {0} {1}." |
| Banka açıklaması tek faturayı göstermiyor | 422 | `InvoiceReferenceNotFoundError` | `The bank description does not name one unpaid invoice of this team.` | "Banka açıklaması bu takımın tek bir ödenmemiş faturasını göstermiyor." |
| Havale ya da belge zaten kullanıldı | 422 | `WithholdingConflictError` | `This transfer, invoice or certificate number is already settled.` | "Bu havale, fatura ya da belge numarası zaten kullanıldı." |

Bu uçlar `/api/method/` yoluyla çağrılır. İstemci hatayı yanıttaki `exc_type` alanından tanır. Frappe bu alanı bu yolun hata yanıtına koyar. `/api/v2/` yolunda alanın adı `errors[].type` olur. Bir uç `/api/v2/` yoluna geçerse istemci o alanı okur.

## 14. Kanıt

Testler şu sayıları ve durumu denetler:

- Açılan kayıt sayısı. Örneğin iki basışta tek sipariş açılır.
- Tahsilat sayısı. Örneğin iki bildirimde tek tahsilat olur.
- Gönderilen bildirim sayısı. Örneğin iki davet isteğinde tek e-posta gider.
- İşin son durumu. Örneğin ödeme kaydı "SUCCESS" olur ve kurulum "etkin" olur.

Bu belgeyi `contracts/tests/test_idempotency_contract.py` testi denetler. Test uç tablosunun kurallarını da denetler.
