# Canlıya eş yerel ortam

Bu klasör canlıya eş yerel ortamı tutar.
Ortam, sunucuya kurulmadan önce MVP kalemlerini denemek içindir.
Karar AJA-6558 işindeki "karar" belgesindedir. Bu ortamın işi AJA-6574 işidir.

Ortam sunucuya dokunmaz. Ortam DNS kaydı değiştirmez.

## Komutlar

Komutları depo kökünden çalıştırın.

| İş | Komut |
| --- | --- |
| Ortamı açar | `deploy/parity/parity.py up` |
| Ortamı kapatır | `deploy/parity/parity.py down` |
| Ortamı dener | `deploy/parity/parity.py test` |
| Bir canlı denemeyi koşar | `deploy/parity/parity.py trial secret-files` |
| Yedek şifreleme denemesini koşar | `deploy/parity/parity.py trial backup-encryption` |
| Ülke ayarları denemesini koşar | `deploy/parity/parity.py trial turkey-defaults` |
| Kapsayıcıları listeler | `deploy/parity/parity.py status` |
| Kiracı imajını derler | `deploy/parity/parity.py build` |
| İmaj özetini kayda yazar | `deploy/parity/parity.py build --pin` |
| Ortamı verisiyle siler | `deploy/parity/parity.py down --volumes` |

`up` komutu ilk koşuda siteyi kurar. Sonraki koşular aynı siteyi açar.
`down` komutu veriyi silmez. Veriyi yalnız `down --volumes` siler.

`build`, `up`, `test` ve `trial` komutları ortak ağır test kilidini alır.
Kilidin iki yeri vardır. İki yer de doluysa komut "Test sırası bekleniyor" yazar ve bekler.

Komut Docker bağlamı olarak `colima-factory` kullanır.
Başka bağlam için `PARITY_DOCKER_CONTEXT` değişkenini verin.
`DOCKER_HOST` değişkeni doluysa komut o adresi kullanır.

İşiniz bitince ortamı `down` komutuyla kapatın.

### İmaj etiketi

`build` komutu imajı `fs-parity-tenant:local` etiketiyle derler.
İki çalışma klasörü aynı etiketi kullanırsa ikinci derleme etiketi taşır.
O zaman ilk klasörün kayıtlı imajı adsız kalır ve Docker imajı siler.
Bu yüzden kendi etiketinizi verin. Örnek:

```sh
PARITY_LOCAL_TAG=fs-parity-tenant:aja6575 deploy/parity/parity.py build --pin
```

İşiniz bitince kendi etiketinizi silin.

## Ortam neyi çalıştırır?

Ortam `deploy/compose/stack.yaml` dosyasını çalıştırır. Bu dosya sunucudaki dosyanın aynısıdır.
`deploy/parity/compose.yaml` dosyası yalnız üç şeyi değiştirir:

1. Sır dosyalarının yeri değişir. Sunucudaki `/etc/atonota/<ortam>/` yerine `.state/` klasörü kullanılır.
2. Panel dosyalarının yeri değişir. Sunucudaki klasör yerine `panel-web` birimi kullanılır.
3. İki servis eklenir: ön vekil ve e-posta yakalayıcı.

Ön vekil, yani Caddy, sunucudaki imajın ve iki ayar dosyasının aynısını kullanır.
Tek fark `local_certs` satırıdır. Bu satırla Caddy sertifikayı kendi yerel yetkilisiyle imzalar.

Hiçbir servisin imajı ve komutu değişmez. Bunu `deploy/tests/test_parity_environment.py` denetler.

## Beş şart ve kanıtı

