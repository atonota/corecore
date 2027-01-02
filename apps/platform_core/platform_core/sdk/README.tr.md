# Modül ve alan sözleşmeleri

Bu belge SDK belgesinin Türkçe kopyasıdır. Asıl metin İngiliz İngilizcesiyle (`en-GB`) yazılan [README.md](README.md) dosyasıdır. İlk modülünüz için İngilizce [GETTING_STARTED.md](GETTING_STARTED.md) rehberini izleyin. Başlıklar iki dosyada aynı sırada durur. Denetim için `python -m platform_core.sdk.doc_headings` komutunu çalıştırın.

Corecore, Frappe içinde tek süreçte çalışabilen modüllerden oluşur. Her modül kendi verisinin ve işlemlerinin sahibidir. Modüller arası çağrılar açıkça tanımlanmış işlemler üzerinden geçer. Bir modül başka bir uygulamanın kayıtlarını doğrudan değiştirmez.

<!-- section: enable-module -->
## Modülü açıp kapatma

Kurulu örnek uygulamanın hooks.py dosyası aşağıdaki bildirimi sağlayabilir.

```python
sdk_modules = [{"name": "notes", "version": "1.0.0", "actions": ["list"]}]
```

Site yapılandırmasındaki `sdk_enabled_apps` listesine uygulamanın teknik adı eklenir. Her istekte sunucu `Registry.current()` ile yalnız o site için kayıtları toplar. `catalog()` kurulu ve açık modülleri sıralar. Sürüm üç sayıyla yazılır. Sürümsüz ve tekrarlı kayıtlar reddedilir. `resolve("demo.notes", "list", permitted)` çağrısına kullanıcının yetkisini sınayan bir sunucu fonksiyonu verilir. Dönen değer yalnızca işlem tanımıdır. İşlemi uygulayan kod ayrıca belge izinlerini denetler. Uygulamayı listeden çıkarmak bir sonraki istekte kaydını kapatır, verisini silmez.

<!-- section: capability-provider -->
## Yetenek için sağlayıcı seçimi

Bir özellik bazen başka bir uygulamanın işlemine ihtiyaç duyar. Bu işlemi sunan uygulamaya sağlayıcı denir. Sağlayıcı kendini yeni bir kayıtla bildirmez. Var olan `sdk_modules` bildirimi yeterlidir. Bildirimde modülün sürümü ve sunduğu işlemler yazar.

Özellik sağlayıcıyı şöyle ister:

```python
from platform_core.sdk.capabilities import provider_for

choice = provider_for("sign_document", ">=1.2.0,<2.0.0")
```

Sunucu yalnız `Registry.current()` kayıtlarına bakar. Bu yüzden yalnız kurulu ve sitede açık uygulamalar sayılır. Sağlayıcı işlemi sunmalı ve sürümü aralığa uymalıdır. Aralık virgülle ayrılmış koşullardan oluşur. Koşullar `>=`, `>`, `<=`, `<`, `==` ve `!=` ile yazılır. Boş ya da geçersiz aralık `ValueError` hatası verir.

Uyan tek sağlayıcı varsa o seçilir. Birden çok sağlayıcı uyarsa şirketin site ayarı karar verir:

```json
"sdk_providers": {"sign_document": "acme_sign.signer"}
```

Sağlayıcı seçilemezse özellik kapalı kalır. Sonuçta `available` değeri `false` olur. `reason` alanı nedeni verir:

- `no_provider`: işlemi sunan açık bir modül yok.
- `no_compatible_version`: işlemi sunan modül var, ama sürümü aralığa uymuyor.
- `provider_not_chosen`: birden çok sağlayıcı uyuyor ve site ayarı yok.
- `chosen_provider_unavailable`: site ayarındaki sağlayıcı kapalı ya da uymuyor.

Sunucu başka bir sağlayıcıya sessizce geçmez. `choice.require()` kapalı özellikte `ProviderUnavailableError` hatası verir. Seçim yalnız modülü bulur. İşlemi çalıştırmadan önce `Registry.check_permission(choice.module, işlem)` kullanıcının iznini yine denetler. Çekirdek hiçbir sağlayıcı uygulamasına bağlı değildir.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_p664` çalıştırın.

<!-- section: required-capabilities -->
### Modülün zorunlu yetenekleri

Modül, onsuz çalışamadığı işlemleri `app_module_required_capabilities` kancasına yazar:

```python
app_module_required_capabilities = {"sign_document": ">=1.2.0,<2.0.0"}
```

Site modülü açmadan önce her işlem için `provider_for` ile sağlayıcı seçer. Seçilemeyen işlem varsa modül kapalı kalır. Yanıt 422 ve `ModuleCapabilityError` olur. `module_capability_error.missing` eksik yeteneklerin adını verir. Kancası olmayan modül sağlayıcı olmadan açılır. İsteğe bağlı yetenek bu kancaya yazılmaz. Frappe `required_apps` yalnız kurulum gereksinimidir.

Test için `python3.14 -B -m unittest platform_core.tests.test_mod_04` çalıştırın.

<!-- section: sdk-version -->
## SDK sürümü ve modülün istediği aralık

SDK'nın kendi sürüm numarası vardır. Numara `platform_core.sdk.SDK_VERSION` sabitinde durur. Bugünkü sürüm `1.0.0` değeridir. Eski modülü bozabilecek bir değişiklik ana sayıyı artırır.

Modül, desteklediği SDK aralığını kendi `pyproject.toml` dosyasına yazar:

```toml
[tool.platform_core]
sdk = ">=1.0.0,<2.0.0"
```

Kurulum, `before_app_install` kancasında bu aralığı denetler. Denetim Frappe sürüm denetiminden hemen sonra çalışır. Frappe bu kancayı modül kayıtlarını eklemeden ve DocType eşitlemesinden önce çağırır. Aralık bu SDK sürümünü kapsamıyorsa kurulum `IncompatibleSdkError` hatasıyla durur. Siteye modül kaydı yazılmaz. Geçersiz ya da boş aralık da reddedilir.

<!-- section: legacy-range -->
### Aralık yazmayan eski modül için geçiş kuralı

- `[tool.platform_core]` tablosu ya da `sdk` anahtarı olmayan modül `>=1.0.0,<2.0.0` aralığını istemiş sayılır.
- Bu modül SDK 1 sürümlerinde kurulmaya devam eder.
- SDK 2.0.0 çıkınca aralık yazmayan modül kurulmaz.
- Eski modülün sahibi SDK 2'den önce aralığı `pyproject.toml` dosyasına yazmalıdır.
- `frappe` ve `platform_core` uygulamaları bu denetimden geçmez.

<!-- section: module-actions -->
## Modülün açık işlemleri

Modül, işlemlerini bir sınıfta toplar. Sınıf `platform_core.sdk.Module` sınıfından türer. Dışarı açılan işlemler sınıfın `actions` listesinde yazılır. Örnek:

```python
class Notes(Module):
	actions = ("list_notes",)

	def permitted(self, action):
		return frappe.has_permission("Note", "read")

	def list_notes(self):
		return frappe.get_list("Note", fields=["name"])
