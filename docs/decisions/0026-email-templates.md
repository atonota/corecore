# Mimari karar: iki ürünün e-postaları tek araçla ve tek değer dosyasıyla yapılır

- Durum: kabul edildi.
- Tarih: 3 Aralık 2026 Perşembe.
- Kaynak: proje sahibinin isteği [AJA-6992](/AJA/issues/AJA-6992), ürün işi [AJA-6994](/AJA/issues/AJA-6994), karar işi [AJA-6996](/AJA/issues/AJA-6996).
- Yazan: Team SAFe System Architect.
- Gereksinimler: G-17, G-47, G-144 ve G-152.
- Ölçülen kod: `atonota/corecore` `07b55116`.

## 1. Karar

1. E-posta düzeni MJML ile yazılır. MJML, e-posta için yapılmış bir işaretleme dilidir. MJML derlemede düz HTML üretir.
2. MJML yalnız derleme sırasında çalışır. Sunucuda MJML çalışmaz.
3. idp pass e-postaları FTL olarak kalır. Derleme FTL dosyalarını üretir. Keycloak bu dosyaları bugünkü gibi okur.
4. corecore e-postaları Jinja şablonu olarak kalır. Derleme bu şablonları da üretir. Frappe bu şablonları bugünkü gibi okur.
5. İki ürün aynı düzeni, aynı değer dosyasını ve aynı çeviri dosyalarını kullanır.
6. Şablonlar kodda kalır. Mailgun'ın şablon ekranı kullanılmaz.
7. Çıktıda Keycloak, Frappe, Press ve Mailgun adı geçmez.

Örnek: bir kişi düğme rengini değiştirmek ister. Kişi rengi tek dosyada değiştirir. Derleme iki ürünün altı e-postasını yeniden yazar.

## 2. Bugünkü durum

| Bulgu | Kanıt |
| --- | --- |
| idp pass e-postaları FTL şablonudur. Renkler şablonun içinde yazılıdır. | `identity/keycloak/themes/identity/email/html/template.ftl` |
| idp pass yalnız Türkçe ve İngilizce taşır. | `identity/keycloak/themes/identity/email/theme.properties`, `locales=tr,en` |
| corecore e-postaları Jinja şablonudur. Ortak düzen ayrı bir dosyadadır. | `apps/press_tr/press_tr/templates/emails/ptr_base.html` |
| corecore yalnız Türkçe çeviri taşır. İngilizce kaynak metindir. | `apps/press_tr/press_tr/translations/tr.csv` |
| Açık diller listesinde Almanca yoktur. | `contracts/locales.json`, `open_languages` |
| Panel ve giriş ekranı aynı değer dosyasını kullanır. E-posta bu dosyayı kullanmaz. | `design/shared/tokens.json`, `design/shared/targets.json` |
| idp pass e-postaları Mailpit kutusunda gerçek Keycloak ile denenir. | `identity/keycloak/themes/identity/test/tests/email.spec.ts` |
| E-posta teması Keycloakify arşivine taşınacak. FTL kalır. E-posta React ile yazılmaz. | [AJA-4511](/AJA/issues/AJA-4511), Keycloakify karar notu D-17, P7 adımı |

Bugün iki ürün aynı rengi iki ayrı yerde yazar. Renkler bu yüzden zamanla ayrışabilir.

## 3. Araç seçimi

### 3.1 Seçilen araç: MJML

MJML şu nedenlerle seçildi:

1. MJML yalnız HTML üretir. Çıktı FTL ya da Jinja için bir kalıp olur.
2. Çıktı bir programlama diline bağlı değildir. Keycloak Java ile çalışır. Frappe Python ile çalışır. İkisi de aynı çıktıyı kullanır.
3. MJML çıktısı e-posta programlarında doğru görünür. Örneğin Outlook ve Gmail tabloya dayalı düzeni doğru çizer.
4. Telefon görünümü MJML'in varsayılan davranışıdır.
5. MJML React gerektirmez. Bu yüzden AJA-4511 kararıyla çakışmaz.
6. MJML'in lisansı MIT'tir.

Sürüm tam yazılır. Başında `^` ya da `~` olmaz. Paket yalnız derleme aracının paket dosyasında durur.

### 3.2 Reddedilen seçenekler

| Seçenek | Ret nedeni |
| --- | --- |
| React Email | E-posta React ile yazılır. D-17 kararı "e-posta React ile yazılmaz" der. Python tarafına da React derlemesi girer. |
| Keycloakify e-posta desteği | Yalnız Keycloak için çıktı üretir. corecore bu çıktıyı kullanamaz. E-postalar yine React ile yazılır. |
| Elle yazılan HTML, bugünkü yol | İki ürün iki ayrı düzen taşır. Renk iki yerde yazılır. Bugünkü ayrışma sürer. |
| Mailgun şablon ekranı | Şablon kodun dışına çıkar. Değişiklik incelemeden geçmez. Gönderim hizmeti değişince şablonlar kaybolur. |

