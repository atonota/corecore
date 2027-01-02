# Dil ve bildirim sözleşmesi

Bu belge A ve B takımının ortak sözleşmesidir. Kaynak iş AJA-1776, üst iş AJA-1733'tür.

Belge kuralları açıklar. Sözleşmenin kendisi şu dört dosyadır:

| Dosya | İçerik |
| --- | --- |
| `contracts/locales.json` | Açık diller, varsayılan dil, açık pazarlar ve bildirim dili sırası |
| `contracts/critical_messages.json` | Kritik iletilerin anahtarları ve kullanıldığı yerler |
| `contracts/terms_acceptance.schema.json` | Koşul kabul kaydı |
| `contracts/billing_identity.schema.json` | Fatura tarafı, adres şeması ve vergi numarası sonucu |

Sözleşme testi `contracts/tests/test_locale_contract.py` dosyasıdır.

## Kullanıcının amacı

Kullanıcı iletiyi kendi dilinde okur. Kullanıcı kabul ettiği koşulu sonra görebilir.

## 1. Açık diller

Açık dillerin listesi yalnız `contracts/locales.json` dosyasında durur. Açık diller yalnız `en` ve `tr` dilleridir. Ürün sahibi bu kararı 27 Aralık 2026 Pazar günü verdi. Bu karar, 26 Aralık 2026 Cumartesi günkü dil açılışının yerine geçer (CC-P334).

- Başka dosyalar listeyi kopyalamaz. Liste gerekirse bu dosyadan okunur.
- Yeni bir dili A Takımı PO ilan eder. Sonra bu dosyaya eklenir.
- Varsayılan dil `en-GB` olur (Karar 44).
- Açık pazar şimdilik yalnız `TR` pazarıdır.
- `translated_languages` listesi tam çevrilmiş dilleri yazar. Bugün bu diller `en` ve `tr` dilleridir.
- Kullanıcı daha önce kapalı bir dil seçmiş olabilir. Bu kullanıcı şirketin dilini görür. Şirketin dili de kapalıysa kullanıcı İngilizce görür. Kullanıcı hata almaz.
- Kapalı dillerin çeviri taslakları ve bölge biçimleri silinmez. Kullanıcı bu taslakları görmez.
- Kullanıcının kayıtlı dili kendiliğinden değişmez. Sunucu, kapalı dillerin “Language” kayıtlarını her sitede bir kez devre dışı yapar. Yönetici `retire_language` komutuyla kayıtları şirketin diline taşıyabilir.

Dil kodu iki küçük harftir. Örneğin `tr` bir dil kodudur. Bölge eki isteğe bağlıdır. Örneğin `en-GB` geçerli bir yazımdır.

## Bölge biçimleri

Her pazar dilinin varsayılan biçimleri tek bir tablodadır. Tablo `contracts/locales.json` dosyasındaki `locale_formats` alanıdır (CC-P334).

Tabloda her bölge için yedi değer vardır:

- tarih biçimi,
- saat biçimi ve saat düzeni,
- sayı biçimi,
- para birimi,
- haftanın ilk günü,
- kağıt boyutu.

ABD ve Kanada bölgeleri Letter kağıt kullanır. Öteki bölgeler A4 kullanır. Örneğin `en-US` için hafta pazar günü başlar.

Tablonun para birimi yalnız gösterim varsayılanıdır. İşlem para birimini değiştirmez.

Tabloda satırı olmayan bölge dilin varsayılan bölgesini kullanır. Örneğin `de-AT` için `de-DE` satırı kullanılır. Dil de tabloda yoksa `en-GB` satırı kullanılır.

Uygulama tablonun kopyasını `platform_core/config/locale_formats.json` dosyasında tutar. Kopya farklıysa sözleşme testi düşer.

## 2. Kritik iletiler

Kritik ileti, kullanıcıyı işinden alıkoyan iletidir. Örneğin giriş hatası, ödeme hatası ve hesap kilidi kritiktir.

`contracts/critical_messages.json` her ileti için üç bilgi taşır:

- `key` alanı dilden bağımsız ortak addır. Örneğin `auth.sign_in_failed` bir addır.
- `purpose` alanı iletinin ne zaman çıktığını yazar.
- `used_in` alanı iletinin kullanıldığı yerleri yazar.

Her yerin türü `surface` alanında yazar. Üç tür vardır:

| Tür | Yer | Anahtar |
| --- | --- | --- |
| `keycloak` | `identity/keycloak/themes/identity/<tema>/messages/` | `message_key` alanı |
| `backend` | Frappe uygulamasının `translations/<dil>.csv` dosyası | `source` alanındaki İngilizce kaynak metin |
| `ui` | `atonota-web` deposundaki ileti dosyası | `message_key` alanı |