```

Kanca kaydı sınıfın yolunu `module_class` anahtarında taşır. Örnek: `{"name": "notes", "version": "1.0.0", "actions": ["list_notes"], "module_class": "demo.notes.Notes"}`. Sınıf yolu uygulamanın kendi adıyla başlamalıdır.

Oturum açmış kullanıcı `platform_core.api.app_modules.call_action` ucunu POST ile çağırır. Gövde `{"module": "demo.notes", "action": "list_notes"}` biçimindedir. Sunucu işlemi yalnız iki koşulda çalıştırır. Birinci koşul: işlem hem kanca kaydında hem sınıfın `actions` listesinde olmalıdır. İkinci koşul: sınıfın `permitted` yöntemi izin vermelidir. Varsayılan `permitted` cevabı rettir.

Alt çizgiyle başlayan yöntemler hiç çağrılmaz. Listede olmayan yöntemler ve temel sınıfın yöntemleri de çağrılmaz. Örneğin `clear` yöntemi listede yoksa çağrı 403 hatası alır.

<!-- section: module-check -->
## Modülü tek komutla sınama

Modülünüzü PR açmadan önce şu komutla sınayın: `python -m platform_core.sdk.module_check <uygulama>`.
Komut bildirimi, sürümü, izni, şirket ayrımını, kapatmayı ve çeviriyi denetler.
Her hata ne yapmanız gerektiğini tek cümleyle söyler. Hata varsa komut 1 koduyla biter.
Modül sınıfı test bağlamını `for_check(context)` sınıf yöntemiyle alır.
Bağlam `has_permission(action)`, `company` ve iki şirketin kayıtlarını veren `records()` sunar.
Argüman isteyen işlem için `check_arguments` sözlüğünü yazın.
Komut çalışırken dış ağ kapalıdır. Gerçek sağlayıcılar çağrılmaz ve raporda `not_run` görünür.
Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_p414` çalıştırın.

<!-- section: field-suggestion -->
## Alan önerisi

`schema(doc)` sunucuda okunmuş belge için alanları sınıflandırır. Açıkça izin verilen alanlar site yapılandırmasında örneğin `"sdk_ai_fields": {"Example": ["title"]}` ile tanımlanır. Gizli, kişisel veya yasaklı alanlar şemaya girmez. Diğer alanların varsayılanı elle giriştir. Tanımda alan değerleri yoktur.

`preview(doc, {"field": "title", "text": "İstanbul"}, expected_version)` yalnızca metin önerir. Arayüz sonucu düz metin olarak gösterir. Kullanıcı değişikliği seçerse mevcut öneri ve onay akışı belgeyi tekrar okumalı, yetkiyi, sürümü ve alan kısıtlarını yeniden doğrulamalıdır. Bu kod model çağrısı yapmaz, kayıt yazmaz ve dışarıya yeni bir uç açmaz.

<!-- section: child-table-cell -->
## Alt tablo hücresine öneri

`suggest_cell_reference(doc, "lines", row_name, "item")` bir alt tablo hücresi için kayıt önerir. Hücre üç bilgiyle sabitlenir: tablo alanı, satırın `name` değeri ve alan adı. Satırın sırası (`idx`) hücreyi bulmak için kullanılmaz.

Site yapılandırması hücreyi açıkça açar. Örneğin `"sdk_ai_fields": {"Example": ["lines.item"]}` yazılır. Liste dışındaki hücre öneriye kapalıdır.

Sunucu model cevabından sonra satırı yeniden adıyla arar. Satırların yeri değişirse öneri aynı satırda kalır. Yanıttaki `idx` satırın güncel sırasını gösterir. Satır silinirse işlev `LookupError` verir. Böylece öneri başka bir satıra geçmez.

