# Oturum ve rol testlerinin devri

AJA-72 mevcut kodun testlerini tamamlar. Bu iş dört gereksinimi bütünüyle kapatmaz.
Sistem mimarı kapsamı AJA-163 görevinde doğruladı. Karar O-67 olarak kaydedildi.
A Takımı PO kalan işleri AJA-165 görevinde ayırır.

## Tespitlerin kaynak sürümü

Bu belgenin ilk tespitleri eski kaynağa aittir. Eski kaynak `karacaismail/frappesetup` deposudur.
Tespitin dalı `pc/p1-identity-tests-roles` dalıdır. Commit `2c3ddc46` kodludur.
Tespit tarihi 23 Kasım 2026 Pazartesi günüdür.

O kaynakta üç şey yoktu:

- `Tenant Admin` rolü,
- sınırlı rol yönetimi uçları,
- Frappe parola ve başarısız giriş ayarlarını kuran kod.

Bu depoda üçü de vardır. Durum 1 Aralık 2026 Salı günü kaynaktan okundu.
Aşağıdaki bölümler bugünkü durumu anlatır. Kalan test açığı her bölümde ayrı başlıktadır.

## G-43: Oturum ve parola kuralları

Yeni dosya `apps/platform_core/platform_core/identity/tests/test_session_boundary_contract.py` yolundadır.
Dört test gerçek Frappe istek yolunu kullanır. Kimlik sağlayıcının yanıtı testte taklit edilir.

- Oturum, 3599 saniye boşta kalınca açık kalır.
- Oturum, tam 3600 saniye boşta kalınca sona erer.
- Ek yetki başlığı, süresi dolan çerezi geçerli kılamaz.
- Süresi dolan oturum, kayıttan silinir. İstek 401 koduyla reddedilir.

Tam sınır testi etkinlik kaydı olmadan çalışır. Etkinlik kaydı, son gerçek isteğin Redis'teki zamanıdır.
Redis bu kaydı 3600 saniye sonra kendisi siler. Kod `session_policy.py` dosyasındaki `mark_activity` işlevidir.
Kayıt yokken sistem süreyi oturumun açılış zamanından ölçer.
Test kaydı siler ve saati açılıştan tam 3600 saniye sonraya alır.
Test 401 yanıtını doğrular. Test oturumun tablodan ve Redis'ten silindiğini de doğrular.
Dördüncü test aynı yolu 3599 saniyede dener. Oturum açık kalır.
Bu değişiklik AJA-5078 işinde yapıldı. Kaynak, PR 12'deki ProPR bulgusudur.

O-25 kararı bir saat sınırını belirler. Sitedeki eski on iki saat değeri uygulanmaz.
Keycloak süreleri `identity/keycloak/tests/test_session_lifetimes.py` dosyasında sınanır.
Başarısız giriş sınırı `identity/keycloak/tests/test_realm_files.py` dosyasında sınanır.

Eski kaynakta Frappe parola ve başarısız giriş ayarlarını kuran kod yoktu.
Bu depoda ayarları `identity/session_policy.py` dosyasındaki `apply` işlevi kurar.
Ayarların testi `identity/tests/test_password_session_settings.py` dosyasındadır.

### G-43 için kalan test açığı

- Gerçek Keycloak giriş denemeleri bu teslimde çalıştırılmadı.
- Acil yönetici hesabının parola kuralları bu teslimde sınanmadı.
- Bu belge G-43 için kapanış kararı vermez. Kararı PO verir.

## G-53: Kiracı yöneticisinin sınırları

Yeni dosya `apps/platform_core/platform_core/access/tests/test_identity_role_denials.py` yolundadır.
Test kullanıcısı `Website User` türündedir. Bu tür, uygulama kullanıcısını belirtir.

- Kullanıcı oturum ayarını değiştiremez. Ayar önceki değerini korur.
- Kullanıcı operatör hesabının rollerini değiştiremez. Hesap aynı kalır.
- Kullanıcı standart yönetici rolünü kapatamaz. Rol aynı kalır.

Eski kaynakta `Tenant Admin` rolü yoktu. Bu depoda rol vardır.
Rolün kuralları `apps/platform_core/platform_core/access/tenant_admin.py` dosyasındadır.
Bu üç test rolü kullanmaz. Bu testler kiracı yöneticisinin kabul testi değildir.
Rolün kendi testleri `access/tests/test_tenant_admin.py` dosyasındadır.
Rol testleri `access/tests/test_role_tenant_admin.py` dosyasında da vardır.
`test_login_policy.py` dosyası yönetim ekranının yönlendirmesini sınar.
Kullanıcı `/desk` ve `/app` adreslerinden `/panel` sayfasına gider. Oturumu açık kalır.

