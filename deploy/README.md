# Dağıtım hattı

Bu klasör canlı ortamların Jenkins hattını tutar. Tasarım [ortamlar belgesindedir](../docs/dagitim/ortamlar.md).

Bu klasördeki kod henüz gerçek sunucuda çalışmadı.

## Marka ayarı

Ürün adı ve kök alan adı `brand.env` dosyasından gelir.
Dosya yalnız `PRODUCT_NAME` ve `BRAND_DOMAIN` anahtarlarını taşır.
Bu dosyaya gizli bilgi yazmayın.

Ortam dosyaları `ATONOTA_HOST_LABEL` anahtarını taşır.
Değer alpha, beta ve rc için ortamın adıdır.
Prod için değer boştur.
`release.py`, bu etiketten ve kök alan adından beş adres üretir.
Adresler ana adres, giriş adresi, Press adresi, kiracı bölgesi ve örnek kiracı adresidir.

Çözülen ayarı şu komut gösterir:

```sh
python3 -I deploy/release.py env-show alpha
```

`pack-deploy`, çözülen değerleri sürüm paketine yazar.
Paketin dosya özetleri bu değerleri de korur.
Yeni marka ayarı eski paketi değiştirmez.
Yeni değerler için yeni paket hazırlayın.
Sağlık denetimi paketteki adresleri kullanır.
Yarım kalan dağıtım sürdürülürse denetim, tamamlanan sürümün adreslerini sunucudan okur.
Bağlantı bilgileri çalışma dalındaki ortam ayarından gelir.
Kabuk betikleri ayarları veri olarak okur.
Betikler `brand.env` dosyasını `source` veya `eval` ile çalıştırmaz.

Compose, Keycloak için `IDENTITY_BRAND_NAME` değerini paketteki `PRODUCT_NAME` değerinden alır.
Sunucunun `keycloak.env` dosyasında ikinci marka değeri varsa dağıtım durur.
DevOps sorumlusu bu ikinci değeri kaldırmalıdır.

Dağıtım, kiracı sitesindeki `identity_brand_name` değerini yedekten sonra yazar.
Ardından siteyi yeni sürüme hazırlar.
Sitede farklı bir marka değeri varsa dağıtım ön kontrolde durur.
DevOps sorumlusu farkın nedenini incelemelidir.

Marka denetimini şu komutla çalıştırın:

```sh
python3 -I -m unittest discover -s deploy/tests -p test_brand.py -v
```

Dağıtım komutları Python 3.9 ve sonrasını destekler.
Tüm testler için Python 3.12 veya üstünü kullanın.
Bazı testler uygulama kaynaklarını da okur.
Bu kaynaklarda yeni Python yazımı vardır.
Compose denetimi kurulu komut aracını kullanır. Servis başlatmaz.
Sunucu betiği testleri sahte komutlarla çalışır.

## Kiracısız kip

Kiracısız kip, Frappe sitesinin bu sunucuda çalışmadığı kiptir.
Bu kipte site Press'te çalışır.
Sunucuda yalnız dört parça çalışır: `keycloak`, `keycloak-db`, `identity-sync` ve ön vekil.

Kipi ortam dosyasındaki `ATONOTA_TENANTLESS=1` satırı açar.
Bugün yalnız `environments/alpha.env` dosyası bu satırı taşır.
Satırı taşımayan ortam tam yığınla çalışır.

Kipte şu dosyalar kullanılır:

- `compose/stack.tenantless.yaml` üç servisi tanımlar.
- `compose/site.tenantless.caddy.template` ön vekilin kurallarını tanımlar.

Ön vekil kipte üç iş yapar:

1. Kiracı adının `/panel/assets/<dosya>` isteğini sitedeki `/assets/platform_core/panel/assets/<dosya>` yoluna çevirir.
2. Kiracı adına gelen öteki istekleri HTTPS ile Press'teki siteye iletir.
3. Ortamın kök adını ilk kiracının `/panel` adresine yönlendirir.

Ön vekil `/panel/assets/` altında yalnız düz bir dosya adını çevirir.
Klasörün kendisi, alt klasör ve `..` içeren yol 404 alır.

Sitenin Press'teki adı depoya yazılmaz.
DevOps sahibi bu adı sunucudaki `/etc/atonota/<ortam>/site-upstream.env` dosyasına yazar.
Dosyanın izni `0600` olur.
Dosyada tek satır bulunur: `ATONOTA_SITE_UPSTREAM_HOST=<sitenin Press'teki adı>`.
Değer yalnız addır. Başına `https://` yazılmaz.