Frappe İngilizce kaynak metni anahtar olarak kullanır. Bu yüzden `en` dili için metin kodda aranır. Diğer diller için metin `translations/<dil>.csv` dosyasında aranır.

### Kim denetler

- Bu depodaki sözleşme testi `keycloak` ve `backend` yerlerini denetler. Test `translated_languages` listesindeki her dilde her anahtarı arar.
- `ui` yerlerini `atonota-web` deposunun testi denetler. O test aynı listeyi okur. Bu iş B Takımının AJA-1735 işindedir.
- Bir dilde kritik anahtar eksikse test düşer. Eksik anahtar sürüme giremez.

### Bilinen eksik

`billing.payment_failed` anahtarı bugün yalnız arayüzde kullanılacak. `atonota-web` bu anahtarı henüz taşımıyor. AJA-1735 testi bu yüzden önce kırmızı olur.

### Hesap kilidi

`auth.account_locked` iletisi `auth.sign_in_failed` iletisiyle aynı metni taşır. Bu bilinçli bir karardır. Böylece ileti hesabın var olup olmadığını söylemez.

### Kesinti, bakım ve düzelme duyuruları

Operasyon ekibi kesinti, planlı bakım ve düzelme duyurusunu üç şablonla gönderir (`status.outage_announcement`, `status.maintenance_announcement`, `status.recovery_announcement`). Şablonlar her açık dilde bulunur. Bir dilde şablon metni eksikse sözleşme testi düşer. Tarih ve saat alıcının dilinde ve saat diliminde yazılır.

## 3. Bildirim dili

Bildirimin dilini sistem seçer. Sıra `contracts/locales.json` dosyasındaki `notification_locale_order` alanındadır:

1. Önce alıcının kendi dili seçilir. Alanın adı `recipient` olur.
2. Alıcının dili boşsa bölümün dili seçilir. Alanın adı `department` olur. Bu dili bir uygulama `locale_layer_resolvers` kancasıyla verir. Çekirdek bu katmanı boş bırakır.
3. Bölümün dili de boşsa kiracının dili seçilir. Alanın adı `tenant` olur. Kiracının dili `System Settings.language` alanındadır.
4. Kiracının dili de boşsa sistemin dili seçilir. Alanın adı `system` olur. Sistemin dili site ayarındaki `default_language` anahtarındadır.
5. Hepsi boşsa `en-GB` seçilir.

Bir değer yalnız dili açıksa sayılır. Örneğin alıcının dili `pl` ise bu adım atlanır. Sonra kiracının dili denenir.

Gönderenin oturumundaki dil e-postanın dilini seçmez.

Seçilen dilden bir yedek dil zinciri çıkar. Zincir CLDR üst dil kuralını izler. Örneğin `de-AT` için sıra `de-AT`, `de` ve `en-GB` olur. Ekran etiketleri ve bildirim e-postası aynı işlevi kullanır. İşlevin adı `resolve_locale_chain` olur.

Bu kural e-postaya ve uygulama bildirimine uygulanır. Tarih ve sayı da seçilen dilin biçimiyle yazılır. Örneğin Türkçe kullanıcıya giden e-postada tarih Türkçe yazılır.

## 4. Koşul kabul kaydı

Kullanıcı bağlayıcı bir metni kabul edince sistem yeni bir kayıt yazar. Şema `contracts/terms_acceptance.schema.json` dosyasıdır.

### Koşul sürümü

Bağlayıcı metin bir ülke ve bir dil için yayımlanır. Bu kayda koşul sürümü denir. Şemadaki yeri `$defs.terms_version` bölümüdür.

Koşul sürümü şu alanları taşır:

| Alan | Anlamı |
| --- | --- |
| `terms_id` | Koşulun kimliği. Örneğin `terms-of-use` |
| `terms_version` | Metnin sürümü. Yeni metin yeni sürüm alır |
| `jurisdiction` | Metnin bağlı olduğu ülke. İki büyük harfle yazılır. Örneğin `TR` |
| `locale` | Metnin dili. Örneğin `tr` ya da `en-GB` |
| `document_type` | Metnin türü |
| `text_sha256` | Metnin SHA-256 özeti. Sunucu bu özeti yayında hesaplar |

SHA-256 özeti, metinden hesaplanan 64 karakterlik bir parmak izidir. Metnin tek harfi değişse özet de değişir.

Metnin türü dört değerden biridir:

- `terms_of_use`: kullanım koşulu
- `data_processing_agreement`: veri işleme sözleşmesi
- `imprint`: künye
- `accessibility_statement`: erişilebilirlik beyanı

Sunucu yayımlanmış sürümün metnini değiştirmez ve silmez. Metin değişecekse yeni bir sürüm yayımlanır. Aynı sürüm başka bir metinle yayımlanmak istenirse sunucu bunu reddeder. Bu durumda eski özet geçerli kalır.

Metnin içeriğini hukuk danışmanı yazar. Bu sözleşme yalnız metnin nasıl saklandığını anlatır.

### Metin seçimi

Ülke, şirket kaydındaki ülkeden okunur. İstemciden gelen ülkeye güvenilmez. Sunucu metni bu ülkeye ve seçilen dile göre seçer. Sıra şöyledir:

1. Sunucu o ülkede seçilen dildeki metni arar.
2. Metin yoksa aynı ana dildeki metni arar. Örneğin `tr-TR` için `tr` metnine bakar.
3. Metin yine yoksa o ülkenin `en-GB` metnini seçer.
4. O ülkenin `en-GB` metni de yoksa o ülkede yayında olan ilk metni seçer. Bu metin başka bir dilde olabilir.
5. O ülkede hiç metin yoksa sunucu isteği reddeder.

Örneğin `GB` için Türkçe metin yoktur. Kullanıcı Türkçeyi seçerse ekranda `en-GB` metni görünür.

Örneğin `TR` için yalnız `tr` metni yayındadır. Kullanıcı `en-GB` seçerse ekranda `tr` metni görünür. Böylece kullanıcı kilitlenmez.

Şirket ülkesi bulunamazsa sunucu metin aramaz. Kapı kimseyi tutmaz ve `required` değeri `false` olur. Sunucu işletmecinin göreceği tek bir hata kaydı yazar. GET isteği ve hata yanıtı geri alındığı için kayıt ertelenmiş yazılır. Bir önbellek anahtarı kaydın bir kez yazılmasını sağlar. Kayıt başlığı `CC-P294: the company country is not configured` olur. Özeti olmayan eski sürüm güncel sürüm sayılmaz.

### Kabul kaydı

Kayıt şu alanları taşır:

| Alan | Anlamı |
| --- | --- |
| `acceptance_id` | Kaydın tek kimliği |
| `terms_id` | Koşulun kimliği. Örneğin `terms-of-use` |
| `terms_version` | Ekranda gösterilen metnin sürümü |
| `jurisdiction` | Şirket kaydından okunan ve ekranda gösterilen metnin ülkesi |
| `shown_locale` | Ekranda gösterilen metnin dili |
| `text_sha256` | Ekranda gösterilen metnin SHA-256 özeti |
| `user` | Kabul eden kullanıcının Keycloak kimliği (`sub`) |
| `accepted_at` | Kabul anı. UTC saatiyle ISO 8601 biçiminde yazılır |

- Kayıt yalnız eklenir. Ürün eski kaydı değiştirmez ve silmez.
- Yeni bir kabul yeni bir kayıttır.
- Aynı koşul, sürüm, ülke ve kullanıcı için tek kayıt olur. Veritabanındaki `unique_terms_acceptance` anahtarı bunu korur. Başka dilde aynı anda gelen ikinci istek ilk kaydı döndürür.
- `backfill_terms_jurisdiction` yaması eski sürüm ve kabul kayıtlarına şirket ülkesini yazar. Yama özet uydurmaz ve kaç kayda dokunduğunu yazar. Şirket ülkesi yoksa kayıtları değiştirmez ve hata kaydı yazar. Aynı kişinin aynı sürüm için birden çok eski kabulü varsa yalnız ilk kabul ülkeyi alır. Sonrakiler ülkesiz kalır, böylece benzersiz anahtar migrate işlemini durdurmaz. Yama atladığı kayıtları sayar, çıktıya ve hata kaydına yazar.
- Yama her sitede bir kez çalışır. Yalnız ülkesi boş kayıtlara dokunduğu için yeniden çalıştırmak güvenlidir. Şirket ülkesini girdikten sonra şu komutla yeniden çalıştırın: `bench --site <site> execute platform_core.identity.terms_acceptance.backfill_jurisdiction`.
- Aynı anda gelen ikinci kabul yinelenen kayıt ya da kilitlenme hatası alırsa sunucu işlemi geri alır. Sonra ilk kabul kaydını yeniden okur ve onu döndürür.
- Kullanıcı kayıt sırasında dili değiştirebilir. Bu durumda `shown_locale` son gösterilen metnin dilidir.
- Kullanıcının dilinde metin yoksa `shown_locale` alanına `en-GB` yazılır.
- Sunucu özeti yayımlanmış sürümden alır. Önce kayıtlı metnin özetini yeniden hesaplar. Özet uyuşmazsa kabulü reddeder.

