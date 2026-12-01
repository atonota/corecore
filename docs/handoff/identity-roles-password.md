# Kimlik, rol ve parola işlerinin devri

Bu belge AJA-167 görevinin kapsamını ve kalan işleri açıklar.
AJA-163 kararı, bu işi mevcut davranışların testleriyle sınırlar.
A Takımı PO, kalan ürün işlerini AJA-165 üzerinden ayırmalıdır.

G-43, G-53 ve G-62 açık kalır.
Görev panosunda üç gereksinimin durumu `in-progress` değerindedir.
Bu değer, işin sürdüğünü belirtir.

## Tespitlerin kaynak sürümü

Bu belgenin ilk tespitleri eski kaynağa aittir. Eski kaynak `karacaismail/frappesetup` deposudur.
Öteki devir belgesi tespitin dalını `pc/p1-identity-tests-roles` olarak yazar.
Aynı belge commit kodunu `2c3ddc46` olarak yazar.
İlk doğrulama 24 Kasım 2026 Salı günü yapıldı.

O kaynakta dört şey yoktu:

- Frappe parola ve başarısız giriş ayarlarını kuran kod,
- `session_expiry` dışındaki ayarların yazımı,
- `Tenant Admin` rolü,
- sınırlı rol yönetimi uçları.

Bu depoda dördü de vardır. Durum 1 Aralık 2026 Salı günü kaynaktan okundu.
Okunan dal `pc/aja1618-identity-tests` dalıdır. Dal başı `02532edc` commit'idir.
Aşağıdaki bölümler bugünkü durumu anlatır. Kalan test açığı her bölümde ayrı başlıktadır.
Bu düzeltme AJA-5120 işinde yapıldı.

## Mevcut testler

HTTP, tarayıcı ile sunucu arasındaki istek biçimidir.
Testler Frappe'nin gerçek HTTP istek yolunu kullanır.
Keycloak, kimlik doğrulama hizmetidir. Testler Keycloak yanıtını taklit eder.
Bu testler gerçek Keycloak sunucusuyla giriş yapıldığını kanıtlamaz.

`apps/platform_core/platform_core/identity/tests/test_login_policy.py` dosyasına iki test eklendi:

1. Parolayla giriş kapalıyken sunucu geçerli bilgileri de reddetmelidir.
   Test `/api/method/login` ve `cmd=login` yollarını kapsar.
   Yanıt 401 olmalıdır. API yolunda hata türü `AuthenticationError` olmalıdır.
   Kök yol genel bir HTML hata sayfası döner. Bu sayfada hata türü yazmaz.
   Kullanıcı misafir kalmalıdır. Sunucu yeni oturum kaydı oluşturmamalıdır.
2. Yetkisiz uygulama kullanıcısı `/desk` ve `/app` sayfalarını açamamalıdır.
   Sunucu kullanıcıyı 302 yanıtıyla `/panel` sayfasına yönlendirmelidir.
   Bu kural G-53 içindir. Kullanıcının mevcut oturumu açık kalmalıdır.
   Kullanıcı türü ve roller değişmemelidir.

Oturum sınırı testleri yeni `test_session_boundary_contract.py` dosyasındadır.
Dosya `apps/platform_core/platform_core/identity/tests/` klasöründedir.

Dosyada dört test vardır:

- Kullanıcı 3599 saniye boşta kalınca oturum açık kalır.
- Etkinlik kaydı yokken de oturum 3599 saniyede açık kalır.
- Kullanıcı tam 3600 saniye boşta kalınca oturum silinir.
- Ek yetki başlığı, süresi dolan oturumu uzatamaz.

Etkinlik kaydı, son gerçek isteğin Redis'teki zamanıdır.
İlk teslimde dosyada üç test vardı. Üç test AJA-167 doğrulamasında çalıştı ve geçti.
Dördüncü test AJA-5078 işinde eklendi.
Dört test 1 Aralık 2026 Salı günü yerel test ortamında geçti.
Önceki sonuçların ayrıntıları [önceki devir belgesindedir](identity-role-test-gaps.md).

## G-43: Parola ve başarısız giriş ayarları

`session_policy.py` dosyası `apps/platform_core/platform_core/identity/` klasöründedir.
Dosyadaki `SYSTEM_SETTINGS` sözlüğü dokuz ayar yazar.
Bu ayarlar `session_expiry` ayarı ve aşağıdaki tablodaki sekiz ayardır.
O-25 kararı, boşta kalan oturum için bir saat sınırı belirler.
Gereksinim metnindeki eski `12:00` değeri bu testin beklentisi değildir.