`preview(doc, {"table": "lines", "row": row_name, "field": "item", "record": record_id}, expected_version)` öneriyi aynı kurallarla gösterir. İki işlev de kaydı değiştirmez.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.sdk.test_sdk` çalıştırın.

<!-- section: genui -->
## Alanlardan arayüz üretimi

`platform_core.sdk.genui.components(doc)` izin verilen alanları elle doldurmaya uygun bir liste döndürür. Model yanıtı varsa ikinci parametreye örneğin `[{"field":"title","type":"text"}]` verin. Model yalnızca öneriye açık alanları seçebilir. Tanımsız, tekrarlı veya yetkisiz tek bir alan tüm yanıtı geçersiz kılar. Kayıt değerleri bileşenlere eklenmez. Bu işlev model çağırmaz ve kaydı değiştirmez.

`platform_core.sdk.genui.generate(doc, provider)` model bağdaştırıcısına yalnız öneriye açık alan adlarını verir. Bağdaştırıcı süre sınırını uygular ve süre aşımında `TimeoutError` yükseltir. Bu durumda elle doldurulacak alanlar döner. Gönderilebilecek alan yoksa bağdaştırıcı çağrılmaz. Yanıt geldiğinde sunucu izinleri tekrar denetler.

<!-- section: selective-approval -->
## Birden çok alan için seçmeli onay

Model birden çok alan için değişiklik önerebilir. Kullanıcı bu değişiklikleri tek tek onaylar.

1. Sunucu `platform_core.ai.fields.offer_field_changes(doc, {"title": "Yeni ad", "priority": "Yüksek"})` çağrısını yapar.
2. Çağrı her değişikliği alan adıyla ayırır. Her değişiklik "pending" durumunda bekler.
3. Kullanıcı bazı alanları seçer. Sunucu `decide_field_changes(doc, offer, accepted=["priority"])` çağrısını yapar.
4. Sunucu yalnız seçilen alanı kayda yazar. Seçilmeyen alanlar "pending" durumunda kalır.

Kullanıcı bütün alanları reddedebilir. Bu durumda `rejected` listesine bütün alanlar girer. Sunucu kayda hiç güncelleme isteği göndermez.

Sunucu her kararda yetkiyi ve alan kuralını yeniden denetler. Kayıt öneriden sonra değiştiyse karar reddedilir. Öneri tek başına kaydı değiştirmez. Alan değerleri günlüğe yazılmaz.

<!-- section: storage-quota -->
## Depolama kotası

`StorageQuota` bir sitenin depolama sınırını korur. Ürün kodu her dosya için `upload(boyut, yaz)` çağırır. Sınır ve boyut tam sayı birimdir.

1. Hizmet boyutu yazmadan önce ayırır.
2. Ayırma ile sınır denetimi tek adımda yapılır.
3. Yazma başarılı olursa ayrılan alan kullanılmış sayılır.
4. Yazma hata verirse hizmet ayrılan alanı geri bırakır.

Örneğin sınır on birimdir. Altı birimlik bir yükleme henüz bitmedi. Aynı anda gelen ikinci altı birimlik yükleme reddedilir. Hizmet bu durumda `StorageQuotaExceededError` hatası verir.

Varsayılan sayaç sitenin Redis önbelleğinde durur. Sitenin bütün sunucu süreçleri bu sayacı paylaşır. Testler `MemoryUsage` sayacını kurucuya verir.

<!-- section: file-suggestion -->
## Dosyadan alan değeri önerisi

`suggest_from_file(doc, "end_date", file_name)` kullanıcının okuyabildiği bir dosyadan tek alan değeri önerir. Alan düzenlenebilir olmalı ve `sdk_ai_fields` listesinde bulunmalıdır. Alan türü metin, sayı ya da tarih olmalıdır.

Sunucu kullanıcının dosyayı okuma iznini Frappe'ye sorar. Frappe izni dosya sahibine, paylaşıma ve dosyanın ekli olduğu kayda göre verir. Paylaşımı kaldırılmış dosyada izin yoktur. Bu durumda dosya okunmaz ve çıkarıcı çalışmaz.

Çıkarıcıyı kurulu bir uygulama sağlar. Uygulama, çıkarıcının yolunu `ai_file_extractors` kancasına yazar. Site bu yollardan birini `ai_file_extractor` ayarıyla seçer. Listede olmayan çıkarıcı çalışmaz.

Belgenin beklenen dilini ve yazı yönünü ayrı ayrı belirtebilirsiniz. Örneğin Arapça bir belge için şu çağrıyı kullanın.

```python
suggest_from_file(doc, "end_date", file_name, expected_language="ar", writing_direction="rtl")
```

Çıkarıcı dili `request.expected_language` alanından okur. Dil için `ar` veya `tr-TR` gibi bir dil kodu kullanın. Çıkarıcı yönü `request.writing_direction` alanından okur. `ltr` soldan sağa, `rtl` sağdan sola, `vertical` dikey yazıyı belirtir. Belirtmediğiniz alanlar çıkarıcıya `None` olarak gider.

Çıkarıcı `value` ve `page` yanında `seal_detected` alanını da döndürebilir. Çıkarıcı mühür veya kaşe bulursa `true`, bulamazsa `false` döndürür. Sunucu bu bilgiyi yalnızca öneriye ekler. Bu bilgi kaydı değiştirmez. Sunucu geçersiz mühür değerlerini ve diğer ek alanları atar. Değer alanın türüne uymazsa öneri boş döner. Örneğin tarih `2026-11-13` biçiminde olmalıdır.

Yanıt `{"type": "file-suggestion", "field": "end_date", "suggestions": [{"value": "2026-11-13", "source": {"file": "...", "page": 2}}]}` biçimindedir. Sunucu yanıtı vermeden önce izinleri yeniden denetler. Bu kod kaydı değiştirmez ve dosya içeriğini günlüğe yazmaz. Kullanıcı öneriyi onaylarsa mevcut öneri akışı kaydı yazar.

<!-- section: confidence-threshold -->
## Güven eşiğine göre çıkarım ayırma

`extract_field(doc, fieldname, source_text)` izinli bir alan için model çıkarımını alanın asgari güven eşiğiyle karşılaştırır. Eşik `ai_field_confidence_thresholds` site ayarından, alanın `ai_min_confidence` tanımından veya varsayılan yüzde seksen sınırından okunur.

Güven puanı eşiğe eşit veya yüksekse çıkarım `ready_for_review` durumunda `suggested` anahtarında incelemeye hazır önerilir. Güven puanı eşiğin altındaysa çıkarım `needs_review` ve `low_confidence` etiketiyle `review_candidate` alanına ayrılır. Güven puanı eksik veya geçersizse kesin sonuç etiketi gösterilmez ve yanıt `unverified` etiketiyle incelemeye ayrılır. İşlev kaydı değiştirmez ve ham metni günlüğe yazmaz.

<!-- section: job-site-context -->
## Arka plan işinde site bağlamı

Arka plan işi, kullanıcının isteğinden sonra ayrı bir süreçte çalışır. Modül bu işi `platform_core.sdk.jobs.enqueue("demo.notes.rebuild", note="A")` ile kuyruğa koyar. Sunucu siteyi açık isteğin Frappe bağlamından alır. Çağıran kod site adını parametre olarak veremez. `site`, `job_site`, `job_method`, `job_kwargs`, `job_language` ve `job_user` adları reddedilir.

İşçi süreç `platform_core.sdk.jobs.run_site_job` yöntemini çağırır. Bu yöntem işi yalnız kendi sitesinde çalıştırır. İşçide site açık değilse yöntem siteyi açar. İş bitince ya da hata verince siteyi kapatır. Böylece aynı süreçteki sonraki iş önceki sitenin bağlamını görmez.

Sitesi olmayan iş çalışmaz ve `MissingSiteError` verir. İşçide başka bir site açıksa iş de çalışmaz ve `SiteMismatchError` verir. Açık bir istek olmadan `enqueue` çağrılırsa iş kuyruğa girmez.

İş, kuyruğa koyan oturumun kullanıcısıyla çalışır (TEN-05). `enqueue` kullanıcıyı açık isteğin oturumundan alır. Siteyi kendisi açan işçi bu kullanıcıyla oturum açar. Kullanıcı yoksa iş `Guest` olarak çalışır. İş hiçbir zaman `frappe.connect` sonrasındaki `Administrator` yetkisini almaz. Böylece işteki izin denetimi kuyruğa koyanın rolünü kullanır.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_185 platform_core.tests.test_ten_05` çalıştırın.

