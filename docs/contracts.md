# Bileşenler arası sözleşmeler

Ürün adı `PRODUCT_NAME` ayarından gelir. Alan adı `BRAND_DOMAIN` ayarından gelir.
İki değer [ortak marka dosyasında](../brand.env) tutulur.
Bu belgedeki `<PRODUCT_NAME>` ve `<BRAND_DOMAIN>` alanlarını bu değerlerle doldurun.

Bu dosya backend bileşenlerinin ortak adlarını tutar. İşler paralel yürür. Bu yüzden herkes aynı adları kullanmalıdır. Bir adı değiştirmek gerekirse raporda isteyin. Orkestratör bu dosyayı günceller.

Ayrıntılı istek ve yanıt biçimi `contracts/` klasöründeki OpenAPI dosyalarındadır. OpenAPI, uçları tarif eden belge biçimidir. Her uç sahibi kendi dosyasını yazar:

| Dosya | Sahip iş | Durum |
| --- | --- | --- |
| `contracts/platform_core-identity.openapi.yaml` | platform-core-kimlik | Etkin |
| `contracts/platform_core-identity-console.openapi.json` | platform-core-kimlik | Etkin |
| `contracts/platform_core-shell.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-collection.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/press_tr.openapi.yaml` | press-tr | Etkin |
| `contracts/press_tr-support.openapi.yaml` | press-tr | Etkin |
| `contracts/press_tr_finance.openapi.yaml` | press-tr | Etkin |
| `contracts/identity_sync.openapi.yaml` | identity-sync | Etkin |
| `contracts/invoice_relay.openapi.yaml` | invoice-relay | Etkin |
| `contracts/account_api.openapi.json` | hesap-api | Dağıtımda yok |
| `contracts/login_audit.openapi.json` | kimlik-realm | Etkin |
| `contracts/platform_core-model-gateway.openapi.yaml` | platform-core-gecit | Etkin |
| `contracts/platform_core-ai.openapi.yaml` | platform-core-yz | Etkin |
| `contracts/platform_core-access.openapi.yaml` | erisim-kurali | Etkin |
| `contracts/platform_core-mobile.openapi.yaml` | platform-core-mobil | Etkin |
| `contracts/platform_core-help.openapi.yaml` | platform-core-yardim | Etkin |
| `contracts/platform_core-articles.openapi.yaml` | platform-core-yardim | Etkin |
| `contracts/platform_core-reports.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-signature-verification.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-reseller.openapi.yaml` | platform-core-bayi | Etkin |
| `contracts/platform_core-region-catalogue.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-app-modules.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/locales.json` | platform-core-kabuk | Etkin |
| `contracts/currencies.json` | platform-core-kabuk | Etkin |
| `contracts/critical_messages.json` | platform-core-kabuk | Etkin |
| `contracts/terms_acceptance.schema.json` | platform-core-kimlik | Etkin |
| `contracts/consent_preference.schema.json` | platform-core-kimlik | Etkin |
| `contracts/data_protection.schema.json` | platform-core-kimlik | Etkin |
| `contracts/parental_consent.schema.json` | platform-core-kimlik | Etkin |
| `contracts/billing_identity.schema.json` | press-tr | Etkin |
| `contracts/platform_core-customization.openapi.yaml` | platform-core-ozellestirme | Etkin |
| `contracts/platform_core-subscription.openapi.yaml` | platform-core-abonelik | Etkin |
| `contracts/platform_core-invoices.openapi.yaml` | platform-core-abonelik | Etkin |
| `contracts/platform_core-billing.openapi.yaml` | platform-core-abonelik | Etkin |
| `contracts/platform_core-notification-deliveries.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-observability.openapi.yaml` | platform-core-olcum | Etkin |
| `contracts/platform_core-tour.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-discovery.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-list-view.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-table-import.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-work-calendar.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-closed-language.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-translation-review.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-membership-retention.openapi.yaml` | platform-core-kimlik | Etkin |
| `contracts/platform_core-record-identity.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-party-address.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-party-channels.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-notifications.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-approvals.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-idempotency.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-support.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-suite-mail.openapi.yaml` | platform-core | Etkin |
| `contracts/platform_core-domains.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-webhooks.openapi.yaml` | platform-core-kabuk | Etkin |
| `contracts/platform_core-data-region.openapi.yaml` | platform-core | Etkin |
| `contracts/tax_result.openapi.json` | vergi-sonucu | Etkin |
| `contracts/tr_localization.openapi.yaml` | tr-yerellestirme | Etkin |
| `contracts/erpnext_bridge.openapi.yaml` | platform-core | Etkin |

“Etkin” durumu, sözleşmedeki uçların kodda çalıştığını gösterir. “Dağıtımda yok” durumu başka bir şey gösterir. Uçlar kodda vardır ve testleri geçer. Ancak hiçbir compose dosyası bu hizmeti başlatmaz. Kullanıcı bu uçlara ulaşamaz. Örneğin hesap geçidi `identity/account_api` klasöründedir. Kenar vekili `__ID_API_HOST__` adresindeki her yola 404 döndürür.

Bazı sözleşmeler ayrı bir hizmette çalışır. Bu sözleşme ancak hizmeti compose dosyasında varsa “Etkin” olur. Örneğin `identity_sync` sözleşmesi `identity-sync` hizmetine bağlıdır. Eşleme `deploy/contract_deployment.py` dosyasındadır. `deploy/tests/test_cc_p200.py` testi bu kuralı denetler. `contracts/` klasörüne eklenen her sözleşme bu tabloya da yazılır. `dev/ai_readiness/test_call_registry.py` testi tabloda olmayan sözleşmeyi yakalar.

Dil, para birimi ve bildirim sözleşmesinin JSON veri dosyaları uç tanımlamaz. Bu yüzden `paths` alanları boştur. Her dosya sürümünü `info.version` alanında taşır.

## 1. Marka

- Kimlik ürününün adı `PRODUCT_NAME` ayarından gelir.
- Düğme metni `<PRODUCT_NAME> ile oturum aç` olur.
- Kimlik ürününün alan adı `IDENTITY_DOMAIN` ayarından gelir. Ayar `brand.env` dosyasındadır.
- Giriş adresi üretimde `https://pass.<IDENTITY_DOMAIN>` olur. alpha, beta ve rc ortamlarında adres `https://pass.<ortam>.<IDENTITY_DOMAIN>` olur (AJA-6687, bölüm 4).
- Kimlik geçidinin adresi üretimde `https://api.<IDENTITY_DOMAIN>` olur. Öteki ortamlarda adres `https://api.<ortam>.<IDENTITY_DOMAIN>` olur. Geçit bugün her yola 404 verir.
- Kod marka adını ve alan adını ayardan okur. Kodda sabit yazmayın.

## 2. Keycloak

### Realm ve adresler

- Realm adı `platform` olur.
- Tarayıcının gördüğü adres `keycloak_public_url` ayarıdır.
- Belirteçteki `iss` değeri `<keycloak_public_url>/realms/platform` olur.
- Sunucu Keycloak'a başka adresten ulaşacaksa `keycloak_internal_url` ayarını kullanın. Bu ayar boşsa genel adres kullanılır.
- Realm'in görünen adı `PRODUCT_NAME` ayarından gelir. Realm adı ve istemci kimlikleri değişmez. Giriş, hesap ve e-posta teması yansız `identity` adını taşır (AJA-5435).
- Tema Keycloak'ın kendi tema yapısıyla kurulur (Proje kaydı O-4).
- Varsayılan dil `en-GB` olur (Karar 44). Açık diller `contracts/locales.json` dosyasındadır. Kurallar 13. bölümdedir.

### İstemciler

İstemci, Keycloak'a bağlanan uygulamadır. Bu turdaki istemciler şunlardır:

| İstemci | Tür | Akış | Dönüş adresi | Çıkış bildirimi |
| --- | --- | --- | --- | --- |
| `site-tenant1` | Gizli sırlı | Yetkilendirme kodu ve PKCE (S256) | `<kiracı adresi>/api/method/sign_in.complete` | `<kiracı adresi>/api/method/platform_core.api.keycloak_backchannel_logout` |
| `press` | Gizli sırlı | Yetkilendirme kodu ve PKCE (S256) | `<Press adresi>/api/method/account.sign_in_complete` | `<Press adresi>/api/method/account.signed_out` |
| `site-tenant1-service` | Servis hesabı | İstemci kimlik bilgisi | Yok | Yok |
| `identity-sync` | Servis hesabı | İstemci kimlik bilgisi | Yok | Yok |
| `press-service` | Servis hesabı | İstemci kimlik bilgisi | Yok | Yok |
| `press-invite-preview` | Servis hesabı | İstemci kimlik bilgisi | Yok | Yok |
| `site-ops` | Gizli sırlı | Yetkilendirme kodu ve PKCE (S256) | `<operasyon sitesi adresi>/api/method/sign_in.complete` | `<operasyon sitesi adresi>/api/method/platform_core.api.keycloak_backchannel_logout` |
| `agent-service` | Servis hesabı | İstemci kimlik bilgisi | Yok | Yok |
| `mobile-app` | Açık istemci | Yetkilendirme kodu ve PKCE (S256) | `ATONOTA_MOBILE_REDIRECT_URI` | `<kiracı adresi>/api/method/platform_core.api.keycloak_backchannel_logout` |
| `account-console` | Açık istemci | Yetkilendirme kodu ve PKCE (S256) | Realm dosyasındaki Keycloak hesap sayfaları | Yok |

- Dönüş adresini tam adresle kaydedin. Joker karakter kullanmayın.
- Keycloak hesap ekranı kendi belirtecini kullanır. Bu belirtecin hedefi `account` olur.
- `account-console` yalnız kullanıcıya verilmiş hesap rollerini taşır. İstemci yönetim rolü alamaz.
- Çıkış bildiriminde “oturum gerekli” ayarını açın.
- `mobile-app` istemcisi de çıkış bildirimi alır. Bu sayede telefon oturumu hemen kapanır. Telefon erişim anahtarının süresini beklemez (G-163).
- Keycloak bir istemciye tek çıkış adresi verir. Bu adres `site-tenant1` sitesidir. Yeni kiracının telefon oturumu bu bildirimi almaz. O oturum en çok 300 saniye daha açık kalır.
- Yeni kiracı için aynı biçimi kullanın. Örneğin `site-kiraci2` yazın.
- Her kiracının iki istemcisi vardır. `site-<kiracı>` yalnız tarayıcı girişi içindir. Servis hesabı kapalıdır ve isteğe bağlı servis kapsamı taşımaz. `site-<kiracı>-service` yalnız servis hesabıdır. Tarayıcı akışı kapalıdır. Kiracının iki istemcisi içinde `aud-identity-sync` kapsamını yalnız servis istemcisi isteyebilir. Böylece tarayıcı girişi servis hedefli belirteç alamaz. Press'teki `press` ve `press-service` ayrımı da böyledir.
- `site-ops` operasyon sitesinin istemcisidir (G-77). Çalışan oturum sınırlarını kullanır: 1 saat boşta kalma ve 24 saat toplam süre.
- `press-invite-preview` Press'in davet önizleme istemcisidir (AJA-3546). Press davet önizlemesini bu istemciyle ister. Hesap silme isteği `press-service` ile kalır. identity-sync bir istemciyi tek listeye koyar. Bu yüzden Press'in iki ayrı servis istemcisi vardır. İstemcinin tarayıcı akışı kapalıdır. Tek hedef kapsamı `aud-identity-sync` olur.
- `agent-service` yapay zekâ aracı servisinin istemcisidir (G-77, G-148). Kiracı ayarındaki `ai_agent_audience` değeri bu adı taşır. İstemcinin tarayıcı akışı ve isteğe bağlı hedef kapsamı yoktur.
- `ops-bff` bu turda yoktur.

### Hedef kapsamları

Hedef kapsamı, belirtece tek bir `aud` değeri ekleyen isteğe bağlı kapsamdır. `aud`, belirtecin hangi uygulama için olduğunu söyler.

| Kapsam | Eklediği `aud` | Kullanan |
| --- | --- | --- |
| `aud-site-tenant1` | `site-tenant1` | `identity-sync`, `press-service`, `mobile-app` |
| `aud-press` | `press` | `identity-sync` |
| `aud-identity-sync` | `identity-sync` | Kiracı sitelerinin servis istemcileri, `press-service` ve `press-invite-preview`. Örnek: `site-tenant1-service` |

- Bu kapsamlar varsayılan değildir. İstekte `scope` ile istenir.
- Servisler her uygulama isteği için tek hedef kapsamı ister. Keycloak birleşik kapsam isteğinde birden çok hedef verebilir. Alıcı, birden çok hedef taşıyan belirteci `wrong_audience` ile reddeder. Ayrı yönetim belirteci aşağıdaki kurala uyar.
- Admin API yetkileri kiracıya giden belirtece girmez.
- `identity-sync` Admin API belirtecini ayrı ister. İstekte `scope=admin-api kc-admin-api` olur. Bu belirtecin `aud` değeri `realm-management` ve Admin API adresidir. Keycloak 26.8 Admin API'si bu kapsamı ister.
- `press-service` istemcisi `aud-press` kapsamını isteyemez. Keycloak bu isteği `invalid_scope` ile reddeder.
- `identity-sync` servis hesabı davet ve kuruluş hazırlama için Keycloak'a yazar. Bu yüzden şu rolleri taşır: `view-users`, `query-users`, `manage-users`. Kuruluş ve üyelik için gereken en az ek rol Keycloak 26.8 kaynağında doğrulanır ve realm dosyasına yazılır.
- Bu roller yalnız `scope=admin-api kc-admin-api` ile istenen belirtece girer. Kiracıya ve Press'e giden belirteç bu rolleri taşımaz. Canlı test bunu sınar: kiracı hedefli belirteç Admin API'de reddedilir. Keycloak 26.8.2 bu durumda 401 döner, çünkü önce belirtecin hedefini denetler. Test 401 ya da 403 kabul eder, 2xx kabul etmez.
- Sihirli bağlantı eklentisinin bağlantı üreten yönetim ucu kapalıdır. Bu uç, belirteçteki rolü değil hesabın kayıtlı rolünü denetliyordu. Kapalı olduğu canlı testle (404) gösterilir.

### Politikalar

Keycloak giriş sayfası çerçeve içinde açılamaz. Yanıt `frame-ancestors 'none'` ve
`X-Frame-Options: DENY` taşır. Keycloak yalnız kendi üç oturum denetimi belgesini çerçevede açar.

Keycloak giriş sayfası kendi satır içi betiklerini kullanır. Giriş formu, kullanıcıyı
doğrulanmış istemci adresine yönlendirir. O-40'ın kiracıya özgü betik ve form kuralları
Frappe giriş ve panel sayfalarında uygulanır.

Realm politikaları G-78 ve G-144'ü uygular. Örneğin şu ayarlar vardır:

- e-postayla giriş ve zorunlu e-posta doğrulaması,
- 300 saniyede 5 hatalı denemeden sonra kilit,
- en az 12 karakterli parola, parola geçmişi ve yaygın parola listesi,
- TOTP ve passkey,
- Karar 19 oturum süreleri (Proje kaydı O-25): kiracı sitesi ve telefon istemcileri için 1 saat boşta kalma ve 24 saat toplam süre, Press için 7 gün boşta kalma ve 30 gün toplam süre,
- 5 dakikalık erişim belirteci,
- her kullanımda değişen yenileme belirteci,
- kapalı “Beni hatırla” seçeneği.

## 3. Belirteç doğrulama

Bu kuralları `libs/oidc_verify` kitaplığı uygular. `platform_core` ve `press_tr` bu kitaplığı kullanır.

### Servis belirteci

- Yalnız RS256 imzasını kabul edin.
- `iss` değerini tam eşleştirin.
- `aud` tek değer olmalı. Değer, çağrılan sitenin istemcisi olmalı.
- `azp` değeri ucun izin listesinde olmalı. `azp`, belirteci alan istemcidir.
- `exp` zorunludur. Saat payı 30 saniyedir.
- Anahtar listesini 10 dakika saklayın. Bilinmeyen `kid` gelirse listeyi bir kez yenileyin.
- İstekte `cmd` alanı varsa isteği reddedin.
- İstek hem geçerli bir kullanıcı oturumu çerezi hem belirteç taşıyorsa isteği reddedin. Misafir çerezi oturum sayılmaz (AU-5).

### Çıkış belirteci

Keycloak çıkışta `logout_token` gönderir. Doğrulamada şunları denetleyin:

- imza, `iss` ve `aud`,
- `iat` değeri,
- `events` içindeki `http://schemas.openid.net/event/backchannel-logout` anahtarı,
- `sid` ya da `sub` değerinin varlığı,
- `nonce` alanının yokluğu.

### Telefon kimliği

Telefon uygulaması giriş isteğinde `scope=openid aud-site-tenant1 mobile` gönderir.
Keycloak, erişim belirtecine `aud=site-tenant1` ve `scope` alanına `mobile` ekler.

Telefon belirteci doğrulanınca kimlik modülü isteğe `frappe.local.mobile_identity` değerini yazar. Değer şu alanları taşıyan bir sözlüktür:

| Alan | Tür | Not |
| --- | --- | --- |
| `account` | metin | Frappe kullanıcısının adı |
| `scope` | metin | Her zaman `mobile` |
| `site` | metin | İsteğin geldiği site |
| `installation` | metin | Telefon kurulumunun kimliği. Telefon bu değeri `X-Platform-Installation` başlığında gönderir. |
| `sid` | metin | Keycloak oturum kimliği |
| `auth_time` | tamsayı | Belirteçteki son kimlik doğrulama zamanı (Unix saniyesi) |

Kabuk ve mobil modülü bu değeri okur. Değer yoksa ya da biçimi tutmazsa istek telefon isteği sayılmaz.
Kabuk, `installation` ve `sid` alanlarında boş olmayan metin ister.
Yalnız boşluk içeren metin de geçersizdir.

`X-Platform-Installation` başlığı yalnız harf, rakam, `_` ve `-` taşır. Uzunluğu 1 ile 128 karakter arasındadır. Başlık yoksa ya da biçimi tutmazsa `installation` boş metin olur. Başlık yetki vermez. Mobil modülü kurulumu kendi kaydıyla karşılaştırır.

- Kiracı sitesinde ve telefon paketinde bütün kullanıcılar çalışan süresini alır: 1 saat boşta kalma, 24 saat toplam süre. Realm bu istemcilerde `employee` düzeyini ister. Müşteri süreleri yalnız Press'e uygulanır.
- Sunucu boşta kalma sayacını `auth_time` değeri sayaç başlangıcından yeni olunca sıfırlar. Böylece aynı `sid` ile yeniden giriş de telefonu açar.
- Süre dolunca sunucu 401 durumunu ve `reauthentication_required` kodunu döndürür.
- Uygulama bu yanıtı alınca eşitlemeyi durdurur. Kullanıcıdan Keycloak ile yeniden giriş ister.
- Uygulama yeni belirteçle aynı kurulumu kaydeder. Ardından bekleyen işlemleri aynı kimliklerle yeniden gönderir.
- Oturum kimliği değişirse uygulama önce kurulumu kaydeder. Kayıttan önce eşitleme 403 ve `installation_unavailable` döndürür.

### Kitaplığın arayüzü

`press_tr` ve `platform_core` kitaplığı aynı anda kullanacak. Bu yüzden arayüz önceden belirlendi. Kitaplık Python 3.11 ve sonrasında çalışır. Frappe 16 Python 3.14 kullanır. Kitaplık Frappe'ye bağlı değildir.

```python
from oidc_verify import (
    JwksCache,
    TokenError,
    verify_access_token,
    verify_id_token,
    verify_logout_token,
)

cache = JwksCache(jwks_url, ttl_seconds=600)
claims = verify_access_token(token, cache=cache, issuer=iss, audience="site-kiraci1", allowed_azp={"identity-sync"}, leeway=30)
claims = verify_id_token(token, cache=cache, issuer=iss, client_id="press", nonce=nonce, leeway=30)
claims = verify_logout_token(token, cache=cache, issuer=iss, client_id="press", leeway=30)
```