Kipte sunucuda `tenant.env`, `tenant-db.env` ve `press.env` dosyaları gerekmez.

`identity-sync.env` dosyasındaki `IDENTITY_SYNC_TENANTS` değeri kipte denetlenir.
Her `base_url` değeri `https://` ile başlar ve kiracı adını taşır.
Örneğin alpha'da değer `https://demo.app.alpha.<BRAND_DOMAIN>` olur.
Değer başka bir ad ya da `http://` taşırsa dağıtım hiçbir şeyi değiştirmeden durur.

`ATONOTA_REGISTRATION_ALLOWED=false` satırı giriş ürününde kaydı kapatır.
Giriş ürünü bu değeri yalnız realm ilk kez kurulurken okur.
Satırı taşımayan ortamda kayıt açık kalır.

Kipte `bin/build-release` yalnız `keycloak` ve `identity-sync` imajını derler.
Jenkins işi bunun için betiğe `ATONOTA_TENANTLESS=1` değerini verir.

Bir ortam bir kipten ötekine kendiliğinden geçmez.
Çalışan sürümün kipi yeni sürümün kipinden farklıysa `remote/apply` durur.
Bu durumda kararı bir kişi verir.

### Ayrı dağıtımda geçiş sırası ve denetimler

`identity-sync` ve kiracı uygulaması ayrı dağıtıldığında şu sırayı izleyin:

1. Geçişten önce kiracı sitesinde `Disabled` durumunda kalan eski silme kayıtlarını denetleyin: `bench --site <site> execute platform_core.identity.anonymization.inspect_disabled_deletions`. Çıktıda `stuck: true` olan kayıt varsa önce kullanıcı bağını inceleyin.
2. Önce `identity-sync` sürümünü yayına alın, sonra kiracı uygulamasını güncelleyin. Eski `identity-sync` HTTP 409 `AnonymizationPending` yanıtını tanımaz ve beş denemesini tüketir.
3. Geçişten sonra yavaş silme işlerini `/metrics` ve `GET /v1/dead-letters` uçlarından izleyin. `AnonymizationPending` kayıtları yeni olay ya da yeni istek gelene kadar `unknown` durumunda bekler (`deploy/runbooks/alerts.md`).
4. Press geçişinden sonra vazgeçme süresi son günü boş kalan açık kapanış kayıtlarını listeleyin: `bench --site <press-site> execute press_tr.press_identity.organization_closure.open_closures_without_deadline`. Liste doluysa Press Settings üzerindeki süreyi düzeltin ve `press_tr.patches.freeze_closure_deadlines.execute` adımını yeniden çalıştırın.

## Ön vekil sunucudaki vekilin arkasında

Bazı sunucularda 80 ve 443 portlarını başka bir vekil kullanır.
Örneğin alpha sunucusunda bu vekil başka siteleri yayınlar.
Bu durumda sertifikayı sunucudaki vekil alır.
Ön vekil kabı dışarıya port açmaz ve sertifika almaz.

Biçimi ortam dosyasındaki `ATONOTA_EDGE_MODE` satırı seçer.

| Değer | Ön vekil kabı nasıl bağlanır | Compose dosyası |
| --- | --- | --- |
| `public` | Kap 80 ve 443 portlarını kendisi açar. Satır yoksa değer budur | `compose/edge.yaml` |
| `loopback` | Kap yalnız `127.0.0.1` adresinde tek bir iç port dinler | `compose/edge.loopback.yaml` |

- İç portun numarası `ATONOTA_EDGE_PORT` satırındadır.
- Port sunucuda boş olmalıdır. Numarayı değiştirmeden önce sunucu sahibine sorun.
- 2019 portu reddedilir. Ön vekilin yönetim arayüzü bu portu kullanır.
- Bugün yalnız `environments/alpha.env` dosyası bu satırları taşır.

Alpha sunucusundaki vekil bir sunucu servisidir. Bu vekil kap değildir.
Bu bilgi 3 Aralık 2026 Perşembe günü ölçüldü. Kaynak AJA-6687 işidir.
Bu yüzden iki kabın ayrı bir Docker ağında buluştuğu bir biçim yoktur.

### Eski sürüm paketi

Bu değişiklikten önce üretilen paketlerde iç ön vekil dosyaları yoktur.
Bu dosyalar `compose/edge.loopback.yaml` ve `compose/Caddyfile.inner` dosyalarıdır.