<!-- section: job-language -->
## Arka plan işinde ve olay bildiriminde dil bilgisi

`platform_core.sdk.jobs.enqueue` açık isteğin dilini (`frappe.local.lang`) işe ekler. `run_site_job` işi bu dille çalıştırır. İş içindeki `frappe._()` çağrıları oturumun dilinde metin üretir.

İş bitince ya da hata verince dil eski değerine döner. Aynı işçideki sonraki iş önceki işin dilini görmez.

Alıcıya giden bildirim iletisi kuyruğa koyanın dilini kullanmaz. İleti `platform_core.notification_email.choose_locale` ile alıcının dilini seçer. Alıcının dili yoksa kiracı dili, sonra `en-GB` seçilir.

`WebhookSender` ve `EventPublisher` her HTTP isteğine `Content-Language` başlığını ekler. Başlık değeri `choose_locale` kuralıyla seçilir. Olay gövdesindeki `type`, `code`, `status` ve `data` kodları çevrilmez. Bu makine kodları İngilizce kalır. `EventPayload` yalnız `message` alanındaki insan metnini hedef dile çevirir.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p305` şeklindedir.

<!-- section: event-transaction -->
## Olay bildirimi ve veritabanı işlemi

`platform_core.sdk.webhooks.publish_event` bildirimi hemen göndermez. Teslim işini Frappe'nin `frappe.db.after_commit` listesine ekler. İş, açık işlem (transaction) commit olunca kuyruğa girer.

İşlem geri alınırsa (`frappe.db.rollback()`) Frappe bu listeyi boşaltır. Bu durumda iş kuyruğa girmez ve alıcıya istek gitmez. Savepoint'e geri dönüş listeyi boşaltmaz. Bu durumda karar dıştaki işleme kalır.

Commit sonrası alıcı geçici hata verirse sonraki deneme aynı `webhook-id` ile gider. Alıcı bildirimi bir kez kabul eder. Ayrı bir mesaj altyapısı yoktur.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p665` şeklindedir.

<!-- section: single-runner -->
## Zamanlanmış işi tek çalıştırıcıya verme

Frappe aynı zamanlanmış işi birden çok çalıştırıcıda başlatabilir. Bu durumda iş iki kez çalışır. `platform_core.sdk.scheduled.single_runner` bunu önler. Eklenti uygulaması işlevini şöyle sarar:

```python
from platform_core.sdk.scheduled import single_runner

@single_runner(period_seconds=86400, lease_seconds=900)
def update_rate():
	...
```

1. Çalıştırıcı işten önce o döneme özel kilidi Redis'te almaya çalışır.
2. Kilidi alan çalıştırıcı işi çalıştırır. Öteki çalıştırıcı işi atlar ve `None` döndürür.
3. İş başarıyla biterse dönem sonuna kadar "bitti" işareti kalır. Geç kalan çalıştırıcı işi yine atlar.
4. İş hata verirse kilit hemen bırakılır. Başka çalıştırıcı aynı dönemde yeniden deneyebilir.
5. Çalıştırıcı yarıda kalırsa kilit `lease_seconds` sonunda kendiliğinden düşer. Kilit dönem sonunu hiç aşmaz.

Dönemler UTC saatine göre başlar. Günlük dönem 00:00 UTC'de başlar. Kilit anahtarı site önekini taşır, böylece her şirketin sitesi ayrı kalır. Bu modül `scheduler_events` kaydı eklemez. Kaydı eklenti uygulaması kendi kurallarına göre yapar.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_186` çalıştırın.

<!-- section: organization-package -->
## Kurum teslim paketi

Teslim paketi bir kurumun kayıtlarını ve eklerini tek ZIP dosyasında toplar. Her kurumun kendi sitesi vardır.

1. Sistem yöneticisi `platform_core.api.collection.organization_package` ucunu POST ile çağırır.
2. Gövde `{"organization": "org-a"}` biçimindedir.
3. Sunucu bu değeri sitenin `keycloak_organization_id` ayarıyla karşılaştırır.
4. Değerler aynı değilse sunucu 403 hatası döndürür. Hata mesajı kurum adı içermez.
5. Değerler aynıysa sunucu paketi yanıtın içinde gönderir.

Paket açık modüllerin bütün kayıtlarını içerir. Bu kayıtlara bağlı ve sitede saklanan dosyalar da pakete girer. Başka sitenin dosyası hiç okunmaz. Aynı adlı dosya başka kurumda olsa bile pakete girmez.

`manifest.json` dosyası paketin içerik listesidir. Bu dosyada her DocType için kayıt ve dosya sayısı yazar. Her dosyanın boyutu ve SHA-256 özeti de yazar. Özet, dosyanın değişmediğini gösteren kısa bir parmak izidir.

Paket ya tam olur ya hiç gönderilmez. Sunucu kayıtları ve dosyaları çağıranın izinleriyle okur. Çağıran bir kaydı ya da dosyayı göremiyorsa sunucu 403 hatası döndürür. Alt tablo satırları yalnız üst kaydıyla birlikte pakete girer.

Bir dosya okunamazsa sunucu 417 hatası döndürür. Eklerin toplamı 256 MiB değerini aşarsa da aynı hata döner. Bu iki durumda hiçbir şey gönderilmez.