| Şart | Nerede yazılı | Hangi test denetler |
| --- | --- | --- |
| 1. Aynı imaj | `release.env` içindeki `ATONOTA_IMAGE_TENANT` | `ImageTest` |
| 2. Aynı sürümler | `release.env` içindeki sürüm satırları | `VersionTest`, `PinTest` |
| 3. Aynı site ayarı anahtarları ve uygulama listesi | `deploy/settings/tenant-site.production.env.example` | `SiteSettingsTest`, `VersionTest` |
| 4. TLS'li yerel alan adı | `parity.py` içindeki `hosts` işlevi | `TlsTest`, `EdgeTest` |
| 5. Deneme testle yapılır | `tests/test_live.py` | `parity.py test` komutu |

Dosya testleri `deploy/tests/test_parity_environment.py` dosyasındadır. Bu testler CI'da koşar.
Çalışan ortamın testleri `deploy/parity/tests/test_live.py` dosyasındadır. Bu testler kilitli yerel koşuda koşar.

Site ayarını sunucudaki denetimin aynısı denetler.
Bu denetim `deploy/remote/settings.py` ve `deploy/remote/site-probe.py` dosyalarıdır.
Denetim `alpha` ortamının kurallarıyla koşar.

## Adresler

Adresler `.test` ile biter. Bu son ek testler için ayrılmıştır. Bu adlar için DNS kaydı yoktur.
Adlar `brand.env` dosyasından üretilir. Güncel adları şu komut yazar:

```sh
python3 -I -c "import sys; sys.path.insert(0, 'deploy/parity'); import parity; print(parity.hosts())"
```

Kapsayıcılar siteye adıyla ulaşır. Örneğin `tenant-frontend` kapsayıcısı `https://<site adı>` adresini açar.
Yerel yetkilinin sertifikası Caddy kapsayıcısındadır.
Dosyanın yolu `/data/caddy/pki/authorities/local/root.crt` yoludur.

Ön vekil bilgisayarda `127.0.0.1:48443` portunu açar.
Başka port için `PARITY_HTTPS_PORT` değişkenini verin.
Colima'nın `factory` profilinde yeni portlar bilgisayara açılmayabilir. Bu durumda `dev/bin/tunnel` betiğindeki yolu kullanın.

## Sırlar

Bütün sırlar uydurmadır. `up` komutu sırları ilk koşuda rastgele üretir.
Sırlar `.state/` klasöründe durur. Git bu klasörü yok sayar.
Yönetici parolası `.state/site.env` dosyasındaki `ADMIN_PASSWORD` değeridir.
Sırları depoya, iş kaydına ve commit mesajına yazmayın.

## Canlı denemeler

Canlı deneme, alpha ortamında koşacak adımları kod olarak yazan betiktir.
Betikler `deploy/live/` klasöründedir. `trial` komutu betiği bu ortama karşı koşar.

| Deneme | Betik | Bu ortamdaki testi |
| --- | --- | --- |
| `secret-files` (G-112) | `deploy/live/secret_files.py` | `tests/test_secret_files.py` |
| `backup-encryption` (G-49) | `deploy/live/backup_encryption.py` | `tests/test_backup_encryption.py` |
| `turkey-defaults` (G-41) | `deploy/live/turkey_defaults.py` | `tests/test_turkey_defaults.py` |

`secret-files` denemesi sırların yalnız kendi dosyasında durduğunu gösterir.
Ayrıntı [gizli değerler belgesindedir](../../docs/dagitim/secrets.md).

`backup-encryption` denemesi yedeğin şifreli olduğunu gösterir.
Deneme her sitenin yedeğini alır ve dosyaları okur. Sonra yedeği siler.
Yedek sitenin kendi anahtarıyla açılmalıdır. Yedek yanlış anahtarla açılmamalıdır.
Ayrıntı [yedek devir notundadır](../../docs/handoff/backup-restore.md).

Bu ortamda yedek şifreleme ayarı kapalıdır. Bu yüzden deneme bu ortamda `FAIL` verir.
Ayarı açan kod henüz yoktur. Test ayarı kendisi açar ve iş bitince eski değeri geri yazar.