Eski kaynakta Frappe parola ayarlarını uygulayan kurulum kodu yoktu.
Eski kaynakta başarısız giriş ayarlarını uygulayan kurulum kodu da yoktu.
Bu depoda ayarları aynı dosyadaki `apply` işlevi kurar.
`hooks.py` bu işlevi kurulumdan ve her güncellemeden sonra çağırır.
İşlev zayıf değeri değiştirir. İşlev daha sıkı değeri korur.
Bu kural `docs/decisions/0021-g43-settings-floor.md` belgesindedir.
Ayarların testi `identity/tests/test_password_session_settings.py` dosyasındadır.
Parolayla girişin reddedilmesi tek başına bu ayarları kanıtlamaz. Kanıt bu test dosyasıdır.

G-43 kaydı şu değerleri ister:

| Ayar | İstenen değer |
| --- | --- |
| `enable_password_policy` | `1` |
| `minimum_password_score` | `3` |
| `allow_consecutive_login_attempts` | `5` |
| `allow_login_after_fail` | `300` |
| `logout_on_password_reset` | `1` |
| `reset_password_link_expiry_duration` | `900` |
| `password_reset_limit` | `3` |
| `document_share_key_expiry` | `7` |

Tablo, gereksinimdeki ham ayar değerlerini korur.
`SYSTEM_SETTINGS` sözlüğündeki değerler bu tabloyla aynıdır.
Bu PR ayarları değiştirmez.
Frappe parola kuralları yönetici ve acil erişim hesapları içindir.

Ayarların kurulumu yeniden planlanmaz. Kurulum bu depoda vardır.

### G-43 için kalan test açığı

- Gerçek Keycloak giriş denemeleri bu teslimde çalıştırılmadı.
- Acil yönetici hesabının parola kuralları bu teslimde sınanmadı.
- Parola sıfırlanınca oturumların kapanması bu teslimde gerçek girişle denenmedi.
- Bu belge G-43 için kapanış kararı vermez. Kararı PO verir.

## G-53: Kiracı yöneticisinin sınırları

Kiracı, platformu kullanan ayrı müşteri kuruluşudur.
`Tenant Admin`, kiracı yöneticisi rolünün adıdır.
Eski kaynakta bu rol yoktu. Bu depoda rol vardır.
Rolün kaydı `apps/platform_core/platform_core/setup/role.json` dosyasındadır.
Rolün kuralları `apps/platform_core/platform_core/access/tenant_admin.py` dosyasındadır.
`fixtures/role.json` dosyası yalnız `PLT AI Manager` rolünü içerir. Bu durum değişmedi.

Yönetim ekranının kuralı `config/desk_policy.py` dosyasındadır.
Bu dosya yönetim ekranını yalnız platform işletmecisine açar.
Dosya yönetim bildirimlerini kapatır ve `/panel` sayfasını başlangıç sayfası yapar.
Dosyanın testi `platform_core/tests/test_desk_policy.py` dosyasındadır.
Rolün testleri `access/tests/test_tenant_admin.py` dosyasındadır.
Rol testleri `access/tests/test_role_tenant_admin.py` dosyasında da vardır.

Bu PR'ın ret testleri `Website User` türündeki uygulama kullanıcısını sınar.
Bu testler kiracı yöneticisinin bütün sınırlarını kanıtlamaz.
Test, `/panel` yönlendirmesini sınar. Panelin içeriğini sınamaz.

Rolün kuralları yeniden planlanmaz. Kurallar bu depoda vardır.

### G-53 için kalan test açığı

- Korunan bütün ayarlar `Tenant Admin` kullanıcısıyla tek tek doğrulanmadı.
- Bu PR'ın ret testleri `Tenant Admin` kullanıcısıyla yinelenmedi.
- Kiracı yöneticisi ve platform işletmecisi bu teslimde ayrı hesaplarla denenmedi.
- Arayüz gerektiren bölüm bu deponun dışındadır. O bölüm `atonota-web` deposundadır.
- Bu belge G-53 için kapanış kararı vermez. Kararı PO verir.

## G-62: Rol ve yetki yönetimi