Sunucu indirme bağlantısı üretmez. Sunucu yeni `File` kaydı da açmaz. İç yedekler ve dış bağlantılı dosyalar pakete girmez.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_29` şeklindedir.

<!-- section: homoglyph -->
## Benzer görünen metin

`platform_core.sdk.homoglyph.skeleton(metin)` metnin iskeletini döndürür. İskelet, benzer görünen metinler için ortak anahtardır. Kural Unicode UTS #39 belgesinden gelir. Örneğin Kiril “а” ile yazılan “pаypal” ile Latin “paypal” aynı iskeleti alır.

`mixed_script_words(metin)` karışık sözcükleri döndürür. Bu sözcüklerde Latin harfi ile Kiril ya da Yunan harfi birliktedir. Türkçe harfler Latin harfi sayılır. Bu yüzden “Ayşe Işık” karışık değildir.

Veri `sdk/data/confusables.txt` dosyasındadır. Lisans ve sürüm kararı `docs/decisions/0033-uts39-confusables.md` dosyasındadır.

Kimlik modülü bu iki işlevi kişi adında kullanır. Karışık ad 400 yanıtı alır. Başka bir kullanıcıya benzeyen ad kaydedilir. Bu durumda yanıt `similar_name` uyarısını taşır.

<!-- section: quantity -->
## Ölçü değerini birimiyle saklama

`platform_core.sdk.quantity.Quantity` bir ölçü değerini saklar. Örneğin `Quantity(Decimal("1"), "mile")` yazılır.

Kayıt dört bilgi taşır:

- `entered_value` alanı girilen değeri tutar. Örnekte değer 1 olur.
- `entered_unit` alanı girilen birimi tutar. Örnekte birim mil olur.
- `base_unit` alanı temel birimi tutar. Uzunlukta temel birim metre olur.
- `base_value` alanı temel birimdeki değeri tutar. Örnekte değer 1609.344 olur.

Değerler `Decimal` türündedir. Kod `float` değeri `ValueError` ile reddeder.

Dönüşüm katsayıları tek tabloda durur. Tablo `contracts/units.json` dosyasıdır. Uygulama bu dosyanın `config/units.json` kopyasını okur. İki dosya farklıysa test düşer.

`value_in("metre")` değeri başka birimde verir. Saklanan girilen değer değişmez. Sonuç tam bölünmüyorsa sistem değeri 6 basamağa yuvarlar.

`QuantityDisplay().for_user(quantity, user)` değeri kullanıcının biriminde gösterir. Sistem birimi kullanıcının ölçü sisteminden seçer. Bazı ülkelerin karma birim profili vardır. Örneğin İngiltere'de mesafe mil, ağırlık kilogram olur.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p263` şeklindedir.

<!-- section: formula -->
## Kullanıcı formülü

Kullanıcı bir formülü kendi dilinde yazar. SDK formülü dilden bağımsız bir sözdizimi ağacı olarak saklar. Sözdizimi ağacı, formülün parçalarını JSON nesneleriyle anlatır.

- `platform_core.sdk.formula.parse_formula("=TOPLA(A1; 1,5)", "tr")` formülü okur. Sonuç bir JSON ağacıdır.
- Ağaç işlevin İngilizce adını taşır. Örneğin `TOPLA` ağaçta `SUM` olur.
- Ağaçtaki sayılar ondalık nokta taşır. Örneğin `1,5` ağaçta `"1.5"` olur.
- `render_formula(agac, "en")` aynı ağacı İngilizce çizer. Sonuç `=SUM(A1, 1.5)` olur.
- `render_formula(agac, "tr")` ağacı Türkçe çizer. Sonuç `=TOPLA(A1; 1,5)` olur.

Ayırıcılar ve işlev adları `config/formula_functions.json` tablosundadır. Türkçede argüman ayırıcısı noktalı virgüldür. Türkçede ondalık işareti virgüldür. Tablo, `contracts/locales.json` dosyasındaki açık dillerin hepsini taşır. Tablo kapalı dillerin adlarını da saklar. Yeni işlev eklerken tablodaki her dil için bir ad yazın.

Ayrıştırıcı Python kodu çalıştırmaz. Tabloda olmayan işlev adı `FormulaError` hatası verir. Örneğin `__import__` yazan formül reddedilir. Kayıtlı ağaç çizilmeden önce yeniden denetlenir. Bu yüzden elle bozulmuş ağaç da reddedilir.

Bu modül formülü hesaplamaz. Formülü kayıtlara uygulayan hesaplama motoru ayrı bir iştir.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p284` şeklindedir.


<!-- section: counterparty-document -->
## Dış alıcıya giden belge

Dış alıcı, sitede kullanıcısı olmayan kişidir. Örneğin teklif alan bir müşteri dış alıcıdır. Sunucu dış alıcının dilini kullanıcı kaydından okuyamaz. Bu yüzden çağıran kod `CounterpartyProfile` nesnesi verir. Bu nesne alıcının e-posta adresini, dil etiketini ve bölgesini taşır. Örnek: `CounterpartyProfile(email="satin.alma@ornek.test", language="de-DE", region="DE")`.

`CounterpartyDocumentService().render_quote(teklif, alici)` teklifi alıcının dilinde üretir. Göndericinin dili belgeye hiç girmez. Alıcının dili bilinmiyorsa belge kiracı dilinde üretilir. Kiracı dili, sitenin `System Settings` ayarındaki dildir. Bu durumda yanıtın `warnings` alanı uyarı taşır. Alıcının dili için belge metni yoksa da aynı kural uygulanır.

`mode="bilingual"` seçilirse belge iki dilli üretilir. Her satır iki sütunda yazılır. Bir sütun kiracı dilinde, öteki alıcının dilindedir. Sütun sırasını site ayarı belirler. Örnek: `"counterparty_document": {"column_order": "counterparty_first", "legal_language": "tr"}`. Varsayılan sıra `tenant_first` değeridir. Bu değer kiracı dilini öne koyar.

Belgenin hukuken geçerli dili her sütunda açıkça yazar. Bu dili `legal_language` ayarı belirler. Ayar boşsa iki dilli belgede kiracı dili geçerlidir. Tek dilli belgede ise belgenin kendi dili geçerlidir.

Bu kod e-posta göndermez ve e-imza eklemez. Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p281` şeklindedir.


<!-- section: locale-providers -->
## Ülkeye özgü sağlayıcılar

Bazı hizmetler ülkeye göre değişir. Örneğin her ülkede başka bir kargo şirketi çalışır. Sağlayıcı kaydı, şirketin veri bölgesine uyan hizmeti seçer. Kod `platform_core.sdk.locale_providers` modülündedir.

Kayıt dokuz tür tutar: `e_signature`, `shipping`, `accounting`, `messaging`, `national_identity`, `maps`, `payment`, `tax` ve `e_invoice`. Her tür için bir temel sınıf vardır. Örneğin mesaj sağlayıcısı `MessagingProvider` sınıfından türer ve `send` yöntemini yazar.

Uygulama sağlayıcıyı kendi `hooks.py` dosyasında `locale_providers` kancasıyla kaydeder:

```python
locale_providers = [
	{"kind": "messaging", "name": "acme_tr_sms", "regions": ["TR"], "provider": "acme.sms.TrSms"},
	{"kind": "messaging", "name": "acme_any_sms", "regions": [], "provider": "acme.sms.AnySms", "fallback": True},
]
```

Her satır sağlayıcının türünü, adını ve geçerli bölgelerini tutar. Bölge iki harfli ülke kodudur. Örneğin Türkiye için `TR` yazılır. `fallback` değeri yedek sağlayıcıyı gösterir.