- Her işlev geçerli belirtecin alanlarını sözlük olarak döner.
- Geçersiz belirteçte `TokenError` yükseltir. Hatanın `code` alanı nedeni söyler.
- `code` değerleri şunlardır: `malformed`, `invalid_signature`, `unknown_kid`, `wrong_issuer`, `wrong_audience`, `wrong_azp`, `expired`, `not_yet_valid`, `wrong_nonce`, `not_logout_token`.
- Anahtar listesi alınamazsa ve önbellekte güvenilir anahtar kalmadıysa kitaplık `JwksUnavailable` yükseltir. Bu hata `TokenError` değildir. Geçici bir hizmet sorunudur. Çağıran uç bu hatayı 503 gibi açık bir geçici hata olarak döner. Belirteci geçersiz saymaz.
- Kitaplık kimlik doğrulama sonucunu günlüğe yazmaz. Belirteci hiçbir yere yazmaz.

## 4. Kimlik bağı

Kullanıcının kalıcı anahtarı `(iss, sub)` çiftidir (G-120). E-posta yalnız iletişim bilgisidir.

| Uygulama | DocType | Alanlar |
| --- | --- | --- |
| `platform_core` | `Platform Identity Link` | `issuer`, `subject`, `user` |
| `press_tr` | `Press Identity Link` | `issuer`, `subject`, `user` |

- `issuer` ve `subject` zorunludur. İkisi birlikte veritabanında tekildir.
- `user` alanı bir kullanıcıya bağlanır ve tekildir.
- İlk bağı yalnız doğrulanmış e-postayla kurun (AU-4).
- Bağ farklıysa oturum açmadan reddedin.
- Keycloak oturum kimliğini (`sid`) Frappe oturumuyla eşleştirin. Çıkış belirteci bu eşleşmeyle oturumu kapatır.

## 5. `platform_core` uçları

Adres biçimi `/api/method/<yol>` olur.

Tarayıcı iki ucu açık adıyla çağırır (AJA-5417):

- `sign_in.start`, `platform_core.api.auth.start_login` ucuna gider.
- `sign_in.complete`, `platform_core.api.auth.keycloak_callback` ucuna gider.

| Yol | Yöntem | Kimlik | İşi |
| --- | --- | --- | --- |
| `platform_core.api.auth.get_login_url` | POST | Misafir, istek sınırlı | Keycloak giriş adresini üretir. `state` sunucuda üretilir. `redirect_to` yalnız aynı kökende göreli yol olabilir. |
| `platform_core.api.auth.keycloak_callback` | GET | Misafir, `state`, kod ve tarayıcı çerezi | Kodu belirteçle değiştirir. Kullanıcıyı `(iss, sub)` ile bulur. Oturum açar ve `sid` değerini oturuma yazar. |
| `platform_core.api.auth.logout` | POST | Oturum | Frappe oturumunu kapatır. Keycloak çıkış adresini döner. |
| `platform_core.api.auth.get_csrf_token` | GET | Oturum, istek sınırlı | Oturumun CSRF belirtecini döner. Oturumda belirteç yoksa üretir. Yanıt önbelleğe alınmaz. |
| `platform_core.api.keycloak_backchannel_logout` | POST | Misafir, çıkış belirteci | Eşleşen Frappe oturumlarını kapatır. |
| `platform_core.api.identity.provision` | POST | Servis belirteci, `azp=identity-sync` | Kullanıcıyı açar ya da günceller. Aynı istek iki kez gelirse aynı sonucu döner. |
| `platform_core.api.identity.set_enabled` | POST | Servis belirteci, `azp=identity-sync` | Kullanıcıyı açar ya da kapatır. |
| `platform_core.api.identity.set_company_status` | POST | Servis belirteci, `azp=identity-sync` | Şirketi askıya alır, yeniden açar ya da kalıcı olarak kapatır (CC-75). Yalnız askıdaki şirket yeniden açılır. Kapalı şirket 409 `CompanyClosed` döner. |
| `platform_core.api.identity.change_email` | POST | Servis belirteci, `azp=identity-sync` | E-postayı `rename_doc` ile değiştirir. |
| `platform_core.api.identity.reserve_company_address` | POST | Oturum, yalnız “System Manager” | Şirket adresini tek başvuruya ayırır (CC-69). Ayrıntı aşağıdaki “Şirket adresini ayırma” bölümündedir. |
| `platform_core.api.shell.get_bootstrap` | GET | Oturum | Kullanıcıyı, rolleri, kurulu uygulamaları ve kenar çubuğunu döner. Kiracı markasını da `branding` alanında döner. |
| `platform_core.api.meta.get_doctype` | GET | Oturum | Kullanıcının görebildiği DocType tanımını döner. `ETag` başlığı taşır. |
| `platform_core.api.mobile.revoke_user_installations` | POST | Servis belirteci, `azp=identity-sync` | Bir kullanıcının bütün telefon kurulumlarını iptal eder ve bildirim bağlarını siler (CK-7). Aynı istek iki kez gelirse aynı sonucu döner. Sahibi platform-core-mobil işidir. |
| `platform_core.api.identity.anonymize_user` | POST | Servis belirteci, `azp=identity-sync` | Kiracıdaki kullanıcıyı kapatır ve kişiyi gösteren alanları anonim yapar. İş kayıtlarını silmez (Proje kaydı O-27). Frappe 16'nın hazır kişisel veri silme yolu uygunsa o kullanılır. Sahibi platform-core-kimlik işidir. |

- Kiracı girişi kendi dönüş ucunu kullanır. Frappe'nin hazır `login_via_keycloak` ucu kullanılmaz. Nedeni şudur: hazır uç `state` değerini tarayıcıya bağlamaz. Ayrıca kimlik belirtecini saklamaz, bu yüzden `sid` bulunmaz.
- `get_login_url` rastgele bir tarayıcı değeri üretir. Değer `HttpOnly`, `Secure` ve `SameSite=Lax` çerezinde durur. Üretimde çerez adı `__Host-` önekini taşır.
- Sunucu `state` kaydında bu değerin özetini, PKCE doğrulayıcısını, `nonce` değerini ve dönüş yolunu saklar. Kayıt 600 saniye yaşar.
- Dönüş ucu kaydı tek bölünmez işlemle okur ve siler. Örneğin Redis `GETDEL` kullanılır. Çerezdeki değer kayıttaki özetle eşleşmezse giriş reddedilir.
- Dönüş ucu kimlik belirtecindeki `nonce` değerini denetler. Belirteç `oidc_verify.verify_id_token` ile doğrulanır.
- `kimlik_yalniz_keycloak` ayarı açıkken Frappe'nin yerel giriş işlevleri kapanır. Kapatma adrese değil, çağrılan işleve uygulanır. `override_whitelisted_methods` kancası kullanılır. Kapsam şudur: parola girişi, parola sıfırlama ve güncelleme, e-posta bağlantısıyla giriş ve hazır sosyal giriş uçları. `/api/method`, `/api/v1/method`, `/api/v2/method` ve `cmd` biçimlerinin hepsi 403 alır.
- Yönetici kurtarma yolu yalnız site ayarıyla açılır. Ayarı sunucuya erişen yönetici yazar. Yol README'de anlatılır.
- `/panel` sayfası `platform_core/www/` altında durur. Sayfa CSRF belirtecini taşır (G-45). Sahibi platform-core-kabuk işidir.
- Ayrı arayüz (`atonota-web`) belirteci sayfadan okumaz. Arayüz girişten sonra `get_csrf_token` ucunu çağırır. Arayüz dönen değeri her yazma isteğinde `X-Frappe-CSRF-Token` başlığıyla gönderir. Uç yalnız açık oturumla çalışır. Misafir 403 alır. Uç yalnız `GET` kabul eder. Oturumda belirteç yoksa uç `frappe.sessions.get_csrf_token()` ile üretir. Frappe belirteci yanıtın `message` alanına koyar. Yanıt `{"message": {"csrf_token": "<belirteç>"}}` biçimindedir. Süresi dolmuş oturumun çerezi 401 ve `SessionExpired` alır. Hiç çerez yoksa yanıt 403 olur. Bir oturumun ilk belirtecini yalnız bir istek üretir. Bu istek oturuma bağlı kısa bir Redis kilidi tutar. Bekleyen istek belirteci oturum kaydından okur. Böylece aynı oturumdaki iki sekme aynı belirteci alır. Yanıt `Cache-Control: private, no-store` taşır. Yanıtta `ETag` yoktur. Uç çapraz kökene izin vermez. `allow_cors` ayarı değişmez (G-45). `get_bootstrap` yanıtı belirteç taşımaz. O yanıt önbelleklenir.

### Şirket adresini ayırma (CC-69)

Şirket adresi, ileride açılacak şirket sitesinin alt alan adıdır. Örneğin `acme-yazilim` bir şirket adresidir. Başvuru, site açılmadan önce bir adres ister.

Sunucu adresi önce düzenler:

1. Baştaki ve sondaki boşluğu siler.
2. Harfleri küçültür. Türkçe harfleri İngilizce harfe çevirir. Örneğin "ı" ve "İ" harfi "i" olur.
3. Harfin üstündeki işareti siler. Örneğin "é" harfi "e" olur.
4. Boşluğu, alt çizgiyi, uzun tireyi ve art arda gelen tireleri tek tireye çevirir.

Sunucu başka bir ASCII dışı karakteri silmez. Bu karakter varsa adresi reddeder. Örneğin "Ωmega" adresi 400 yanıtı alır.

Sonuçta yalnız küçük harf, rakam ve tire kalır. Uzunluk 3 ile 63 karakter arasındadır. Noktalı adres reddedilir. `www`, `api` ve `panel` gibi platform adları da reddedilir.

Ayırma tek veritabanı işlemidir. Adres, `PLT Company Address` kaydının adıdır. Bu yüzden veritabanı aynı adres için ikinci kaydı kabul etmez.

- İlk başvuru adresi alır.
- Aynı başvuru yeniden sorarsa aynı yanıtı alır. Yanıtta `replayed` değeri `true` olur. Yeni kayıt yazılmaz.
- Başka bir başvuru 409 ve `CompanyAddressTaken` alır. İlk ayırma değişmez.
- Aynı anda gelen iki istekten yalnız biri adresi alır.
- Bu uç site açmaz. Siteyi daha sonra site sağlayıcısı açar.

### Hassas işlemler (G-163)

Bazı yöntemler taze ve güçlü giriş ister. Bu yöntemlere hassas işlem denir. Liste `contracts/platform_core-identity.openapi.yaml` dosyasının `x-sensitive-operations` alanındadır.

Giriş düzeyine `acr` denir. Keycloak bu değeri kimlik belirtecine yazar. İki düzey vardır:

- `employee` düzeyi 1'dir. Parola, e-posta bağlantısı ya da TOTP ile ulaşılır.
- `admin` düzeyi 2'dir. Yalnız geçiş anahtarı ya da donanım anahtarı ile ulaşılır.

Giriş dönüşü iki değeri Frappe oturum kaydına yazar. `keycloak_acr` giriş düzeyidir. `keycloak_auth_time` Keycloak'taki son gerçek girişin zamanıdır.

Listedeki her yöntem ilk satırda `platform_core.identity.step_up.require` işlevini çağırır. İşlev iki durumda isteği reddeder:

1. Son giriş 300 saniyeden eskidir.
2. Oturumun düzeyi, yöntemin istediği düzeyden düşüktür.

Altı yöntem `admin` düzeyini ister. `add_return_address` ve `invite_member` yöntemleri `employee` düzeyini ister, çünkü kiracı yöneticisinin güçlü anahtarı olmayabilir (karar 0046). `approve_proposal` yöntemi de yalnız `employee` düzeyini ister. Bunun nedeni şudur: Son kullanıcı kendi yapay zekâ önerisini onaylar. Son kullanıcının güçlü anahtarı yoktur. Son kullanıcı yine de son 300 saniye içinde giriş yapmış olmalıdır.

Ret yanıtı 403 olur. Yanıtta `error: reauthentication_required` yazar. Yanıt `reauthentication_url` alanını da taşır. Bu alan sitenin `start_login` adresidir. Adres `prompt=login`, `max_age=0` ve `acr_values` değerlerini taşır. `acr_values` yöntemin istediği düzeydir. Kullanıcı bu adrese gidince Keycloak girişi yeniden ister.

Token ile gelen istek oturum kaydı taşımaz. Bu yüzden token ile gelen istek bu yöntemleri çağıramaz. Böyle bir istek de 403 alır.

300 saniye, press_tr hesap silmedeki `REAUTHENTICATION_TTL` değeriyle aynıdır.

Liste şu on yöntemdir:

- `platform_core.api.access.set_field_level`
- `platform_core.api.access.set_level_access`
- `platform_core.api.ai.approve_proposal`
- `platform_core.api.ai.purge_logs`
- `platform_core.api.ai.set_specialist_enabled`
- `platform_core.api.identity_console.add_return_address`
- `platform_core.api.identity_console.invite_member`
- `platform_core.api.model.save_connection`
- `platform_core.api.model.clear_api_credential`
- `platform_core.api.model.purge_usage`

İki yöntem listede yoktur:

- Hesap silme `press_tr` içinde kalır. press_tr bu işlemi kendisi denetler.
- `platform_core.api.mobile.revoke_user_installations` yöntemini yalnız identity-sync servisi çağırır. Servis bu çağrıyı servis belirteciyle yapar. Denetim token isteğini reddeder. Bu yüzden denetim, kapanan kullanıcının telefon kayıtlarının silinmesini durdururdu. Bu yöntemi servis belirteci denetimi korur.

Bilinen bir sınır vardır. Denetim yalnız listedeki yöntemleri korur. Frappe'nin hazır uçları aynı kayıtları yine değiştirebilir. Örneğin sistem yöneticisi `Custom DocPerm` kaydını `frappe.client.save` ile yazabilir. Bu kayıtlara da denetim gerekip gerekmediğine ayrı bir iş karar verir.

Geliştirici başka bir hassas yöntem bulursa listeye ekler. Eklediği yöntemin nedenini commit mesajına yazar. `identity/tests/test_step_up.py` testi koddaki liste ile sözleşmedeki listenin aynı olduğunu denetler.

Sistem yöneticisi rolü olan kişi yalnız `admin` düzeyiyle oturum açar. Giriş dönüşü başka bir düzey görürse oturum açmaz. Giriş `acr_values=admin` ile yeniden başlar. İkinci denemede de düzey `admin` değilse giriş reddedilir.

### Ayrı arayüzün üretimde sunulması

Ayrı arayüz üretimde aynı kökende düz dosya olarak sunulur. Dosyalar kiracı sitesinin adresinden iner. Sayfanın içinde CSRF belirteci yoktur. Arayüz belirteci `get_csrf_token` ucundan alır. Arayüz yerelde ve üretimde aynı ucu kullanır. Güvenlik başlıklarını sunucu katmanı verir. Bu başlıklar `Content-Security-Policy` ve `Referrer-Policy` başlıklarıdır. `frame-ancestors` ayrı bir başlık değildir. Bu kural sayfayı hangi sitelerin çerçeve içine alabileceğini belirler. Kural `Content-Security-Policy` başlığının içinde yazılır. Örneğin `Content-Security-Policy: frame-ancestors 'none'` yazılır. Bu kurulum kıdemli DevOps mühendisinin işidir. Bu depo bunun için sunucu ayarı içermez.

### Kabuk yanıt boyutu

- Açılış ve DocType tanımı uçları en çok 262.144 bayt döner.
- Sunucu, sıkıştırılmamış JSON gövdesini ölçer. Frappe'nin eklediği alanları da sayar.
- Tam yanıt sınırı aşarsa sunucu HTTP 200 ve `truncated: true` döner.
- Kısa açılış yanıtında kullanıcı kimliği ve biçim ayarları kalır.
- Sunucu rol, uygulama ve menü listelerini boş olarak gönderir.
- Kısa tanımda DocType kimliği ve sürüm bilgileri kalır.
- Sunucu alanları ve alt tablo tanımlarını çıkarır. Telefon bu tanımı çevrimdışı saklayamaz.
- Sunucu `ETag` değerini dönecek veriden üretir.

### Dil ve biçim

- Açılış verisi kullanıcının dilini `user.language` alanında döner.
- Oturum açmış kullanıcıda sunucu dili Frappe 16 sırasıyla bulur. Önce `_lang` değerine bakar. Sonra kullanıcının diline bakar. Sonra site ayarındaki dile bakar.
- Frappe kapalı bir dil bulabilir. Bu durumda sunucu isteğin dilini yedek dil zincirinden seçer. Bu kural `platform_core/request_language.py` dosyasındadır. Böylece yanıtın bütün metinleri tek dilde olur. Kullanıcıya gösterilen biçimler `locale.formats` alanındadır.
- Yeni sitede site ayarındaki dil `en-GB` olur (Karar 44). Bu değer `contracts/locales.json` dosyasındaki `default_locale` alanıdır. Site kurulumunu PR #38 (AJA-1778) yapar.
- Site ayarındaki dil boşsa Frappe en son `en` dilini seçer. Bu yalnız Frappe'nin kendi yedeğidir. Ürünün varsayılan dili değildir.
- Oturum açmış kullanıcıda `Accept-Language` başlığı kullanılmaz.
- `formatting` alanı tarih biçimini (`date_format`) taşır.
- `formatting` alanı saat biçimini (`time_format`) taşır.
- `formatting` alanı haftanın ilk gününü (`first_day_of_the_week`) taşır.
- Bu üç değer önce dilin “Language” kaydından gelir. Kayıtta değer yoksa site ayarı kullanılır.
- `languages` alanı sitede açık olan dilleri listeler. Her öğe dil kodunu (`code`) ve dilin adını (`name`) taşır.
- Kısa açılış yanıtında da `languages` listesi kalır.
- Açılış verisi en çok 60 saniye önbellekte kalır. Yönetici dil kaydını değiştirebilir. Bu durumda eski dil listesi ve eski biçim 60 saniye dönebilir.
- Hesap yok sayfası dili isteğin dilinden alır. Sayfa `lang` özniteliğini bu dile göre yazar.
- Kullanıcının Frappe dili boş olabilir. Bu durumda giriş ucu belirteçteki `locale` değerini kullanıcıya yazar.
- `locale` değeri açık diller listesinde yoksa giriş ucu dili yazmaz. Kullanıcının seçtiği dil de değişmez.

Yedek dil, kullanıcının dili bilinmeyince seçilen dildir. Yedek dil MVP'de iki tarafta farklıdır. Arayüzün yedek dili `tr` değeridir. Backend'in son yedeği `en` değeridir. Bu fark bilinçli bir MVP kararıdır. Açılış verisinde `user.language` her zaman doludur. Arayüz bu değeri kullanırsa iki taraf aynı dili gösterir. Varsayılan dil işi iki yedeği birlikte değiştirir.

### Kiracı markası (G-63)

Kiracı markası, kiracının logosu ve birincil rengidir. Kiracı, kendi sitesi olan müşteridir.

- Açılış verisi markayı `branding` alanında döner. Alan her yanıtta bulunur.
- `branding.logo_url` logonun adresidir. Adres sitenin herkese açık dosyasıdır ve `/files/` ile başlar.
- `branding.primary_color` birincil renktir. Renk küçük harfli `#rrggbb` biçimindedir. Örnek: `#0a7d5a`.
- Kiracı markasını tanımlamadıysa iki değer de `null` olur. Yanıt hata vermez. Arayüz ürünün varsayılan logosunu ve rengini kullanır.
- Marka “PLT Tenant Branding” kaydında durur. Her sitede tek kayıt vardır. Kaydı yalnız “System Manager” rolü değiştirir.
- Kayıt başka sitenin adresini ve özel dosyayı kabul etmez. Kayıt geçersiz rengi de kabul etmez.
- Kayıt adreste `%` işaretini kabul etmez. Tarayıcı `%2e%2e` parçasını `..` gibi okur. Böyle bir adres `/files/` klasörünün dışına çıkar.
- Veritabanında güvensiz bir değer bulunabilir. Bu durumda sunucu o değer yerine `null` döner.
- Her kiracının sitesi ayrı veritabanı kullanır. Önbellek anahtarı sitenin veritabanı adıyla başlar. Bu yüzden bir kiracı başka kiracının markasını göremez.
- Açılış ucu kiracı seçen bir alan kabul etmez. Fazla alan gelirse uç isteği reddeder.
- Yönetici markayı kaydedince sunucu eski açılış yanıtlarını geçersiz sayar. Sunucu bunun için `perm_version` değerini yeniler.
- Önbellek anahtarı `v3` sürümünü taşır. Sunucu, `branding` alanı olmayan eski `v2` kayıtlarını okumaz.
- Kısa açılış yanıtında da `branding` alanı kalır.
- Arayüz rengi kullanmadan önce karşıtlığı denetler. Bu denetim arayüzün işidir (G-67).