API ucu, programın sunucuya işlem isteği gönderdiği adrestir.
Role Profile, birlikte verilen rol grubudur. DocPerm, kayıt türünün izin tanımıdır.
Eski kaynakta `platform_core` sınırlı rol yönetimi uçlarını sunmuyordu.
Bu depoda uçlar vardır. Uçlar `apps/platform_core/platform_core/api/access.py` dosyasındadır:

- `list_role_permissions` bir kayıt türünün izin satırlarını listeler.
- `set_role_permission` bir role izin satırı verir ya da satırı değiştirir.
- `remove_role_permission` bir rolün izin satırını kaldırır.
- `list_permission_logs` izin değişikliklerinin günlüğünü listeler.

Aynı dosyadaki `explain_permission` ucu izin sonucunu açıklar. Bu uç rol yönetimi sağlamaz.
Uçları `System Manager` ve `Tenant Admin` rolleri kullanır.
Kural `tenant_admin.py` dosyasındaki `require_manager` işlevidir.
Aynı dosya standart rolleri ve işletmeci hesaplarını değişiklikten korur.
İzin günlüğünün kodu `access/permission_log.py` dosyasındadır.

İzinli rol yönetiminin testleri `access/tests/test_tenant_admin.py` dosyasındadır.
Günlük testleri `access/tests/test_permission_log.py` dosyasındadır.
Rol yönetimi yeniden planlanmaz. Rol yönetimi bu depoda kuruludur.

### G-62 için kalan test açığı

- Bu PR'ın testleri yalnız reddi sınar. İzinli yolu yukarıdaki iki dosya sınar.
- GitHub CI bu Frappe testlerini koşmaz. Testler yerel test ortamında koşar.
- Rol yönetimi gerçek Keycloak girişiyle ve tarayıcıyla denenmedi.
- İzin günlüğünü gösteren ekran bu deponun dışındadır.
- Bu belge G-62 için kapanış kararı vermez. Kararı PO verir.

## İlk doğrulama ve sonraki adım

Bu bölüm eski kaynaktaki ilk teslimin sonucudur.
Doğrulama 24 Kasım 2026 Salı günü yapıldı. Yeni testler yerel test sitesinde geçti.
Ortam `fs-dev-ortam-7167` adlı ayrı Colima projesidir. Çalışan başka ortama dokunulmadı.
Test verileri uydurmadır. Zamanlanmış iş kurulmadı.

| Kontrol | Sonuç |
| --- | --- |
| `platform_core.identity.tests.test_login_policy` | `pass`. 12 test çalıştı. |
| `platform_core.identity.tests.test_session_boundary_contract` | `pass`. O gün üç test çalıştı. |
| `platform_core.access.tests.test_identity_role_denials` | `pass`. Yedi test çalıştı. |
| Dalın değiştirdiği üç Python dosyasında Ruff | `pass`. Kod ve biçim denetimi geçti. |
| Dal kapıları ve Playwright | `not_run`. Görev bu kapıları kapsam dışında bıraktı. |
| Gerçek Keycloak girişi ve CI | `not_run`. |

İlk koşuda bir test düştü. Kök yol yanıtı JSON değil, HTML idi.
Test yalnız API yolunda hata türünü denetleyecek biçimde düzeltildi.
Kök yolda 401 yanıtı, misafir kullanıcı ve sıfır oturum denetimi korunur.
Ürün kodu değişmedi.

Testler şu biçimde çalıştırıldı:

```bash
PANE_PORT=7167 dev/bin/test platform_core --module <modül>
```

İlk komut siteyi kurdu. Sonraki modüller aynı sitede `bench run-tests` ile çalıştı.
Ortamda Python 3.14.10, Frappe 16.56.0 ve ERPNext 16.55.0 gözlendi.
Bu sürümler ürünün bütün ortamlarını kanıtlamaz.

Çalıştırılan modüller şunlardır:

```text
platform_core.identity.tests.test_login_policy
platform_core.identity.tests.test_session_boundary_contract
platform_core.access.tests.test_identity_role_denials
```

Bugünkü dört oturum testinin sonucu [öteki devir belgesindedir](identity-role-test-gaps.md).
Sonuç o belgede "1 Aralık 2026 Salı günü yerel kontrol sonuçları" bölümündedir.

QA incelemesi AJA-75, dal incelemesi AJA-76 görevindedir.
Bu görev canlı sunucuya ve canlı veriye dokunmaz.
Gerçek okurla denenmedi.