### G-53 için kalan test açığı

- Korunan bütün ayarlar `Tenant Admin` kullanıcısıyla tek tek doğrulanmadı.
- Bu dosyadaki üç ret testi `Tenant Admin` kullanıcısıyla yinelenmedi.
- Arayüz gerektiren bölüm bu deponun dışındadır. O bölüm `atonota-web` deposundadır.
- Bu belge G-53 için kapanış kararı vermez. Kararı PO verir.

## G-62: Rol ve yetki yönetimi

Yeni dosya `apps/platform_core/platform_core/access/tests/test_identity_role_denials.py` yolundadır.
Yetkisiz izin verme çağrısı 403 koduyla reddedilir.
Test, ret sonrasında izin tablosunun aynı kaldığını da denetler.
Standart rol ve operatör hesabı için ret testleri de bu dosyadadır.

Eski kaynakta sınırlı kiracı yöneticisi uçları yoktu. Bu depoda uçlar vardır.
Uçlar `apps/platform_core/platform_core/api/access.py` dosyasındadır:

- `list_role_permissions` bir kayıt türünün izin satırlarını listeler.
- `set_role_permission` bir role izin satırı verir ya da satırı değiştirir.
- `remove_role_permission` bir rolün izin satırını kaldırır.
- `list_permission_logs` izin değişikliklerinin günlüğünü listeler.

Uçları `System Manager` ve `Tenant Admin` rolleri kullanır. Kural `tenant_admin.py` dosyasındaki `require_manager` işlevidir.
İzinli rol yönetiminin testleri `access/tests/test_tenant_admin.py` dosyasındadır.
Günlük testleri `access/tests/test_permission_log.py` dosyasındadır.
Rol yönetimi yeniden planlanmaz. Rol yönetimi bu depoda kuruludur.

### G-62 için kalan test açığı

- Bu PR'ın testleri yalnız reddi sınar. İzinli yolu yukarıdaki iki dosya sınar.
- GitHub CI bu Frappe testlerini koşmaz. Testler yerel test ortamında koşar.
- Rol yönetimi gerçek Keycloak girişiyle ve tarayıcıyla denenmedi.
- Bu belge G-62 için kapanış kararı vermez. Kararı PO verir.

## G-121: Her veri yolunda aynı yetki

Yeni dosya `apps/platform_core/platform_core/access/tests/test_identity_role_denials.py` yolundadır.
Üç test, oturum açmış fakat kayıt türüne yetkisi olmayan kullanıcıyı kullanır.

1. Liste çağrısı 403 koduyla reddedilir.
2. Rapor çağrısı 403 koduyla reddedilir.
3. Dışa aktarma çağrısı 403 koduyla reddedilir.

Yanıtlar kayıt verisi içermez. Dışa aktarma yanıtı dosya eki içermez.
İstekler Frappe'nin gerçek istek dağıtıcısından geçer. Yetki denetimi taklit edilmez.

Arama, dosya, arka plan işi ve yapay zekâ yolları bu yeni testlerin dışında kaldı.
Bu yolların birleşik kabul denemesi ayrıca gerekir. G-121 bütünüyle kapanmadı.

## Doğrulama sınırı

Kanıt yalnız yerel test ortamına aittir. Çalışan 7400 yığını değiştirilmedi.
Test ortamı `fs-aja72` adlı ayrı Colima projesidir. Dışarıya açık portu yoktur.
Test verileri uydurmadır. Zamanlanmış iş kurulmadı.

Paket Python 3.14 ister. Frappe sürüm aralığı `>=16.56.0,<17.0.0` değeridir.
Yerel ortamda Python 3.14.10 ve Frappe 16.56.0 gözlendi.
ERPNext sürümü 16.55.0 olarak gözlendi. Bu üç sürüm ürünün bütün ortamlarını kanıtlamaz.

Yeni ürün davranışı eklenmedi. Bu yüzden önce düşen yeni davranış testi uygulanmaz.
QA, kabul ölçütlerine göre denetim yapan ekip üyesidir.
Bağımsız QA incelemesi ayrı görevde yapılacaktır.
Gerçek okurla denenmedi.