### Yerel ayar ve pazar

Açılış verisi `locale` alanını taşır. Alanın şeması `Locale` bileşenidir. Sözleşmenin kaynağı `contracts/platform_core-shell.openapi.yaml` dosyasıdır.

Bu alan yalnız okunur. Açılış verisi bir şey yazmaz.

Her değer ayrı bir alandadır. İstemci bir alanı başka bir alandan çıkarmaz. Örneğin dil seçmek pazar açmaz. Dil seçmek parayı ve fatura ülkesini de değiştirmez.

Örnek bir oturum şöyle olabilir. Arayüz Almancadır. Fatura adresi Türkiye'dedir. Fiyatlar avrodur. Bu oturum geçerlidir.

| Alan | Tür | Örnek | Ayar boşsa değer |
| --- | --- | --- | --- |
| `language_tag` | Metin. BCP 47 dil etiketi. | `en-GB` | `en-GB` |
| `language` | Metin. ISO 639 dil kodu. | `en` | `en` |
| `region` | Metin ya da `null`. ISO 3166-1 iki harfli kod. | `GB` | `GB` |
| `time_zone` | Metin. IANA saat dilimi adı. | `Europe/Istanbul` | Sitenin `formatting.time_zone` değeri |
| `transaction_currency` | Metin ya da `null`. ISO 4217 para kodu. | `EUR` | `null` |
| `display_currency` | Metin ya da `null`. ISO 4217 para kodu. | `TRY` | `transaction_currency` değeri |
| `settlement_currency` | Metin ya da `null`. ISO 4217 para kodu. | `EUR` | `transaction_currency` değeri |
| `reporting_currency` | Metin ya da `null`. ISO 4217 para kodu. | `TRY` | `transaction_currency` değeri |
| `billing_country` | Metin ya da `null`. ISO 3166-1 iki harfli kod. | `TR` | `null` |
| `measurement_system` | Metin. Değer `metric` ya da `imperial` olur. | `metric` | `metric` |
| `text_direction` | Metin. Değer `ltr` ya da `rtl` olur. | `rtl` | `ltr` |
| `trend_colors` | Nesne. `increase` ve `decrease` alanları `red` ya da `green` olur. | `{"increase": "red", "decrease": "green"}` | `{"increase": "green", "decrease": "red"}` |
| `density_hint` | Metin. Değer `comfortable` ya da `compact` olur. | `compact` | `comfortable` |
| `selected_market` | Metin ya da `null`. İki büyük harfli pazar kodu. | `TR` | `open_markets` listesinin ilk öğesi |
| `open_markets` | Metin listesi. Öğeler tekrar etmez. | `["TR"]` | `["TR"]` |
| `fallback_chain` | Metin listesi. Öğeler BCP 47 dil etiketidir. | `["de-AT", "de", "en-GB"]` | `["en-GB", "en-001", "en"]` |

Alanların kuralları şunlardır:

- `language_tag` alanı `language` ve `region` alanlarından kurulur. İstemci etiketi bölüp dili bulmaz. İstemci `language` alanını okur.
- `region` alanı sayı ve tarih biçimini seçer. Bu alan pazarı ve fatura ülkesini seçmez.
- `region` alanı yalnız dil etiketinde bölge yoksa `null` olur. Örneğin etiket `tr` ise bölge `null` olur.
- `time_zone` alanı kullanıcının saat dilimidir. Kullanıcı saat dilimi seçmediyse sunucu sitenin saat dilimini yazar.
- `transaction_currency` alanı fiyat ve fatura işlem parasıdır. Sunucu önce kiracının ayarına bakar. Sonra seçili pazarın parasına bakar. İkisi de yoksa değer `null` olur.
- `display_currency` alanı arayüzde referans gösterim parasıdır. `settlement_currency` alanı tahsilat parasıdır. `reporting_currency` alanı düzenlenen fatura kopyalarındaki raporlama parasıdır. Bu üç ayardan boş olan `transaction_currency` değerine düşer.
- Para `null` ise istemci fiyat göstermez. İstemci fiyatlı bir eylem de sunmaz.
- `billing_country` alanı kiracının fatura adresindeki ülkedir. Fatura adresi yoksa değer `null` olur.
- `selected_market` her zaman `open_markets` listesindedir. Kayıtlı pazar listede yoksa sunucu `null` yazar. Bu durumda istemci kullanıcıdan pazar seçmesini ister.
- `text_direction` alanı yazı yönüdür. `ltr` soldan sağa, `rtl` sağdan sola demektir. Yönü dilin yazısı belirler. Örneğin `ar`, `he`, `fa` ve `ur` dilleri `rtl` olur. Dil etiketindeki yazı kodu önce gelir. Örneğin `az-Arab` etiketi `rtl` olur.
- Sunucu e-posta ve PDF üretir. Bu belgelerin kök öğesine aynı kuralla `dir` özniteliği yazılır. E-postada belgenin dili, PDF'te yazdırma dili karar verir.
- `trend_colors` alanı grafikteki artış ve azalış rengidir. Bölge karar verir. Önce kullanıcının ülkesine, sonra dil etiketinin bölgesine bakılır. `CN`, `JP` ve `KR` bölgelerinde artış kırmızı olur. Öteki bölgelerde artış yeşil olur. İstemci yönü yalnız renkle göstermez. Örneğin ok ya da işaret de ekler.
- `density_hint` alanı ekran yoğunluğu önerisidir. Kullanıcının seçimi önce gelir. Seçim yoksa bölgenin varsayılanı kullanılır. `CN`, `JP` ve `KR` bölgelerinde değer `compact` olur. Öteki bölgelerde değer `comfortable` olur. İstemci bu öneri için yazıyı küçültmez.
- Ürün sahibi pazar listesini henüz ilan etmedi. Liste gelene kadar yalnız `TR` pazarı açıktır.

Sunucu dili katman sırasıyla seçer. Dili olan ilk katman kazanır. Sıra şöyledir:

1. Oturum. İstek dili `_lang` alanıyla adlandırır.
2. Kullanıcı. Değer `User.language` alanındadır.
3. Bölüm. Bir uygulama bu katmanı `locale_layer_resolvers` kancasıyla ekler. Çekirdek bu katmanı boş bırakır.
4. Kiracı. Değer `System Settings.language` alanındadır.
5. Sistem. Değer site ayarındaki `default_language` anahtarındadır.
6. Hiçbir katmanda dil yoksa sunucu `en-GB` yazar.

Bir dil yalnız açıksa sayılır. Bu kural her katmanda geçerlidir. Açık diller `contracts/locales.json` dosyasındadır. Örneğin oturum `pl-PL` isterse bu katman atlanır. Sonra kullanıcının dili denenir. Sunucu oturum açmış kullanıcıda `Accept-Language` başlığını okumaz.

- `fallback_chain` alanı çevirinin denenme sırasıdır. İlk öğe `language_tag` değeridir. Sonra CLDR üst dilleri gelir. En sonda `en-GB` gelir. Örneğin `de-AT` için sıra `de-AT`, `de` ve `en-GB` olur.
- Ekran etiketleri ve bildirim e-postası aynı işlevi kullanır. İşlevin adı `resolve_locale_chain` olur.
- `formats` alanı kullanıcının ülkesinin biçimlerini taşır (D-20). Sunucu ülkeyi bilmiyorsa biçimi seçilen dilden alır (CC-P334). Alanda tarih, saat, sayı, para birimi, haftanın ilk günü ve kağıt boyutu vardır. Değerler `contracts/locales.json` dosyasındaki `country_formats` ve `locale_formats` tablolarından gelir. Örneğin ABD için tarih `mm/dd/yyyy`, kağıt boyutu `Letter` olur. Kullanıcı kapalı bir dil seçmişse biçimler o dilin bölgesinden gelir. Örneğin Almanca seçmiş kullanıcı metni İngilizce, sayıyı `1.234,56` görür.
- `formatting` alanı Frappe'nin kendi ekranı içindir. Değerleri açık dilin “Language” kaydından gelir. Panel kullanıcıya gösterdiği tarih ve sayı için `locale.formats` alanını okur.

Kullanıcı ayarı ve kiracı ayarı boş olabilir. Bu durumda tam dil etiketi `en-GB` olur (Karar 44). Şemada bu değer `default` anahtarıyla yazılıdır.

Bu üç durum ayrı ayrı denenir:

1. Kullanıcı ayarı boştur. Sunucu kiracı ayarını kullanır.
2. Kiracı ayarı da boştur. Sunucu tablodaki boş değerleri yazar.
3. Seçili pazar açık değildir. Sunucu `selected_market` alanına `null` yazar.

Eski alanlar kalır. `user.language` alanı yanıtın dilini taşımaya devam eder. `formatting.time_zone` alanı sitenin saat dilimini taşımaya devam eder. Eski istemci `locale` alanını okumaz ve bozulmaz.

`locale` alanı sözleşmede şimdilik isteğe bağlıdır. Sunucu bu alanı artık her yanıtta üretir. Alanı `platform_core/shell/session_locale.py` dosyası doldurur. Kısa açılış yanıtında da `locale` alanı kalır.

Sunucu ayarları Frappe varsayılanlarından okur:

1. Dil önce kullanıcının `User.language` alanından okunur. Bu alan boşsa `System Settings.language` okunur. İkisi de boşsa `en-GB` kullanılır.
2. Saat dilimi önce `User.time_zone` alanından okunur. Değer geçersizse sitenin saat dilimi kullanılır.
3. Kullanıcı ayarları `market`, `country`, `measurement_system` ve `density_hint` anahtarlarıdır. Bu anahtarların sahibi kullanıcıdır.
4. Kiracı ayarları `market`, `transaction_currency`, `display_currency`, `settlement_currency`, `reporting_currency` ve `billing_country` anahtarlarıdır. Bu anahtarlar genel varsayılandır.
5. Kullanıcı ölçü sistemi seçmediyse kullanıcının ülkesi karar verir. Ülkenin değeri `contracts/locales.json` dosyasındaki `measurement_systems` tablosundan okunur. Örneğin `TR` için değer `metric`, `US` için değer `imperial` olur.
6. Ülke bilinmiyorsa değer `metric` olur. Arayüz dili ve dil bölgesi ölçü sistemini seçmez.

Uygulama kurulurken `contracts/` klasörü gelmez. Bu yüzden uygulama tablonun bir kopyasını `platform_core/config/measurement_systems.json` dosyasında tutar. Kopya sözleşmeden farklıysa `contracts/tests/test_locale_contract.py` testi düşer.

Kullanıcının ölçü seçimini `set_measurement_system` işlevi yazar. Bu işlev yalnız `metric` ve `imperial` değerini kabul eder.

Kullanıcının yoğunluk seçimini `set_density_hint` işlevi yazar. Bu işlev yalnız `comfortable` ve `compact` değerini kabul eder.

Açılış yanıtının önbellek anahtarı bütün `locale` alanını içerir. Böylece iki pazar ya da iki para birimi aynı yanıtı paylaşmaz.

Takvim günü ile an iki ayrı türdür:

- Takvim günü `CalendarDate` türüdür. Biçimi `YYYY-MM-DD` olur. Örnek: `2026-11-27`. Takvim günü saat ve saat dilimi taşımaz. İstemci takvim gününü saat dilimine göre kaydırmaz. Örneğin doğum günü ve fatura tarihi takvim günüdür.
- An `Instant` türüdür. An, saat dilimi farkı olan ISO 8601 zamanıdır. Örnek: `2026-11-27T09:30:00+03:00` ya da `2026-11-27T06:30:00Z`. Farkı olmayan zaman geçersizdir. İstemci anı `time_zone` alanına göre gösterir.

Sözleşme testi `apps/platform_core/platform_core/tests/test_shell_contract.py` dosyasındaki `TestLocaleContract` sınıfıdır. Test şema kopyasını denetler. Kopya `apps/platform_core/platform_core/tests/shell_contract_components.json` dosyasıdır. Kopya `generate_snapshot.py` ile üretilir.

### Takvim günü ve an

Takvim günü ile an ayrı türdür. Kod `platform_core/time_values.py` dosyasındadır (AJA-1769).

Bu bölüm yukarıdaki iki türün sunucudaki karşılığını anlatır. `CalendarDay` sınıfı `CalendarDate` şemasının karşılığıdır. `parse_instant` işlevi `Instant` şemasını okur. İki ad aynı türü anlatır.

- Takvim günü saatsiz bir tarihtir. Örneğin teslim günü bir takvim günüdür.
- Takvim günü saat dilimiyle kaymaz. `2026-03-29` her saat diliminde `2026-03-29` kalır.
- API takvim gününü `YYYY-MM-DD` biçiminde verir. Saat ya da fark içeren değer takvim günü sayılmaz.
- An, zamanda tek bir noktadır. Örneğin kapanış anı bir andır.
- Sunucu anı UTC olarak saklar. Saklanan değer `+00:00` farkını taşır.
- Dışarıdan gelen an `Instant` şemasının biçiminde olur. Örnek: `2026-11-27T09:30:00+03:00`. Farksız değeri sunucu reddeder.
- Sunucu şemaya uymayan anı da reddeder. Örneğin `T` yerine boşluk, eksik saniye ve `+0300` yazımı reddedilir.
- Sunucu saniyenin kesrinde en çok 6 basamak kabul eder. Daha uzun kesir sessizce kısaltılmaz, reddedilir.
- Farkın dakikası en çok 59 olur. Örneğin `+03:99` ve `+00:60` reddedilir. `Instant` şeması da bu kuralı taşır.
- Sunucu yalnız 1 ile 9999 arasındaki yılları işler. UTC'ye çevrilince bu aralıktan çıkan an reddedilir. Örneğin `0001-01-01T00:00:00+03:00` reddedilir. Hata yine `ValueError` olur.
- Metin olmayan girdi de reddedilir. Takvim günü ve an bu durumda aynı hatayı verir: `ValueError`.
- API kapanış anını üç alanla verir:
  - `closes_at` alanı UTC değeridir.
  - `time_zone` alanı okurun saat dilimidir. Örneğin `Europe/Istanbul`.
  - `closes_at_local` alanı aynı anı okurun saatiyle ve farkıyla verir.
- Bildirim metni `closes_at_local` değerinin aynısını yazar. Böylece API ve bildirim aynı anı gösterir.
- Eski tarihlerde bazı saat dilimlerinin farkı saniye taşır. Örneğin 1900 yılında İstanbul'un farkı `+01:56:56` idi. `Instant` şeması saniyeli farkı taşımaz. Bu yüzden sunucu böyle bir `closes_at_local` değeri üretmez ve `ValueError` verir.
- `closing_instant` işlevi yalnız `datetime` değeri alır. Metin ya da boş değer gelirse `ValueError` verir.
- Yaz saati geçişinde bazı saatler hiç yaşanmaz. Örneğin 29 Mart 2026 Pazar günü Londra'da 01:30 yoktur. Sunucu bu saati reddeder.
- Bazı saatler iki kez yaşanır. Örneğin 25 Ekim 2026 Pazar günü Londra'da 01:30 iki kezdir.
- Yerel saat iki kez yaşanıyorsa yazan taraf `fold` değerini verir. `fold=0` ilk saattir. `fold=1` ikinci saattir.
- `fold` verilmezse sunucu yazmayı reddeder. Böylece saklanan an tek kalır.
- Kod yerel saati saat dilimiyle birlikte de alabilir. Örneğin `ZoneInfo("Europe/London")` ile. Sunucu bu saati de duvar saati sayar. Aynı yaz saati kuralları geçerlidir.
- Girdinin saat dilimi `time_zone` değerinden farklıysa sunucu `ValueError` verir.
- Sabit farklı girdi anını korur. Örneğin `datetime.timezone` ile `+01:00` farklı bir saat doğrudan UTC'ye çevrilir.
- Sunucu öteki saat dilimi nesnelerini reddeder ve `ValueError` verir. Bu nesnelerin yaz saati kuralı denetlenemez.
- `fold` yalnız `0` ya da `1` olur. Sunucu öteki değerleri her saatte reddeder. Örneğin `2` ve `True` reddedilir.
- Saat dilimi dilden ve pazardan ayrıdır. Dil seçmek saat dilimini değiştirmez.

### İleri tarihli duvar saati (CC-P260)

Duvar saati, kullanıcının seçtiği yerel tarih ve saattir. Örnek: Londra'da pazartesi 09:00.
TZDB, saat dilimi kurallarını tutan IANA veritabanıdır. Kurallar yeni sürümle değişebilir.

Sunucu ileri tarihli olayı üç değerle saklar:

- `wall_time` alanı duvar saatidir. Saat dilimi farkı taşımaz. Örnek: `2027-10-25T09:00:00`.
- `time_zone` alanı IANA saat dilimi adıdır. Örnek: `Europe/London`.
- `at` alanı bu iki değerden hesaplanan UTC anıdır.

Kod şu dosyalardadır:

- SDK modeli `platform_core/sdk/wall_clock.py` dosyasındaki `WallClockEvent` sınıfıdır.
- Kayıt türü `PLT Wall Clock Event` adını taşır. Kayıt saklanırken sunucu UTC anını hesaplar.
- Kayıt iki zamanı metin olarak tutar. Masaüstü ekranı tarih ve saat alanını kullanıcının saat dilimine çevirir. Metin alanı bu çeviriden etkilenmez.
- Yeniden hesaplama `platform_core/wall_clock_events.py` dosyasındadır.

Kurallar şunlardır:

- Kullanıcı olayı kaydederken yaz saati boşluğundaki saati seçemez. Sunucu bu saati reddeder.
- Saat iki kez yaşanıyorsa kullanıcı “Repeated Hour” alanını doldurur.
- Tekrarlayan olayın her anı kendi duvar saatinden hesaplanır. Sunucu önceki UTC anına saat eklemez.
- Örneğin haftalık bir toplantı Londra'da 09:00'dadır. Londra 31 Ekim 2027 Pazar günü yaz saatinden çıkar. Toplantı yine 09:00'da kalır. UTC anı 08:00'dan 09:00'a kayar.
- Tekrarlayan an yaz saati boşluğuna düşebilir. Bu durumda sunucu geçişten önceki farkı kullanır. Örneğin 01:30 yaz saatiyle 02:30 olur.

Yeni TZDB sürümü bir saat diliminin kuralını değiştirebilir. Bu durumda yönetici yeniden hesaplamayı elle başlatır. İki yol vardır:

1. Yönetici `bench --site <site> recalculate-wall-clock-events` komutunu çalıştırır.
2. Yönetici ya da yapay zekâ aracı `platform_core.api.wall_clock.recalculate_wall_clock_events` ucunu çağırır.

Yeniden hesaplama şöyle çalışır:

- Yalnız “System Manager” rolü HTTP ucunu çağırabilir.
- Varsayılan kip önizlemedir. Önizleme yalnız UTC anı değişecek olayları listeler. Hiçbir kayıt yazılmaz.
- Komuta `--apply` eklenirse ya da uca `apply=1` gönderilirse uygulama kipi çalışır.
- Uygulama kipi yalnız değişen olayların UTC anını yazar. Duvar saati ve saat dilimi adı değişmez.
- Sunucu yalnız şu andan sonraki olayları hesaplar. Geçmiş olaylar değişmez.
- Saat dilimi okunamayan kayıt `skipped` listesine girer. Sunucu bu kaydı değiştirmez.
- Kullanıcı kaydı hesap sırasında değiştirebilir. Sunucu bu durumda kaydın üzerine yazmaz. Kayıt `skipped` listesine girer.
- Sunucu saat dilimi kurallarını her hesapta dosyadan yeniden okur. Böylece çalışan süreç eski kuralı kullanmaz.
- Zamanlanmış iş bu hesabı çalıştırmaz.

Açılış verisi sunucunun TZDB sürümünü taşır. Alan `formatting.tzdb_version` adını taşır. Örnek: `2026f`. Sunucu sürümü okuyamazsa alan `null` olur. Sunucu sürümü şu sırayla okur:

1. `zoneinfo.TZPATH` klasöründeki `+VERSION` dosyası.
2. Aynı klasördeki `tzdata.zi` dosyasının ilk satırı.
3. `tzdata` paketinin `IANA_VERSION` değeri.