- Eski paket yine öteki ortamlara taşınabilir. Geri dönüş de eski paketle yapılabilir.
- `release.py check-deploy` bu iki dosyayı yalnız bir koşulda ister.
- Koşul şudur: paketteki bir ortam dosyası `loopback` biçimini seçer.
- `bin/deploy` bu dosyaları yalnız pakette varsa gönderir.
- Eski paket `loopback` biçimindeki ortama gönderilmez. Örneğin eski paket alpha ortamına gitmez.
- Nedeni şudur: eski paketin `apply` betiği biçimi bilmez. Betik açık ön vekili geri koyardı.
- `bin/deploy` paketteki biçimi ortamın biçimiyle karşılaştırır. Biçimler farklıysa betik durur.
- Yeni paket bu iki dosyayı her zaman taşır. `release.py pack-deploy` bunu denetler.

### Neden Unix soket dosyası değil?

Plan önce iki vekilin bir Unix soket dosyasıyla konuşmasını ister.
Ön vekilin sürümü 2.10.2 sürümüdür. Bu sürüm soketten gelen adres başlığına güvenemez.

- Sürümde `trusted_proxies_unix` ayarı yoktur.
- Soket bağlantısının adresi olmaz. Bu yüzden hiçbir adres listesi bağlantıyı eşlemez.
- Denemede arkadaki servis hiçbir istemci adresi görmedi.

Bu yüzden planın yedek yolu kullanılır: `loopback` biçimi.
Yedek yolda sunucudaki her yerel süreç iç porta bağlanabilir.
Bu risk yalnız alpha için kabul edildi. Kayıt planın R-17 satırındadır.
`SocketLink` testi bu nedeni kayda geçirir. Sürüm ayarı öğrenirse test düşer.

### Ön vekil kabı

`loopback` biçiminde ön vekil `compose/Caddyfile.inner` dosyasını kullanır.

- Bu biçim sertifika almaz. Bu yüzden `/etc/atonota/edge.env` dosyası gerekmez.
- Sertifika e-postası yalnız `public` biçiminde istenir.

- Ön vekil adları düz HTTP ile ve yalnız iç portta karşılar.
- Ön vekil yalnız ortamın adlarını karşılar. Başka adla gelen istek 421 alır.
- Ön vekil `X-Forwarded-For` başlığına yalnız tek bir adresten gelirse güvenir.
- Ön vekil `X-Real-IP` ve `Forwarded` başlıklarını siler. Bu başlıklar giriş ürününe ve siteye ulaşmaz.

Güvenilen adresi `remote/apply` sunucudan okur.

- Adres, ön vekil ağının geçit adresidir. Sunucunun kendisi bu adresten bağlanır.
- Yanıt boşsa, bir aralıksa ya da iki adres taşıyorsa dağıtım durur. Örneğin `0.0.0.0/0` reddedilir.

### Giriş ürünü

Giriş ürünü vekil başlıklarına yalnız ortamın ön vekil ağından gelirse güvenir.
Ayarın adı `KC_PROXY_TRUSTED_ADDRESSES` adıdır. Giriş ürününün 26.8.2 sürümü bu ayarı destekler.

- Ön vekil kabının sabit adresi yoktur. Adresi kap açılırken Docker verir.
- Bu yüzden değer ön vekil ağının alt ağıdır. Bu ağın iki üyesi vardır: giriş ürünü ve ön vekil.
- `remote/apply` alt ağı sunucudan okur ve `release.env` dosyasına yazar.
- Alt ağ genişse dağıtım sürüm başlamadan durur.

### Sunucudaki vekil için ek dosya

Ek dosyanın şablonu `host/edge-proxy.caddy.template` dosyasıdır.
Dosya yalnız ortamın adlarını taşır. Her ad isteği yalnız iç bağlantıya iletir.
Her blok `X-Forwarded-For` başlığını kendisi yazar. Böylece istemcinin yazdığı değer geçmez.

Dağıtım sunucudaki vekile dokunmaz ve bu dosyayı sunucuya yazmaz.
Dosyayı sunucuya yalnız sunucu sahibi koyar.

1. Dosyayı şu komutla üretin: `python3 deploy/release.py host-proxy alpha`.
2. Dosyayı sunucudaki vekilin ayarına elle ekleyin. Dosyanın sahibi root olur.
3. Sunucudaki dosyanın özetini komutun çıktısının özetiyle karşılaştırın.
4. Önce `caddy validate` komutunu koşun.
5. Denetim geçerse vekili yeniden yükleyin. Vekili yeniden başlatmayın.

Bir test dosyayı `caddy adapt` çıktısından okur ve izin listesiyle denetler.
Test beşinci bir adı, genel ayar bloğunu, `import` satırını, `tls` satırını ve başka hedefi reddeder.

### Biçim değişikliği