## 4. Ortak değer dosyası

### 4.1 Yeri ve biçimi

Dosyanın yeri `design/email/tokens.json` olur. Dosya JSON biçimindedir.

Dosya renk değeri yazmaz. Dosya ortak tasarım değerlerinin adını yazar. Ad süslü parantez içinde durur.

```json
{
  "schema": "email-tokens/v1",
  "color": {
    "page": "{color-bg-layout}",
    "card": "{color-bg-panel}",
    "text": "{color-text}",
    "text-quiet": "{color-text-quiet}",
    "link": "{color-link}",
    "button": "{color-primary}",
    "button-text": "{color-text}"
  },
  "font": {
    "family": ["Outfit", "Segoe UI", "Helvetica", "Arial", "sans-serif"],
    "body": "16px",
    "small": "14px",
    "title": "22px"
  },
  "layout": {
    "max-width": "560px",
    "card-radius": "16px",
    "button-radius": "10px"
  },
  "logo": {
    "file": "logo-email.png",
    "width": "120px"
  }
}
```

Değerlerin kaynağı şöyledir:

1. Renk adları `design/shared/tokens.json` dosyasından çözülür. Bu dosya panelin kopyasıdır.
2. Marka klasörü gelince marka rengi oradan gelir. Bu kural [0024](0024-brand-independence.md) kararındadır.
3. Logo marka klasöründen gelir. E-posta logosu PNG dosyasıdır. Birçok e-posta programı SVG göstermez.
4. Ürün adı marka ayarından gelir. idp pass `PRODUCT_NAME` ayarını kullanır. corecore `APP_NAME` ayarını kullanır.

Örnek: `color-primary` değeri `#00aacc` ise düğme bu renkte çizilir.

### 4.2 Dosyanın iki ürüne ulaşması

Derleme aracı `design/email/build.mjs` dosyasıdır. Araç `design/shared/build-css.mjs` aracının düzenini izler.

1. Araç değer dosyasını ve ortak tasarım değerlerini okur.
2. Araç MJML kaynaklarını HTML'e çevirir.
3. Araç kalıptaki boşlukları her ürünün diline çevirir.
4. Araç idp pass için FTL dosyalarını yazar.
5. Araç corecore için Jinja dosyalarını yazar.
6. Araç `--check` ile çalışınca hiçbir dosya yazmaz. Üretilen dosya kaynaktan farklıysa araç hata verir.

Kalıptaki boşluklar ürün dilinden bağımsızdır. Örnek boşluklar şunlardır:

| Kalıp boşluğu | idp pass çıktısı | corecore çıktısı |
| --- | --- | --- |
| `[[t:greeting]]` | `${msg("greeting")}` | `{{ _("Hello", context="press_tr.email") }}` |
| `[[v:link]]` | `${link}` | `{{ link }}` |
| `[[brand]]` | `${realmName}` | `{{ brand_name }}` |

Hedef dosyalar `design/email/targets.json` dosyasında yazılır. idp pass hedefi AJA-4511 ile Keycloakify arşivine taşınır. O zaman yalnız hedef yolu değişir.

Üretilen dosyalar depoya commit edilir. Bu dosyalar elle değiştirilmez. Dosyanın başında "Bu dosya üretilir" uyarısı durur.

Renkler şablona derlemede yazılır. Başka marka kurulurken araç `BRAND_DIR` ayarıyla yeniden çalışır. `other-brand` işi bu yolu dener. Bu kural 0024 kararındaki başka marka denemesine eklenir.

### 4.3 Klasör düzeni

```text
design/email/
  tokens.json          e-posta değerleri ve ortak değer adları
  targets.json         iki ürünün hedef dosyaları
  build.mjs            derleme aracı, --check denetimi
  layout/              ortak çerçeve, düğme ve alt not
  emails/<ad>.mjml     her e-postanın HTML gövdesi
  emails/<ad>.txt      her e-postanın düz metni
  messages/tr.json     Türkçe metinler
  messages/en.json     İngilizce metinler
  messages/de.json     Almanca metinler
  samples/<ad>.json    deneme verisi
```

## 5. Çeviri dosyaları

1. Çevirilerin tek kaynağı `design/email/messages/` klasörüdür. Her dil bir JSON dosyasıdır.
2. Anahtar adı iki üründe aynıdır. Örneğin `greeting` anahtarı iki üründe de aynı selamı verir.
3. Araç idp pass için `messages_tr.properties`, `messages_en.properties` ve `messages_de.properties` dosyalarını yazar.
4. Araç corecore için `translations/tr.csv` ve `translations/de.csv` dosyalarına yazar. İngilizce kaynak metindir.
5. Araç CSV'de yalnız `press_tr.email` bağlamındaki satırları yazar. Öteki satırlara dokunmaz.
6. idp pass `theme.properties` dosyasında `locales=tr,en,de` olur.