## 5. Adres ve vergi numarası

Şema `contracts/billing_identity.schema.json` dosyasıdır.

### Adres şemasını ne belirler

Adres şemasını fatura ülkesi belirler. Alanın adı `billing_country` olur. Değer iki büyük harfli ülke kodudur.

Arayüz dili adres şemasını belirlemez. Örneğin İngilizce ekranı açan kullanıcı Türkiye adresi girebilir.

- Türkiye (`TR`) adresinde `line1`, `district` ve `province` zorunludur. `province` alanı ili tutar. Posta kodu girildiyse 5 rakam (`^[0-9]{5}$`) olur. Sitede `trl_address_catalogue_ready` açıksa il ve ilçe eşlemesi `TRL District` kataloğundan doğrulanır.
- Öncelikli pazarların (`DE`, `GB`, `US`, `JP` ve `TR`) alan sırası, zorunlu alanları ve posta kodu deseni `google/libaddressinput` (Apache-2.0) verisinden alınır.
- Posta kodunun zorunlu olduğu ülkeler şemadaki `required` listesindedir. Örneğin `DE`, `GB`, `US` ve `JP` bu ülkelerdendir. Posta kodu ülkenin `postal_code_pattern` desenine uymazsa sunucu adresi HTTP 422 ile reddeder.
- Tabloda olmayan ülkeler `default` biçimini kullanır ve hata dönmez.
- Kuzey Kıbrıs kodu `QN` fatura ülkesi olamaz. Bu kod yalnız bu sistemin içindedir. Sunucu bu ülkeyle gelen adresi HTTP 422 ile reddeder (D-20).
- Adres formu biçimini `platform_core.api.billing.get_address_format` okuma ucu verir. Dış adres doğrulama servisine istek atılmaz.

### Ad ve unvan

Ad tek alandır. Alanın adı `name` olur. Tek parçalı ad geçerlidir. Soyadı alanı yoktur. Uzun şirket unvanı kesilmez.

### Vergi numarası sonucu

Vergi numarası denetiminin sonucu `result` alanındadır. Üç değer vardır:

| Değer | Anlamı | Ekran ne yapar |
| --- | --- | --- |
| `valid` | Servis numarayı doğruladı. | İşe devam eder. |
| `invalid` | Ülke kuralı ya da servis numarayı reddetti. | "Numara yanlış" der. |
| `unavailable` | Servis yanıt vermedi. Numara hakkında bilgi yok. | "Numara yanlış" demez. Taslağı korur. Sonra yeniden dener. |

### `invalid` sonucunun iki kaynağı

`invalid` sonucunu iki kaynak verir:

1. Ülke kuralı numarayı reddeder. Bu durumda sunucu servisi hiç çağırmaz.
2. Vergi servisi numarayı reddeder.

Ülke kuralları şemadaki `x-tax-id-rules` bölümündedir. Kuralı olmayan ülkenin numarası doğrudan servise gider.

- Türkiye (`TR`) için numara iki biçimden birine uymalıdır. Birincisi 10 haneli VKN (vergi kimlik numarası) biçimidir. İkincisi 11 haneli TCKN (T.C. kimlik numarası) biçimidir. Son haneler sağlama hanesidir. Sağlama hanesi yanlışsa sonuç `invalid` olur.
- AB ülkesinin numarası o ülkenin KDV numarası kalıbına uymalıdır. Numaranın başındaki ülke kodu fatura ülkesinin kodu olmalıdır. Yunanistan için bu kod `EL` olur.
- AB numarasını VIES denetler. VIES, AB'nin KDV numarası denetim servisidir. Denetleyiciyi site ayarındaki `tax_id_vies_checker` anahtarı seçer.
- Şimdilik yalnız sahte denetleyici vardır. Değeri `fake` olur. Sahte denetleyici dışarıya istek atmaz.
- Sahte denetleyici `tax_id_fake_vies_rejected` listesindeki numaraları reddeder. `tax_id_fake_vies_silent` listesindeki numaralara yanıt vermez. Numaralar ülke koduyla yazılır. Örneğin `DE999999999` yazılır.
- Ayar yoksa AB numarasının sonucu `unavailable` olur.

Bu sonuç vergi tutarı değildir. Vergi tutarı `contracts/tax-result.md` sözleşmesindedir. O sözleşmenin kaynak işi AJA-1756'dır.

