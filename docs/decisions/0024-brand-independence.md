# Mimari karar: corecore ve idp pass markaya ve alan adına bağlı değildir

- Durum: kabul edildi.
- Tarih: 30 Kasım 2026 Pazartesi.
- Kaynak: proje sahibinin aynı günkü ilkesi, [AJA-4586](/AJA/issues/AJA-4586).
- Yazan: Team SAFe System Architect.
- Ölçülen kod: `metafrappe/backend` `b343ff86`, `metafrappe/frontend` `60ef57e1`.

## 1. Karar

1. Ürün kodu hiçbir marka adını ve alan adını bilmez.
2. Görünen her marka değeri marka klasöründen gelir.
3. Teknik adlar işi anlatır. Teknik adlar marka taşımaz. Teknik adlar ayar yapılmaz.
4. corecore ve idp pass ayrı marka klasörü taşır. İki ürün birbirinin dosyasını okumaz.
5. Başka marka kurmak için yalnız marka klasörü ve ortam ayarları değişir.
6. İlke yeni kod için bugün geçerlidir.

Örnek: bir kişi `brand/` klasörünü değiştirir. Giriş ekranı onun adını, logosunu ve rengini gösterir.

Bu karar [AJA-4396](/AJA/issues/AJA-4396) kararını genişletir. O karardaki `login.` ve `api.` önekleri artık ayardır. Backend PR #171 bu karar için bekletilmez.

## 2. Ölçüm sonucu

| Bulgu | Kanıt |
| --- | --- |
| Arayüzde marka ayarı yok. Ad koda yazılı. | `index.html`, `src/auth/messages.json`, `src/auth/product/messages.json`, `WorkspaceIdentity.tsx`, `AiStudio.tsx`, `ai-agent.ts` |
| Marka testi sahibin bugünkü değerlerini koda yazıyor. Marka değişince test düşer. | `deploy/tests/test_brand_hardcode.py`, `EXPECTED_PRODUCT_NAME` ve `EXPECTED_BRAND_DOMAIN` |
| Adres önekleri kodda sabit. | `deploy/release.py`, `platforms.py` |
| Marka ayarını birden çok okuyucu okuyor. | `deploy/brand.py`, `kc-dev.sh`, `brand_values.py`, e2e testleri, site `brand.mjs` |
| Renkler üç yerde yazılı. | giriş teması CSS dosyası, e-posta `template.ftl`, arayüz `design/source` |
| Backend'de 215 dosya yolu eski adı taşıyor. | `git ls-files` sayımı |
| Backend'de `ATONOTA_` ile başlayan 85 farklı metin var. Bazıları ad parçasıdır. | `git grep` sayımı |

## 3. Görünen marka değerleri

Alan adları kök ad olarak yazılır. Değerde `https://`, yol ve port olmaz.

### 3.1 Adlar, alan adları ve önekler

| Ayar | Ürün | Anlamı | Varsayılan |
| --- | --- | --- | --- |
| `APP_NAME` | corecore | uygulamanın görünen adı | yok |
| `BRAND_DOMAIN` | corecore | uygulamanın alan adı | yok |
| `PRODUCT_NAME` | idp pass | kimlik ürününün görünen adı | yok |
| `IDENTITY_DOMAIN` | idp pass | kimlik alan adı | yok |
| `IDENTITY_LOGIN_PREFIX` | idp pass | giriş adresinin öneki | `login` |
| `IDENTITY_API_PREFIX` | idp pass | program geçidinin öneki | `api` |
| `PLATFORM_PRESS_PREFIX` | corecore | Press adresinin öneki | `press` |
| `PLATFORM_TENANT_PREFIX` | corecore | kiracı bölgesinin öneki | `app` |
| `PLATFORM_SAMPLE_TENANT` | corecore | örnek kiracının adı | `demo` |
| `PLATFORM_CI_PREFIX` | corecore | derleme sunucusunun öneki | `ci` |

`login` değeri adreste `login.` olarak görünür. Ayara nokta yazılmaz.

Önek kuralları şunlardır:

1. Varsayılan önekler tek yerde yazılır. Bu yer marka ayarı okuyucusudur.
2. Her önek tek bir geçerli DNS parçasıdır. Önek boş olamaz.
3. Önek bir ortam adı olamaz. Örneğin `beta` reddedilir.
4. Üretilen bütün adresler birbirinden farklı olmalıdır. İki alan adı aynıysa da bu kural geçerlidir.
5. Adresleri yalnız `release.py` birleştirir. Öteki kodlar hazır adresi okur.
6. `platforms.py` öneki ortam ayarından alır.
7. Bütün okuyucular aynı anahtarları aynı kuralla kabul eder. Ortak bir örnek dosya testi bunu denetler.

Kimlik ayrılınca corecore, idp pass'i dış hizmet sayar. corecore giriş düğmesindeki adı ve giriş adresini ayardan alır. Anahtar adları aynı kalır.

### 3.2 Öteki görünen değerler

| Değer | Kaynağı |
| --- | --- |
| Logo, koyu tema logosu, sekme simgesi | marka klasörü |
| Ana renk, vurgu rengi, yazı tipi | `tokens.json` |
| Sayfa başlığı ve arayüzdeki ad | `APP_NAME` |
| Giriş ekranı adı, e-posta gönderen adı, geçiş anahtarında görünen ad | `PRODUCT_NAME` |
| Giriş düğmesi ve tanıtım metnindeki ad | metinde `{brand}` boşluğu, değer `PRODUCT_NAME` |
| Asistanın adı ve asistana verilen yönerge | `APP_NAME` |
| E-posta gönderen adresi, sertifika e-postası | ortam ayarı (bugün de ayardır) |
| Hesap silme sayfasının adresi | ortam ayarı (bugün de ayardır) |
| Giriş sunucusu adresi ve dönüş adresleri | `release.py` ürettiği adresler |
| Dış sağlayıcı kimlikleri, örneğin Google | ortam ayarı |
| Kaynak kod bağlantısı, destek, gizlilik ve koşul adresleri | bugün kullanılan ya da sonradan eklenen her biri ayar olur |
| `corecore.app` tanıtım sitesinin alan adı | MVP işi değil, yapılınca ayar olur |

Takım bu listeyi derlenmiş çıktıda da denetler. Yeni bulunan görünen değer bu listeye eklenir. Press ekranlarındaki marka alanları henüz ölçülmedi.

## 4. Marka klasörü

```text
brand/
  brand.env        adlar, alan adları, önekler
  tokens.json      renkler ve yazı tipi
  logo.svg         ana logo
  logo-dark.svg    isteğe bağlı koyu tema logosu
  favicon.svg      sekme simgesi
  fonts/           isteğe bağlı yazı tipi ve onun lisans dosyası
  retired-names.txt  terk edilen eski adlar
```

1. Klasörün yeri `BRAND_DIR` ayarıdır. Ayar yoksa depodaki `brand/` kullanılır.
2. Depodaki `brand/` proje sahibinin güncel markasını taşır.
3. `examples/brand/` klasörü örnek markayı taşır.
4. İki depo aynı dosya düzenini kullanır.
5. Yalnız kendi ürününün anahtarları o deponun dosyasında durur. Ayrılma bitene kadar tek dosya kalır.

Teslim kuralları şunlardır:

1. İmajlar ve arayüz paketi marka taşımaz. Marka dağıtım anında bağlanır. Bu kural "bir kez derle, her ortamda kullan" düzenini korur.
2. Arayüz ad, renk ve logo bilgisini açılışta okur. Sunucu bu dosyaları marka klasöründen verir.
3. Keycloak teması marka dosyalarını bağlanan klasörden okur. E-posta renkleri de aynı `tokens.json` dosyasından gelir.
4. Takım 2. ve 3. maddeyi önce küçük bir denemeyle doğrular. Deneme olmazsa mimara geri döner.
5. Logo yalnız resim dosyası olarak gösterilir. Sayfanın içine kod olarak gömülmez.
6. Denetim, betik ya da dış bağlantı taşıyan SVG dosyasını reddeder.
7. Denetim, okunabilirlik eşiğini geçmeyen rengi reddeder. Eşik WCAG 2.2 AA ölçüsüdür.
8. Hareketli logonun bütün davranışı `logo.svg` içindedir. Temada logoya özel kod olmaz. Logo çizimi [AJA-4308](/AJA/issues/AJA-4308) onayını bekler.

## 5. Marka testi

Test iki depoda da çalışır. Arayüz deposu da corecore'un parçasıdır.