Almanca bugün açık dil değildir. Proje sahibi AJA-6992 ile Almanca e-posta istedi. PO, `contracts/locales.json` dosyasına `de` eklenmesini ayrı bir işle açar. O iş bitmeden Almanca e-posta canlıda gönderilmez.

## 6. 36 çıktının üretimi

Çıktı sayısı şöyle bulunur: 6 e-posta, 3 dil ve 2 biçim. Sonuç 36 çıktıdır.

| Ürün | E-postalar | Çıktı |
| --- | --- | --- |
| idp pass | adres doğrulama, parola sıfırlama | 2 × 3 × 2 = 12 |
| corecore | takım daveti, ödeme hatası, fatura, site kapanma uyarısı | 4 × 3 × 2 = 24 |

corecore şablon adları `invite_team_member`, `payment_failed`, `ptr_invoice` ve `notify_before_site_archival` adlarıdır.

Şablon sayısı ile çıktı sayısı farklıdır. Araç her e-posta için iki şablon yazar: HTML ve düz metin. Dil, gönderim anında çeviri dosyasından seçilir.

36 çıktıyı ürünün gerçek motoru üretir:

1. idp pass çıktılarını gerçek Keycloak üretir. Test e-postayı Mailpit kutusundan okur. Test bugün `email.spec.ts` dosyasındadır.
2. corecore çıktılarını Frappe üretir. Frappe `templates/emails/<ad>.html` dosyasını okur. Frappe düz metin için aynı adlı `.txt` dosyasını okur.
3. Her test deneme verisini `design/email/samples/` klasöründen alır.
4. Testler 36 çıktıyı bir CI eserine yazar.
5. Ortak denetim 36 çıktının hepsini okur. Bir çıktı eksikse denetim düşer.

Ortak denetim şunları arar:

- Yasak adlar. Liste aşağıdaki 7. bölümdedir.
- 14 pikselden küçük yazı.
- İlk sırada Outfit olmayan yazı tipi listesi.
- Dış betik, dış stil ve dış yazı tipi.
- Düz metinde eksik bağlantı. HTML'deki her bağlantı düz metinde de bulunur.
- Çevrilmemiş anahtar. Örneğin `[[t:` ile başlayan metin hatadır.

Görsel karşılaştırma 320 ve 600 piksel genişlikte yapılır. Bu düzen bugünkü idp pass testinde vardır.

## 7. Beyaz etiket kuralı

Beyaz etiket, ürünün altyapı adlarını göstermemesi demektir.

1. Çıktıda şu adlar geçmez: Keycloak, Frappe, Press ve Mailgun.
2. Kural konu satırını, HTML gövdesini, düz metni ve gönderen adını kapsar.
3. Kural bağlantı adreslerini de kapsar. Örneğin `frappe.cloud` adresi yasaktır.
4. Mailgun'ın tıklama izleme ve açılma izleme ayarı kapalı olur. Açık kalırsa Mailgun bağlantıları kendi adresiyle değiştirir.
5. Denetim büyük ve küçük harfe bakmaz. Örneğin `KEYCLOAK` da yakalanır.
6. Yasak adlar `design/email/forbidden-names.txt` dosyasında durur. Eski marka adları marka klasöründeki `retired-names.txt` dosyasından da okunur.

Bu kural yalnız e-posta çıktısı içindir. Kaynak kod ve yorumlar bu kurala girmez.

## 8. Yazı kuralı

1. Okunan her yazı en az 14 pikseldir. Gövde yazısı 16 pikseldir.
2. Her `font-family` listesinde Outfit ilk sıradadır.
3. Listenin devamı güvenli yedek yazı tipleridir: Segoe UI, Helvetica, Arial ve sans-serif.
4. E-posta dış yazı tipi yüklemez. Bu yüzden çoğu okur yedek yazı tipini görür. Düzen yedek yazı tipiyle de bozulmamalıdır.
5. Yazı boyutu piksel olarak yazılır. Birçok e-posta programı `rem` birimini doğru çizmez.

## 9. Sınırlar

- Bu karar sunucu ayarına dokunmaz. Mailgun ayarını işletim takımı yapar.
- Gönderim kuralları G-47 kararında kalır. Bu karar yalnız şablonu ve görünümü anlatır.
- Keycloak'a Java kodu eklenmez. Bu kural G-152 kararındadır.
- Öteki e-postalar da aynı düzene geçmelidir. Örneğin `payment_method_invalid` ve `executeActions` e-postaları. PO bu e-postalar için ayrı iş açar.
- Uygulama sırasında bir madde çalışmazsa takım mimara geri döner. Örneğin MJML çıktısı FTL boşluklarını bozarsa.