Sürüm değişince açılış verisinin önbellek anahtarı da değişir. Böylece istemci eski sürümü görmez.

### Website User için yöntem izin listesi

- Website User yalnız izin listesindeki yöntemleri çağırabilir. Öteki her yöntem 403 döner. Kural `/api/method`, `/api/v1/method`, `/api/v2/method` ve `cmd` biçimlerinin hepsine uygulanır.
- Denetim adrese değil, Frappe'nin çözdüğü işleve uygulanır. Böylece takma yol da aynı kurala takılır.
- Liste `website_user_allowed_methods` kancasından gelir. Her uygulama yalnız kendi yöntemlerini ekler. Örneğin `platform_core.api.shell.get_bootstrap` ve `platform_core.api.meta.get_doctype` bu listededir.
- Frappe'nin yöntemlerinden yalnız şunlar listededir: `frappe.auth.get_logged_user`, `logout` ve kurallı aramayı saran `frappe.desk.search.search_link`. Yeni bir Frappe yöntemi listeye ancak testle girer.
- REST kayıt uçları (`/api/resource`, `/api/v2/document`) bu kuralın dışındadır. Bu uçlar Frappe'nin kayıt izinleriyle ve erişim kuralı motoruyla denetlenir.
- `/api/v2/document/<doctype>/<name>/method/<method>/` yolu ve eski `run_method` biçimi yöntem izin listesinin dışındadır. Frappe bu çağrılarda belge izinlerini denetler.
- Sahibi platform-core-kabuk işidir. Masaüstü kullanıcısı bu kuraldan etkilenmez.
- `api/__init__.py`, `api/auth.py` ve `api/identity.py` dosyaları platform-core-kimlik işinindir.
- `api/shell.py` ve `api/meta.py` dosyaları platform-core-kabuk işinindir.
- Uç dosyası ince kalır. İş kuralı modül klasöründe durur.

### Hizmet hesabının işlem kapsamı (CC-176)

Hizmet hesabı, bir programın API anahtarıyla kullandığı site kullanıcısıdır.

- Site ayarı her hizmet hesabını `service_account_scopes` altında listeler. Örnek: `{"rapor@example.test": {"site": "a.example.test", "operations": ["ToDo:read"]}}`.
- Denetim `platform_core.access.service_scope.check_request` kancasıdır. Kanca `auth_hooks` listesinde durur. Frappe kancayı API anahtarı kullanıcıyı bulduktan sonra çağırır.
- Listede olmayan kullanıcı için hiçbir şey değişmez.
- Kayıttaki `site` değeri o anki siteyle aynı olmalıdır. Başka sitenin kaydı hiçbir işlemi açmaz.
- Kayıt isteğinin işlem kodu `<DocType>:<izin türü>` olur. Örneğin liste okuması `ToDo:read`, silme `ToDo:delete` olur. `/api/resource` ve `/api/v2/document` yolları aynı kodu verir.
- Yöntem çağrısının işlem kodu, Frappe'nin çalıştıracağı yöntemin tam adıdır. Örneğin `frappe.client.delete` olur.
- İşlem kodu listede yoksa istek çalışmadan 403 döner. Kodu çıkmayan istek de 403 alır.
- Kayıt isteği `run_method`, `expand` ya da `expand_links` alanı taşırsa işlem kodu çıkmaz. Bu alanlar belge yöntemi çalıştırır ya da bağlı kayıtları okur.
- İstekte adı geçen başka bir yöntemi çalıştıran yöntemler hiçbir zaman açılmaz. Örneğin `upload_file` ve `run_doc_method` böyledir.
- Kanca, kullanıcıyı belirleyen bütün kimlik kancalarından sonra çalışmalıdır. Sonra kurulan bir uygulama kullanıcıyı kendi kancasında belirlerse `check_request` işlevini kendisi çağırır.
- Bozuk kayıt hiçbir işlemi açmaz. Liste kullanıcının kendi kayıt izinlerini genişletmez.

`provision` isteğinin alanları şunlardır:

| Alan | Tür | Not |
| --- | --- | --- |
| `issuer` | metin | Zorunlu |
| `subject` | metin | Zorunlu |
| `email` | metin | Zorunlu |
| `email_verified` | doğru ya da yanlış | Yanlışsa ilk bağ kurulmaz. |
| `first_name`, `last_name` | metin | İsteğe bağlı |
| `enabled` | doğru ya da yanlış | Zorunlu |
| `role_profiles` | metin listesi | İsteğe bağlı |

Açılan kullanıcının türü “Website User” olur (Proje kaydı D-5).

### Alan ayarı kayıtlarının koruması (G-97)

Karar AJA-2961 işinin `karar` belgesidir. Kod `platform_core/access/customization.py` ve `platform_core/access/tenant_admin.py` dosyalarındadır.

`Property Setter` kaydını genel yoldan yalnız güvenilen çağrıcı yazar. Güvenilen çağrıcı kurulum, geçiş, “Administrator” ve “System Manager” demektir. Panel yalnız `platform_core.api.customization` uçlarını kullanır.

Bilinen üç sonuç şudur:

1. **Altı özellik kuralı.** ERPNext ve HRMS bir ayar kaydı kaydedilince alan ayarı yazar. Örneğin `HR Settings` kaydı `Employee.naming_series` alanının `hidden` kaydını yazar. Koruma bu yazmayı dört koşulun hepsi sağlanınca geçirir:
   - Yazmayı sunucu kodu yapar. Bunu kayıttaki `flags.ignore_permissions` işareti gösterir.
   - Kayıt alan düzeyindedir. `doctype_or_field` değeri `DocField` olur.
   - Özellik şu altı özellikten biridir: `hidden`, `print_hide`, `reqd`, `read_only`, `precision`, `mandatory_depends_on`.
   - Uygulamanın fixture dosyası aynı kaydı kurmamıştır.
2. **Özel sayfa reddi.** “System Manager” olmayan masa kullanıcısı özel çalışma alanı açamaz. Kullanıcı 403 alır.
3. **Boyut alanı reddi.** “System Manager” olmayan kullanıcı `Inventory Dimension` kaydedemez. Kullanıcı 403 alır ve kayıt geri alınır.

Altı özellik kuralının ek kuralları şunlardır:

- `mandatory_depends_on` değeri yalnız boş metin ya da `eval: doc.discount_amount` olur. Koruma başka değeri reddeder.
- Kural silmede de geçerlidir. Frappe yeni kaydı yazmadan önce eski kaydı siler.
- `permlevel` listede yoktur. Sunucu kodu istese bile koruma `permlevel` kaydını yazdırmaz ve sildirmez.
- İstek gövdesindeki `flags` anahtarı korumayı açmaz. REST isteği 403 alır.
- Tür düzeyindeki kayıt 403 alır.

**Sürüm denetimi.** Liste ERPNext 16.55.0, HRMS 16.54.1 ve Frappe 16.56.0 kaynağından okundu. ERPNext ya da HRMS sürümü değişince geliştirici listeyi yeniden denetler. Geliştirici iki uygulamada `make_property_setter` çağrılarını arar. Liste `customization.py` dosyasındaki `SERVER_PROPERTIES` sabitidir. İzinli iki değer `SERVER_EXPRESSIONS` sabitidir.

Testler `apps/platform_core/platform_core/access/tests/test_setting_guards.py` dosyasındadır. `HR Settings` ve `Payroll Settings` testleri HRMS ister. Bu testler `test-hrms-tr.localhost` sitesinde koşar.

## 6. `press_tr` uçları

Tarayıcının çağırdığı dört ucun açık bir adı vardır (AJA-5417). Kenar vekil yalnız açık adı açar. Açık adlar şunlardır:

- `account.sign_in`, `press_tr.api.auth.get_login_url` ucuna gider.
- `account.sign_in_complete`, `press_tr.api.auth.keycloak_callback` ucuna gider.
- `account.delete`, `press_tr.api.account.request_deletion` ucuna gider.
- `account.recover`, `press_tr.api.account.request_recovery` ucuna gider.

| Yol | Yöntem | Kimlik | İşi |
| --- | --- | --- | --- |
| `press_tr.api.auth.get_login_url` | POST | Misafir, istek sınırlı | Keycloak giriş adresini üretir. |
| `press_tr.api.auth.keycloak_callback` | GET | Misafir, `state` ve kod | Kodu belirteçle değiştirir. Kullanıcıyı `(iss, sub)` ile bulur. Takım yoksa açar (G-12). |
| `press_tr.api.keycloak_backchannel_logout` | POST | Misafir, çıkış belirteci | Eşleşen Press oturumlarını kapatır. Keycloak bu ucu `account.signed_out` açık adıyla çağırır (AJA-5545). |
| `press_tr.api.account.request_recovery` | POST | Misafir, yalnız e-posta adresi | Bağlı hesap varsa bir kurtarma inceleme kaydı açar. Kaydı yanıttan sonra bir arka plan işi açar. Yanıt süresi her adreste aynı kalır. Saatte 5 istek sınırı vardır. Her adrese aynı yanıtı verir (G-163). |
| `press_tr.api.account.remove_recovered_keys` | POST | Desk oturumu, `Recovery Reviewer` rolü ve kayıtta yazma izni olan, hesap sahibi olmayan kişi. `Administrator` hesabı reddedilir | Onaylı kurtarma kaydında eski anahtarları identity-sync ile siler. Kayıt "Completed" ya da "Removal Failed" olur (AJA-420). |
| `press_tr.api.identity.ensure_team` | POST | Servis belirteci, `azp=identity-sync` | Takımı ve üyeliği hazırlar. Aynı istek iki kez gelirse aynı sonucu döner. |
| `press_tr.api.identity.remove_team_member` | POST | Servis belirteci, `azp=identity-sync` | Üyeliği kaldırır. |
| `press_tr.api.identity.close_organization` | POST | Servis belirteci, `azp=identity-sync` | Kurumu kapatır. Yeni girişi ve açık oturumları durdurur. Sonucu kaydeder (CC-30). |
| `press_tr.api.identity.anonymize_user` | POST | Servis belirteci, `azp=identity-sync` | Press kullanıcısını kapatır, API anahtarlarını geçersiz kılar ve kişiyi gösteren alanları anonim yapar. Fatura gibi iş kayıtları silinmez. |

### Kuruluş ile takım eşlemesi

Keycloak'taki “Organization” kaydı Press'teki “Team” kaydına karşılık gelir (Rail 4). Bağ Press tarafında “Team” kaydının `keycloak_org_id` alanında durur. Bu alanı `press_tr` ekler.

`ensure_team` isteğinin alanları şunlardır:

| Alan | Tür | Not |
| --- | --- | --- |
| `issuer` | metin | Zorunlu |
| `subject` | metin | Zorunlu |
| `email` | metin | Zorunlu |
| `email_verified` | doğru ya da yanlış | Zorunlu. Yanlışsa Press ilk bağı kurmaz. |
| `organization_id` | metin | Zorunlu. Keycloak'taki kuruluşun kimliğidir. |
| `organization_name` | metin | İsteğe bağlı. Yeni takımın görünen adı olur. |

- Press takımı `keycloak_org_id` alanıyla arar. Takım yoksa açar ve alana kimliği yazar.
- `keycloak_org_id` alanı veritabanında tekildir (V-8).
- Girişte Press, kullanıcının hiç takımı yoksa takım açar. Kullanıcı başka bir takımın üyesiyse yeni takım açılmaz.
- Takıma `free_account` bayrağı yazılmaz. Bu bayrak yalnız iç ve deneme siteleri içindir (G-24).
- Yanıt `team` ve `created` alanlarını taşır. `team`, Press'teki takımın adıdır.
- `remove_team_member` isteği `issuer` ve `subject` alanlarını taşır. İstek ayrıca şu iki alandan yalnız birini taşır:
  - `organization_id`: Press üyeyi yalnız bu kuruluşun takımından çıkarır.
  - `all_organizations: true`: Press üyeyi `keycloak_org_id` alanı dolu olan bütün takımlardan çıkarır. Bu biçim Keycloak'ta kapatılan ve silinen kullanıcı içindir. Silinen kullanıcının kuruluşları Keycloak'tan artık okunamaz. Press bu istekte kullanıcıyı da kapatır ve API anahtarlarını geçersiz yapar.
- İki alan birlikte gelirse ya da ikisi de gelmezse Press 400 döner. Boş `organization_id` değeri “bütün takımlar” anlamına gelmez, 400 döner.
- `keycloak_org_id` alanı boş takımlara `remove_team_member` dokunmaz. Bu takımlar Keycloak dışında elle açılmıştır.
- Aynı `remove_team_member` isteği iki kez gelirse ikinci istek de 200 döner ve bir şey değiştirmez.
- Takım adı istekte gelmez. Takım adını Press üretir.
- `close_organization` isteği `issuer` ve `organization_id` alanlarını taşır (CC-30).
  - Press kurumun takımını kapatır (`enabled = 0`). Takım, üyeler ve kayıtlar silinmez.
  - Başka açık kurumu olmayan üyelerin Press oturumları kapanır.
  - Başka açık kuruma da üye olan kişinin oturumu açık kalır. Bu oturum kapalı takımı açamaz.
  - Kapalı kurumun üyesi yeniden giriş yaparsa Press girişi reddeder.
  - Press sonucu “PTR Organization Closure” kaydına yazar. Aynı olay yeniden gelirse ikinci kayıt açılmaz.
  - Takım bulunamazsa Press 200 döner. Yanıtta `team` boş, `closed` yanlış olur.
  - Kurum yeniden açılıp sonra kapanırsa Press aynı kaydı günceller.
  - Press takımı başka bir nedenle kapatmış olabilir. Örneğin hesap sahibi hesabını kapatmıştır. Kapanış kaydı olmayan takım kapanmış kurum sayılmaz.
  - Başka bir istek aynı kurumu güncelliyorsa Press 409 döner. identity-sync aynı isteği yeniden gönderir.

### Press kullanıcısını anonim yapma

- `anonymize_user` isteği `issuer` ve `subject` alanlarını taşır. İki alan da zorunludur.
- İş geri alınamaz. Uç bunu açıklamasında yazar.
- Yanıt 200 döner ve `anonymized` ile `found` alanlarını taşır. Kimlik bulunamazsa `found: false` olur. Tekrar çağrı aynı yanıtı alır.
- Kilit çakışması ya da zaman aşımı 409 döner. identity-sync isteği yeniden dener.
- Anonim yapma kuralları 7. bölümdeki ortak kurallardır.

- Press de Frappe 16 üzerinde çalışır (Proje kaydı D-7). press-tr işi `on_social_login` kancasını kaynakta doğrular. Sonra kancayı ya da kendi dönüş ucunu seçer. Yukarıdaki dönüş adresi bu seçime göre değişebilir.
- G-12'deki Press giriş, kayıt ve parola uçları 403 döner.
- Press'te misafir için izin listesi uygulanır. Misafir yalnız listedeki yöntemleri çağırabilir. Liste şudur: `ping`, `press_tr.api.auth.get_login_url`, `press_tr.api.auth.keycloak_callback`, `press_tr.api.keycloak_backchannel_logout`, `press_tr.api.account.request_recovery`. Kurtarma isteği listededir, çünkü anahtarını kaybeden kişi giriş yapamaz. Bu yöntemin sıklık sınırı vardır ve her adrese aynı yanıtı verir (G-163). Öteki bütün yöntemler misafire 403 döner.
- Denetim yöntemin adına değil, çağrılan işleve uygulanır. Böylece başka modülün içe aktardığı aynı işlev de kapanır. `/api/method`, `/api/v1/method`, `/api/v2/method` ve `cmd` biçimlerinin hepsi aynı denetimden geçer.
- Takım üyeliği yalnız Keycloak kuruluşundan gelir. Press'in kendi takım davet ve davet kabul uçları kapanır.
- G-12'deki yerel giriş, kayıt, parola, tek kullanımlık kodla giriş ve bağlantıyla giriş uçları her çağırana kapalıdır. Misafir de, oturum açmış kullanıcı da 403 alır. Denetim işlev nesnesiyle yapılır.
- Press'in makineden makineye çağrılan misafir uçları açık kalır. Bunlar ajan geri bildirimi, ödeme sağlayıcısı, GitHub, izleme, e-posta ve yedek uçlarıdır. Her biri kendi imzasını ya da anahtarını denetler. Liste sözleşmenin Press OpenAPI dosyasında tek tek yazılır. Bir uç listeye ancak kendi kimlik denetimi testle gösterilince girer.
- Takım sahibi kapatılınca takım silinmez. Kuruluşa yeni üye eklenebilir. Sahipliği yönetici elle devreder. Sahibi kapalı takım için `ensure_team` 200 döner ve yanıtta `owner_disabled: true` taşır.
- Kullanıcı Keycloak'ta kapatılınca ya da silinince Press kullanıcıyı da kapatır. Kullanıcının Press API anahtarları geçersiz olur.
- Misafir istek sınırı istemcinin gerçek adresine bağlıdır. Üretimdeki ara sunucu `X-Forwarded-For` başlığının üzerine yazar. Ara sunucu ayarı depoda durur.

### Operatör ve personel girişi (O-86)

SA-1, SA-2 ve SA-3 için mevcut Keycloak dönüş uçları kullanılır.
Yeni hesap açılmaz. Önceden bağlı kimlik gerekir.
İnsan hesabı ve servis hesabı ayrı tutulur.
Grup yolu `/platform-operator` olur.
Roller doğrulanmış `realm_access.roles` alanından alınır.
Press masasında yapılan kayıt bu rolleri ekleyemez. Kayıt rolleri yalnız koruyabilir ya da kaldırabilir.

Press, genel mali yazma uçlarını kişisel fatura hesabıyla sınırlar.
İç faturalama yolları kendi izin denetimini korur.
Destek istekleri kişisel hesap adıyla kaydedilir.
Yönetici başka bir hesap adına çalışırsa kayıt yöneticiyi `impersonated_by` alanına yazar.
İstek gövdesi ve gizli anahtar denetim kaydına girmez.

Operasyon sitesi personel girişini ayrı ayarla açar.
Helpdesk sürümü sabitlenmemişse personel girişi reddedilir.
İlk destek girişinde `HD Agent` kaydı açılır.
Destek rolünün adı `Agent` olur.
Son rol kaldırılırsa eski roller temizlenir. Giriş reddedilir.
Temizlik, başarısız girişin geri almasıyla kaybolmaz.
Yönetilen personel hesapları rol profili kullanamaz.
Eski belirteç kaldırılan rolü geri getiremez. Kimlik bağı en yeni belirtecin `iat` değerini `last_token_iat` alanında tutar. Daha eski `iat` taşıyan giriş reddedilir (AJA-5483).
[Devir notu](handoff/operator-identity.md) ayarları ve canlı kabul denemelerini açıklar.

## 7. `identity_sync`