`turkey-defaults` denemesi her sitenin Türkiye ayarlarını okur. Deneme hiçbir ayarı değiştirmez.
Deneme on ayarı ve on site varsayılanını denetler.
ERPNext kuruluysa deneme şirket varsayılanlarını da denetler.
Sitede marka adı ayarlıysa deneme uygulama adını da denetler.
Deneme sitenin dilini yargılamaz. Site kendi dilinde kalır. Bu kural Karar 44 kuralıdır.
Okunamayan site bir bulgudur. Deneme öteki siteleri yine okur.
Ayar dosyasına bakılamayan site klasörü de bir bulgudur.
Deneme kapsayıcıların içinden yalnız `tenant-web` kapsayıcısını arar.
Ön yüz kapsayıcısı kapalıyken de deneme koşar.
`tests/test_turkey_defaults.py` testi dört ayarı ve dört site varsayılanını değiştirir.
Bir test site dilini de değiştirir.
Test sonra geçişi ve sihirbaz kancasını koşar. Test eski değerleri geri yazar.

Site kurulurken Frappe veritabanı parolasını `database.log` dosyasına yazar.
`site_setup.py` kurulumdan sonra parolayı bu dosyalardan çıkarır.

## E-posta yakalayıcı

E-posta yakalayıcının servis adı `mailpit` adıdır. Yakalayıcı e-postayı hiçbir yere göndermez.

- Kiracı kapsayıcıları e-postayı `mailpit:1025` adresine gönderir.
- Testler gelen e-postayı `http://mailpit:8025/api/v1/messages` adresinden okur.

Yakalayıcı bilgisayara port açmaz.
Gerçek gönderim bu ortamda denenmez. Gerçek gönderim alpha ortamında denenir.

## Yazı tanıma aracı

Kiracı imajında Tesseract kuruludur. Türkçe ve İngilizce dil verisi de kuruludur.
Kurulum `deploy/images/tenant.Dockerfile` dosyasındadır.
`TextRecognitionTest` aracın Türkçe bir satırı okuduğunu gösterir.

Uygulamanın `model_gateway_ocr` kancası bu işte yazılmadı. Kancayı G-156 işi yazar.

## İmaj değişince

Uygulama kodu değişince imaj da değişir. O zaman şu adımları izleyin:

1. `deploy/parity/parity.py build --pin` komutunu çalıştırın.
2. `release.env` dosyasındaki yeni özeti commit edin.
3. Ortamı `down` ve `up` komutlarıyla yeniden açın.

`up` komutu kayıttaki imaj bilgisayarda yoksa durur.

Bir imaj yeni uygulama eklerse eski site birimi eski listeyi tutar.
Bu durumda `VersionTest` düşer. Ortamı `down --volumes` ile silin ve yeniden açın.

## Eksikler

Bu ortam şu noktalarda canlıdan ayrılır. Her eksik iş kaydında da yazılıdır.

1. **Kayıt deposunda sürüm imajı yok.** Jenkins hattı henüz imaj üretmedi. Kayıttaki özet, bu bilgisayarda derlenen imajın özetidir.
2. **İşlemci mimarisi farklı.** Sunucu imajı `linux/amd64` olur. Bu bilgisayardaki imaj `linux/arm64` imajıdır.
3. **Press çalışmıyor.** `alpha` ortamında da Press kapalıdır. Press sürümü yalnız dosyadan denetlenir.
4. **Kimlik servisleri çalışmıyor.** Keycloak ve identity-sync bu ortamda açılmaz. `identity` profili bu servisleri kapalı tutar.
5. **Panel dosyaları yok.** `panel-web` birimi boştur. `/panel` sayfası için web paketi gerekir.
6. **Zamanlayıcı kapalı.** Geliştirme bilgisayarında zamanlanmış iş kurulmaz.
7. **Gerçek e-posta gönderimi yok.** E-posta yalnız yakalayıcıya gider.
