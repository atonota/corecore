# Kimlik ekranı testlerinin devri

Bu belge AJA-74 görevinin yerel kanıtını ve açık parçalarını kaydeder.
Dal `pc/aja74-identity-tests` adını taşır.
Testler önce eski depodaki `pc/p1-identity-tests-ui` dalında yazıldı.
Eski dalın son commit'i `f2179600404285556b252abedd225706a4493858` değeridir.
Dosyalar 27 Kasım 2026 Cuma günü bu depoya taşındı.

## Gereksinim sınırı

| Kayıt | Eklenen test | Açık parça |
| --- | --- | --- |
| G-80 | `identity/keycloak/themes/identity/test/tests/identity-safety.spec.ts` giriş ve kurtarma ekranlarını sınar. Test Türkçe metni, klavye geçişini ve en az 14 CSS px yazıyı denetler. | Keycloak sürüm yükseltmesi denenmedi. İki sürüm arasında geçiş kanıtı gerekir. |
| G-132 | `apps/platform_core/platform_core/identity/tests/test_url_privacy.py` backend adreslerini sınar. Tarayıcı testi de uydurma e-posta, telefon ve kimlik numarası kullanır. | Ekran, filtre ve kayıt yönlendirmesinin okuma yetkisi için kapsam dışı: atonota-web. Kalıcı vekil kayıt kimliği ayrı bir backend işidir. |
| G-145 | Tarayıcı testi üç zararlı içerik örneğini sınar. Örnekler `script`, SVG olay kodu ve görsel olay kodudur. Test, yanıtın içeriği güvenli metne çevirdiğini doğrular. | Yazdırma önizlemesi için kapsam dışı: atonota-web. Güvenlik başlıkları DevOps sorumlusunun kapsamındadır. |

Bu görev üç gereksinimi bütünüyle kapatmaz.
Depo yalnız Keycloak `26.8.2` sürümünü sabitler.
Yükseltmenin başlangıç ve hedef sürümleri tanımlı değildir.
Bu yüzden sürüm yükseltmesi açık kalır.

G-132 sınırını Sistem Mimarı AJA-81 görevinde değerlendirdi.
Karar, proje kaydındaki O-70 maddesindedir.
Backend, giriş sonrası dönüş yolunu çağıran ekrandan alır.
Backend, giriş tamamlanınca bu yolu aynen döndürür.
Testler, kişisel dönüş yolunun Keycloak giriş adresine taşınmadığını doğrular.
Testler, kullanıcının son dönüş adresinin kişisel veri taşımadığını kanıtlamaz.

Testler mevcut davranışı kapsar. Uygulama kodu değişmedi.
Bu yüzden önce başarısız test kanıtı yoktur.
Backend testi gerçek adres kurucularını çağırır.
Önbellek, oturum, ayarlar ve belirteç doğrulaması testte taklit edilir.
Bu test gerçek HTTP yetkilendirmesini veya belirteç doğrulamasını kanıtlamaz.

## ProPR bulgularının düzeltmesi (AJA-2918)

ProPR, PR #62 incelemesinde altı küçük bulgu yazdı.
Altı bulgu 3 Aralık 2026 Perşembe günü düzeldi.

1. Telefon deseni artık `state`, `nonce` ve `code_challenge` değerlerine bakmaz. Sunucu bu değerleri rastgele üretir. Kişisel değer ve `@` denetimi adresin tamamında sürer. Yeni bir test bu sınırı ayrıca sınar.
2. Tarayıcı testi gönderimden sonraki adresleri `expectPrivateAddresses` ile denetler. Gezinme sayısı denetimi de yalnız bu adresleri sayar.
3. Çıkış testi oturumu gerçek kodla kurar. Test, giriş dönüşünün çağırdığı yazma işlevlerini kullanır. Çıkıştan sonra Keycloak oturum dizini, Keycloak durum kaydı ve etkinlik kaydı boş kalmalıdır.
4. `IDENTITY_BRAND_NAME` boşsa marka denetimi açıkça başarısız olur.
5. Kaçış kanıtı yalnız yanıttaki kullanıcı adı alanına bakar. Kişisel değer yanıtta yalnız bu alanda geçer.
6. Projelerin durumu aşağıdaki "Kalan doğrulama" tablosunda adıyla yazar.

Çıkış testinin sınırı şudur:
Önbellek bellekte taklit edilir. Gerçek Redis ve gerçek Frappe oturum tablosu denenmedi.

3. maddenin testi önce kırmızı koştu. `main` dalında çıkış testi hata veriyordu. G-163 işi çıkışa `keycloak_session.forget` çağrısını eklemişti. Testin sahte önbelleği bu çağrıyı karşılamıyordu.
Yeni test sızıntıyı yakalar. Bu, şöyle denendi: `keycloak_session.forget` satırı geçici olarak silindi. Test bu durumda başarısız oldu. Satır sonra geri geldi.

Öteki maddeler yalnız test kodunu değiştirir. Uygulama kodu değişmedi.