- Keycloak olaylarını alır. Olay kaynağı şudur: Keycloak'a bir olay dinleyici eklentisi kurulur. Eklenti kullanıcı ve yönetim olaylarını imzalı olarak `identity_sync` servisinin `/v1/events` ucuna gönderir. Eklentinin lisansı Apache-2.0 ya da MIT olur. Seçim T-2 karar notuna yazılır (Proje kaydı O-11).
- Olay kaybolabilir. Bu yüzden elle başlatılan mutabakat komutu yedek yoldur. Komut farkları bulur ve önizleme ile onay akışından geçirir. Zamanlanmış iş yoktur.
- Belirteci Keycloak'tan istemci kimlik bilgisiyle alır.
- `press_tr.api.identity.*` ve `platform_core.api.identity.*` uçlarını çağırır.
- Kiracı listesini ayardan okur. Geliştirmede tek kiracı `kiraci1` vardır.
- Her işlem tekrar edilebilir olmalıdır. Aynı olay iki kez gelirse sonuç değişmez.
- Başarısız olay ayrı kuyrukta bekler.
- Mutabakat elle başlatılan bir komuttur. Komut farkları raporlar.
- `POST /v1/sessions/revoke` ucu bir Keycloak oturumunu kapatır. Gövde `{"sid": "<oturum kimliği>", "subject": "<kullanıcı>"}` olur. Ucu yalnız `platform_core` servis belirteci çağırır. identity-sync önce oturumun bu kullanıcıya ait olduğunu Keycloak Admin API'den doğrular. Sonra kullanıcının çağıran kiracının kuruluşuna üye olduğunu doğrular. Kiracı, belirtecin `azp` değerinden kiracı listesiyle bulunur. Kullanıcı bu kuruluşa üye değilse uç 403 döner. Oturum bu kullanıcıya ait değilse identity-sync hiçbir oturumu silmez ve 200 döner. Telefon istemcisi `subject` değerini kendi kurulum kaydından alır. identity-sync, Keycloak Admin API ile o oturumu siler. Oturum silinince yenileme belirteci de geçersiz olur. Uç tekrar edilebilir: kapalı oturum için de 200 döner.
- Telefon kurulumu kayıt anında belirteçteki `sid` değerini saklar. Kurulum iptal edilince `platform_core` bu ucu çağırır. Aynı `sid` ile gelen belirteç de reddedilir (Proje kaydı O-25).
- `POST /v1/recovery-key-removals` ucu onaylı kurtarmadan sonra eski güçlü anahtarları siler (AJA-420). Ucu yalnız Press çağırır. Gövde `issuer`, `subject`, `review_id` ve `approved_at` alanlarını taşır. Uç yalnız onaydan önce kurulan geçiş anahtarlarını ve donanım anahtarlarını siler. Sonra kullanıcının Keycloak oturumlarını kapatır. Uç tekrar edilebilir.
- `POST /v1/account-deletions` ucu hesap silme isteğini kaydeder (Proje kaydı O-27). Ucu yalnız Press çağırır. Belirteç `azp=press-service` ve `aud=identity-sync` taşır. Gövde `issuer`, `subject` ve `reauthenticated_at` alanlarını taşır.
- `POST /v1/trial-signups` ucu deneme hesabı açar (G-79, AJA-3547). Ucu yalnız Press'in arka plan işi çağırır. Belirteç `azp=press-service` ve `aud=identity-sync` taşır. Gövde yalnız `email` ve `request_id` alanlarını taşır. Uç parolasız ve e-postası doğrulanmamış bir Keycloak hesabı açar. Ya da doğrulanmamış hesaba bağlantıyı yeniden gönderir. Uç var olan hesabı değiştirmez. Uç onay katmanından geçmez. İstisna 10. bölümdedir.
- Müşteri silme isteğini Press'te verir. Press önce kullanıcıyı Keycloak'ta yeniden doğrular (`prompt=login`, `max_age=0`). `reauthenticated_at` bu doğrulamanın zamanıdır. identity-sync 300 saniyeden eski doğrulamayı reddeder.
- Press bağlantıyı 10 saniye, yanıtı varsayılan olarak 45 saniye bekler.
- `press_deletion_request_timeout` yanıt süresini değiştirir. Sayı 0'dan büyük ve en çok 90 olmalıdır.
- Ayar ondalıklı değer kabul eder. Geçersiz ayar isteği durdurur ve günlüğe uyarı yazılır.
- Okuma süresi dolarsa veya Identity Sync `unknown` döndürürse Press `pending: true` döndürür. Bağlantı hatasında Press 502 döndürür.
- Press son bildiği durumu aynı oturumda beş dakika saklar. Yenileme Identity Sync'e durum sormaz.
- Press'in gönderildi yanıtı, işin tamamlandığını doğrulamaz.
- Tekrar gönderim aynı hesap için yeni bir silme işi açmaz.
- Keycloak'ın kendi `delete_account` eylemi kapalıdır. Bu eylem kullanıcıyı ilk adımda siler. Hesap ekranındaki silme bağlantısı Press'teki silme sayfasına gider.
- Yönetici kullanıcıyı Keycloak yönetim ekranından silerse olay dinleyici olayı gönderir. identity-sync 2., 3. ve 4. adımları yine çalıştırır. Olay kaybolursa elle başlatılan mutabakat komutu silinmiş kullanıcıyı bulur. Komut önce önizleme gösterir. İnsan onay verirse komut kalan silme adımlarını sırayla çalıştırır. Yerel hesap önceden kapalı olsa da bu adımlar çalışır.
- Press isteği ve Keycloak silme olayı aynı hesap işine bağlanır. İş kimliği hesabın özetidir. Tamamlanan adım yeniden çağrılmaz. Yeniden deneme yanıtı hesap kimliğini değil iş kimliğini gösterir.
- Akış sırası şudur:
  1. Keycloak kullanıcısı kapanır.
  2. Press kullanıcısı kapanır ve API anahtarları geçersiz olur (`remove_team_member`, `all_organizations: true`).
  3. Kiracı sitelerindeki kullanıcı kapanır. Telefon kurulumları ve bildirim bağları silinir.
  4. Kişiyi gösteren alanlar anonim yapılır. İş kayıtları silinmez.
  5. Keycloak kullanıcısı silinir. İstek kaydı anonim yapılır.
- Her adım tekrar edilebilir. Bir adım başarısız olursa istek hata kuyruğuna girer ve elle yeniden denenir.

### Anonim yapma kuralları

Temel kurallar kiracı sitesi (`platform_core.api.identity.anonymize_user`) ve Press (`press_tr.api.identity.anonymize_user`) için geçerlidir. Kuralların kaynağı proje kaydındaki O-27'dir.

- İki uç da kimlik bulunamazsa HTTP 200 döner. Yanıt `anonymized: true` ve `found: false` alanlarını taşır.
- Anonim yapma isteği HTTP 404 dönerse identity-sync silme akışını durdurur.

1. Silme iki adımdır. Birinci adım hesabı kapatır, oturumları sayfalayarak kapatır, API anahtarlarını iptal eder ve silme durumunu kaydeder. İkinci adım kişisel veriyi anonim yapar. İki adım da tekrar güvenlidir.
2. Silme kaydı ham kimliği tutmaz. Kayıt `(iss, sub)` çiftinin HMAC-SHA256 özetini tutar. Anahtar site ayarındaki gizli değerdir. Kimlik bağındaki ham `sub` silinir.
3. Hesap açma, durum değiştirme ve e-posta değiştirme uçları önce silme kaydını denetler. Silinmiş kimlik yeniden açılamaz. Bu uçlar aynı satır kilidini kullanır.
4. Kapsam Frappe'nin `user_data_fields` kancasından türer. Ek olarak şunlar temizlenir ya da anonim yapılır:
   - kullanıcıya bağlı “Contact” ve adres kayıtları,
   - “Activity Log” kayıtlarındaki ad ve IP adresi,
   - kiracıda “User” ve kişiye ait “Contact” geçmişi ile kullanıcının yazdığı “Version” kayıtlarındaki ad ve e-posta,
   - profil fotoğrafı ve kişiye ait “User” veya “Contact” kayıtlarına bağlı dosyalar,
   - “Communication” ve e-posta kuyruğundaki adresler,
   - iki adımlı doğrulama anahtarları, varsayılan değer satırları, sosyal giriş ve ek e-posta satırları,
   - Press'te takımın fatura adı ve telefonu, SSH anahtarları ve sertifikaları.

   Kiracı sitesi `user_data_fields` kancasını aşağıdaki kurallarla uygular.

   - `clear_fields`, `redact_fields` içindeki tek değerli alanları boşaltır. Sistem, zorunlu olmayan alana `null` yazar. Listede zorunlu bir alan varsa sistem hata verir.
   - Sistem, boşalttığı `Attach` ve `Attach Image` alanlarına bağlı “File” kayıtlarını siler. Başka bir dosya kaydı aynı içeriği kullanıyorsa içerik diskte kalır. Başka bir kayıt ortak küçük resmi kullanıyorsa sistem küçük resmi korur. Son bağlı kayıt silindiğinde dosya da diskten silinir. Sistem, aynı kayıtta aynı dosya adresi kullanılmıyorsa geçmişteki yükleme bağlantısını da siler.
   - Sistem, ilgili kaydın “Version” geçmişinde seçili tek değerli alanların eski ve yeni değerlerini temizler. Sistem bu işlemi geçmişi kimin yazdığına bakmadan yapar. Alt tablo ve diğer alanların geçmişi kalır. Geçmiş verisi bozuksa sistem hata verir ve mevcut geçmişi korur.

5. Frappe'nin tam adı bütün satırlarda arayan değiştirmesi kullanılmaz. Yalnız kullanıcıya bağlı alanlar değişir. Böylece aynı adı taşıyan başka bir kişinin verisi değişmez.
6. Fatura kayıtları değişmez. Fatura yasal kayıttır ve kesildiği hâliyle saklanır. Bu istisna proje kaydında yazılıdır.
7. Kullanıcı bir takımın tek üyesiyse takım kapatılır ve siteleri askıya alınır. Siteler silinmez.
- `/v1/sessions/revoke` ucunu kiracı sitesi kendi servis istemcisiyle çağırır. Belirteç `aud-identity-sync` kapsamıyla istenir. İzinli istemciler `IDENTITY_SYNC_SESSION_AZP` ayarındadır. Listede yalnız `site-<kiracı>-service` istemcileri bulunur.
- Onaylı işlem yürütme ucunu da kiracı sitesinin servis istemcisi çağırır. Onay kiracı sitesindeki yapay zekâ katmanında verilir. Bu yüzden `IDENTITY_SYNC_EXECUTE_AZP` ayarı kiracı servis istemcilerinin listesidir. Liste `IDENTITY_SYNC_SESSION_AZP` ile aynı istemcileri taşır.
- Kiracı servis istemcisi yalnız kendi kuruluşu için iş yürütür. `POST /v1/invitations` isteği yalnız istemcinin kendi kuruluşuna kullanıcı ekler. `/v1/operations/{operation_id}/resolve` isteği yalnız kendi kuruluşunun işlemini sonuçlandırır. Başka kuruluşun işlemi için yanıt 403 olur.
- Bütün platformu etkileyen uçları yalnız operatör istemcisi çağırır. Bu uçlar `POST /v1/reconcile`, `POST /v1/dead-letters/replay`, `GET /v1/dead-letters` ve `GET /v1/operations` uçlarıdır. İzinli istemciler `IDENTITY_SYNC_OPERATOR_AZP` ayarındadır. Kiracı istemcisi bu uçları çağırırsa yanıt 403 olur.
- `IDENTITY_SYNC_OPERATOR_AZP`, `IDENTITY_SYNC_PREVIEW_AZP` ve `IDENTITY_SYNC_DELETION_AZP` listelerinde `site-` ile başlayan istemci bulunmaz. Bu üç liste birbirinden ve kiracı listelerinden ayrıdır. Servis kuralı bozan ayarla açılmaz.
- Mutabakat için Press ve kiracı sitesi `list_identities` ucunu sunar. Uç yalnız identity-sync servis belirtecini kabul eder. Yanıt sayfalıdır. Satırda `issuer`, `subject` ve hesabın açık ya da kapalı durumu (`enabled`) bulunur. Ad dönmez. Uç adları `press_tr.api.identity.list_identities` ve `platform_core.api.identity.list_identities` olur.
  - Uç `GET` ile çağrılır. İstek `start` ve `page_length` sorgu alanlarını alır. `cursor` ve `limit` alanları kullanılmaz. `start` varsayılan 0 olur. `page_length` en çok 500, varsayılan 500 olur. Sıra `subject` değerine göre artandır.
  - Yanıt `{"identities": [...], "has_next_page": true|false}` biçimindedir.
  - Press satırı iki alan daha taşır (CC-P184). `email`, Press kullanıcısının e-postasıdır. Bağ bir kullanıcıya ulaşmıyorsa değer boş olur.
  - `organization_ids`, kullanıcının takımlarının Keycloak kuruluş kimlikleridir. Kimlik takımın `custom_ptr_keycloak_org_id` alanından gelir. Liste sıralıdır.
  - Bu alanı boş takım listeye girmez. Kapatılmış takım da listeye girmez (CC-30).
  - identity-sync bu iki alanla Press farklarını bulur. E-posta farklıysa fark `email_mismatch` olur. Fazla takım üyeliği `unexpected_team_membership` farkıdır. Farkları sistem kendiliğinden düzeltmez.
  - Kiracı satırı bu iki alanı taşımayabilir. Alan yoksa identity-sync o farkı karşılaştırmaz.
  - identity-sync bütün sayfaları toplar. Farkları ancak son sayfadan sonra hesaplar.
- identity-sync, Keycloak'ta istemci açmaz. Servis hesabı `manage-clients` rolünü almaz. Yeni kiracının Keycloak istemcisini kimlik-realm işinin elle başlatılan komutu açar. Komut insan onayıyla çalışır.
- Hesap silme akışının 3. ve 4. adımı şu uçları çağırır: `platform_core.api.mobile.revoke_user_installations`, `platform_core.api.identity.anonymize_user` ve `press_tr.api.identity.anonymize_user`.

## 8. Site ayarları

Ayarlar `site_config.json` dosyasında durur. Sır taşıyan ayar depoya girmez.

| Anahtar | Örnek | Not |
| --- | --- | --- |
| `keycloak_public_url` | `http://kimlik.localhost:<port>` | Tarayıcının gördüğü adres |
| `keycloak_internal_url` | Boş | Sunucunun ulaştığı adres |
| `keycloak_realm` | `platform` | |
| `keycloak_client_id` | `site-kiraci1` ya da `press` | |
| `keycloak_client_secret` | Sahte değer | Yalnız site ayarında ve `.env` dosyasında |
| `keycloak_service_client_id` | `site-tenant1-service` ya da `press-service` | Servis belirteci için |
| `keycloak_service_client_secret` | Sahte değer | Yalnız site ayarında ve `.env` dosyasında |
| `mobile_allow_development_http` | Kapalı | Yalnız geliştirmede açılır. `developer_mode` da açık olmalıdır. Mobil iptal isteği yalnız yerel kimlik servisine HTTP ile gider. Keycloak belirteç adresi HTTPS kalır. |
| `identity_brand_name` | `<PRODUCT_NAME>` | Düğme metni bundan üretilir |
| `platform_panel_url` | `http://kiraci1.localhost:<port>/panel` | Çıkıştan sonraki adres |
| `identity_oidc_issuer` | Boş | Boşsa giriş idpass iledir. Doluysa giriş bu OIDC sağlayıcısı iledir. Yalnız HTTPS adresi yazılır (karar 0046). |
| `identity_oidc_extra_hosts` | `["keys.example.test"]` | Sağlayıcı belirteç ya da anahtar için başka sunucu kullanıyorsa o sunucuların adları |
| `identity_console_url` | Boş | Panelin Kimlik bölümünün sorduğu idpass sitesi. Boşsa bölüm kapalıdır (karar 0046). |

### Parola ve oturum ayarları (G-43)

`platform_core` kurulumda ve her `migrate` işleminde şu `System Settings` değerlerini yazar. Kaynak `platform_core/identity/session_policy.py` dosyasıdır.

| Alan | Değer | Anlamı |
| --- | --- | --- |
| `session_expiry` | `01:00` | Oturum 1 saat boşta kalınca biter. |
| `enable_password_policy` | `1` | Parola kuralı açıktır. |
| `minimum_password_score` | `3` | Parola puanı en az 3 olur. |
| `allow_consecutive_login_attempts` | `5` | Art arda 5 hatalı giriş hesabı kilitler. |
| `allow_login_after_fail` | `300` | Kilit 300 saniye sürer. |
| `logout_on_password_reset` | `1` | Parola sıfırlanınca açık oturumlar kapanır. |
| `reset_password_link_expiry_duration` | `900` | Sıfırlama bağlantısı 900 saniye geçerlidir. |
| `password_reset_limit` | `3` | Bir saatte en çok 3 sıfırlama isteği kabul edilir. |
| `document_share_key_expiry` | `7` | Belge paylaşım anahtarı 7 gün geçerlidir. |

- Bu değerler izin verilen en zayıf değerlerdir. Yönetici daha zayıf bir değer yazarsa sonraki `migrate` G-43 değerini geri yazar.
- Yönetici daha sıkı bir değer yazarsa `migrate` o değeri korur. Örneğin parola puanı 4 olarak kalır.
- Sıfır değeri sınırı kapatır. Bu yüzden `migrate` sıfırı da G-43 değeriyle değiştirir.
- `session_expiry`, `enable_password_policy` ve `logout_on_password_reset` tam değerdir. Karar notu `docs/decisions/0021-g43-settings-floor.md` dosyasıdır.
- Oturum girişten 24 saat sonra biter. Kullanıcı o sırada etkin olsa da oturum biter.
- Frappe'de toplam süre için ayar yoktur. Sınırı `platform_core` her istekte denetler.
- Oturum 24 saat sınırıyla biterse kullanıcı Keycloak'ta yeniden giriş yapar. Açık Keycloak çerezi bu adımı atlatmaz.
- Süreler Keycloak'taki kiracı istemcilerinin süreleriyle aynıdır. Bunu `identity/keycloak/tests/test_frappe_session_alignment.py` testi denetler.

### Kişisel veri silme yolları

Aşağıdaki tablo, Press TR ve Platform Core kayıtlarında kişisel verinin nasıl silindiğini gösterir.

| Kişisel veri | Silme yolu |
| --- | --- |
| Press TR kimlik bağı (`PTR Identity Link`) | `user_data_fields` kancası kaydı `user` alanıyla bulur. Kişisel veri indirme dosyası bu kaydı gösterir. Hesap silme kaydı silmez. Sistem ham `subject` değerini HMAC özetiyle değiştirir. Kullanıcı bağı anonim adrese geçer (G-52). |
| Press TR kurtarma incelemesi (`PTR Recovery Review`) | Kanca kaydı `identity_link.user` yoluyla bulur. Kişisel veri indirme dosyası bu kaydı gösterir. Hesap silme yalnız `review_note` alanını boşaltır. Durum, inceleyen ve tarihler karar kaydı olarak kalır. Sistem geçmiş kayıtlarını silmez. Geçmişte yalnız not alanının eski ve yeni değeri boşalır (G-52). |
| Press TR Keycloak oturumu (`PTR Keycloak Session`) | Kayıt kancada yoktur, çünkü canlı oturum kimliği taşır. İndirme dosyasına oturum kimliği girmez. Hesap silmenin ilk adımı bu kayıtları siler (G-52). |
| Platform Core yapay zekâ işlem kaydı (`PLT AI Action Log`) | `user_data_fields` kancası kaydı `user` alanıyla bulur. Kişisel veri indirme dosyası bu kaydı gösterir. Hesap silme kaydı silmez. Sistem IP adresini ve istemci bilgisini boşaltır. Karar, araç ve sonuç alanları denetim kaydı olarak kalır (G-56). |
| Platform kayıtları (`PLT Tour Progress`, `PLT Terms Acceptance`, `PLT Organization Membership`, `PLT Identity Link`, `PLT Mobile Account State`, `PLT AI Usage Log`) | `user_data_fields` kancası kaydı kişinin alanıyla bulur. Kişisel veri indirme dosyası bu kayıtları gösterir. Hesap silme kaydı silmez. Sistem kayıttaki e-posta ve adı anonim değerle değiştirir (G-97). |
| Dışarıda kalan platform kayıtları | Yapay zekâ işlem önerisi, kurumsal giriş istisnası, yardım konusu, mobil kurulum ve bayi müşteri isteği kancada yoktur. Nedenleri `dev/tests/test_platform_user_data_fields.py` dosyasında yazılıdır. Örneğin mobil kurulum canlı oturum kimliği taşır (G-97). |

## 9. Geliştirme ortamı

### Adlar

| Ad | Değer |
| --- | --- |
| Kiracı sitesi | `kiraci1.localhost` |
| Press sitesi | `press.localhost` |
| Keycloak sunucusu | `kimlik.localhost` |
| Compose proje adı | `fs-<iş adı>` |
| Ana compose dosyası | `dev/compose.yaml` |
| Kiracı compose dosyası | `dev/compose.tenant.yaml` |
| Keycloak compose dosyası | `dev/compose.keycloak.yaml` |
| Press compose dosyası | `dev/compose.press.yaml` |
| Örnek kullanıcıların alan adı | `example.test` |

### Portlar

Port tabanı `PANE_PORT` değişkenidir. Kısaca `P` diyelim.

| Port | Servis |
| --- | --- |
| `P` | Keycloak |
| `P+1` | Kiracı sitesinin web sunucusu |
| `P+2` | Kiracı sitesinin anlık bağlantı sunucusu |
| `P+3` | Press'in web sunucusu |
| `P+4` | Press'in anlık bağlantı sunucusu |
| `P+5` | `identity_sync` |
| `P+6` | Test e-posta kutusunun ekranı |

### Önerilen adres yolu