| Değer türü | Denetim yolu |
| --- | --- |
| `APP_NAME`, `PRODUCT_NAME`, iki alan adı | marka klasörü dışında metin taraması |
| Ana renk ve vurgu rengi | marka klasörü dışında renk taraması |
| Logo ve sekme simgesi | marka klasörü dışında bu dosyalar bulunmaz |
| Altı adres öneki | örnek markada farklı öneklerle davranış testi |

1. Test anahtar listesini marka ayarı okuyucusundan alır.
2. Denetim yolu yazılmamış bir anahtar varsa test düşer.
3. Test boşluklu, tireli ve bitişik yazımı da arar.
4. Alan adının ilk parçası da aranır. Böylece teknik addaki marka da yakalanır.
5. Bugün var olan bulgular bir taban listesine yazılır. Liste yalnız küçülür. Yeni bulgu testi düşürür.
6. Eski adlar `retired-names.txt` dosyasından okunur. Test kodunda marka adı yazılı olmaz.
7. Sahibin bugünkü değerini bekleyen testler ürün testlerinden çıkar. Karar bu belgede ve karar kaydında durur.
8. Depo adresi gibi gerekli istisnalar nedenleriyle bir listede durur.
9. Tarihsel kayıt belgeleri tarama dışında kalır.

Taban listesinin denetimi yalnız varsayılan marka klasörüyle çalışır.

## 6. Başka marka denemesi

CI'ya `other-brand` adlı bir iş eklenir. `build-and-test` toplayıcısı bu işi de bekler.

Örnek değerler şunlardır. `.test` ile biten adresler gerçek değildir.

| Ayar | Örnek değer |
| --- | --- |
| `APP_NAME` | `Ornek Uygulama` |
| `PRODUCT_NAME` | `Ornek Giris` |
| `BRAND_DOMAIN` | `app-brand.example.test` |
| `IDENTITY_DOMAIN` | `id-brand.example.test` |
| `IDENTITY_LOGIN_PREFIX` | `signin` |
| `IDENTITY_API_PREFIX` | `gateway` |

Öteki dört önek de varsayılandan farklı seçilir. Örnek logo ve renk de farklıdır.

İşin adımları şunlardır:

1. İş `BRAND_DIR` ayarını örnek klasöre çevirir. Depo dosyaları değişmez.
2. İş dört ortamın adreslerini üretir. Her adres örnek alan adı ve öneklerle uyuşmalıdır.
3. İş dağıtım ve kimlik testlerini koşar.
4. İş imajları ve arayüz paketini derler.
5. İş uçtan uca giriş testini `signin` adresiyle koşar. Giriş belirtecinin yayıncı adresi de bu adres olmalıdır.
6. Tarayıcı testi başlığı, adı, logoyu, rengi ve e-postayı denetler.
7. İş üretilen ayarları, sayfaları ve e-postaları tarar. Varsayılan marka değeri bulunursa iş düşer.
8. Henüz değişmemiş teknik adlar taban listesinden okunur.

Yerel adres çözümü yalnız test ortamında yapılır. İş DNS kaydına ve canlı sunucuya dokunmaz. `.github` değiştiği için önce SecOps inceler.

## 7. Markasız ad düzeni

Her ad bir alanla başlar. Alan işi anlatır.

| Alan | Kullanımı |
| --- | --- |
| `identity` | kimlik ürünü |
| `platform` | uygulama platformu |
| `deploy` | dağıtım hattı |
| `ui` | arayüz stil adları |

Yeni teknik adda "atonota", "idpass", "idp pass" ve "corecore" geçmez.