Ön vekil bütün sunucu için tek projedir.
Çalışan ön vekilin biçimi yeni sürümün biçiminden farklıysa `remote/apply` durur.
Bu durumda kararı bir kişi verir.

İlk dağıtım `edge/mode.claim` adlı bir sahiplik dosyası yazar.

- Dosya ön vekilin biçimini taşır. `loopback` biçiminde ortamın adını da taşır.
- Örnek içerik şudur: `loopback alpha`.
- Kabuk dosyayı `noclobber` ayarıyla açar. Aynı anda başlayan iki dağıtımdan yalnız biri dosyayı yazar.
- Öteki dağıtım sunucuda hiçbir şeyi değiştirmeden durur.
- Biçimi değiştirmek için dosyayı bir kişi siler.
`loopback` biçiminde aynı sunucuda tek ortam çalışır.

İkinci bir ortam aynı sunucuya `loopback` biçiminde gelebilir.
Bu durumda `remote/apply` servislere dokunmadan önce durur.
Betik ortak site klasörüne de dosya yazmaz.
Nedeni şudur: her ortamın ön vekil ağı ayrıdır. Bu yüzden iki ayrı geçit adresi çıkar.
Ön vekil yalnız tek bir adrese güvenir.

### Testler

Testler `tests/test_edge_behind_host_proxy.py` dosyasındadır.
Sürümün iç uç dosyalarını taşıdığını `tests/test_edge_release_files.py` sınar.
`TwoProxies` sınıfı iki vekili ve arkadaki servisi açar. Sınıf sahte adres başlığı yollar.
Arkadaki servis sahte adresi görürse test düşer.
Bu testler `caddy` ve `wget` programlarını ya da kap aracını ister. CI'da biri yoksa test düşer.

## Klasörler

| Klasör | İçerik |
| --- | --- |
| `jenkins/` | Üç Jenkins hattı. Botun komut listesi, şeması ve neden listesi de buradadır |
| `bin/` | Jenkins'in koştuğu betikler |
| `remote/` | Sunucuda çalışan betikler |
| `compose/` | Bir ortamın servisleri ve ön vekil |
| `images/` | Üretim imajlarının derleme dosyaları |
| `environments/` | Dört ortamın sır içermeyen ayarı |
| `press/` | Press'in kuracağı uygulama paketlerini üreten betik. Betik `platform_core` ve `tr_localization` uygulamalarını paketler |
| `parity/` | Canlıya eş yerel ortam. Ayrıntı `parity/README.md` dosyasındadır |
| `settings/` | Sunucudaki sır dosyalarının anahtar listeleri. Değer yoktur |
| `tests/` | Paket kuralı, sunucu betiği ve Jenkins tarafı testleri |

## Testler

Testleri depo kökünde şu komutla çalıştırın:

```sh
python3 -I -m unittest discover -s deploy/tests
```

Sunucu betiği testleri yalnız Linux'ta koşar. macOS'ta bu testler atlanır. GitHub'daki PR kapısı Linux'ta koşar.

Betikleri `shellcheck` ile denetleyin:

```sh
shellcheck -x -P deploy/bin:deploy/remote deploy/bin/* deploy/remote/*
```

## Kurallar

- Depoya sır yazmayın. Sırlar sunucuda `/etc/atonota/<ortam>/` klasöründe durur.
- Kod yeni bir üretim ayarı okursa ayarı `settings/` listesine ekleyin. Liste eksikse `tests/test_settings.py` düşer.
- `atonota_verification_secret` sırrını doğrulama sağlayıcısı verir. DevOps sorumlusu sırrı kiracı sitesinin `site_config.json` dosyasına yazar.
- Sunucuda bir ayar eksikse `remote/apply` hiçbir şeyi değiştirmeden durur ve eksik anahtarı yazar.
- İmajı etiketle değil, özetle çağırın.
- Taşımada kodu yeniden derlemeyin.
- Veritabanı değişikliğini "genişlet, sonra daralt" kuralıyla yazın.
- Depoya zamanlanmış iş eklemeyin. Geliştirme Mac'inde zamanlanmış iş kurulmaz.
- Frappe zamanlayıcısı ve düzenli yedek sunucularda açıktır (D-16, 26 Kasım 2026). İkisini DevOps sorumlusu sunucuda kurar.
- Weblate kendi iç bakım işlerini sunucuda zamanlayabilir (D-18, 27 Aralık 2026). Depoya gönderim elle başlar.
- Her ortam kendi SSH anahtarını ve kendi sunucu kullanıcısını kullanır. Kullanıcı `deploy-<ortam>` adını taşır.
- Uzak komutu `bin/lib.sh` içindeki `remote` işleviyle çalıştırın. İşlev her sözcüğü tırnaklar.
- Otomatik geri dönüşe başarısız paketin kimliğini verin: `--failed <paket kimliği>`. Sağlıklı paket geri alınmaz.
- Paket kendi commit'inin dağıtım dosyalarını taşır. Derleme işi `release.py pack-deploy` komutunu çalıştırır. `bin/deploy` sunucuya yalnız bu kopyayı gönderir.
- Yarım kalan taşımada aynı paketi yeniden taşımayın. Taşımayı elle bitirin ve `resume` eylemini kullanın. Ya da `rollback-restore` seçin.