## Backend testini çalıştırma

Test site ve veri tabanı istemez. Test, hazır Frappe imajında ağsız bir kapta koşar.
Depo kökünde şu komutu çalıştırın:

```bash
tar -cf - apps/platform_core libs/oidc_verify |
  docker --context colima-factory run --rm -i --network none \
    --read-only --tmpfs /tmp --entrypoint /bin/bash \
    fs-tenant-dev:<etiket> -c \
    'tar -xf - -C /tmp &&
     PYTHONPATH=/tmp/apps/platform_core:/tmp/libs/oidc_verify/src \
     env/bin/python -B -m unittest -v platform_core.identity.tests.test_url_privacy'
```

`<etiket>` yerine yerel `fs-tenant-dev` imajlarından birini yazın.
Komutu ortak test kilidiyle çalıştırın:
`/usr/bin/lockf -k -s -t 600 ~/.cache/frappesetup-test-kilidi/yer-1 <komut>`.

## Tema testini çalıştırma

Tema testi Keycloak ve Mailpit kaplarını ister.
Adımlar tema belgesinin "Testler" bölümündedir: `identity/keycloak/themes/identity/README.md`.
Ayar dosyası bu testi altı projede koşar.
Projeler `chromium-320`, `chromium-desktop`, `chromium-1366`, `webkit-320`, `webkit-desktop` ve `webkit-1366` adını taşır.
Yerelde testi yalnız şu iki projede koşun: `chromium-320` ve `webkit-desktop`.
Firefox testi koşulmaz.
Koşudan sonra `theme-dev.sh down` ile ortamı kapatın.

Bu depoda `package.json` dosyası yoktur.
Bu yüzden `@playwright/test` paketi ve tarayıcılar önce kurulmalıdır.
Playwright, test klasöründe `{"type":"module"}` içeren bir `package.json` dosyası da ister.
Bu dosyayı koşudan önce geçici olarak yazın. Koşudan sonra dosyayı silin.

## Koşulan testler

Testler 29 Kasım 2026 Pazar günü koştu. Kayıt AJA-2913 işindedir.

| Kontrol | Durum | Ortam |
| --- | --- | --- |
| `test_url_privacy` | `pass`, 5 test | `fs-tenant-dev:51300` imajı, ağsız kap. Test depodaki `oidc_verify` paketini kullandı. |
| `identity-safety.spec.ts`, `chromium-320` | `pass`, 10 test | macOS arm64, Playwright 1.64.0, 320x568 görünüm, klavye ve fare girişi. |
| `identity-safety.spec.ts`, `webkit-desktop` | `pass`, 10 test | macOS arm64, Playwright 1.64.0, 1280x800 görünüm, klavye ve fare girişi. |

Testler 3 Aralık 2026 Perşembe günü yeniden koştu. Kayıt AJA-2918 işindedir.
`test_url_privacy` artık 5 test sayar. Beşinci test telefon deseninin sınırını sınar.

Tema testi Keycloak `26.8.2` imajıyla koştu. Ortam `colima` profilinde açıldı.
İmaj bu dalın `test/Dockerfile` dosyasından ayrı bir etiketle derlendi.
Yerel geçiş CI geçişi değildir.

## Kalan doğrulama

| Kontrol | Durum | Neden |
| --- | --- | --- |
| `identity-safety.spec.ts`, `chromium-desktop` | `not_run` | Kural yerelde yalnız iki projeye izin verir. CI bu testi koşmaz. |
| `identity-safety.spec.ts`, `webkit-320` | `not_run` | Kural yerelde yalnız iki projeye izin verir. CI bu testi koşmaz. |
| `identity-safety.spec.ts`, `chromium-1366` | `not_run` | Kural yerelde yalnız iki projeye izin verir. CI bu testi koşmaz. |
| `identity-safety.spec.ts`, `webkit-1366` | `not_run` | Kural yerelde yalnız iki projeye izin verir. CI bu testi koşmaz. |
| Keycloak sürüm yükseltmesi | `not_run` | İkinci sürüm tanımlı değildir. |
| Gerçek Safari ve gerçek telefon | `not_run` | WebKit denemesi gerçek cihaz denemesi değildir. |
| Firefox | `not_applicable` | Kullanıcı bu testleri yasakladı. |
| Tema testlerinin tür denetimi (`tsc`) | `not_run` | Bu bilgisayarda `tsc` kurulu değildir. Playwright koşusu dosyayı derledi. |

## CI

Bu depoda CI koşar. CI, GitHub'ın testleri kendiliğinden koşturan sistemidir.
PR açılınca ya da dala yeni commit gelince CI dokuz denetimi koşar.
Sonuç PR #62 sayfasındaki denetim listesindedir.
CI `test_url_privacy` testini ve tema testini koşmaz.
Göndermeden önce `naming` denetimini yerelde koşun:
`python3.14 -B dev/naming/check_new_names.py --base-ref origin/main`.

Gerçek okurla denenmedi.