| Bugünkü ad | Yeni ad |
| --- | --- |
| `identity/atonota_login`, paket `atonota_login` | `identity/identity_login`, `identity_login` |
| komut `atonota-login` | `identity-login` |
| `platform_core.api.atonota_login` | `platform_core.api.identity_login` |
| klasör `platform_core/identity/atonota` | `platform_core/identity/login_link` |
| şema adları `Atonota…` | `IdentityLogin…` |
| ayar `atonota_verification_secret` | `identity_verification_secret` |
| tema `themes/atonota`, tema adı `atonota` | `themes/identity`, `identity` |
| akışlar `atonota-browser…` | `identity-browser…` |
| Java paketi `net.atonota.keycloak` | `platform.identity` |
| sağlayıcı kimlikleri `atonota-…` | `identity-…` |
| stil adları `--at-…`, `at-…` | `--ui-…`, `ui-…` |
| `ATONOTA_ID_HOST`, `ATONOTA_ID_API_HOST`, `ATONOTA_ID_BASE_HOST` | `IDENTITY_LOGIN_HOST`, `IDENTITY_API_HOST`, `IDENTITY_BASE_HOST` |
| `ATONOTA_SMTP_*`, `ATONOTA_MCP_*`, `ATONOTA_APPLE_*` ve öteki giriş sağlayıcıları | `IDENTITY_` ile aynı ad |
| `ATONOTA_BASE_HOST`, `ATONOTA_PRESS_*`, `ATONOTA_SITE_*`, `ATONOTA_TENANT_*` | `PLATFORM_` ile aynı ad |
| `ATONOTA_ENV`, `ATONOTA_ROOT`, `ATONOTA_SSH_*`, `ATONOTA_IMAGE_*` | `DEPLOY_` ile aynı ad |
| `/etc/atonota`, `/srv/atonota`, `atonota-*` sunucu adları | corecore'da `platform`, idp pass'te `identity` |
| `atonota-web` paketi ve paket dosyası | `platform-web` |
| belge adı `atonota-login-platforms.md` | `identity-login-platforms.md` |

Listede olmayan ad, kullanıldığı işe göre bir alan alır. Takım tam eşleme tablosunu ilk PR'da yazar. `IDENTITY_BRAND_NAME` markasız olduğu için kalır. `platform` realm adı da kalır.

Depo adları [AJA-4543](/AJA/issues/AJA-4543) kararına göre kalır.

## 8. Sıra

### 8.1 Hemen

1. Yeni kodda marka adı, alan adı ve önek sabit yazılmaz.
2. Yeni teknik ad 7. bölüme uyar.
3. İnceleyen ajan bu iki kurala uymayan yeni kodu geri çevirir.
4. Var olan açık PR'larda ad değiştirilmez.

### 8.2 Marka işleri

Bu işler PR #171 birleşince ve [AJA-4543](/AJA/issues/AJA-4543) taşıması bitince başlar. idp pass parçasında PM önce [AJA-4564](/AJA/issues/AJA-4564) kararını denetler.

1. M1: önek ayarları, genişleyen marka testi ve taban listesi.
2. M2: marka klasörü, backend ve Keycloak teması.
3. M3: marka klasörü ve arayüz.
4. M4: `other-brand` CI işi.

### 8.3 Teknik ad parçaları

Bu parçalar marka işlerinden sonra gelir. Koşulları [AJA-4307](/AJA/issues/AJA-4307) işindedir. Her parça ayrı daldır ve ayrı PR'dır. Her parça önce testle başlar.

1. T1: arayüz paket adı.
2. T2: Python paketi, Frappe yolları ve sözleşme. İki depo uyumlu birleşir.
3. T3: kimlik ortam değişkenleri.
4. T4: platform ve dağıtım ortam değişkenleri.
5. T5: tema, akış adları ve stil adları.
6. T6: Java paketi ve sağlayıcı kimlikleri.
7. T7: sunucu yolları, kullanıcıları ve Jenkins adları. DevOps mühendisi sunucu tarafını yapar.
8. T8: tarihsel olmayan belge adları.

Eski ad için takma ad yazılmaz. Dayanak, ürünün canlıda olmamasıdır ([AJA-4396](/AJA/issues/AJA-4396)). T5, T6 ve T7 başlamadan DevOps mühendisi kurulu ortam olup olmadığını yazar. Kurulu ortam varsa takım önce taşıma adımlarını mimara sunar.

## 9. Sınırlar ve riskler

"Yalnız ayar değişir" sözü yeni kurulum için tam geçerlidir. Çalışan bir kurulumda ad ve renk değişimi de ayar işidir. Kimlik alan adı değişimi ise ek işler ister:

1. Geçiş anahtarları alan adına bağlıdır. Kullanıcılar anahtarlarını yeniden kaydeder.
2. Giriş belirtecinin yayıncı adresi değişir. Oturumlar kapanır.
3. Frappe'deki kimlik bağları yayıncı adresini tutar. Bu bağlar taşınır.
4. Dış giriş sağlayıcılarında dönüş adresleri elle güncellenir.
5. DNS, sertifika ve e-posta gönderen kayıtları elle güncellenir.

Bu yüzden canlıya çıkmadan önce bir "alan adı değiştirme" işletim belgesi yazılmalıdır.

Bu karar lisans konusunda bir karar vermez.