Sitenin kendi yapılandırması şirketin veri bölgesini `tenant_data_region` ayarında tutar. Örneğin `"tenant_data_region": "TR"` yazılır. Sunucu `provider_for("messaging")` çağrısında sağlayıcıyı şu sırayla seçer:

1. Sunucu, bölgesi sitenin bölgesine uyan sağlayıcıyı seçer.
2. Uyan sağlayıcı yoksa sunucu o türün yedek sağlayıcısını seçer.
3. Yedek de yoksa sunucu `ProviderNotFoundError` hatası verir. Sunucu başka bir sağlayıcıya sessizce geçmez.

Bir türde iki sağlayıcı aynı bölgeyi alamaz. Bir türün en çok bir yedeği olur. Bu yüzden seçim uygulamaların kurulum sırasına bağlı değildir. Kural dışı satır hata verir.

Modül vergiyi `platform_core.sdk.tax.calculate_tax` ile hesaplar. Modül belgenin satırlarını gönderir. Sonuç her satırın vergisini ve toplamı taşır. Sonuç `contracts/tax_result.openapi.json` sözleşmesine uyar. Vergi kurallarını `TaxProvider` sağlayıcısı tutar. SDK vergi oranı tutmaz. Ülkenin kuralı yoksa satır “hesaplanamadı” olur. Sunucu bu satıra sıfır vergi yazmaz.

Modül e-Faturayı `e_invoice` türüyle gönderir (CC-P420). Sağlayıcı `EInvoiceProvider` sınıfından türer. Yeni ülke yalnız eklentiyle gelir, çekirdek değişmez.

- `send_invoice` faturayı gönderir ve takip numarasını (`tracking_id`) verir. Aynı `invoice_key` ikinci belge oluşturmaz. Yanıt ilk belgeyi `replayed` işaretiyle döndürür.
- `invoice_status` durumu okur. `download_invoice` belgeyi indirir.
- İptal ve iade her ülkede farklıdır. Modül önce `supports("cancel")` ya da `supports("return")` ile sorar. Desteklenmeyen işlem `UnsupportedActionError` verir ve sağlayıcıya gitmez.

`platform_core.sdk.fake_providers` her tür için sahte bir sağlayıcı içerir. Sahte sağlayıcı dışarıya istek atmaz. Çağrıları `calls` listesine yazar ve sabit bir yanıt verir. Sahte sağlayıcılar yalnız test ve deneme sitesi içindir. Hiçbir uygulama onları üretimde kaydetmez.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_p274` çalıştırın.

<!-- section: module-payment -->
### Modül ödemesi

`payment` türü modülün kendi müşterisinden ödeme almasını sağlar (CC-P419). Kod `platform_core.sdk.payments` modülündedir. Sağlayıcı `PaymentProvider` sınıfından türer.

Modül üç işlev çağırır:

- `start_payment` ödemeyi başlatır. Yanıt `payment_url` adresini taşır. Ödeyen kartını sağlayıcının bu sayfasına yazar.
- `payment_status` ödemenin durumunu sağlayıcıdan okur.
- `refund_payment` ödemenin bir kısmını ya da tamamını iade eder.

Kurallar şunlardır:

- Sağlayıcıyı yukarıdaki bölge kuralı seçer. Bölge için sağlayıcı yoksa `ProviderNotFoundError` hatası döner. Bu durumda hiçbir kayıt yazılmaz.
- Kart bilgisi modüle ve SDK'ya hiç gelmez. İstekte kart alanı ya da kart numarası varsa `CardDataError` hatası döner. Sağlayıcının yanıtından yalnız bilinen alanlar alınır.
- `idempotency_key` küçük harfli bir UUID 4 değeridir. Aynı modül ve anahtar tek "PLT Module Payment" kaydı açar. Aynı istek ikinci kez gelirse sunucu aynı ödemeyi döner ve sağlayıcıyı çağırmaz. Aynı anahtar başka içerikle gelirse `IdempotencyKeyReusedError` hatası döner.
- Ödemeyi açan sağlayıcı ödemenin sonuna kadar kullanılır. Bölge başka sağlayıcıyı seçerse `PaymentProviderChangedError` hatası döner.
- Modül yalnız kendi ödemesini okur ve iade eder. İadelerin toplamı ödeme tutarını geçemez.

`fake_providers.FakePayment` sahte ödeme sağlayıcısıdır. Dışarıya istek atmaz. Corecore'un kendi faturalarını `press_tr.iyzico` tahsil eder. Bu kod ona dokunmaz.

Test için apps/platform_core içinde `python3.14 -B -m unittest platform_core.tests.test_cc_p419` çalıştırın.


<!-- section: backup-key -->
## Yedek şifreleme anahtarı ve algoritması

`platform_core.sdk.key_provider` yedeği şifreler ve açar. `encrypt_backup_bytes(veri)` yedeği şifreler. `decrypt_backup_bytes(şifreli_yedek)` yedeği açar. İki işlev de anahtarı bir anahtar sağlayıcısından alır. Anahtar sağlayıcısı, anahtarı veren koddur. Sağlayıcı `KeyProvider` sınıfından türer.

Site yöneticisi seçimi sitenin kendi `site_config.json` dosyasına yazar. `common_site_config.json` dosyasındaki bu ayarlar okunmaz:

- `backup_key_provider` sağlayıcının adıdır. Ayar yoksa `site` sağlayıcısı kullanılır.
- `backup_encryption_algorithm` algoritmanın adıdır. Ayar yoksa `aes-256-gcm` kullanılır.
- `tenant_data_region` şirketin veri bölgesidir. Örneğin `"tr"` yazılır.

Varsayılan `site` sağlayıcısı bugünkü anahtarı kullanır. Bu anahtar sitenin kendi dosyasındaki `backup_encryption_key` değeridir. Bu yüzden eski yedekler aynı anahtarla açılır. Anahtar `common_site_config.json` dosyasında da varsa sağlayıcı reddedilir.

Algoritma bir izin listesinden seçilir. Liste FIPS onaylı `aes-256-gcm` ile başlar. Listede olmayan algoritma istenirse işlev `AlgorithmNotAllowedError` verir.

Şirket kendi anahtar kasasını bir eklenti uygulamasıyla bağlar. Uygulama `hooks.py` dosyasına şu satırı yazar:

```python
backup_key_providers = {"company_vault": "company_app.backup_keys.vault_provider"}
```

Site ayarı `{"name": "company_vault", "key_ref": "kms/backups"}` biçiminde olur. Fabrika işlevi bu ayarı alır ve bir `VaultKeyProvider` döndürür. Anahtar her işlemde kasadan istenir. Anahtar hiçbir dosyaya yazılmaz.

Kasanın bölgesi `tenant_data_region` ile aynı olmalıdır. Bölge farklıysa sağlayıcı reddedilir. Site bölgesi yazılı değilse de kasa reddedilir.

Her şifreli çıktı dört bilgi taşır: biçim, algoritma, sağlayıcı ve anahtar kimliği. Anahtar kimliği anahtarı göstermez. Kasa anahtarı yenilerse yeni yedek yeni bir kimlik alır. Yedek başka bir anahtarla açılmak istenirse işlev `BackupKeyMismatchError` verir.

Test için `apps/platform_core` klasöründe `python3.14 -B -m unittest platform_core.tests.test_cc_p279` çalıştırın. Test `cryptography` paketini ister. Frappe bu paketi kurar.


<!-- section: name-match -->
## Alfabeler arası ad eşleştirme ve ICAO MRZ

`platform_core.sdk.NameMatchKey` kişi adlarını farklı alfabeler arasında eşleştiren arama anahtarı sözleşmesidir. `IcaoNameMatchKey` yerleşik işleyicidir ve bağımlılıklarını kurucu üzerinden alır.

1. Yerleşik işleyici Latin, Kiril ve Yunan harfleri için ICAO Doc 9303 harf çevirisini uygular. Örneğin `mrz("ÇAĞLA")` çağrısı `"CAGLA"`, `mrz("Иван")` çağrısı `"IVAN"` döndürür.
2. Kiracının ad varyasyon sözlüğü `name_variation_dictionary` site ayarından okunur. Örneğin sözlükte `"Mohammed"` ile `"Muhammad"` eş tanımlandığında `key("Mohammed")` ve `key("Muhammad")` aynı arama anahtarını üretir.
3. Arapça, İbranice ve Çince çeviri `ScriptTransliterationProvider` arayüzünün arkasında durur. Kurulu uygulama sağlayıcı yolunu `name_transliteration_providers` kancasına yazar. Site bu yollardan birini `name_transliteration_provider` ayarıyla seçer. Sağlayıcı yoksa sistem tahmin yürütmez ve `MissingTransliterationProviderError` verir.
4. `NamePhoneticIndex` arama anahtarı ve `phonetic_key` fonetik iskeleti üzerinden alfabeler arası dizin araması sağlar.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p283` şeklindedir.