## 6. SMS bildirimi

Kod `apps/platform_core/platform_core/notification_sms.py` dosyasındadır. Kaynak iş CC-P306'dır.

### Metnin dili

SMS metni alıcının dilinde hazırlanır. Dil sırası 3. bölümdeki e-posta sırasıyla aynıdır.

### Parça hesabı

Sunucu SMS metninin parça sayısını gönderimden önce hesaplar. Parça, tek SMS içinde giden metin bölümüdür.

- Metnin bütün harfleri GSM-7 alfabesindeyse hesap GSM-7 ile yapılır. GSM-7, SMS'in 7 bitlik temel alfabesidir.
- GSM-7 dışında tek harf varsa hesap UCS-2 ile yapılır. Örneğin `ş`, `ğ` ve `ı` harfleri GSM-7 dışındadır.
- Tek parça GSM-7'de 160, UCS-2'de 70 birimdir.
- Metin tek parçaya sığmazsa her parça GSM-7'de 153, UCS-2'de 67 birim taşır. Kalan birimleri parça başlığı kullanır.
- GSM-7 ek tablosundaki harfler 2 birimdir. Örneğin `€` ve `{` böyledir.
- UCS-2'de temel düzlem dışındaki harf 2 birimdir. Örneğin bir emoji 2 birimdir.

### Gönderimin durması

Şablon en çok kaç parça olacağını `max_segments` alanında yazar. Parça sayısı bu sınırı aşarsa sunucu gönderimi durdurur.

Sunucu gönderimi durdurursa `status` alanı `blocked` olur. Nedeni `reason_code` alanı yazar:

| Neden kodu | Anlamı |
| --- | --- |
| `SMS_PHONE_MISSING` | Alıcının telefon numarası yok. |
| `SMS_PROVIDER_MISSING` | Site ayarında bilinen bir sağlayıcı yok. |
| `SMS_COUNTRY_SETTINGS_MISSING` | Alıcının ülkesi için SMS ayarı yok. |
| `SMS_SENDER_NAME_MISSING` | Ülke ayarında gönderici adı yok. |
| `SMS_TEMPLATE_REGISTRATION_MISSING` | Ülke ayarında şablonun kayıt numarası yok. |
| `SMS_SEGMENT_LIMIT_EXCEEDED` | Parça sayısı şablonun sınırını aşıyor. |
| `SMS_COMPANY_LIMIT_REACHED` | Şirketin günlük SMS sınırı doldu (CC-P431). |

Aynı olay aynı alıcıya ikinci kez gönderilirse `status` alanı `duplicate` olur. Sağlayıcı ikinci iletiyi göndermez.

### Ülke ayarı

Gönderici adı ve şablon kayıt numarası ülke başına site ayarından gelir. Anahtar `sms_country_settings` olur. Örnek:

```json
{
  "sms_provider": "fake",
  "sms_country_settings": {
    "TR": {
      "sender_name": "SAMPLE",
      "template_registrations": {"sample_notice": "TR-SAMPLE-0001"}
    }
  }
}
```

### Sağlayıcı

Sağlayıcıyı site ayarındaki `sms_provider` anahtarı seçer. Sahte sağlayıcının değeri `fake` olur.
Başka bir ad, bir uygulamanın `sms_providers` kancasından gelir (CC-P431).
`tr_localization` uygulaması `http_json` sağlayıcısını kaydeder. Adresi `sms_gateway.url` ayarındadır ve HTTPS olur.
API anahtarı sitenin şifreli parola tablosunda durur. Anahtar site ayarına ve kayda yazılmaz.
Sağlayıcı kabul ettiği ileti için takip numarası döndürür.
Sağlayıcı yanıt vermezse teslim `Unknown` olur. İleti kendiliğinden tekrar gönderilmez.
`sms_daily_limit_per_company` ayarı şirket başına günlük sınırı verir. Sınır dolunca yeni SMS gitmez.

- Sahte sağlayıcı dışarıya istek atmaz. İletiyi yalnız bellekte tutar.
- Ayar boşsa ya da ad bilinmiyorsa gönderim durur.
- Ticari ileti onayı bu sözleşmenin dışındadır.

## Başarı, hata ve belirsiz sonuç

- Alıcının dili boşsa kiracının dili seçilir.
- Bir dilde kritik anahtar eksikse sözleşme testi düşer.
- Vergi servisi yanıt vermezse sonuç `unavailable` olur.
- SMS parça sayısı şablonun sınırını aşarsa gönderim durur.

## Testi çalıştırma

```bash
python3 -I -m unittest discover -s contracts/tests -v
```