Tarayıcı ve container aynı adresi kullanmalıdır. Yoksa `iss` değeri tutmaz. Önerilen yol şudur:

1. Keycloak container içinde de `P` portunu dinler.
2. Compose, `P` portunu `127.0.0.1:P` adresine açar.
3. Keycloak servisi ağda `kimlik.localhost` takma adını taşır.
4. Tarayıcı `http://kimlik.localhost:P` adresine gider.
5. Container'lar aynı adresle Keycloak'a ulaşır.

Kiracı ve Press sunucuları için de aynı yol geçerlidir. Keycloak çıkış bildirimini bu adreslere gönderir. Bu yolu ilk deneyen iş sonucu raporlar.

## 10. Yapay zekâ erişim katmanı

Proje sahibinin kararı şudur: Her şey yapay zekâyla yönetilebilir olacak. Katman model sağlayıcısından bağımsız olacak (Proje kaydı D-9). Bu bölüm bütün işler için geçerlidir.

### Temel kurallar

1. Her DocType ve her alan yapay zekâ katmanından görünür. Yeni DocType için ayrı kod gerekmez. Araçlar DocType tanımından çalışma anında üretilir.
2. Yapay zekâ kullanıcının kimliğiyle çalışır. Yetki denetimi REST uçlarıyla aynıdır. `ignore_permissions` kullanılmaz (G-85).
3. Yazma işi önce önizleme üretir. Önizlemeyi insan onaylar. Onay sunucuda üretilir ve tek kullanımlıktır (G-86). Model onay veremez.
4. Her çağrı “AI Action Log” kaydına yazılır. Ret de yazılır (G-64).
5. Ham SQL, ham Python, kabuk ve “Server Script” aracı yoktur. Veritabanı yalnız DocType katmanından açılır.
6. Gizli alan hiç dönmez. Örneğin “Password” türündeki alanlar, belirteçler ve anahtarlar böyledir. Press'te okuma açık alan listesiyle yapılır.
7. Kuyruğa alınma başarı sayılmaz. Başarı kaydın son durumundan okunur. Sonucu bilinmeyen iş “unknown” kalır. Aynı hedefe kör tekrar yapılmaz.
8. Frappe uygulamalarına model sağlayıcısı kitaplığı eklenmez. Kodda model adı yazılmaz.
9. Dış arayüz açık standartlardır: MCP ve OpenAPI. MCP, modellerin araç kullandığı açık protokoldür. Her sağlayıcının istemcisi bağlanabilir.

### Onay katmanından geçmeyen uçlar

Bazı yazma uçları onay katmanından geçmez. Bu uçlarda onayı işin sahibi kendisi verir. Liste şudur:

1. `POST /v1/account-deletions` ucu hesabı siler (O-27). Onay, hesap sahibinin yeni girişidir. Giriş 300 saniyeden eski olamaz.
2. `POST /v1/trial-signups` ucu deneme hesabı açar (G-79). Onay, e-posta sahibinin bağlantıyı açmasıdır. Kararı Team SAFe System Architect 30 Kasım 2026 Pazartesi günü verdi. Kayıt AJA-3554 işindedir.

Deneme ucunun istisnası yalnız şu koşullarla geçerlidir:

1. Ucu yalnız `IDENTITY_SYNC_TRIAL_AZP` listesindeki istemci çağırır. Varsayılan değer `press-service` olur.
2. Bu liste silme listesiyle istemci paylaşabilir. Yürütme, önizleme, oturum ve operatör listeleriyle istemci paylaşamaz. Paylaşırsa servis açılmaz.
3. Gövde yalnız `email` ve `request_id` alanlarını alır. Başka alan gelirse servis 400 döner.
4. Aynı `request_id` ikinci kez gelirse servis işi tekrar yapmaz. Servis ilk sonucu döner.
5. Uç yeni hesaba rol, grup ve Organization üyeliği vermez. Uç parola da koymaz.
6. Uç var olan hesabı değiştirmez. Yalnız doğrulanmamış hesaba bağlantıyı yeniden gönderir. Bu hesabın Organization üyeliği ve kimlik bilgisi olmamalıdır. Örneğin davet edilen hesap bağlantı almaz.
7. Uç yapay zekâ katmanında araç olarak bildirilmez. Sözleşmede `x-ai-tool: false` yazar.
8. Servis her çağrıyı günlüğe yazar. Günlükte açık e-posta durmaz. Günlükte anahtarlı özet durur.
9. `execute-actions-email` isteği `lifespan` değerini her zaman açıkça verir. Varsayılan değer 3600 saniyedir.

Her koşulun testi `identity/identity_sync/tests/test_trial_signups.py` dosyasındadır.

### Araç türleri

| Tür | Örnek | Kaynak |
| --- | --- | --- |
| Tanım | DocType'ı, alanları ve izinleri anlatır | DocType tanımı ve alan açıklamaları |
| Okuma | Liste, kayıt, rapor | Kullanıcının okuma izni |
| Yazma | Oluşturma, güncelleme, onaya gönderme, iptal, silme | Önizleme ve insan onayı |
| Yönetim | Özel alan, alan ayarı, rol ve izin değişikliği | Yalnız yönetici rolü, önizleme ve insan onayı |
| Uygulama aracı | Örneğin izin onayı | Uygulamanın `ai_tools` kancası (G-105) |
| Geliştirme | DocType iskeleti, alan ekleme önerisi | İskelet davranış değildir. İş kuralı tek dosyalık onaylı öneriyle yazılır. Araç kod çalıştırmaz. |

### Her işin uyacağı kurallar

- Yazdığınız her DocType alanına `description` verin. Açıklama İngilizce yazılır. Türkçesi çeviri dosyasındadır. Yapay zekâ alanı bu açıklamadan anlar.
- Yazdığınız her uca OpenAPI dosyasında özet ve açıklama yazın.
- Bir Frappe adresini değiştirirseniz eski adresi hedef işlemin `x-frappe-original` alanına yazın.
- Ucu yıkıcı ya da ücretli bir iş yapıyorsa bunu sözleşmede belirtin.
- Elle başlatılan her komut için bir HTTP ucu da yazın. Böylece yapay zekâ da komutu başlatabilir. Örneğin mutabakat komutu böyledir.
- `press_tr` aynı kuralları uygular. Press işlemleri için depodaki `packages/press-ai` sözleşmesi temel alınır.

### Karar sitesindeki AI kuralları

Karar sitesinin AI bölümü de geçerlidir. Sayfalar `src/content/docs/ai-*.md` dosyalarıdır. Özellikle şu kurallar bu katmana uyar:

- Her yazma insan onaylıdır. Onay özete bağlı, tek kullanımlık ve sürelidir. Modelde onay aracı ya da `confirm` alanı yoktur.
- Yürütme aynı işlem ve hedef için kilit alır. İstekten önce sonucu “unknown” olarak kaydeder.
- Altyapı, DNS, yasal kutu ve ödeme işleri insanda kalır. Yapay zekâ bunlar için yalnız gereksinim metni üretir.
- Resmî uygulamaların dosyası varsayılan olarak değiştirilmez.
- AGPL lisanslı bir bileşen kendi kodumuzla birleşmeden önce lisans uyumu proje sahibine sorulur.

### Sahiplik

- `platform_core` içinde katmanı platform-core-yz işi kurar. Modül klasörü `ai` olur.
- Önce Frappe'nin hazır MCP yolunu inceleyin (T-1). Karar sitesi bunu `frappe_mcp` olarak anar (G-84).
- Ayrıntılı tasarım `docs/decisions/0002-ai-layer.md` dosyasındadır.
- Frappe 16'nın hazır MCP ucu (`/api/v2/mcp`) kiracı sitesinde kapatılır. Bu uç önizleme, onay ve günlük taşımaz.

### Uçlar

| Yol | Yöntem | Kimlik | İşi |
| --- | --- | --- | --- |
| `platform_core.api.ai.mcp` | POST | İnsan oturumu, aracı belirteci veya açıkken OAuth | Araçları listeler ve çağırır. |
| `platform_core.api.ai.mcp_resource_metadata` | GET | Herkese açık | OAuth açıkken Keycloak adresini ve kapsamı bildirir. |
| `platform_core.api.ai.issue_agent_token` | POST | İnsan oturumu | 300 saniyelik, 20 çağrılık aracı belirteci üretir. |
| `platform_core.api.ai.list_proposals` | GET | İnsan oturumu | Kullanıcının önerilerini listeler. |
| `platform_core.api.ai.list_second_approvals` | GET | İnsan oturumu | Kişinin ikinci onay verebileceği R3 önerileri listeler. |
| `platform_core.api.ai.get_proposal` | GET | İnsan oturumu | Önerinin önizlemesini ve özetini döner. |
| `platform_core.api.ai.approve_proposal` | POST | İnsan oturumu | Öneriyi onaylar ve yürütür. |
| `platform_core.api.ai.reject_proposal` | POST | İnsan oturumu | Öneriyi reddeder. |
| `platform_core.api.ai.resolve_proposal` | POST | İnsan oturumu | Sonucu bilinmeyen öneriyi kapatır. |
| `platform_core.api.ai.purge_logs` | POST | “System Manager” rolü | Saklama süresi dolan günlükleri elle siler. Yıkıcıdır. |
| `platform_core.api.ai.set_specialist_enabled` | POST | “System Manager” rolü | Bir yapay zekâ uzmanını bu sitede açar ya da kapatır. |

- `list_proposals` yanıtı bir nesnedir: `proposals` ve `has_next_page`. İstek `start` alır. Süzme ve sayfalama veritabanında yapılır.
- Öneri `created_at` ve `expires_at` taşır. Zaman sitenin saat dilimiyle ve farkıyla ISO 8601 biçiminde döner.
- Okuma araçlarının sonucu `as_of`, `site` ve `source` taşır. Sonuç sınırı aşarsa `truncated: true` döner. Alt tablo en çok 200 satır, sonuç verisi en çok 262.144 bayttır.
- OAuth kapalıyken kimliksiz MCP isteği 403 alır. Süresi dolmuş oturum 401 alır.
- OAuth varsayılan olarak kapalıdır. Açıkken kimliksiz MCP isteği 401 alır.
- Sunucu 401 yanıtında keşif adresini `WWW-Authenticate` başlığına yazar.
- Keşif ucu yanıtı doğrudan JSON olarak döner.
- Keşif ucu, bir IP adresinden dakikada en çok 60 istek kabul eder.
- MCP ucu, kullanıcı başına dakikada en çok 120 istek kabul eder.
- MCP ucu, misafirler için bu sınırı IP adresine uygular.
- Sunucu, Keycloak sorgusundan önce IP adresi başına dakikada 120 istek sınırı uygular.
- Kiracı ara sunucusu, `X-Forwarded-For` başlığını doğruladığı istemci adresiyle değiştirmelidir.
- İstemci Keycloak'ta yetki kodu akışını ve PKCE S256 yöntemini kullanır.
- Sunucu `mcp` kapsamını ve tek hedef olarak sitenin tam MCP adresini ister.
- Sunucu her istekte imzalı `mcp_resource` alanını da tam MCP adresiyle karşılaştırır.
- Keycloak dönüş adresini tam eşleşmeyle denetler. Joker, parça işareti ve kullanıcı bilgisi reddedilir.
- Sunucu her çağrıda Keycloak oturumunun açık olduğunu denetler.
- Oturum sorgusu 3 saniyeyi aşarsa sunucu 503 döner.
- Belirteç en çok 300 saniye geçerlidir. Bir belirteç en çok 20 araç çağrısı yapabilir.
- Sayaç veritabanında kalır. Önceki kullanımı gösteren kayıt Redis'te kalır.
- Bu iki kayıt, tek kayıp durumunda belirtecin yeniden hak almasını önler.
- İki kayıt deposu birlikte geri yüklenirse OAuth desteğini 300 saniye kapalı tutun.
- İstemci belirteci yalnız `Authorization` başlığında gönderir.
- OAuth ile yazma aracı öneri açar. İnsan ayrı oturumda onay verir.

#### Kullanım günlüğü temizliğinin modül arayüzü

- “AI Usage Log” kaydının sahibi model geçididir. Temizlik işlevi `platform_core.model_gateway.api.purge_usage_logs(*, dry_run=False, names=None)` olur.
- İşlev yetkiyi kendisi denetler. Yalnız “System Manager” çağırabilir. Öteki kullanıcı `frappe.PermissionError` alır.
- Süre 365 gündür. Ayar bu süreyi değiştiremez. Kayıtlar O-32'ye göre kalıcı silinir.
- `dry_run=True` iken işlev hiçbir kaydı silmez. `{"eligible": <sayı>, "deleted": 0, "names": [...]}` döner. `names` bu çalıştırmada silinecek kayıtların adlarıdır, en çok 500 tanedir.
- `dry_run=False` iken çağıran taraf önizlemedeki `names` listesini verir. İşlev yalnız bu kayıtları siler. Kayıtları kilit altında yeniden doğrular. Bir kayıt artık uygun değilse ya da listede olmayan bir kayıt seçilirse işlev hiçbir şey silmez ve `frappe.ValidationError` verir. Çağıran taraf yeni önizleme ister.
- Silme tek bir veritabanı işlemi ve geri dönüş noktası içinde yapılır. Bir kayıt silinemezse hiçbir kayıt silinmez ve hata çağırana iletilir. Başarılı yanıt `{"eligible": <sayı>, "deleted": <sayı>, "names": [...]}` olur.
- İşlev önizleme belirteci istemez. İnsan onayını çağıran taraf yönetir. Örneğin `platform_core.api.ai.purge_logs` kendi önizleme ve onay yolunu kullanır ve onaya `names` listesini bağlar. Geçidin kendi HTTP ucu da kendi önizleme belirtecini kullanabilir.


### Genel araçlar

`search_doctypes`, `get_doctype_schema`, `list_documents`, `get_document`, `run_report`, `create_document`, `update_document`, `submit_document`, `cancel_document`, `delete_document` ve `get_proposal`.

- Yazma araçları yalnız öneri açar. Öneri 10 dakika geçerlidir.
- Uygulama araçlarının adı `<uygulama>_<araç>` biçimindedir. Uygulama araçlarını `ai_tools` kancasıyla bildirir.
- Yönetim araçları şunlardır: `add_custom_field`, `set_field_property`, `set_role_permission`, `assign_role`, `remove_role` ve `purge_action_log`. Yalnız “System Manager” rolü kullanır. “System Manager” rolü yapay zekâ yoluyla verilmez.
- MCP istemcisi konuşma kimliğini `Mcp-Conversation-Id` başlığıyla gönderir. Günlükler bu kimlikle eşleşir.
- İstemci aynı başlığı `platform_core.api.model.complete` ucuna da gönderir. Başlık isteğe bağlıdır.
- Sunucu başlığın SHA-256 özetini iki kaydın `session_id` alanına yazar. Bu kayıtlar “AI Action Log” ve “AI Usage Log” kayıtlarıdır. Sunucu ham değeri saklamaz.
- Eşleşme konuşma düzeyindedir. Başlık yoksa “AI Usage Log” kaydında alan boş kalır.
- Panel, yazan her istekte `X-Frappe-CSRF-Token` başlığını gönderir. Oturumda CSRF belirteci yoksa onay reddedilir.

### Öteki modüllerin araç bildirimi

Her modül elle başlatılan komutlarını ve yazma işlerini `ai_tools` kancasıyla araç olarak bildirir. Bildirim biçimi `contracts/platform_core-ai.openapi.yaml` dosyasının `x-ai-tools-hook` bölümündedir. Yazma araçları önizleme işlevi taşır. Bu bölüm platform-core-yz dalı birleşince geçerli olur.

## 11. Model geçidi ve sağlayıcı kaydı

Altyapı yapay zekâ tabanlıdır. Sisteme n tane sağlayıcı, her sağlayıcıdan n tane hesap ve her hesaptan n tane API eklenebilir (Proje kaydı D-11). Sağlayıcı, model sunan şirket ya da sunucudur. Hesap, o sağlayıcıdaki üyeliktir. API, hesaba bağlı bir adres ve anahtardır.

### DocType'lar

Bütün DocType'lar `model_gateway` modülündedir. Her alan açıklama taşır (D-9).

| DocType | Görevi | Önemli alanlar |
| --- | --- | --- |
| `AI Provider` | Sağlayıcı türü | ad, bağdaştırıcı, varsayılan adres, açık mı |
| `AI Account` | Sağlayıcıdaki hesap | sağlayıcı, hesap adı, kurum ya da proje kimliği, aylık bütçe ve para birimi, açık mı |
| `AI API` | Hesaba bağlı adres ve kimlik bilgisi | hesap, adres, kimlik türü, gizli anahtar, izinli modeller, dakika sınırları, öncelik, ağırlık, sağlık durumu, açık mı |
| `AI Model` | Model ve yetenekleri | sağlayıcı, model kimliği, yetenekler, bağlam boyu, birim fiyatlar |
| `AI Route` | İş türüne göre model sırası | ad, gereken yetenekler, seçme yolu, sıralı model ve API listesi, veri kısıtı |
| `AI Usage Log` | Her çağrının kaydı | zaman, kullanıcı, konuşma özeti (`session_id`), yol, sağlayıcı, hesap, API, model, token sayıları, maliyet, süre, sonuç, dosya işi, parça sırası |
| `AI File Job` | Büyük dosya işi (G-156) | yol, kaynak dosya, talimat, çıktı sınırı, durum, parça sayısı, tahmini maliyet, parçalar |
| `AI File Chunk` | Dosya işinin bir parçası | sıra, ilk ve son sayfa, metin, durum, hata kodu, sonuç |

### Bağdaştırıcılar

Bağdaştırıcı, ortak çağrıyı sağlayıcının biçimine çeviren küçük koddur. İlk bağdaştırıcılar şunlardır:

- OpenAI uyumlu sohbet biçimi,
- Anthropic Messages biçimi,
- Google Gemini biçimi,
- yerel sunucu, örneğin Ollama.

Yeni sağlayıcı eklemek kod istemez. Yeni bir biçim eklemek yalnız yeni bağdaştırıcı ister. Bağdaştırıcılar düz HTTP kullanır. Sağlayıcı kitaplığı eklenmez.

Kimlik türleri şunlardır: API anahtarı, taşıyıcı belirteç, OAuth istemci kimlik bilgisi ve kimliksiz yerel sunucu.

### Ortak çağrı

`model_gateway` dışarıya tek bir işlev açar. İşlev bir yol adı ve mesajları alır. Araç tanımı ve yanıt biçimi isteğe bağlıdır. Yanıt sağlayıcıdan bağımsız tek biçimdedir: metin, araç çağrıları, kullanım ve hangi model ile API'nin kullanıldığı.

### Yönlendirme

1. Yol kaydından aday modelleri ve API'leri alın.
2. Kapalı, yeteneği eksik, bütçesi dolmuş ve devresi açık adayları çıkarın.
3. Adayları yolun seçme biçimine göre sıralayın. Seçme biçimleri öncelik, ağırlık ve en düşük maliyettir.
4. İlk adayı çağırın.
5. 429 ya da 5xx gelirse adayı bir süre dinlendirin ve sıradakine geçin.
   - Zaman aşımında sağlayıcı işi bitirip ücret almış olabilir. Bu yüzden bütçeli hesapta sıradakine geçilmez. Kayıt “unknown” kalır ve kullanıcı 503 alır.
   - Bütçesiz hesapta zaman aşımı sıradakine geçebilir.
   - Modelin çıktı hızı kayıtta durur (`output_tokens_per_second`). Yol süresine sığmayan `limit` değeri, bütçe ayrılmadan önce 400 ile reddedilir.
6. Kimlik hatası gelirse API'yi kapalı sayın ve yönetici kaydına yazın.
7. Her denemeyi “AI Usage Log” kaydına yazın.

Dinlenme süresi önbellekte süreli değerdir. Süre dolunca aday kendiliğinden döner. Zamanlanmış iş yoktur (O-15).

### Büyük dosya (G-156)

Büyük PDF sağlayıcıya dosya olarak gitmez. İşin adımları şunlardır:

1. Kullanıcı işi `create_file_job` işleviyle açar. Bu adımda sağlayıcı çağrılmaz.
2. Kuyruk işi PDF metnini sayfa sayfa okur. Metni olmayan sayfa yazı tanıma adımına gider.
3. Kuyruk işi metni sayfa sınırından parçalara böler. Parça boyunu yolun en küçük bağlam boyu belirler.
4. Kullanıcı `file_job_status` ile parça sayısını ve tahmini maliyeti görür.
5. Kullanıcı işi `start_file_job` ile başlatır. Her parça geçitten ayrı istek olarak gider.
6. Başarısız parçayı kullanıcı `retry_file_chunk` ile tek başına yeniden kuyruğa koyar.

- Tahmini maliyet her parça için yolun en pahalı hedefini sayar. Bir hedefin fiyatı bilinmiyorsa tahmin “bilinmiyor” olur. Para birimleri farklıysa da tahmin “bilinmiyor” olur.
- Geçit her parçayı maskeler (G-90). Hesabı öncelik, ağırlık, dinlenme süresi, dakika sınırı ve bütçeye göre seçer.
- Bir hesap 429 dönerse parça o hesabın başka API'sine gitmez. Parça başka bir hesaba gider.
- Her deneme “AI Usage Log” kaydına dosya işi kimliği ve parça sırasıyla yazılır.
- Yazı tanıma adımı `model_gateway_ocr` kancasıyla bağlanır. Kanca yoksa taranmış sayfalı iş `ocr_unavailable` koduyla durur.
- İş kuyruk işidir. Zamanlanmış iş yoktur.
- Her adımın bir HTTP ucu vardır (D-9). Uçlar aşağıdaki tabloda yazılıdır. Başka kullanıcının işini yalnız yönetici okuyabilir.

Parça metni yalnız iş sürerken tutulur. Bekleyen metin için iki süre sınırı vardır:

1. Bir iş en çok 24 saat “planned” durumunda kalır. Süre dolunca iş “failed” olur. Hata kodu `expired` olur.
2. Bir parça en çok 1 saat “running” durumunda kalır. Süre dolunca parça “failed” olur. Hata kodu `worker_lost` olur. Sonra işin durumu yeniden hesaplanır.
3. İki durumda da parçanın metni silinir.

- Süreler saniye cinsinden site ayarından okunur. Ayarlar `model_gateway_file_planned_ttl` ve `model_gateway_file_running_ttl` adını taşır. Varsayılanlar 86400 ve 3600 saniyedir. Geçersiz ayar `invalid_setting` hatası verir.
- Bu temizliği zamanlanmış iş yapmaz. Temizlik `create_file_job`, `start_file_job`, `retry_file_chunk` ve `file_job_status` işlevlerinin başında çalışır.
- “System Manager” rolü temizliği `expire_file_jobs` işleviyle elle de başlatabilir. Başka rol bu işlevi çağıramaz.
- `worker_lost` koduyla düşen parça `retry_file_chunk` ile yeniden denenebilir. Metin dosyadan yeniden kurulur.

### Güvenlik

- Dış bağlantı (`external`) özel ağ adresine gidemez. Denetim bağlantı anında çözülen adrese yapılır.
- Yerel bağlantı (`local`) yalnız site ayarındaki sabit adres listesine gider. Örnek: `{"kind": "local", "addresses": ["10.0.5.7"]}`. Bağlantı yerel adresler (`169.254.0.0/16`, `fe80::/10`), `0.0.0.0/8` ve çoklu yayın adresleri her zaman reddedilir.
- Şifresiz HTTP yalnız listedeki yerel adrese izinlidir. Açık internetteki adrese şifresiz istek gönderilmez.
- Gizli anahtar “Password” alanında şifreli durur. Hiçbir uç ve hiçbir yapay zekâ aracı anahtarı dönmez.
- Kayıt, günlük ve hata metni anahtarı içermez.
- Kaydı yalnız “AI Manager” rolü ve “System Manager” rolü yönetir.
- Genel yazma araçları AI API ve AI Account kayıtlarına yazamaz (Proje kaydı O-28). Yapay zekâ bu kayıtları yalnız model geçidinin kendi yönetim araçlarıyla değiştirir. Her değişiklik önizleme ve insan onayı ister.
- Yönetim aracı bağlantı adresini değiştirirse kayıtlı anahtar silinir ve bağlantı kapanır. Yeni anahtarı insan Desk ekranında girer. Böylece kayıtlı anahtar yeni adrese gitmez.
- Bağlantı denetimi ücretli bir çağrıdır. Bu yüzden ücretli işaretini taşır.
- Mesaj içeriği varsayılan olarak günlüğe yazılmaz.
- Yol kaydının veri kısıtı, model çağrısından önce veri seçimini ve maskelemeyi ister (G-90).
- Maske desenleri ülke başına bir kayıtta durur (CC-P322). Kod `platform_core.privacy.masking` modülündedir.
- Hazır kayıtlar Türkiye, genel IBAN, Brezilya CPF ve Hindistan Aadhaar desenleridir. Genel IBAN mod-97 sağlamasıyla denetlenir.
- CPF ve Aadhaar kendi sağlama rakamıyla denetlenir. Sağlaması tutmayan sayı maskelenmez.
- Kurulu bir uygulama `pii_country_patterns` kancasıyla yeni desen ekleyebilir. Kanca, `CountryPatterns` kayıtları dönen işlevin yolunu verir.
- Kanca yalnız desen ekler. Hazır desenler her zaman önce çalışır. Aynı ülkede aynı adı taşıyan yeni desen yok sayılır.
- Kancadan gelen desenler ülke, ad ve ifadeye göre sıralanır. Böylece aynı girdi her zaman aynı çıktıyı verir.
- Dış sağlayıcıya giden içerik her zaman maskelenir. Yolun veri kısıtını “AI Manager” rolü seçer. Kısıt `masked` ise maskelenmiş içerik dış sağlayıcıya gidebilir. Ayrıca içerik bazında ön onay istenmez.
- Aracı belirteci model ucunda geçmez. Aracı modele `ai` katmanı üzerinden ulaşır. Bu katman `platform_core.model_gateway.api.complete` işlevini çağırır. Böylece belirtecin biçimi tek yerde, `ai` modülünde kalır.
- `model_gateway` modülünün açık çağrı işlevi arka plan işinde de çalışır. İşlev o anki kullanıcının yetkisini denetler. Misafir kullanıcı çağıramaz.

### Uç

| Yol | Yöntem | Kimlik | İşi |
| --- | --- | --- | --- |
| `platform_core.api.model.complete` | POST | İnsan oturumu ya da API anahtarı | Ortak çağrıyı yapar. Yetki ve kota denetlenir. |
| `platform_core.api.model.test_api` | POST | “AI Manager” rolü | Bir API'ye küçük deneme çağrısı yapar. Ücretlidir. |
| `platform_core.api.model.create_file_job` | POST | İnsan oturumu | Büyük PDF işini açar. Yol ve dosya yetkisi denetlenir. Sağlayıcı çağrılmaz. |
| `platform_core.api.model.file_job_status` | POST | İşin sahibi ya da yönetici | Parça planını, tahmini maliyeti ve parça durumlarını gösterir. Parça metnini dönmez. |
| `platform_core.api.model.start_file_job` | POST | İşin sahibi ya da yönetici | Planlanmış işin parçalarını kuyruğa koyar. Her parça ücretli olabilir. |
| `platform_core.api.model.retry_file_chunk` | POST | İşin sahibi ya da yönetici | Başarısız tek parçayı yeniden kuyruğa koyar. |


### AJA-84 kullanım özeti ve konuşma bağı

Yönetici `platform_core.api.model.usage_summary` ucuna POST isteği gönderir.
Uç insan oturumu ister. "PLT AI Manager" ve "System Manager" rolleri kullanabilir.
Özet, mevcut ayın başından isteğin başladığı ana kadar olan kayıtları kapsar.
Kaynak aynı sitenin "PLT AI Usage Log" kayıtlarıdır.
Sistem yöneticinin kayıt izinlerini uygular. Özet yalnız okunabilen kayıtları toplar.

- `team`, yöneticinin okuyabildiği kayıtların toplamıdır. Bu alan çoklu site toplamı değildir.
- `users`, tüketimi kullanıcıya göre ayırır.
- `accounts`, tüketimi sağlayıcı hesabına göre ayırır.
- Her grup para birimini ayrı tutar. Tutarlar ondalık metin olarak döner.
- `cost`, doğrulanmış ücrettir. `reserved_cost`, henüz kapanmayan ayrılmış tutardır.
- `cost_unknown`, ücreti bilinmeyen çağrı sayısıdır. Ayrılan tutar doğrulanmış ücrete eklenmez.
- `usage_unknown`, kullanım miktarı bilinmeyen çağrı sayısıdır.
- Özet mesaj içeriğini ve gizli bağlantı değerlerini döndürmez.

Kullanım kaydı, `Mcp-Conversation-Id` başlığının SHA-256 özetini `session_id` alanında tutar.
SHA-256, metinden sabit uzunlukta bir iz üretir. Ham başlık saklanmaz.
Başlık yoksa alan boş kalır. Alan Keycloak oturum kimliği değildir.
Araç ve onay günlüğü aynı izi kullanır. İz, kimlik veya yetki kanıtı değildir.
Birleştiren tüketici site ve kullanıcı sınırını da korumalıdır.
Eski kullanım kayıtlarının boş alanları geriye dönük doldurulmaz.

Konuşma içeriği saklanmaz. Konuşma içeriği için kayıt deposu yoktur.
Konuşma üst verisi 90 gün saklanır. Bu karar AJA-5650 işindedir.

Araç günlüğünün varsayılan saklaması 365 gündür. Kullanım günlüğünün süresi sabit 365 gündür.
Onay önerisinin mevcut 30 günlük süresi değişmez.

Gönderilmediği kanıtlı süre aşımı ayrılan krediyi serbest bırakır.
Gönderilmiş olabilecek çağrı `unknown` kalır. Yönetici gerçek ücreti doğrulayana kadar tutar korunur.
Aynı kullanım kaydının tekrar kapanması ikinci ücret oluşturmaz.
Yeni bir HTTP isteği ayrı çağrıdır. Bu uç istek tekrarını tek çağrıya indirmez.

#### Plan tabanlı yapay zekâ kotası (G-92)

Kota değerlerini proje sahibi belirler. Değerler site ayarındadır. Kod yalnız sayar ve kapıyı uygular.

- `platform_ai_quota_app`, yapay zekâ kullanımını ödeyen uygulamanın adıdır. Ad `platform_subscriptions` altındaki uygulamadır.
- Planın kotası `platform_subscriptions.<uygulama>.plans.<plan>.ai_quota` altındadır.
- Kotada iki alan vardır: `monthly_messages` ve `monthly_tokens`. İki değer de sıfır ya da pozitif tam sayıdır.
- `platform_ai_quota_app` yazılmamışsa plan kotası yoktur. Geçidin eski davranışı sürer.
- Ayar yazılmışsa çağrı etkin bir plan ister. Uygulama kurulu, abone ve açık olmalıdır. Askıda ve salt okunur durum çağrıyı durdurur.
- Planın geçerli kotası yoksa çağrı 403 alır.
- Sağlayıcının ücret almış olabileceği her çağrı bir mesaj sayılır. Kapanan çağrı bildirilen tokenları ekler. Açık çağrı ayrılan tokenları ekler.
- Sayaç sitenin kayıtlarını ayın başından sayar. Yeni çağrı mesaj ya da token sınırını aşacaksa geçit 429 `quota_exceeded` döndürür. Kullanım kaydı yazılmaz.
- Sayaç ve kayıt aynı site kilidi altında çalışır. Böylece eşzamanlı çağrılar sınırı birlikte aşamaz.

Yönetici `platform_core.api.model.plan_quota_status` ucuna POST isteği gönderir.
Uç insan oturumu ister. "PLT AI Manager" ve "System Manager" rolleri kullanabilir.
Yanıt planı, sınırları, bu ayın kullanımını ve kalan kotayı verir. `exceeded` alanı kotanın bittiğini gösterir.
Panel sınır uyarısını ve plan yükseltme önerisini bu yanıttan gösterebilir.

Kredi yükleme ve Press kullanım kaydı bu işin dışındadır. Bu parça SA-15 ödeme bağına bağlıdır (O-74).

#### Konuşma izinin 90 günlük saklaması (G-87, AJA-5650)

Konuşma üst verisi kayıtlardaki `session_id` izidir. Bu iz 90 gün kalır.
Kaydın kendisi kendi süresi kadar kalır. Araç ve kullanım günlüğü 365 gün kalır.

- Süre sabittir. Kodda `SESSION_DAYS = 90` olarak yazılır. Çağıran bu süreyi değiştiremez.
- İzi elle çalışan `platform_core.ai.retention.purge` komutu boşaltır. Zamanlanmış iş yoktur (D-6).
- Web ucu ve AI aracı aynı komutu kullanır. Önizleme ve onay kuralları aynen geçerlidir.
- Önizleme boşaltılacak kayıtların sayısını `sessions` alanında ayrı gösterir.
- Seçim özeti (`digest`) boşaltılacak kayıtların adlarını da kapsar.
- Bu çalıştırmada silinecek kayıtlar boşaltma listesine girmez.
- “AI Usage Log” izini model geçidi boşaltır. İşlev `platform_core.model_gateway.api.clear_usage_sessions(*, dry_run=False, names=None)` olur.
- Geçidin işlevi yetkiyi kendisi denetler. Yalnız “System Manager” çağırabilir.
- `dry_run=True` iken işlev hiçbir kaydı değiştirmez. `{"eligible": <sayı>, "cleared": 0, "names": [...]}` döner.
- `dry_run=False` iken işlev yalnız verilen adların izini boşaltır. Bir ad artık uygun değilse hiçbir izi boşaltmaz ve `frappe.ValidationError` verir.
- İz boşalınca denetim izi o konuşmayı bulamaz. Kayıt yine okunabilir, ama hiçbir konuşmaya bağlanmaz.

#### Konuşmanın denetim izi (G-87, AJA-2500)

`platform_core.ai.audit_trail.conversation_trail(session_id)` bir konuşmanın izini tek okumada döndürür.
Bu işlev bir Python işlevidir. Yeni HTTP ucu açılmadı.

- Okuma üç kaynağı aynı `session_id` değeriyle birleştirir.
- Kaynaklar araç günlüğü, onay önerisi ve kullanım günlüğüdür.
- Her satır `kind` alanı taşır. Değer `tool`, `approval` veya `cost` olur.
- Satırlar zamana göre eskiden yeniye sıralanır.
- İşlev önce "System Manager" rolünü denetler. Rol yoksa hiçbir kayıt okunmaz.
- Okuma kullanıcının kayıt izinlerini korur.
- `session_id` 64 karakterlik küçük harfli SHA-256 metni olmalıdır.
- İz mesaj içeriğini, araç girdisini, önizlemeyi ve IP adresini taşımaz.
- Ücret ondalık metin olarak döner. Bilinmeyen ücret ve token sayısı `null` kalır.
- Tam sayı ücret noktasız döner. Örneğin `9.0` değil, `9` döner.
- Her kaynaktan en çok 500 satır okunur. Dolan kaynak `truncated` listesinde yazılır.

## 12. Uygulama modülü listesi (G-103)

Arayüz, siteye kurulu uygulamaları girişten sonra bu adresten okur.

`GET /api/method/platform_core.api.app_modules.get_manifest`

Sunucu, sitenin geçerli oturum çerezini ister. İstek alanı gerekmez.
İstemci isterse `version` alanıyla gereken liste sürümünü yazar (CC-P464).
`version` göndermeyen istemci ve `version=1` gönderen istemci aynı alanları alır.
Sunucu bilinmeyen istek alanlarını ve bildirimdeki bilinmeyen anahtarları yok sayar.
Desteklenmeyen sürüm 400 kodu ve `UnsupportedManifestVersion` hatasıyla reddedilir.
Hata iletisi desteklenen sürümleri yazar. Sunucu bu durumda uygulama verisi okumaz.
Sunucu yanıtı `Cache-Control: private, no-store` ile gönderir.
Frappe, aşağıdaki veriyi yanıtın `message` alanına koyar.

```json
{
  "message": {
    "version": 1,
    "generated_at": "2026-12-23T09:00:00+00:00",
    "apps": [
      {
        "name": "sample",
        "screens": [{"id": "overview", "title": "Overview"}],
        "help_topics": [{"id": "start", "title": "Getting started"}],
        "tools": [{"name": "sample_list"}]
      }
    ]
  }
}
```

Sunucu yalnız o sitede kurulu uygulamaları ada göre sıralar.
Tanım yoksa ilgili liste boş gelir.

`generated_at` alanı listenin üretildiği anı UTC olarak verir.
Liste hizmeti saati kurucusundan alır. Saat verilmezse hizmet hata verir.
Hizmet bu durumda sistem saatine kendiliğinden geçmez.

- Uygulama, ekranları `hooks.py` dosyasındaki `app_module_screens` listesine yazar.
- Uygulama, yardım konularını `app_module_help_topics` listesine yazar.
- Her listede `id` ve `title` boş olmayan metinlerdir.
- Her `id`, kendi listesinde benzersiz olmalıdır.
- Sunucu her `id` değerini tek biçime getirir. Baştaki ve sondaki boşluğu siler, harfleri küçültür. Örneğin " Etiket " ve "ETİKET" değerleri "etiket" olur.
- Sunucu aynı listede aynı `id` değerini ikinci kez kabul etmez. İlk tanım kalır, sonraki tanım listeye girmez.
- Ekran ve yardım başlıkları, giriş yapan herkese açık olmalıdır.
- Ekran bildirimi sürümlü de olabilir (CC-P404). Bu bildirim `route`, `file`, `version` ve `sha256` alanlarını taşır. İsterse `permission` alanını da taşır.
- `route` ekranın panel yoludur. `file` ekranın betik dosyasıdır. `version` anlamsal sürümdür, örneğin `1.2.0`. `sha256` dosya özetidir.
- `file` yalnız bildiren uygulamanın kendi `public` klasöründeki `.js` ya da `.mjs` dosyası olur. Biçimi `/assets/<uygulama>/<yol>` olur.
- Sunucu dosyayı bu sitede okur ve özetini `sha256` ile karşılaştırır.
- Sunucu tam adresi, başka sitenin adresini, başka uygulamanın dosyasını ve klasör dışına çıkan bağlantıyı reddeder.
- Reddedilen ekran `screens` listesine girmez. `rejected_screens` listesinde nedeniyle görünür. Örneğin dış adresin nedeni `external_file` olur.
- `permission` uygulamanın kısa izin adıdır. Sunucu tam adı döndürür, örneğin `sample.read`. Kullanıcıda bu rol yoksa ekran listede görünmez.
- Yalnız `id` ve `title` taşıyan eski bildirim aynı biçimde çalışmaya devam eder.
- Kapalı modülün ekranı listede görünmez.
- Sunucu, araç adlarını mevcut `ai_tools` kaydından alır.
- Sunucu, kullanıcının rolüne açık olan uygulama araçlarını listeler.
- Veri okuma ve araç çalıştırma izinlerini ilgili sunucu uçları denetler.

Arayüz paketi ortak renk, yazı ve boşluk değerlerini
`@platform/design-tokens` paketinden alır. Bu ortak değerler tasarım tokenı olarak anılır.
Örneğin düğme rengi, paketin kendi renk kodu yerine ortak ana eylem değerini kullanır.

Bu ucun OpenAPI tanımı `contracts/platform_core-app-modules.openapi.yaml` dosyasındadır.

[Arayüz devir notu](handoff/app-module-manifest.md)

### Modülü kapatma ve açma (CC-53)

Site yöneticisi bir modülü veri kaybetmeden kapatabilir. Modül sonra yeniden açılabilir.

`POST /api/method/platform_core.api.app_modules.set_module_state`

- İstek `module` ve `enabled` alanlarını taşır. Örneğin `{"module": "notlar", "enabled": false}` gönderilir.
- Bu ucu yalnız "System Manager" rolü çağırır.
- Sunucu kapalı modülleri sitenin `site_config.json` dosyasına yazar. Anahtar `closed_app_modules` olur.
- Her site kendi listesini tutar. Bir sitedeki karar öteki siteyi etkilemez.
- Sunucu listeyi kilit altında yeniden okur. Böylece aynı anda gelen iki değişiklik de korunur.
- Bütün modüller açılınca boş liste yazılır. Boş liste ortak site ayarındaki listeyi de geçersiz kılar.
- Sunucu modülün kayıtlarını değiştirmez ve silmez. Kayıtlar modülün kendi DocType tablolarında durur.
- `frappe` ve `platform_core` kapatılamaz. Kurulu olmayan uygulama da reddedilir.