<!-- section: codes -->
## Barkod, ödeme karekodu ve etiket yazıcısı

`platform_core.sdk.codes.CodeEncoders` bir kodlayıcı kaydıdır. Kodlayıcı, veriden tek bir kodun metnini üretir. `CodeEncoders.default()` üç hazır kodlayıcıyla gelir:

- `gs1` numaraya GS1 denetim hanesini ekler. Örneğin `{"digits": "629104150021"}` için sonuç `6291041500213` olur.
- `epc_qr` Avrupa ödeme karekodunun metnini üretir. Metin `BCD` satırıyla başlar. Tutar `Decimal` türünde avro olarak verilir.
- `zatca_tlv` Suudi Arabistan e-fatura karekodunun verisini üretir. Beş alan sırayla yazılır ve Base64 ile kodlanır.

`encode("gs1", veri)` bir `EncodedCode` döndürür. Sonuç kodun türünü, çizim biçimini ve metnini taşır. Hatalı veri `ValueError` alır. Örneğin denetim hanesi yanlış IBAN reddedilir. `float` tutar da reddedilir.

Yeni sağlayıcıyı kurulu bir uygulama ekler. Örnekler TR Karekod ve Swiss QR-bill sağlayıcısıdır. Uygulama sınıfın yolunu `sdk_code_encoders` kancasına yazar. Sınıf `CodeEncoder` sınıfından türer. Sınıf yolu uygulamanın kendi adıyla başlamalıdır. `CodeEncoders.current()` yalnız sitede kurulu ve açık uygulamaların sağlayıcılarını yükler. Sağlayıcı hazır bir kodlayıcının yerine geçemez.

`ZplLabelPrinter` etiketi ZPL diliyle çizer. ZPL, etiket yazıcılarının komut dilidir. Her etiket `^CI28` komutuyla başlar. Bu komut yazıcıya UTF-8 kod sayfasını seçtirir. Böylece "ş" ve "İ" gibi Türkçe harfler doğru basılır. Etiket metni onaltılı kaçış kodlarıyla yazılır. Bu yüzden metin yazıcıya yeni komut ekleyemez.

Yazıcı cihazı `LabelPrinter` sınıfından türer. Gerçek cihazı kurulu uygulama sağlar. Testler `MemoryLabelPrinter` kullanır. Bu sahte yazıcı gönderilen veriyi ve kod sayfasını saklar. Bu modül yazıcıya, bankaya ya da ödeme sistemine bağlanmaz.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p285` şeklindedir.


<!-- section: message-format -->
## Çoğul, cinsiyet ve liste biçimli iletiler

`platform_core.sdk.message_format.format_message(message, values, language_tag)` sunucu iletisini dile göre yazar. İleti ICU MessageFormat 1.0 biçimindedir. ICU, iletideki seçenekleri ayraçla yazan ortak bir biçimdir.

Bu çağrı "5 records" yazar: `format_message("{count, plural, one {# record} other {# records}}", {"count": 5}, "en")`.

İşlev şu yapıları okur:

- `plural`, sayıya göre biçim seçer. Kurallar CLDR'nin altı sınıfını taşır: `zero`, `one`, `two`, `few`, `many`, `other`. CLDR, dillerin ortak kural veri tabanıdır.
- `selectordinal`, sıra sayısına göre biçim seçer. Örneğin İngilizcede 2 için "2nd" yazılır.
- `select`, bir anahtara göre biçim seçer. Örneğin kişinin cinsiyetine göre cümle seçilir.
- Değer liste ise dilin liste biçimiyle yazılır. Türkçe örnek: "Ali, Ayşe ve Can".

Her `plural`, `selectordinal` ve `select` yapısı `other` dalını taşımalıdır. Dal yoksa işlev `MessageFormatError` hatası verir.

Kişinin cinsiyeti bilinmiyorsa `select` yapısı `other` dalını yazar. Kurum cinsiyetsiz dil isterse site ayarına `"gender_neutral_language": true` yazılır. Bu durumda bildirimlerdeki her `select` yapısı `other` dalını yazar.

Çevrilmiş iki parçayı `+` ile birleştirmeyin. Başka bir dilde sözcük sırası değişebilir. Tek bir tam ileti yazın. `dev/check_translations.py` bu birleştirmeyi bulur.

Çoğul ve liste kuralları Babel paketinden gelir. Frappe 16 bu paketi kurar.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p259` şeklindedir.