## İlk teslimin yerel kontrol sonuçları

Kontroller dalın çalışma klasöründe çalıştırıldı. Kontroller ortak kilitle sıraya alındı.
Dal `pc/p1-identity-tests-roles` adını taşır.

| Kontrol | Sonuç |
| --- | --- |
| `dev/bin/module-boundaries` | `pass`. İhlal yok. |
| `UV_OFFLINE=1 dev/bin/security-audit` | `pass`. |
| `dev/bin/ai-readiness` | `pass`. Var olan uyarılar korundu. |
| `~/.local/bin/python3.14 -B -m unittest discover -s dev/tests` | `pass`. 102 test çalıştı. İki test atlandı. |
| `~/.local/bin/python3.14 -B -m unittest discover -s dev/naming/tests` | `pass`. 68 test çalıştı. |
| Yeni yetki testleri | `pass`. Yedi test çalıştı. |
| Yeni oturum testleri | `pass`. Üç test çalıştı. |
| Keycloak dosya testleri | `pass`. 28 test çalıştı. |
| Değişen Python dosyalarında Ruff | `pass`. Kod ve biçim denetimi geçti. |
| Türkçe yazım denetimi | `pass`. İki Markdown dosyası denetlendi. |
| Gerçek Keycloak girişleri, tarayıcı ve CI | `not_run`. CI, depodaki otomatik kontrol ortamıdır. |

Yeni testler şu komutlarla çalıştırıldı:

```bash
docker --context colima-factory exec fs-aja72-runner-1 \
  bench --site test-aja72.localhost run-tests \
  --module platform_core.access.tests.test_identity_role_denials

docker --context colima-factory exec fs-aja72-runner-1 \
  bench --site test-aja72.localhost run-tests \
  --module platform_core.identity.tests.test_session_boundary_contract

PYTHONPATH=identity/keycloak/tests ~/.local/bin/python3.14 -B -m unittest \
  test_realm_files.RealmFileTest test_session_lifetimes.SessionLifetimeFileTest
```

Yukarıdaki tablo eski kaynaktaki ilk teslimin sonucudur.

## 1 Aralık 2026 Salı günü yerel kontrol sonuçları

Bu kontroller AJA-5078 işinde bu depoda çalıştırıldı. Dal `pc/aja1618-identity-tests` adını taşır.
Test ortamı `fs-dev-ortam-45078` adlı ayrı Colima projesidir. Ortam iş bitince kapatıldı.

| Kontrol | Sonuç |
| --- | --- |
| `test_session_boundary_contract` | `pass`. Dört test çalıştı. |
| `test_password_session_settings` | `pass`. 23 test çalıştı. |
| `test_tenant_admin` | `pass`. 45 test çalıştı. |
| `test_permission_log` | `pass`. Beş test çalıştı. |
| `test_identity_role_denials` | `pass`. Yedi test çalıştı. |
| Gerçek Keycloak girişleri ve tarayıcı | `not_run`. |

Oturum testleri şu komutla çalıştırıldı:

```bash
PANE_PORT=45078 dev/bin/test platform_core \
  --module platform_core.identity.tests.test_session_boundary_contract
```

Yeni sınır testi ayrıca bozuk bir kopyada denendi. Bu kopya gönderilmedi.
Kopyada etkinlik kaydı yokken oturum açık kalıyordu.
Eski üç test bu kopyada geçti. Yeni testlerden ikisi `200 != 401` hatasıyla düştü.
Bu sonuç, yeni testin eksik kaydı gerçekten yakaladığını gösterir.

## İlk teslimdeki düzeltmeler

İlk çalıştırmada iki test beklentisi düzeltildi. Ürün kodu değişmedi.
Frappe v2, hata türünü `errors[].type` alanında verir.
Kaynak `frappe/utils/response.py` dosyasının 54. satırıdır.
Oturum tablosunda `name` alanı yoktur. Test artık oturum satırlarını sayar.
Test, denemeden önce bir oturum bulunduğunu da doğrular.
Silme yolu `frappe/sessions.py` dosyasının 82. satırında başlar.
Bu kaynaklar yerel Frappe 16.56.0 kurulumundan okundu.

Yazım denetimindeki uzun kelime uyarıları elle incelendi.
Yeni açıklama cümleleri 15 kelime sınırını korur.
Proje kaydındaki eski uyarılar bu işte değiştirilmedi.