Modül işlemleri tek bir giriş ucundan geçer.

`POST /api/method/platform_core.api.app_modules.call`

- İstek `module`, `action` ve `params` alanlarını taşır. `params` bir nesnedir.
- Modül işlemlerini `hooks.py` dosyasındaki `app_module_actions` sözlüğüne yazar.
- Örneğin `app_module_actions = {"create": "notlar.api.create"}` yazılır.
- İşlem yolu modülün kendi adıyla başlamalıdır. Başka uygulamanın işlevi reddedilir.
- Sunucu önce oturumu denetler. Sonra modülün açık olduğunu denetler.
- Modül kapalıysa sunucu `PermissionError` döndürür. Modülün kodu çalışmaz ve yeni kayıt oluşmaz.
- İşlev `frappe.whitelist` ile açılmış olmalıdır. Açılmamış işlev reddedilir.
- Portal kullanıcısı yalnız `website_user_allowed_methods` listesindeki işlevleri çağırır.
- Sunucu işlevin tanımadığı değerleri atar. `ignore_permissions` ve `flags` değerlerini de atar.
- Modül açıkken işlemi modülün kendi işlevi çalıştırır. Kayıt izinlerini bu işlev denetler.
- Sunucu isteği önce türü belli bir komut nesnesine çevirir (CC-58).
- Sonra modülün kayıtlı işlevini aynı sunucu sürecinde doğrudan çağırır.
- Sunucu bu iş için başka bir sunucuya HTTP isteği göndermez.
- Bilinmeyen işlem reddedilir. Bu durumda hiçbir dış sunucu çağrılmaz.
- Modül bir işlemin iznini `app_module_action_permissions` sözlüğüne yazabilir (CC-61).
- Örneğin `app_module_action_permissions = {"list_tags": "okuma"}` yazılır.
- Sunucu modül adını izin adıyla birleştirir. Sonuç `etiket.okuma` olur.
- Kullanıcının bu tam adla bir rolü olmalıdır. Rol yoksa sunucu `PermissionError` döndürür.
- Modül başka modülün iznini yazamaz. Örneğin `etiket` modülündeki `belge.okuma` reddedilir.
- İstek izin adını belirleyemez. Sunucu izni kancadan ve kullanıcının rollerinden okur.
- İzin yazılmamış işlem için önceki kurallar geçerlidir.

Kapalı modül başka yollardan da kapalıdır.

- Sunucu kapalı modülün işlevine doğrudan gelen çağrıyı reddeder. Örneğin `/api/method/notlar.api.create` reddedilir.
- Sunucu kapalı modülün DocType tablolarına yeni kayıt eklemez. Bu kural form, REST ve iç çağrı için geçerlidir.
- Kurulum, göç ve yama sırasında bu kural uygulanmaz. Böylece modül güncellenebilir.

### Modülü pazar kuralına göre açma (CC-P271)

Modül hangi ülkelerde açılabileceğini kendisi bildirir. Sunucu bu kuralı her kiracı için ayrı denetler.

- Modül kuralı `hooks.py` dosyasındaki `app_module_markets` sözlüğüne yazar.
- Örneğin `app_module_markets = {"allowed_markets": ["TR"], "blocked_markets": []}` yazılır.
- `allowed_markets` modülün açılabileceği ülkeleri listeler.
- `blocked_markets` modülün açılamayacağı ülkeleri listeler.
- Ülke kodu iki büyük harftir. Örneğin Türkiye için `TR` yazılır.
- Sunucu kiracının fatura ülkesini `billing_country` ayarından okur.
- Sunucu kiracının pazarını `market` ayarından okur.
- Kuralı olmayan modül her pazarda açılır.
- Kiracının bir kodu `blocked_markets` listesindeyse modül açılmaz.
- `allowed_markets` varsa kiracının bilinen her kodu bu listede olmalıdır.
- Kiracının fatura ülkesi ve pazarı yoksa sınırlı modül açılmaz.
- Örneğin modül yalnız `TR` için açıktır. Fatura ülkesi `DE` olan kiracı bu modülü açamaz.
- Kural dışındaki açma isteği 422 kodu ve `ModuleMarketError` ile reddedilir. Modül kapalı kalır.
- Yanıttaki `module_market_error` alanı nedeni ve karşılaştırılan kodları gösterir.
- Pazar kuralı modül kapatmayı hiçbir zaman engellemez.
- Kural yeni pazar açmaz. Satın alma için kullanılan `open_markets` ayarı değişmez.

Açılış verisi kapalı modüllerin nedenini gösterir.

- `get_manifest` yanıtındaki `closed_apps` listesi kapalı modülleri taşır.
- Her satırda modülün adı ve kapanma nedeni vardır.
- `market_not_allowed` nedeni, kiracının kodunun izin listesinde olmadığını söyler.
- `market_blocked` nedeni, kiracının kodunun yasak listesinde olduğunu söyler.
- `market_unknown` nedeni, kiracının fatura ülkesinin ve pazarının bilinmediğini söyler.
- `closed_by_site` nedeni, modülü site yöneticisinin kapattığını söyler.

Kiracının ülkesi sonradan değişebilir. Bu durumda açık bir modül kural dışına düşebilir.

`GET /api/method/platform_core.api.app_modules.preview_market_closures`

- Bu ucu yalnız "System Manager" rolü çağırır.
- Yanıt kural dışına düşen açık modülleri listeler. Liste kapanış önizlemesidir.
- Uç yalnız okur. Hiçbir modülü kapatmaz.
- Site yöneticisi listedeki modülü `set_module_state` ile kapatır. Modülün kayıtları korunur.

### Modül kurulumunu güvenle tekrarlama (CC-56)

Site yöneticisi modülün kurulum adımlarını çalıştırır. Aynı çağrı tekrar gelirse başarılı adım yeniden çalışmaz.

`POST /api/method/platform_core.api.app_modules.run_module_setup`

- İstek `module` alanını taşır. Örneğin `{"module": "notlar"}` gönderilir.
- Bu ucu yalnız "System Manager" rolü çağırır.
- Modül kurulum adımlarını `app_module_setup_steps` sözlüğüne yazar.
- Örneğin `app_module_setup_steps = {"default-tags": "notlar.setup.create_default_tags"}` yazılır.
- Sözlüğün anahtarı adımın sabit kimliğidir. Sunucu kimliğin boşluklarını atar ve küçük harfe çevirir.
- Adımın işlevi modülün kendi kodunda olmalıdır. Başka uygulamanın işlevi reddedilir.
- Adım başarılı olunca sunucu bir başarı kaydı yazar. Kayıt sitenin veritabanında durur.
- Başarı kaydı olan adım yeniden çalışmaz. Yanıtta bu adımın durumu `skipped` olur.
- Aynı anda gelen iki çağrı site kilidinde sırayla bekler. Bu yüzden adım bir kez çalışır.
- Adım hatayla durursa sunucu adımın yazdıklarını geri alır. Başarı kaydı yazılmaz.
- Sonraki çağrı yarıda kalan adımı yeniden çalıştırır. Önceki başarılı adımlar yeniden çalışmaz.
- Kapalı modül, `frappe`, `platform_core` ve kurulu olmayan uygulama reddedilir.

### Modülün eklediği alanları kaydetme (CC-62)

Site yöneticisi modülün eklediği alanları kaydeder. Alanlar ilgili kayıt türünün tanımına katılır.

`POST /api/method/platform_core.api.app_modules.register_module_fields`

- İstek `module` alanını taşır. Örneğin `{"module": "etiket"}` gönderilir.
- Bu ucu yalnız "System Manager" rolü çağırır.
- Modül alanlarını kendi `hooks.py` dosyasındaki `app_module_fields` sözlüğüne yazar.
- Örneğin `app_module_fields = {"Note": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"}]}` yazılır.
- Sunucu alan adının önüne modül adını koyar. Örneğin `summary` alanı `etiket_summary` olur.
- Alan kayıt türüne uygulama alanı olarak eklenir. Kiracı bu alanı değiştiremez ve silemez.
- Sunucu önce bütün alanları denetler. Tek bir alan geçersizse hiçbir alan yazılmaz.
- Alanın tam adı ya da yalın adı yerleşik bir alanla aynıysa çağrı reddedilir. Yerleşik tür değişmez.
- Alanın küçük harfli bir adı ve bir etiketi olmalıdır.
- Alan türü yalın bir tür olmalıdır. Örneğin `Data`, `Int` ya da `Select` kullanılır.
- Sır, kod, bağlantı, tablo ve dosya türü reddedilir.
- Hedef tür sitede bulunan bir iş türü olmalıdır. Tekil tür, alt tablo ve parola alanlı tür reddedilir.
- `frappe` ve `platform_core` türleri reddedilir. Böylece modül çekirdeği değiştirmez.
- Daha önce eklenen alan olduğu gibi kalır. Bu yüzden çağrı güvenle tekrarlanabilir.
- Kapalı modül, `frappe`, `platform_core` ve kurulu olmayan uygulama reddedilir.

### Modül yükseltmesini güvenle tekrarlama (CC-64)

Site yöneticisi modülün sürüm yükseltmelerini çalıştırır. Aynı çağrı tekrar gelirse biten yükseltme yeniden çalışmaz.

`POST /api/method/platform_core.api.app_modules.run_module_upgrade`

- İstek `module` alanını taşır. Örneğin `{"module": "notlar"}` gönderilir.
- Bu ucu yalnız "System Manager" rolü çağırır.
- Modül yükseltmelerini `app_module_upgrades` sözlüğüne yazar.
- Örneğin `app_module_upgrades = {"2": "notlar.upgrades.move_title"}` yazılır.
- Sözlüğün anahtarı yükseltmenin vardığı sürümdür. Sürüm noktayla ayrılmış en çok dört sayıdır.
- Sunucu yükseltmeleri sürüm sırasıyla çalıştırır. Örneğin "2", "3.1" ve "10" bu sırayla çalışır.
- "2" ile "2.0" aynı sürümdür. Modül ikisini birlikte yazarsa sunucu isteği reddeder.
- Yükseltmenin işlevi modülün kendi kodunda olmalıdır. Başka uygulamanın işlevi reddedilir.
- Yükseltme başarılı olunca sunucu bir kayıt yazar. Kayıt modülü ve sürümü taşır. Örneğin `notlar:2` yazılır.
- Kaydı olan yükseltme yeniden çalışmaz. Yanıtta bu yükseltmenin durumu `skipped` olur.
- Bu yüzden bir değer iki kez dönüştürülmez. Örneğin lira değeri bir kez kuruşa çevrilir.
- Yükseltme kayıtları kurulum kayıtlarından ayrıdır.
- Aynı anda gelen iki çağrı site kilidinde sırayla bekler. Bu yüzden yükseltme bir kez çalışır.
- Yükseltme hatayla durursa sunucu yükseltmenin yazdıklarını geri alır. Kayıt yazılmaz.
- Sonraki çağrı yarıda kalan yükseltmeyi yeniden çalıştırır. Önceki başarılı yükseltmeler yeniden çalışmaz.
- Yükseltmenin satırları ve sürüm kaydı tek işlemde saklanır (CC-65). Bu işlem birlikte saklanır ya da birlikte geri alınır.
- Modülün kodu her satırdan sonra `frappe.db.commit()` çağırabilir. Modül kodu çalışırken sunucu bu çağrıyı yok sayar.
- Örneğin yükseltme ikinci satırda durursa ilk satır eski değerinde kalır. Modülün sürümü de eski sürümde kalır.
- Şema değiştiren SQL komutu MariaDB'de kendiliğinden kaydedilir. Bu yüzden yükseltme işlevi şema değiştirmemelidir.
- Kapalı modül, `frappe`, `platform_core` ve kurulu olmayan uygulama reddedilir.

### Modül ayarlarını ayırma (CC-57)

Her modül kendi ayarlarını tutar. İki modül aynı ayar adını kullanabilir.

Modül ayar adlarını ve varsayılan değerlerini kendi `hooks.py` dosyasına yazar.
Örneğin `app_module_settings = {"color": "#111111"}` yazılır.

Modülün kodu ayarı şöyle okur: `module_settings().get("color")`.

- `module_settings` işlevi `platform_core.shell.app_modules` dosyasındadır.
- İşlev modülü, çağıran kodun paket adından bulur. Modül başka modülün adını veremez.
- Kurulu olmayan, kapalı ya da çekirdek uygulama okuyamaz. Sunucu `PermissionError` döndürür.
- Modül bir adı tanımlamadıysa okuma `None` döndürür. Başka modülün varsayılanı verilmez.

Site yöneticisi bir ayarı şu uçla değiştirir.

`POST /api/method/platform_core.api.app_modules.set_module_setting`

- İstek `module`, `key` ve `setting_value` alanlarını taşır.
- Örneğin `{"module": "notlar", "key": "color", "setting_value": "#aa0000"}` gönderilir.
- Bu ucu yalnız "System Manager" rolü çağırır.
- Sunucu yalnız modülün tanımladığı adı kabul eder. Başka ad `ValidationError` alır.
- Değer en çok 140 karakterlik metin, sayı, doğru, yanlış ya da boş olur.
- Sunucu değeri sitenin `site_config.json` dosyasına yazar. Ana anahtar `app_module_settings` olur.
- Kayıt anahtarı site ve modül adını taşır. Örneğin `alfa.example:notlar:color` yazılır.
- Sunucu başka sitenin anahtarını okumaz.
- Sunucu dosyayı kilit altında yeniden okur. Böylece öteki modüllerin ayarları korunur.

### Modülü kaldırmadan önce etkisini gösterme (CC-63)

Site yöneticisi bir modülü kaldırmadan önce etkisini görür.

`GET /api/method/platform_core.api.app_modules.preview_module_removal?module=notlar`

- Bu ucu yalnız "System Manager" rolü çağırır.
- Modül sitede kurulu olmalıdır. `frappe` ve `platform_core` reddedilir.
- Sunucu modülün veri türlerini bulur. Veri türü Frappe'de "DocType" adını taşır.
- Sunucu her veri türünün kayıtlarını sayar.
- Alt tablo, tek kayıtlı ve sanal veri türleri sayılmaz.
- Yanıt veri türlerini, kayıt sayılarını ve toplamları taşır.
- Uç yalnız okur. Hiçbir kaydı silmez ve modülü kapatmaz.
- Yönetici önizlemeyi iptal ederse başka çağrı gerekmez. Kayıtlar ve modülün durumu korunur.
- Açık bir modül zorunlu yeteneğini bu modülden alıyorsa yanıt bunu `dependent_capabilities` listesinde gösterir (MOD-07).
- Yetenek başka açık sağlayıcıdan geliyorsa listede yer almaz. Önizleme sağlayıcı seçimini değiştirmez.
- Yanıttaki `data_loss` alanı kaldırmanın sileceği kayıt sayısını ve uyarıyı taşır (CC-P475).

Modülü kaldırmak ile kayıtlarını silmek ayrı iki adımdır (CC-P475).

`POST /api/method/platform_core.api.app_modules.approve_module_data_deletion`

- Bu ucu yalnız "System Manager" rolü çağırır.
- `confirm_records` değeri önizlemedeki kayıt sayısına eşit olmalıdır.
- Onay yalnız bu sitenin ayar dosyasına yazılır. Uç kendisi kayıt silmez.
- Onay yoksa `bench remove-app` komutu silmeden önce durur. Kayıtlar korunur.
- Bir kaldırma onayı bir kez kullanır. Onaydan sonra eklenen kayıt kaldırmayı yeniden durdurur.
- Kaydı olmayan modül onaysız kaldırılır.

### Modül olayını kayıt kesinleşince yayınlama (CC-59)

Modül bir işi bitirince olay yayınlar. Örneğin etiket modülü "tag_added" olayını yayınlar.

Modülün kodu olayı şöyle yayınlar: `publish_module_event("tag_added", {"record": "NOTE-0001"})`.

- `publish_module_event` işlevi `platform_core.shell.app_modules` dosyasındadır.
- İşlev modülü, çağıran kodun paket adından bulur. Modül başka modülün adıyla olay yayınlayamaz.
- Kurulu olmayan, kapalı ya da çekirdek uygulama olay yayınlayamaz. Sunucu `PermissionError` döndürür.
- Olay adı küçük harfle başlar. Ad yalnız küçük harf, rakam ve alt çizgi taşır.
- Olay verisi bir nesnedir. Dinleyici veriyi değiştiremez.

Sunucu olayı işlem süresince bellekte tutar. İşlem, veritabanı kaydının kesinleşmesini bekleyen iş birimidir.

- Kayıt kesinleşirse sunucu olayı her dinleyiciye bir kez iletir.
- Kayıt geri alınırsa sunucu olayı siler. Dinleyiciye olay ulaşmaz.
- Bir kayıt noktasına geri dönmek olayı silmez. Bu durumda dış işlemin sonucu geçerlidir.

Dinleyen modül olayları kendi `hooks.py` dosyasına yazar.
Örneğin `module_event_listeners = {"etiket.tag_added": "rapor.events.on_tag_added"}` yazılır.

- Dinleyici yolu dinleyen modülün kendi adıyla başlamalıdır. Başka uygulamanın işlevi atlanır.
- Kapalı modülün dinleyicisi olay almaz.
- Bir dinleyici hata verirse sunucu hatayı kaydeder. Sonra sıradaki dinleyiciye geçer.

Modül kendi kayıt türünün değişimini bir olaya bağlayabilir (FLOW-09).
Örneğin `module_record_events = {"Flow Note": "note_changed"}` yazılır.
Otomasyon kuralı bu olayı `module_event_listeners` ile dinler.

- Çekirdek olayı Frappe `on_change` kancasından yayınlar. İşlev `platform_core.sdk.automation.publish_record_change` işlevidir.
- Bir kayıt bir işlemde en çok bir olay yayınlar. Aynı kaydı ikinci kez kaydetmek kuralı ikinci kez çalıştırmaz.
- Kural, kullanıcının kaydı kesinleştikten sonra çalışır. Kayıt o anda yoksa kural çalışmaz. Silinen kayıt için de kural çalışmaz.
- Çekirdek her kuraldan sonra kuralın yazdığını kesinleştirir. Kural hata verirse çekirdek kuralın kesinleşmemiş yazmalarını geri alır ve hatayı kaydeder. Sonra sıradaki kurala geçer.
- Olay adı geçersizse kullanıcının kaydı yine tamamlanır. Çekirdek hatayı kaydeder ve olayı atlar.
- Kural çalışırken değiştirdiği kayıtlar olay yayınlamaz. Böylece kural döngü başlatmaz.
- Bu koruma yalnız kuralın kendi sürecinde geçerlidir. Kuyruktaki iş ayrı süreçte çalışır. Kuyruğa iş açan kural kendi döngü korumasını kurar.
- Kural, kaydı değiştiren oturum kullanıcısıyla çalışır. Çekirdek kural için ayrı izin denetimi yapmaz. Kural okumadan ve yazmadan önce `check_permission` ile izni kendisi denetler.
- İçe aktarma da olay yayınlar. Kural, içe aktarılan her satırın kaydı için çalışır.
- Olay verisi yalnız `doctype`, `name` ve varsa `company` değerini taşır. Kural alanları kendi izniyle okur.

## 13. Dil ve bildirim

Ayrıntılı kurallar [dil ve bildirim sözleşmesindedir](../contracts/locale-and-notifications.md). Dosyanın yolu `contracts/locale-and-notifications.md` şeklindedir. Kaynak iş AJA-1776'dır.

- Açık diller yalnız `contracts/locales.json` dosyasında durur. Başka dosyalar listeyi kopyalamaz.
- Açık diller yalnız `en` ve `tr` dilleridir. İki dil de tam çevrilidir.
- Kritik iletiler `contracts/critical_messages.json` dosyasındadır. Backend, Keycloak ve arayüz aynı listeyi okur.
- Bildirim dili şu sırayla seçilir: alıcının dili, kiracının dili, `en-GB`.
- Koşul kabulü yeni bir kayıttır. Kayıt koşulun sürümünü ve gösterilen dili taşır.
- Adres şemasını fatura ülkesi belirler. Vergi numarası sonucu `valid`, `invalid` ya da `unavailable` olur.
- Sözleşme testi: `python3 -I -m unittest discover -s contracts/tests -v`.