<!-- section: grapheme -->
## Görsel karaktere göre uzunluk ve kısaltma

Görsel karakter (grapheme cluster), ekranda tek harf ya da tek simge görünen birimdir. Bir görsel karakter birden çok Unicode kod noktasından oluşabilir. Örneğin `👩‍👩‍👧` emojisi beş kod noktasıdır ama tek görsel karakterdir. Ayrık vurgu taşıyan `e` harfi iki kod noktasıdır ama tek görsel karakterdir.

`platform_core.sdk.grapheme_length(metin)` metindeki görsel karakter sayısını döndürür. `platform_core.sdk.grapheme_truncate(metin, sinir)` metni verilen sayıda görsel karaktere kısaltır. Kesim hiçbir zaman bir emojinin ya da harfin ortasına düşmez. İki işlev de Unicode UAX #29 görsel karakter sınırı kurallarını uygular. Nesne yönelimli kullanım için `GraphemeSegmenter` sınıfı kurucu üzerinden hizmetlere verilir.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p257` şeklindedir.


<!-- section: idn -->
## Uluslararası alan adı ve e-posta

`platform_core.sdk.idn` modülü alan adlarını IDNA2008 kuralıyla çevirir (CC-P278).

- `to_ascii_domain("şirket.com.tr")` sonucu `xn--irket-idb.com.tr` olur. Bu biçimi saklayın.
- `to_unicode_domain("xn--fa-hia.de")` sonucu `faß.de` olur. Bu biçimi kullanıcıya gösterin.
- `parse_email` adresi denetler. Adres `şirket.com.tr` alan adındaysa `address` alanındaki alan adı `xn--irket-idb.com.tr` olur.

Bazı adreslerde @ işaretinden önceki kısımda İngilizce dışı harf vardır. Bu adreslerde `smtputf8` alanı `True` olur. Bu adresler posta sunucusunun SMTPUTF8 desteğini ister.

`smtp_mail_options` gönderimden önce sunucuyu denetler. Sunucu SMTPUTF8 desteklemiyorsa işlev `SmtpUtf8NotSupportedError` hatası verir. Gönderim bu hatayla durur.

<!-- section: business-documents -->
## Satış ve alış kayıtları

Modül müşteri, tedarikçi, teklif, sipariş, fatura ve ödeme kaydını açık bir sözleşmeyle ister (CC-P379). Sözleşme `platform_core.sdk.business_documents` modülündedir. Çekirdek iş uygulamasını tanımaz. ERPNext bağlantısı ayrı `erpnext_bridge` uygulamasındadır.

Modül hizmeti şöyle çağırır:

```python
from platform_core.sdk.business_documents import current_business_documents

receipt = current_business_documents().create_draft(
	"sales_invoice",
	operation_key,
	{"customer": "Demo AS", "items": [{"item_code": "SERVICE-001", "qty": "1", "rate": "100.00"}]},
	module="sales_desk",
)
```

- Kayıt türleri `customer`, `supplier`, `quotation`, `sales_order`, `purchase_order`, `sales_invoice`, `purchase_invoice` ve `payment` olur.
- Her türün zorunlu ve seçimli alanları `KIND_FIELDS` içindedir. Sözleşme dışı alan reddedilir.
- Tutar ve miktar metin olarak yazılır. Örneğin `"1250.50"` yazılır. Tarih ISO biçimindedir.
- Her istek bir işlem anahtarı taşır. Anahtar küçük harfli bir UUID 4 değeridir. Modül anahtarı her kullanıcı işlemi için bir kez üretir.
- Aynı anahtar ve aynı değerler yeniden gelirse ikinci kayıt açılmaz. İlk kaydın adı `replayed=True` ile döner.
- Aynı anahtar başka değerlerle gelirse `OperationKeyReusedError` döner.
- Kayıt yalnız taslak olarak açılır. Onay ve muhasebe kaydı iş uygulamasında kalır.
- Kullanıcının oluşturma yetkisi yoksa kayıt açılmaz. Tekrarlanan istekte okuma yetkisi yeniden denetlenir.

ERPNext kurulu değilse istek `BusinessBackendUnavailableError` ile reddedilir. Hatanın `reason` değeri `backend_not_installed` olur. HTTP durumu 503 olur. Site çalışmaya devam eder. Hizmet hazır mı diye `available` özelliğine bakılabilir.

İş uygulaması bağlantısı kendi `hooks.py` dosyasına şu satırı yazar:

```python
business_document_gateway = "erpnext_bridge.gateway.ErpnextDocumentGateway"
```

Bir sitede yalnız bir bağlantı kurulabilir. İki bağlantı varsa istek `backend_ambiguous` nedeniyle reddedilir. Sözleşmenin ayrıntısı `contracts/business-documents.md` dosyasındadır.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p379` şeklindedir.

<!-- section: domain-glossary -->
## İş alanlarının ortak dili (Ubiquitous Language)

`platform_core.sdk.domain_glossary` her iş alanının ortak terimlerini doğrular (CC-P688). Veri `config/domain_glossary.json` dosyasındadır.

- `default_domain_glossary().resolve(baglam, terim, locale="tr")` bağlamın onaylı terimini, anlamını, tek veri sahibini, Frappe kayıt türünü ve açık API karşılığını döndürür.
- `Tenant`, `Company`, `Organisation` (kuruluş), `Employee` (çalışan), `Contact`, `Customer` (müşteri) ve `Party Account` (cari hesap) her bağlamda ayrı tanımlanır.
- Aynı bağlamda çelişen ad `ConflictingDomainTermError` hatası verir. Tanımsız yeni iş terimi `UndefinedDomainTermError` hatası verir.
- Farklı bağlamlardaki anlam farkları zorla birleştirilmez. Örneğin `Customer` CRM bağlamında alıcı taraf, bayi bağlamında ise yönlendirilen kiracı sitesidir.
- `DomainGlossaryModule` ve `DomainProfileInspector` kurulu uygulamaların sürümünü, uyum aralığını ve açık kaynak lisansını denetler.

Testi `apps/platform_core` klasöründe çalıştırın. Komut `python3.14 -B -m unittest platform_core.tests.test_cc_p688` şeklindedir.