## Kiracı sunucusunun dış bağlantıları

Kiracı uygulaması yalnız izin verilen adreslere bağlanır. Kural, uygulama başlamadan yüklenir.
Kural yüklenemezse uygulama başlamaz.

- Uygulama kimlik adresini mevcut site ayarından alır.
- Uygulama kimlik servisine TCP 443 kapısından bağlanır.
- E-posta için `TENANT_EGRESS_SMTP_HOST` ve `TENANT_EGRESS_SMTP_PORT` alanlarını doldurun.
- İki alan da boşsa e-posta çıkışı kapalı kalır.
- MariaDB, Redis ve açık olan PDF aracı için iç bağlantılar korunur.
- Uygulama, adresleri çözmek için iç DNS hizmetini kullanır.

Kural, başlangıçta bulunan IPv4 adreslerine ve bağlantı kapılarına izin verir.
Aynı IP adresini ve bağlantı kapısını kullanan iki alan adı aynı izni alır.
Adres değişirse kiracı uygulaması kaplarını yeniden başlatın.
PDF aracını sonradan açarsanız web ve kuyruk kaplarını yeniden başlatın.
Kimlik izni site ayarına güvenir. Site ayarına yazma yetkisi olan kişi bu izni değiştirebilir.
E-posta ayarı dosyada değişirse kiracı uygulaması kaplarını yeniden oluşturun.

### Çıkış vekili

Vekil, kiracı adına dışarıya bağlanan ara sunucudur. Kapsayıcının adı `tenant-egress-proxy` olur.
Kiracı uygulaması HTTP ve HTTPS isteklerini bu vekile gönderir.
Vekil her istekte izin listesini yeniden okur. Vekil adı da her bağlantıda yeniden çözer.
Bu yüzden izinli bir hizmetin adresi değişirse bağlantı yine kurulur.

İzin listesi üç kaynaktan oluşur:

1. `tenant.env` dosyasındaki `TENANT_EGRESS_PROXY_ALLOW` alanı. Örneğin `api.ornek.test api.ornek.test:8443` yazın.
2. Kiracı kuralının site ayarından topladığı adresler.
3. Her sitenin `egress_webhook_urls` ayarındaki müşteri webhook adresleri. Bu ayar bir liste olur.

Müşteri webhook'ları da vekilden geçer. Uygulama vekilin adresini `TENANT_EGRESS_PROXY` değerinden okur.
Webhook adresi izin listesinde yoksa bildirim gitmez. Müşteri adres ekleyince `egress_webhook_urls` ayarını da yazın.
Şu istekler de aynı izin listesine bağlıdır:

- Frappe'nin kendi webhook kaydı ve otomasyonun webhook adımı
- Slack bildirimleri
- uzaktan alınan resimler
- ölçüm istekleri

Bu hizmetlerin adreslerini `TENANT_EGRESS_PROXY_ALLOW` alanına yazın.
Bu alan değişince `tenant-egress-proxy` kabını yeniden oluşturun. `egress_webhook_urls` ayarı hemen geçerli olur.
Resim adresi ve otomasyon adresi başka bir ada yönlenebilir. O adı da listeye yazın.

Vekil özel ağ adreslerini her zaman reddeder. Meta veri adreslerini de her zaman reddeder. Örneğin `169.254.169.254` reddedilir.
İzinli bir ad özel adrese çözülürse vekil isteği yine reddeder.
Ayar hatalıysa vekil isteği reddeder.
İç hizmetler vekile uğramaz. Bu hizmetler `NO_PROXY` listesindedir.
Başka bir iç ad vekile uğramayacaksa bu adı `stack.yaml` içindeki `NO_PROXY` listesine ekleyin.
Vekilin kendi adresi değişirse kiracı uygulaması kaplarını yeniden başlatın.

Yerel üretim benzeri ortamda testten önce yeni kiracı imajını hazırlayın.
İmajı yerelde sabitlemek için `python3 -I deploy/parity/parity.py build --pin` komutunu kullanın.
