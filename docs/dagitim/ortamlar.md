# Canlı ortamlar ve dağıtım hattı

Ürün adı `PRODUCT_NAME` ayarından gelir. Alan adı `BRAND_DOMAIN` ayarından gelir.
İki değer [ortak marka dosyasında](../../brand.env) tutulur.
Bu belgedeki `<PRODUCT_NAME>` ve `<BRAND_DOMAIN>` alanlarını bu değerlerle doldurun.

Bu belge ürünün Hetzner sunucularına nasıl çıkacağını anlatır. Belge 23 Kasım 2026 Pazartesi günü yazıldı.

Kod `deploy/` klasöründedir. Bu belge o kodun tasarımıdır.

Belge yalnız tasarımdır. Tasarımdaki dört ortamın hiçbiri kurulmadı. Hiçbir dağıtım yapılmadı.

Bugün dört Press sunucusu ve ayrı bir Jenkins makinesi vardır. Hiçbiri tasarımdaki ortam sunucusu değildir. Ayrıntı ["Bugünkü durum" bölümündedir](#bugünkü-durum).

## Proje sahibinin kararları

Proje sahibi şu kararları 23 Kasım 2026 Pazartesi günü verdi:

1. Önce MVP biter. Sonra ürün Hetzner sunucusunda canlıya çıkar.
2. Dağıtım hattı Jenkins ile kurulur.
3. GitHub Actions yalnız pull request test kapısı olarak kalır.
4. Ana dal güncellenince alpha ortamı kendiliğinden güncellenir.
5. Sonraki ortamlara geçiş Jenkins'te elle basılan düğmeyle olur. Sıra alpha, beta, rc ve prod şeklindedir.
6. alpha, beta ve rc birer alt alan adıdır. Prod ana alan adındadır: `<BRAND_DOMAIN>`.
7. Giriş adresi prod'da `login.<IDENTITY_DOMAIN>` olur. Giriş ürünü Keycloak üzerinde çalışır. Ürünün görünen adı `PRODUCT_NAME` ayarından gelir. Bu adres proje kaydındaki O-78 kararıdır.

Güncel giriş adresi `pass.` ile başlar. Bu kural AJA-6687 kararının 4. bölümünde yer alır.

## Bugünkü durum

Bu bölüm iki kaynağa dayanır. Kaynak iş AJA-5842 kaydıdır.

1. Proje sahibi durumu 2 Aralık 2026 Çarşamba günü bildirdi.
2. Orkestratör aynı akşam sunucu envanterini çıkardı. Orkestratör sunuculara yalnız okumak için bağlandı. Hiçbir şeyi değiştirmedi.

Bu bölüm o günkü durumu yazar. Durum değişince bu bölümü güncelleyin.

Proje sahibi şunu bildirdi:

- Kurulu bir ortam yoktur. alpha, beta, rc ve prod ortamları kurulmadı.
- Yalnız MVP testleri için bir sunucu satın alındı.
- Press elle kuruldu.
- Jenkins kuruldu. Jenkins'te bir deneme işi başarıyla koştu.
- Jenkins ajanında Java 21, git ve ssh vardır.
- Press, Jenkins ve GitHub birbirine bağlanmadı.
- Jenkins'te ürünün derleme ve dağıtım işleri kurulmadı. Jenkins'te ürün işi yoktur.
- Gerçek prod sunucuları Press'e sonra eklenecek.

Bu bildirimin bazı maddeleri sonradan değişti. Güncel bilgi ["3 Aralık 2026 güncellemesi" bölümündedir](#3-aralık-2026-güncellemesi).

Envanter iki grup makine gösterdi.

Birinci grup dört Press sunucusudur. Sunucular canlı Press benchlerini taşır.

| Sunucu | Rolü | Üzerinde ne çalışır |
| --- | --- | --- |
| `press-app` | Press uygulama sunucusu | 7 Press bench kapsayıcısı |
| `press-db` | Press veritabanı sunucusu | MariaDB. Bu sunucuda Docker yoktur |
| `press-panel` | Press paneli | Press paneli, MariaDB, Redis ve Supervisor |
| `press-proxy` | Press ön vekili | nginx, Redis ve `metaframer-headless-api` kapsayıcısı |

İkinci grup tek makinedir. Makinenin adı `b3d` olur.

| Makine | Rolü | Üzerinde ne çalışır |
| --- | --- | --- |
| `b3d` | Jenkins ve MVP testleri | Docker kapsayıcısında Jenkins |

Envanter şunu da gösterdi:

- Elle kurulan Press tek sunucuda değildir. Press dört Press sunucusuna dağılmıştır.
- Jenkins dört Press sunucusunun hiçbirinde yoktur. Jenkins `b3d` makinesindedir.

Bu belge sunucu adresini, parolayı ve anahtarı yazmaz. Envanterin tamamı AJA-5842 kaydındadır.

### 3 Aralık 2026 güncellemesi

Orkestratör 3 Aralık 2026 Perşembe günü yeni bir rapor yazdı. Rapor dört bilgiyi düzeltti. Kaynak iş AJA-6679 kaydıdır.

1. Press'te gerçek müşteri yoktur. 16 etkin site deneme sitesidir.
2. Hetzner hesabında dört Press sunucusu ve `b3d` vardır. Hesapta başka sunucu yoktur.
3. Bugün Jenkins'te dört iş tanımlıdır. Derleme ajanı Jenkins'e bağlıdır. Dağıtım anahtarları Jenkins'e eklenmedi.
4. Bakım ve güvenlik işlerini orkestratör yapar.

Bu dört bilgi, aşağıdaki kararlara da işlendi.

Bu depoda pull request denetimleri GitHub'da koşar. Bu denetimler bildirimin konusu değildir.

Bu belgenin öteki bölümleri hedef tasarımı anlatır. O bölümlerdeki sunucular ve ortamlar henüz yoktur.

Bugünkü durum tasarımdan iki yerde ayrılır. İki farkın kararı aşağıdadır.

### Fark 1: Press elle kuruldu ve dört sunucuya dağıldı

Tasarımda Press'in yeri ortamın Compose projesidir. Press yalnız `ATONOTA_PRESS_ENABLED=1` olan ortamda açılır.

Bu anahtar bugün dört ortamda da 0 değerindedir (E-2). Bu yüzden bir ortam kurulsa bile Press kendiliğinden açılmaz.

Press açılınca sürüm paketindeki `atonota-press` imajından açılır.

Bugünkü Press ise elle kuruldu. Bu kurulum sürüm paketinden gelmedi. Kurulum dört sunucuya dağılmıştır.

Kararı envantere göre yeniden denetledim. Kararım şudur:

1. Elle kurulan Press olduğu gibi kalır. Takım bu dört sunucuya dokunmaz.
2. Elle kurulan Press hiçbir ortam sayılmaz. Bugün kurulu ortam yoktur. Proje sahibinin kararına göre rc ve prod ileride bu kurulumda çalışır. Ayrıntı ["Makine yerleşimi" bölümündedir](#makine-yerleşimi).
3. Elle kurulan Press, Compose projesine taşınmaz.
4. Hedef tasarım değişmez. Bir ortamda Press açılırsa Press sürüm paketindeki imajdan açılır.
5. Press'te gerçek müşteri yoktur. 16 etkin site deneme sitesidir. Veri yeni ortama taşınmaz.
6. Dört Press sunucusu MVP test sunucusu değildir. MVP testleri `b3d` makinesinde koşar. Takım bu kurulumu MVP testinde ancak proje sahibi onaylarsa kullanır.
7. Onay gelene kadar takım bu kurulumda veri yazan deneme yapmaz.
8. Elle kurulan Press'teki bir deneme, hattın sağlık kaydı yerine geçmez. Taşıma denetimi yalnız hattın yazdığı sağlık kaydını kabul eder.

Gerekçe şudur:

- Elle kurulum yinelenemez. Kurulumun adımları ve sürümü depoda yazılı değildir.
- Sürüm paketi imajı özetiyle çağırır. Elle kurulumun özeti yoktur. Bu yüzden elle kurulum bir sonraki ortama taşınamaz.
- Compose içindeki Press henüz tam değildir. Yedek, geri yükleme ve `migrate` adımları artık Press sitesini kapsar (CC-P176, CC-P181). Ama imaj sunucuda denenmedi (E-2).
- Bu yüzden bugün taşınacak hazır bir hedef yoktur.
- Dört sunucu uzun süredir çalışır ve 7 bench taşır. Bu sunucular yalnız MVP için yeni alınmış görünmez.
- Siteler deneme sitesidir, ama çalışır durumdadır. Bu yüzden takım onay olmadan veri yazmaz.
- Taşıma çalışan sunuculara dokunmayı gerektirir. Benchlerdeki işler bu sırada dururdu.

Önceki kararda iki madde vardı. Bu iki madde envanterle çelişti ve değişti:

- Eski karar "veri deneme verisidir" diyordu. Envanter bu bilgiyi doğrulayamadı. Orkestratör bilgiyi 3 Aralık 2026 Perşembe günü doğruladı. 5. madde bugünkü bilgiyi yazar.
- Eski karar "takım bu kurulumu MVP testlerinde kullanır" diyordu. Yeni 6. ve 7. madde bunun yerine geçer.

Bir madde de proje sahibinin kararıyla çelişti ve kalktı. Madde "elle kurulan Press'e gerçek prod sunucusu eklenmez" diyordu. Proje sahibi 2 Aralık 2026 Çarşamba gecesi rc ve prod'un bu kurulumda çalışacağını söyledi.

Bir kural değişmez. Press imajının sunucuda ve amd64'te denenmesi yine gerekir (E-2). Elle kurulumdaki deneme bu denemenin yerini tutmaz.

### Fark 2: bugünkü sunucular tasarımdaki sunucular değil

Tasarım önce dört boş sunucu sayıyordu. Bugün boş sunucu yoktur. Bu varsayım kalktı.

Bugün de dört sunucu vardır. Ama bu dört sunucu tasarımdaki dört sunucu değildir. Örneğin tasarımda ayrı bir veritabanı sunucusu yoktur. Bugünkü dört sunucu yalnız elle kurulan Press'i taşır.

Proje sahibi yerleşimi HZ-42 kararıyla belirledi. Ayrıntı ["Makine yerleşimi" bölümündedir](#makine-yerleşimi).

Bugün iki grup makine vardır:

- `b3d` makinesi Jenkins'i taşır.
- Dört Press sunucusu elle kurulan Press'i taşır.

Karar şudur:

1. Bugünkü dört sunucu tasarımdaki sunuculardan hiçbiri sayılmaz. Bu sunucular tasarımdaki adları almaz.
2. ci, alpha ve beta `b3d` makinesinde çalışır.
3. rc ve prod mevcut Press sunucusunda çalışır. İki ortam yalnız alt alan adıyla ayrılır.
4. Bu yerleşim bugün yalnız karardır. Hiçbir ortam kurulmadı. Proje sahibinin 1. kararı budur: önce MVP biter, sonra ürün canlıya çıkar.
5. İlk ortam kurulmadan önce DevOps sorumlusu ortamın makinesini hazırlar. İlk ortam alpha ortamıdır.
6. Jenkins, rc ve prod'un sunucusunda çalışmaz. Jenkins makinesini alpha ve beta ile paylaşır.
7. Yerleşim değişirse karar bu belgeye yazılır. Örneğin proje sahibi rc ortamını ayrı bir sunucuya taşıyabilir.

Gerekçe şudur:

- Dağıtım kullanıcıları sunucuda root yetkisine denktir. Ayrıntı ["Sırlar" bölümündedir](#sırlar).
- rc ve prod aynı sunucudadır. Bu yüzden rc onayını da prod onaylayıcıları verir. Ayrıntı ["Anahtar kuralı" bölümündedir](#anahtar-kuralı).
- Derleme `b3d` makinesinde koşar. Derleme rc ve prod'un kaynağını tüketmez.
- Derleme, alpha ve beta aynı makinenin kaynağını paylaşır. alpha ve beta deneme ortamıdır. Bu yüzden paylaşım kabul edilir.
- Bugünkü Press sunucuları çalışan benchleri taşır. rc ve prod'un bu sunuculardaki açık konuları ["Açık konular" bölümündedir](#açık-konular).

Önceki karar "Press ve Jenkins bugün aynı sunucudadır" diyordu. Envanter bunu doğrulamadı. Jenkins dört Press sunucusunun hiçbirinde yoktur. Jenkins `b3d` makinesindedir.

### Jenkins işleri betiği nereden okur

Bugün Jenkins'te dört iş tanımlıdır. Derleme ajanı Jenkins'e bağlıdır. Dağıtım anahtarları Jenkins'e eklenmedi. Bu yüzden işler henüz dağıtım yapamaz.

Kural şudur:

1. Jenkins işleri hat dosyasını doğrudan `atonota/corecore` deposundan okur. Hat dosyaları `deploy/jenkins/` klasöründedir.
2. Dağıtım betikleri de aynı depodan gelir. Betikler `deploy/` klasöründedir.
3. Hiçbir Jenkins işi başka bir depodaki kopyayı okumaz. Örneğin eski geliştirme deposundaki kopya kullanılmaz.
5. Jenkins işlerini açan işin kabul ölçütü bu kuralı taşır (AJA-1048).
6. Orkestratör dört işin depo adresini okur. Eski bir depo adı varsa orkestratör adı düzeltir (AJA-4566).

Jenkins'i GitHub'a ve sunuculara DevOps sorumlusu bağlar. Adımlar devir notundadır.

### Bilinmeyenler

Bildirim ve envanter şu ayrıntıları vermedi. Bu belge bu ayrıntıları uydurmaz.

| Konu | Durum |
| --- | --- |
| `b3d` makinesinin belleği ve çekirdeği "İşçi ve kuyruk önerisi" bölümündeki sunucuya uyar mı | Makinede 48 çekirdek ve 125 GiB bellek vardır. Hesapta başka sunucu yoktur. Önerinin bu makineye uyduğu ölçülmedi |
| Elle kurulan Press'in sürümü | bilinmiyor |
| Elle kurulan Press'te `press_tr` ve `oidc_verify` uygulamaları | bilinmiyor |
| `metaframer-headless-api` kapsayıcısının görevi ve sahibi | bilinmiyor |
| Sunucularda `deploy/host/hardening.yml` çalıştı mı | bilinmiyor |
| GHCR hesabı ve imaj yükleme yetkisi | bilinmiyor |
| Bugünkü sunucular MVP sonrasında ne olacak | bilinmiyor. Sunucular kalabilir, kapanabilir ya da tasarıma göre yeniden kurulabilir |
| Gerçek prod sunucuları Press'e nasıl eklenecek | bilinmiyor. Aşağıdaki nota bakın |

Envanter sunucuların bakım ve güvenlik durumunu da çıkardı. Bu bulgular bu belgeye yazılmaz. Bulgular iş kaydındadır. Bakım ve güvenlik işlerini orkestratör yapar. Bazı işler proje sahibinin onayını bekler. Örneğin güvenlik duvarı değişikliği onay bekler.

Son satır için bir not gerekir. Proje sahibi "gerçek prod sunucuları Press'e sonra eklenecek" dedi.

Tasarımda ise MVP'de Press sunucu kurmaz (E-1). Tasarımda rc ve prod ortamlarında Press açılmaz (E-2).

Bu iki bilgi henüz birleştirilmedi. Sunucu ekleme akışı MVP sonrası ayrı bir işte tasarlanır. Bu belge o tasarımı içermez.

DevOps sorumlusu bilinmeyen satırları doğrular. Sonra sonucu bu tabloya yazar.

## Sözlük

Bu belgede şu kelimeler geçer:

- **Ortam**, ürünün ayrı çalışan bir kopyasıdır. Her ortamın kendi verisi ve kendi sırları vardır.
- **Sürüm paketi**, bir kez derlenen kod paketidir. Paket konteyner imajlarından ve arayüz dosyalarından oluşur.
- **İmaj özeti**, imajın içeriğinden hesaplanan değişmez koddur. Örneğin `sha256:4c6e...` bir özettir.
- **Taşıma**, aynı sürüm paketini bir sonraki ortama koymaktır. Taşımada kod yeniden derlenmez.
- **Geri dönüş**, bir ortamı önceki sürüm paketine döndürmektir.
- **Sağlık denetimi**, ortamın çalıştığını dışarıdan sınayan denetimdir.
- **Ön vekil**, sunucunun internete açık tek kapısıdır. Bu projede ön vekil Caddy'dir.

## Dört ortam

| Ortam | Amacı | Kim kullanır | Nasıl güncellenir |
| --- | --- | --- | --- |
| alpha | Ana daldaki son kodu denemek | Geliştirme ekibi | Ana dal güncellenince kendiliğinden |
| beta | Ürün ekibinin iç denemesi | Ürün sahibi ve test ekibi | Jenkins'te "Move to beta" düğmesiyle |
| rc | Prod'un aynısında son kabul denemesi | Test ekibi ve DevOps sorumlusu | Jenkins'te "Move to rc" düğmesiyle |
| prod | Müşteriye açılacak canlı ortam. Bugün yalnız deneme verisi girer | Ürün sahibi ve test ekibi | Jenkins'te "Move to prod" düğmesiyle |

Her ortamın kuralları `deploy/environments/` klasöründedir. Bu dosyalarda sır yoktur.

rc ve prod ortamları daha sıkıdır:

- Sürüm paketinde her parça bulunmalıdır. Örneğin Press imajı eksikse rc dağıtımı reddeder. Press imajı pakette olsa da rc ve prod'da Press açılmaz (E-2).
- Yedeğin sunucu dışına kopyası başarılı olmalıdır. Kopya başarısızsa dağıtım başlamaz.
- Hata olursa veritabanı kendiliğinden geri yüklenmez. Bu kararı DevOps sorumlusu verir.

alpha ortamında hata olursa hat yedeği kendiliğinden geri yükler. alpha verisi deneme verisidir.

Proje sahibi 26 Kasım 2026 Perşembe günü şu kararları verdi:

- Gerçek müşteri verisi için karar yoktur. Bu yüzden prod ortamına yalnız deneme verisi girer.
- IPv6 ağ ayarı önce deneme sunucusunda yapılır. Sonuç doğrulanınca prod ortamına uygulanır (AJA-507).
  - Çözüm planı [IPv6 istemci adresi belgesindedir](ipv6-istemci-adresi.md). Plandaki canlı adımlar proje sahibinin onayını bekler.
- Frappe zamanlayıcısı ve düzenli yedek sunucularda açılır. Bu onay yalnız sunucular içindir. Geliştirme Mac'inde zamanlanmış iş kurulmaz.

## Alan adı haritası

Kararım şudur: her ortamın bir temel adı vardır. Öteki adlar bu temel adın önüne eklenir.

| Ad | alpha | beta | rc | prod |
| --- | --- | --- | --- | --- |
| Makine | `b3d` | `b3d` | Mevcut Press sunucusu | Mevcut Press sunucusu |
| Temel ad | `alpha.<BRAND_DOMAIN>` | `beta.<BRAND_DOMAIN>` | `rc.<BRAND_DOMAIN>` | `<BRAND_DOMAIN>` |
| Kimlik temel adı | `alpha.<IDENTITY_DOMAIN>` | `beta.<IDENTITY_DOMAIN>` | `rc.<IDENTITY_DOMAIN>` | `<IDENTITY_DOMAIN>` |
| Giriş ürünü (Keycloak) | `pass.alpha.<IDENTITY_DOMAIN>` | `pass.beta.<IDENTITY_DOMAIN>` | `pass.rc.<IDENTITY_DOMAIN>` | `pass.<IDENTITY_DOMAIN>` |
| Kimlik geçidi | `api.alpha.<IDENTITY_DOMAIN>` | `api.beta.<IDENTITY_DOMAIN>` | `api.rc.<IDENTITY_DOMAIN>` | `api.<IDENTITY_DOMAIN>` |
| Press | `press.alpha.<BRAND_DOMAIN>` | `press.beta.<BRAND_DOMAIN>` | `press.rc.<BRAND_DOMAIN>` | `press.<BRAND_DOMAIN>` |
| Kiracı bölgesi | `*.app.alpha.<BRAND_DOMAIN>` | `*.app.beta.<BRAND_DOMAIN>` | `*.app.rc.<BRAND_DOMAIN>` | `*.app.<BRAND_DOMAIN>` |
| İlk kiracı | `demo.app.alpha.<BRAND_DOMAIN>` | `demo.app.beta.<BRAND_DOMAIN>` | `demo.app.rc.<BRAND_DOMAIN>` | `demo.app.<BRAND_DOMAIN>` |
| Panel | `https://<kiracı>/panel` | aynı | aynı | aynı |

Jenkins için ayrıca `ci.<BRAND_DOMAIN>` adı açılır. Bu ad yalnız GitHub bildirimini alır.

rc ve prod aynı sunucudadır (HZ-42). İki ortam yalnız bu tablodaki alt alan adlarıyla ayrılır. Bu, HZ-15 maddesidir. Tablo yeni alan adı eklemez.

### Gerekçe

1. Her ortamda adların biçimi aynıdır. Ortam dosyası yalnız temel adı değiştirir.
2. Kimlik ürününün kendi alan adı vardır. Alan adı `brand.env` dosyasındaki `IDENTITY_DOMAIN` ayarından gelir. Giriş adresi `pass.<kimlik tabanı>` biçimindedir. Geçit adresi `api.<kimlik tabanı>` biçimindedir. Kimlik tabanı prod'da `<IDENTITY_DOMAIN>` olur. Öteki ortamlarda `<ortam>.<IDENTITY_DOMAIN>` olur. Eski adresler için yönlendirme gerekmez. Ürün canlıda değildir (AJA-6687, bölüm 4).
   - Kimlik geçidi bugün her yola 404 verir. Bir yol hizmeti hazır olunca tek tek açılır. Nedeni proje kaydına yazılır.
   - Keycloak'ın kendi uçları giriş adresinde kalır. Keycloak yönetim konsolu hiçbir açık adreste yoktur.
3. Kiracı adları karar sitesindeki K-2 biçimini korur. K-2'de kiracılar `<kiracı>.app.<marka>` biçimindedir.
4. Panel her kiracının kendi adresinde `/panel` yolundadır. Ayrı bir `panel.` adı açılmaz. Nedeni şudur: panel Frappe çerezini ve CSRF belirtecini aynı kökten okur (SZ-7). CSRF belirteci, sahte istekleri engelleyen tek kullanımlık koddur.
5. `press.` adı DNS'te geneldir. Kenar vekil bu adı yalnız Tailscale ağına tam açar. Müşteri yalnız hesap silme akışının yollarına ve hesap kurtarma isteğine ulaşır. Öteki her istek 404 alır. Yol listesi O-55 kararındadır. Bu kural G-6, G-13 ve G-119 ile uyumludur.
6. Prod temel adı `<BRAND_DOMAIN>` ürünün ve teknik web sitesinin adresidir. Bu adreste yedi ön sayfa açılır (G-180).
   - Ön sayfalar henüz yok. Bu yüzden temel ad şimdilik ilk kiracının paneline yönlendirir.
   - Ön sayfalar çalışınca bu yönlendirme kalkar.
   - alpha, beta ve rc ortamlarında ön sayfalar o ortamın temel adında açılır.
   - Müşteriye dönük tanıtım sitesi ayrı bir adrestedir (G-181). O site MVP işi değildir.

Bir kural daha geçerlidir. Hiçbir servis `Domain=<BRAND_DOMAIN>` ya da `Domain=<IDENTITY_DOMAIN>` çerezi yazmaz. Yazarsa prod çerezi alpha'ya da gider. Frappe ve Keycloak çerezleri yalnız kendi adlarında geçerlidir.

## Hetzner yerleşimi

Proje sahibi yerleşimi 2 Aralık 2026 Çarşamba günü onayladı. Bu, HZ-42 kararıdır. Ayrıntı ["Makine yerleşimi" bölümündedir](#makine-yerleşimi).

Tasarım önce dört boş sunucu sayıyordu. Bu varsayım kalktı. rc ve prod için ayrı sunucu da yoktur. Yerleşim şudur:

| Sunucu adı | İçinde ne var | Neden |
| --- | --- | --- |
| `b3d` | Jenkins ve derleme ajanı | Jenkins zaten bu makinededir |
| `b3d` | alpha ve beta | İki deneme ortamı Jenkins'in makinesini paylaşır. Makinede çok boş yer vardır |
| Mevcut Press sunucusu | rc ve prod | Proje sahibinin kararıdır. İki ortam yalnız alt alan adıyla ayrılır |

Press sunucusunun Tailscale adı belirlenmedi. Ortam dosyalarında bugün `atonota-press` yer tutucusu vardır.

Sunucu tipini DevOps sorumlusu ölçümle seçer. Proje kaydında üretim işçi sayısı henüz ölçülmedi.

### İşçi ve kuyruk önerisi

**G-50 önerisi doğrulanmadı.** Bildirilen sunucuda 128 GB bellek ve AMD EPYC işlemci vardır.
Çekirdek sayısı bilinmiyor. Sunucuda yük ölçümü yapılmadı.
Bu öneri yalnız bildirilen 128 GB sunucu içindir.
Başka sunucuların belleği ve çekirdek sayısı ayrıca doğrulanmalıdır.

Kararın kaynağı AJA-1055 görevidir. Karar 26 Kasım 2026 Perşembe günü verildi.
Sunucularda zamanlayıcı ve düzenli yedek açık kabul edilir.
Bu görev sunucudaki çalışma durumunu doğrulamaz.
prod ortamına yalnız deneme verisi girer. Öneri gerçek müşteri yükünü kapsamaz.

İşçi, isteği veya arka plandaki işi çalıştıran süreçtir.
Kuyruk, çalıştırılmayı bekleyen işleri tutar.
Gunicorn, web isteklerini işçilere dağıtan programdır.

Bellek hesabı şu varsayımları kullanır:

1. Diğer servisler ve güvenlik payı için 64 GB ayrılır.
   Veritabanı, Redis, Keycloak ve işletim sistemi bu payı kullanır.
   Diğer süreçler ve varsa derleme işleri de bu paya dahildir.
2. Kalan 64 GB, en çok dört ortama bölünür.
   Ortam başına hesap `(128 - 64) / 4 = 16 GB` olur.
   Bu bölme, dört ortamın aynı sunucuda bulunduğu varsayımına karşı pay bırakır.
   Bölme, yukarıdaki sunucu yerleşimini değiştirmez.
   Daha az ortam varsa kalan pay kendiliğinden başka ortama aktarılmaz.
3. `tenant-scheduler` için 1 GB ayrılır. Bu pay doğrulanmadı.
   Bu servis, zamanı gelen Frappe işlerini kuyruğa gönderir.
4. Yedek işi için 3 GB ayrılır. Bu pay doğrulanmadı.
   Her ortamda eşzamanlı tek yedek işi varsayılır.
   Dört ortam aynı anda yedek alabilir.
   Yedeğin sıkıştırma ve aktarım işlemleri de bu paya dahildir.
5. İşçilere kalan bellek `16 - 1 - 3 = 12 GB` olur.
   Zamanlayıcı ve yedek payı, diğer servislerin 64 GB payından ayrıdır.
   Aynı pay iki kez sayılmaz.
6. Her web işçisi için 1 GB varsayılır.
   Her kuyruk süreci için 2 GB varsayılır.
   Kuyruk varsayımı üst süreci ve çalışan işi birlikte kapsar.
   Bu değerler ölçüm sonucu değildir.

| Ortam başına ayrılan pay | Bellek hesabı | Bellekten çıkan üst sınır |
| --- | --- | --- |
| Kiracı web işçileri için 4 GB | `4 / 1 = 4` | 4 işçi |
| Press web işçileri için 2 GB | `2 / 1 = 2` | 2 işçi |
| Üç kuyruk servisi için toplam 6 GB | `6 / 2 = 3` | Toplam 3 süreç |

`C_t`, kiracı web işçilerine ayrılan çekirdek payıdır.
`C_p`, Press web işçilerine ayrılan çekirdek payıdır.
`C_q`, üç kuyruk servisine ayrılan toplam çekirdek payıdır.
`C_env`, diğer servislerden sonra ortama ayrılan çekirdek payıdır.
`C_s`, zamanlayıcının çekirdek payıdır. `C_b`, yedek işinin çekirdek payıdır.
Bu iki işlemci payı da doğrulanmadı. Sayıları ölçüm belirler.
`C_s > 0` ve `C_b > 0` olmalıdır.
Bu paylar, bütün sunucunun çekirdek sayısı değildir.
DevOps sorumlusu diğer servislerden kalan çekirdekleri ortamlar arasında böler.
Ortamların `C_env` toplamı, kalan çekirdek sayısını aşamaz.
Aşağıdaki koşul, zamanlayıcı ve yedek payını işçilere kalan paydan düşer:

`C_t + C_p + C_q <= C_env - C_s - C_b`

DevOps sorumlusu aynı çekirdek payını iki kez ayırmaz.
Sorumlu, yedek çalışırken bu koşulu ayrıca doğrular.

| Ayar veya süreç grubu | Önerilen hesap |
| --- | --- |
| `ATONOTA_GUNICORN_WORKERS` | `min(2 * C_t + 1, 4)` |
| `ATONOTA_PRESS_GUNICORN_WORKERS` | `min(2 * C_p + 1, 2)` |
| `tenant-worker`, `tenant-worker-long` ve `press-worker` toplamı | `min(C_q, 3)` |

`min`, çekirdek ve bellek sınırlarından küçük olanı seçer.
Kesirli sonuç aşağı yuvarlanır.
Web formülü, [Gunicorn başlangıç önerisine](https://gunicorn.org/design/#how-many-workers) dayanır.
Bu formül, yük ölçümünün yerini tutmaz.
Mevcut web süreçleri `gthread` ve `--threads=4` kullanır.
`gthread`, bir işçinin birden fazla yürütme kolu kullanmasını sağlar.
Bellek varsayımı dört kolu birlikte kapsar.

Mevcut geçici değerler kiracı için `4`, Press için `2` olarak korunur.
Çekirdek sayısı bilinmediğinden bu değerler formül sonucu değildir.
Her kuyruk servisi için geçici öneri bir süreçtir.
Press açıksa üç kuyruk süreci için `C_q` en az 3 olmalıdır.
`tenant-worker` kısa ve normal işleri çalıştırır.
`tenant-worker-long` yalnız uzun işleri çalıştırır.
`press-worker` kendi üç kuyruğunu dinler.
DevOps sorumlusu bekleme sürelerini ayrı ölçer.
Press kapalıysa Press süreçleri çalışmaz. Ayrılan pay kiracıya otomatik aktarılmaz.

Press açıkken geçici değerlerin hesabı aşağıdadır. Zamanlayıcı ve yedek aynı anda çalışıyor kabul edilir.

| Hesap | Toplam |
| --- | --- |
| Bir ortamın geçici değerleri | `(4 + 2) * 1 + 3 * 2 + 1 + 3 = 16 GB` |
| Dört ortam ve diğer servisler | `64 + 4 * 16 = 128 GB` |
| Sunucuda kalan bellek | `128 - 128 = 0 GB` |
| Bir ortamın işçi bellek sınırları | `(4 + 2) * 1 + 3 * 2 + 1 + 3 = 16 GB` |
| Dört ortam bellek sınırındayken sunucu | `64 + 4 * 16 = 128 GB` |

İşçilere ayrılan pay toplam `4 * 12 = 48 GB` olur.
Zamanlayıcı ve yedek payları toplam `4 * (1 + 3) = 16 GB` olur.
Bu hesap, işlemci gücünün veya gerçek bellek tüketiminin yeterli olduğunu kanıtlamaz.
Compose bu öneriyle bellek veya çekirdek kotası uygulamaz.

`stack.yaml` dosyasındaki mevcut varsayılanlar çalışır.
`environments/*.env` dosyalarındaki öneri satırları yorumdur.
Mevcut ayar okuyucusu bu iki anahtarı ortam dosyalarında kabul etmez.
Yorum işaretini kaldırmak dağıtım denetimini düşürür.
Ortamdan etkin değer seçmek için okuyucuya ayrı destek gerekir.

DevOps sorumlusu, sayı değişmeden önce şu adımları tamamlar:

1. Sunucunun kullanılabilir çekirdek sayısını doğrular.
2. Bellek ve çekirdek paylarını servisler arasında belirler.
3. Hazırlık ortamında zamanlayıcı ve yedek çalışırken kaynak tüketimini ölçer.
4. Web yanıt süresini ve kuyruk beklemesini ölçer.
5. Ölçümle varsayımları düzeltir ve küçük sınırı yeniden hesaplar.
6. Sonucu E-8 kaydına yazar.

Bir pay yetersizse sorumlu yerleşimi yeniden değerlendirir.
Başka bellek boyutunda veya dört ortam aşıldığında hesap yeniden yapılır.
Bir ortamda eşzamanlı yedek sayısı artarsa hesap yeniden yapılır.
Sunucu kararı, bu Mac'te veya Jenkinsfile içinde zamanlanmış iş kurmaz.
Bu değişiklik yalnız öneriyi düzeltir. Depoya cron veya zamanlanmış iş eklemez.
Mevcut `tenant-scheduler` servisi `COMPOSE_PROFILES=scheduler` ile seçilir.
Bu görev mevcut servis seçimini değiştirmez.
G-50'nin tamamının uygulandığını göstermez.
E-8 engeli, yük ölçümü tamamlanana kadar açık kalır.

Yerel denetim depo kökünde şu komutla çalışır:

```sh
python3 -I -m unittest discover -s deploy/tests -p test_settings.py -k WorkerSizingProposal -v
```

Test, doğrulanmadı notunu, hesapları ve geçici komutları denetler.
Zamanlayıcı, yedek ve prod deneme verisi sınırı da denetlenir.
Test, canlı kapasiteyi doğrulamaz.

### Bir sunucunun içi

Her ortam ayrı bir Docker Compose projesidir. Compose, birden çok konteyneri birlikte yöneten araçtır. Proje adı `atonota-<ortam>` olur. Örneğin `atonota-alpha`.

Her ortamın kendi veritabanı, kendi birimleri ve kendi iç ağı vardır. Ortamlar birbirinin veritabanını göremez.

Her sunucuda tek bir ön vekil vardır. Ön vekil 80 ve 443 portlarını açar. Öteki hiçbir servis port açmaz.

Ön vekil her ortamın servislerine o ortamın kendi ağından ulaşır. Ağın adı `atonota-edge-<ortam>` olur. Örneğin `atonota-edge-alpha` bir ağdır. Bu ağda yalnız üç servis vardır: kiracı ön yüzü, Keycloak ve Press ön yüzü. Veritabanları bu ağda değildir.

Press'in kendi iç ağı vardır. Ağın adı `press-internal` olur. Press servisleri yalnız bu ağdadır. Kiracı kapları bu yüzden Press'in Redis kaplarına ulaşamaz. `press-web:8000` adresine de ulaşamaz. Yalnız veritabanı iki ağdadır. Press ön yüzü ayrıca ortamın kenar ağındadır. Kural `test_press_image.py` dosyasındaki bir testle denetlenir.

Ortamlar aynı ağı paylaşmaz. Bu yüzden alpha'daki bir konteyner beta'nın Keycloak'ına doğrudan ulaşamaz. `remote/apply` betiği ağı açar. Betik ön vekilin ağ listesini de `networks.yaml` dosyasına yazar.

Dosyalar şunlardır:

- `deploy/compose/stack.yaml` dosyası bir ortamın servislerini tanımlar.
- `deploy/compose/edge.yaml` dosyası ön vekili tanımlar.
- `deploy/compose/Caddyfile` dosyası ön vekilin genel ayarını tutar.
- `deploy/compose/site.caddy.template` dosyası bir ortamın adlarını tutar. Dağıtım betiği bu şablonu doldurur.

### Ağ ve erişim

1. Hetzner güvenlik duvarı yalnız 80 ve 443 portlarını internete açar.
2. SSH portu internete kapalıdır. Jenkins sunuculara Tailscale ağı üzerinden bağlanır. Tailscale, sunucuları özel bir ağda birleştiren araçtır.
3. Jenkins arayüzü yalnız Tailscale ağında açılır.
4. `ci.<BRAND_DOMAIN>` adresi yalnız `/github-webhook/` yolunu Jenkins'e iletir. GitHub bildirimi gizli bir paylaşılan anahtarla imzalanır.
5. Keycloak yönetim konsolu herkese açık adreste kapalıdır. Ön vekil `/admin` ve `master` realm yollarına 404 yanıtı verir.

## Makine yerleşimi

Bu bölüm HZ-42 kararını yazar. Kaynak işler AJA-5842 ve AJA-6446 kayıtlarıdır.

Proje sahibi kararı 2 Aralık 2026 Çarşamba günü verdi. Aynı gece rc ve prod yerini düzeltti. Proje sahibinin sözü şudur: "Rc prod aynı press aynı sunucu. Ayrı değil. Aynı zamanda bunlar subdomain."

Proje sahibinin kararı değişmez. MVP bitmeden backend hiçbir makineye dağıtılmaz.

Bu bölüm IP adresi, parola ya da anahtar yazmaz. Makinenin Tailscale adını da yazmaz. Ad yalnız ortam dosyalarında geçer.

### Hangi ortam nerede çalışır

| Yer | Makine | Ortam dosyasındaki ad |
| --- | --- | --- |
| ci: Jenkins | `b3d` | Ortam dosyası yok |
| ci: derleme ajanı | `b3d` | Ortam dosyası yok |
| alpha | `b3d` | `b3d` makinesinin Tailscale adı. Ad `alpha.env` dosyasındadır |
| beta | `b3d` | `b3d` makinesinin Tailscale adı. Ad `beta.env` dosyasındadır |
| rc | Mevcut Press sunucusu | `atonota-press`. Bu ad yer tutucudur |
| prod | Mevcut Press sunucusu | `atonota-press`. Bu ad yer tutucudur |

rc ve prod aynı sunucudadır. İki ortam yalnız alt alan adıyla ayrılır. Adlar ["Alan adı haritası" bölümündedir](#alan-adı-haritası).

Press sunucusunun Tailscale adı belirlenmedi. Dört Press sunucusundan hangisinin kullanılacağı da belirlenmedi. DevOps sorumlusu adı `rc.env` ve `prod.env` dosyalarına yazar.

Ortam dosyaları `deploy/environments/` klasöründedir. `test_release.py` dosyasındaki testler yerleşimi denetler:

- alpha ve beta b3d'nin Tailscale adını gösterir.
- rc ve prod aynı sunucuyu gösterir.
- prod ve rc, alpha ya da beta ile sunucu paylaşmaz.
- Ortam dosyasında IP adresi bulunmaz.

### rc ve prod'a dağıtım yöntemi

İki yöntem vardı:

1. Dağıtım Press üzerinden yapılır. Press, rc ve prod sitelerini kendi kurar.
2. Dağıtım aynı sunucuda ayrı kullanıcılarla yapılır. Her ortam ayrı bir Compose projesidir.

Seçtiğim yöntem 2. yöntemdir. Gerekçe şudur:

- Press yalnız Frappe sitelerini yönetir. Bizim pakette Keycloak, kimlik geçidi ve kiracı ön yüzü de vardır. Press bu servisleri kuramaz.
- Kural şudur: kod bir kez derlenir, her ortam aynı paketi çalıştırır. Press yolu rc ve prod için ikinci bir dağıtım yolu açardı. O zaman rc, prod'un aynısını sınamazdı.
- alpha ve beta da tek makinede ayrı kullanıcılarla çalışır. rc ve prod aynı düzeni kullanır. Hat değişmez.
- Elle kurulan Press olduğu gibi kalır. rc ve prod, Press'in benchlerine dokunmaz.

Yöntem şöyle çalışır:

1. rc'nin kullanıcısı `deploy-rc` olur. prod'un kullanıcısı `deploy-prod` olur.
2. Her kullanıcının kendi anahtarı vardır. Jenkins'te anahtarlar ayrı kimlik kayıtlarıdır: `atonota-deploy-ssh-rc` ve `atonota-deploy-ssh-prod`.
3. Her ortamın kendi Compose projesi, veritabanı, birimleri ve ağı vardır. Ayrıntı ["Bir sunucunun içi" bölümündedir](#bir-sunucunun-içi).
4. Sunucuda tek ön vekil vardır. Ön vekil iki ortamın alt alan adlarını ayırır.
5. rc ve prod geçişini aynı Jenkins işi yapar: `atonota-release/atonota-promote`. İş aynı anda tek derleme çalıştırır. Bu yüzden rc ve prod aynı anda dağıtılmaz.

### Anahtar kuralı

Bir ortamın anahtarı yalnız kendi kullanıcısıyla giriş yapar. rc anahtarı `deploy-prod` kullanıcısıyla giriş yapamaz.

Bir sınır vardır. Dağıtım kullanıcıları docker grubundadır. Bu, sunucuda root'a yakın yetki demektir. Bu yüzden aynı sunucudaki rc kullanıcısı prod'a da ulaşabilir.

Önlem şudur: prod sunucusunu paylaşan ortamın onayı prod onayıdır.

- rc ve prod düğmesine yalnız `atonota-release-managers` grubu basar.
- alpha ve beta düğmesine `atonota-deployers` grubu basar.
- Onay grubunu `release.py approvers <ortam>` komutu verir. Komut grubu ortam dosyalarından hesaplar. `promote.Jenkinsfile` grubu bu komuttan alır.
- Bir gün rc ayrı sunucuya taşınırsa rc onayı kendiliğinden `atonota-deployers` grubuna döner.

### b3d makinesi

- b3d büyük bir makinedir. Makinede 48 çekirdek ve 125 GiB bellek vardır. Makine Debian 13 ve amd64 kullanır.
- Diskin yüzde 4'ü doludur.
- Makinede başka kapsayıcılar da çalışır. Örneğin Penpot, `ui-kit-platform` ve `blender` vardır.
- Jenkins internete kapalıdır. Jenkins yalnız Tailscale ağına açıktır.

### b3d'de yapılan hazırlık

Orkestratör hazırlığı 2 Aralık 2026 Çarşamba gecesi yaptı. Kayıt AJA-5842 işindedir.

1. Derleme ajanı kuruldu (HZ-08). Ajan kendi kullanıcısıyla çalışır. Ajanda Java 21, Node 24, Python, uv, Docker ve git vardır.
2. Jenkins'te ajanın etiketi `atonota-build` olur. Ajan aynı anda 4 iş çalıştırabilir.
3. Ortam kullanıcıları açıldı (HZ-04). Kullanıcılar `deploy-alpha` ve `deploy-beta` adını taşır.
4. Güvenlik duvarına tek kural eklendi. Kural Jenkins kapsayıcısının b3d'ye SSH ile bağlanmasına izin verir.

Press sunucusunda hazırlık yapılmadı. `deploy-rc` ve `deploy-prod` kullanıcıları yoktur.

Dağıtım anahtarları Jenkins'e eklenmedi. Bu yüzden Jenkins bugün hiçbir ortama dağıtım yapamaz. MVP bitmeden dağıtım yapılmaz.

### Açık konular

DevOps sorumlusu bu konuları değerlendirir. Sonuç AJA-5842 kaydına yazılır.

1. Üç kullanıcı b3d'de docker grubundadır: derleme ajanı, `deploy-alpha` ve `deploy-beta`. Bu, b3d'de root'a yakın yetki demektir. b3d başka servisleri de taşır.
2. b3d'de eski bir güvenlik duvarı kuralı vardır. Kural bir adrese bütün portları açar. Adresin sahibi doğrulanmadı. Bu belge adresi yazmaz.
3. b3d'de SSH varsayılan portta dinlemeyebilir. Dağıtım betikleri bugün port ayarı taşımaz. Port, Jenkins'e anahtar eklenmeden önce doğrulanır.
4. rc ve prod hangi Press sunucusunda çalışacak? Sunucunun Tailscale adı nedir?
5. Press sunucularında 80 ve 443 portlarını bugün Press'in nginx'i kullanır. Tasarımdaki ön vekil de bu portları ister. İki vekilin nasıl birlikte çalışacağı belirlenmedi.
6. `deploy-rc` ve `deploy-prod` docker grubuna girerse Press benchlerine de ulaşır. Press canlı benchler taşır. Bu yetkinin sınırı belirlenmedi.
7. Press sunucularında belleğin ve diskin rc ile prod'a yetip yetmediği ölçülmedi.

## Bir kez derle, aynı paketi taşı

Kural şudur: kod bir kez derlenir. Her ortam aynı paketi çalıştırır.

### Arka uç paketi

Arka uç paketinde dört imaj vardır:

- `atonota-tenant` imajı kiracı sitesini taşır. İçinde ERPNext, HRMS, `platform_core` ve `hrms_tr` vardır. İmajı `deploy/images/tenant.Dockerfile` dosyası derler.
- `atonota-keycloak` imajı Keycloak'ı taşır. İmajı `identity/keycloak/Dockerfile` dosyasının `prod` hedefi derler.
- `atonota-identity-sync` imajı kullanıcı eşitleme servisini taşır. İmajı `identity/identity_sync/Dockerfile` dosyası derler.
- `atonota-press` imajı Press'i taşır. İçinde Press v0.154.1, `press_tr` ve `oidc_verify` vardır. İmajı `deploy/images/press.Dockerfile` dosyası derler. Ayrıntı [Press imajı belgesindedir](press-imaji.md).

`build-release` betiği bütün imajları `linux/amd64` için derler. Derleme ajanının mimarisi sonucu değiştirmez (E-15).

Press'in sunucu tarafı işleri henüz tam değildir. Kalan iş E-2 satırındadır.

İmajlar GitHub Container Registry'ye yüklenir. Adres `ghcr.io/karacaismail/atonota-<parça>` olur. Depo açık kaynaktır. İmajlarda sır yoktur.

Paketin kimliği `release.json` dosyasıdır. Dosya her imajı özetiyle yazar. Örnek:

```json
{
  "schema": 1,
  "kind": "backend",
  "release_id": "backend-36afb874abcd-b42",
  "commit": "<40 haneli Git kaydı>",
  "build": 42,
  "components": {
    "tenant": {"image": "ghcr.io/karacaismail/atonota-tenant@sha256:<64 hane>"}
  }
}
```

İmaj etiketle değil, özetle çağrılır. Etiket değişebilir. Özet değişmez.

### Paketin dağıtım dosyaları

Paket, imajlardan başka dağıtım dosyalarını da taşır. Bu dosyalar paketin `deploy/` klasöründedir:

- `compose/` klasöründeki `stack.yaml`, `edge.yaml`, `Caddyfile` ve site şablonu,
- `environments/` klasöründeki dört ortam dosyası,
- `remote/` klasöründeki sunucu betikleri.

Derleme işi bu dosyaları paketin commit'inden kopyalar. Bunu `release.py pack-deploy` komutu yapar. Komut her dosyanın SHA-256 özetini `deploy/files.json` dosyasına yazar. Jenkins paketi bu klasörle birlikte arşivler.

`bin/deploy` sunucuya yalnız paketteki dosyaları gönderir. Göndermeden önce `release.py check-deploy` komutu özetleri denetler. Eksik, değişmiş ya da fazla dosya varsa iş bağlanmadan durur. Arka uç paketinde dosyaların commit'i paketin commit'ine eşit olmalıdır.

Böylece rc ve prod, paketin alpha'da denendiği dosyaları alır. Ana dala sonradan giren bir `stack.yaml` eski paketle birlikte gitmez.

Taşıma işinin kendi kopyası yalnız iki şey verir: Jenkins tarafındaki betikler ve sunucuya bağlanma ayarı. Bağlanma ayarı ortam dosyasındaki `ATONOTA_SSH_HOST` ve `ATONOTA_SSH_USER` değerleridir.

Sunucudaki betik kopyaları da paketten gelir:

- Arka uç paketi kurulunca betikleri `/srv/atonota/<ortam>/bin/` klasörüne yazılır.
- Arayüz paketi kurulunca betikleri `/srv/atonota/web/<ortam>/bin/` klasörüne yazılır.
- Geri dönüş, o türün son kurulan paketinin betiğiyle çalışır.

Arayüz paketi arka uç betiklerine dokunmaz. Böylece eski bir arayüz paketi arka ucun geri dönüş betiğini eskitemez.

### Arayüz paketi

Arayüz `atonota-web` deposundadır. Paket, derlenmiş `dist` klasörünün `tar.gz` arşividir. Arşivin SHA-256 özeti `release.json` dosyasına yazılır.

Arşiv her derlemede aynı baytlarla üretilir. Dosya sırası, sahibi ve zamanı sabittir.

### Arayüz nasıl sunulur

Kararım şudur:

1. Panelin HTML sayfası Frappe'nin `/panel` sayfasıdır. Bu sayfa oturumu denetler. Sayfaya CSRF belirtecini ve güvenlik başlıklarını koyar.
2. Arayüzün betik ve stil dosyaları `/panel/assets/` yolundan sunulur. Bu dosyaları ön vekil sunucudaki arayüz paketinden verir.
3. Arayüz `--base=/panel/ --manifest` ile derlenir. Vite, derleme aracının adıdır. `--manifest` seçeneği `dist/.vite/manifest.json` dosyasını yazar. Bu dosya Vite listesidir. Liste, giriş betiğini ve onun stil dosyalarını adlarıyla verir.

Paketin sunucudaki yolları şunlardır:

| Ne | Yol |
| --- | --- |
| Paket klasörü | `/srv/atonota/web/<ortam>/releases/<paket kimliği>/` |
| Şu anki paket | `/srv/atonota/web/<ortam>/current` bağı |
| Ön vekilin gördüğü yol | `/srv/web/<ortam>/current/assets/` |
| Kiracı container'ının gördüğü Vite listesi | `/srv/panel/current/.vite/manifest.json` |

Sayfa şöyle çalışır:

1. Kiracı container'ı `ATONOTA_PANEL_MANIFEST` değişkenini taşır. Değişken Vite listesinin yolunu verir. Değer `stack.yaml` dosyasındadır.
2. Bir site başka bir liste kullanabilir. Bunun için site ayarına `panel_manifest_path` yazılır. Site ayarı değişkenden önce gelir.
3. `/panel` sayfası listeyi her istekte okur. Sayfa giriş betiğini, stil dosyalarını ve önceden yükleme bağlantılarını listeden yazar. Bütün dosyalar `/panel/assets/` yolundan gelir.
4. Liste yoksa ya da bozuksa sayfa yer tutucuyu gösterir. Yer tutucu "Panelin dosyaları bu siteye kurulmamış." der. Frappe günlüğüne nedeni de yazılır.
5. Ön vekil `/panel/assets/` dosyalarını `/srv/web/<ortam>/current/assets/` klasöründen verir. Dosya yoksa ön vekil 404 döner. İstek Frappe'ye gitmez.
6. `/panel/<yol>` biçimindeki adresler de aynı sayfayı açar. Böylece arayüzün kendi sayfaları doğrudan açılabilir.
7. Oturumsuz istek giriş sayfasına yönlenir. Giriş sonrası kullanıcı aynı adrese döner.
8. Panelin üst satırı ortamın türünü gösterir: “Deneme” ya da “Canlı”. Deneme sitesinin ayarına `site_environment` yazılır, örneğin `alpha`. Ayar yoksa site canlı sayılır. `live`, `prod` ve `production` da canlı demektir.

Geliştirme ortamında ön vekil yoktur. Bu yüzden `/panel/assets/` istekleri de Frappe'ye gider. Frappe bu isteklere dosya yerine panel sayfasının HTML'ini verir. Bu davranış beklenir. Yerelde arayüz dosyalarını Vite'ın kendi sunucusu verir. Canlıda ön vekil bu yolu Frappe'den önce karşılar.

İçerik güvenlik politikası şudur. Bu politika tarayıcıya hangi kaynakların yüklenebileceğini söyler.

- Betik ve stil yalnız sitenin kendi kökeninden gelir.
- Sayfa her yanıtta yeni bir nonce üretir. Nonce, yalnız o yanıtta geçerli rastgele bir koddur.
- Arayüz kütüphanesi kendi `style` öğelerini bu nonce ile işaretler. Politika yalnız bu öğelere izin verir.
- Nonce `<meta property="csp-nonce">` öğesinde durur. Satır içi betik yoktur.
- Sayfa başka sitede çerçeve içinde açılmaz.

Taşıma betiği paketi kurmadan önce Vite listesini denetler. Kural `/panel` sayfasının kuralıyla aynıdır. Giriş betiği, stil dosyaları ve bütün içe aktarmalar `assets/` klasörünün hemen altında olmalıdır. Bu dosyalar pakette de bulunmalıdır. Kurala uymayan paket kurulmaz ve şu anki paket değişmez. Böylece sayfa taşımadan sonra yer tutucuya düşmez.

Arka uç tarafı hazırdır. Arayüz tarafındaki ayar ayrı bir iştir (E-3).

## Jenkins hattı

Üç Jenkins işi vardır. Dosyalar `deploy/jenkins/` klasöründedir.

| Dosya | Ne yapar | Nasıl başlar |
| --- | --- | --- |
| `backend.Jenkinsfile` | Arka uç paketini derler. Paketi alpha'ya ve beta'ya koyar | Ana dala push |
| `promote.Jenkinsfile` | Paketi rc'ye ya da prod'a taşır. Bir ortamı geri döndürür. Yarıda kalan taşımayı sürdürür | Elle |

### Jenkins klasörleri ve anahtarlar

Her ortamın kendi SSH anahtarı vardır. Her ortamın sunucuda kendi kullanıcısı da vardır. Kullanıcının adı `deploy-<ortam>` olur. Örneğin alpha'nın kullanıcısı `deploy-alpha` olur.

Jenkins'te iki klasör vardır. Bir klasördeki iş yalnız o klasörün anahtarlarını görür.

| Klasör | İşler | Anahtarlar |
| --- | --- | --- |
| `atonota-delivery` | `atonota-backend`, `atonota-web`, `atonota-promote` | alpha ve beta |
| `atonota-release` | `atonota-promote` | beta, rc ve prod |

Ana dala gelen bir değişiklik `atonota-delivery` klasöründe çalışır. Bu klasörde rc ve prod anahtarı yoktur. Bu yüzden değişiklik prod'a kendiliğinden bağlanamaz.

`atonota-release` klasöründeki iş kendiliğinden başlamaz. İşi bir kişi başlatır. Sonra onay düğmesine yetkili biri basar.

Sunucuda her anahtarın önünde `restrict` ve `from=` kısıtı vardır. Kısıt yönlendirmeyi kapatır. Kısıt bağlantıyı yalnız Jenkins ajanının adresinden kabul eder. Ayrıntı devir notundadır.

### Ana hat

Ana hatta adımlar şu sıradadır:

1. Jenkins ana daldaki kodu alır.
2. Jenkins kapıları koşar. Kapılar dağıtım testleri, modül sınırı denetimi, güvenlik denetimi ve uygulama testleridir.
3. Jenkins imajları derler ve yükler. Sonra `release.json` dosyasını yazar.
4. Jenkins paketi alpha'ya dağıtır.
5. Jenkins alpha'nın sağlık denetimini koşar. Denetim geçerse sunucuya sağlık kaydı yazar.
6. Hat "Move to beta" düğmesinde bekler. Beklerken bir Jenkins ajanını tutmaz.
7. Biri düğmeye basarsa Jenkins taşıma denetimini koşar. Sonra paketi beta'ya dağıtır ve denetler.
8. rc ve prod için `atonota-release/atonota-promote` işi kullanılır. İş önceki ortamda çalışan paketi taşır.

Onaydan sonraki aşama ilk aşamanın dosyalarını kullanır. Jenkins ilk aşamada dağıtım betiklerini ve paketi saklar. Sonraki aşama bu saklanan kopyaları alır. Aşama ana daldan yeni kod almaz. Böylece beta'ya da aynı commit ve aynı imaj özeti dağıtılır. Bu kural rc ve prod için de geçerlidir. Orada dosyalar paketin arşivinden gelir.

### Elle taşıma

`promote.Jenkinsfile` şu sırayla çalışır:

1. İş önceki ortamın sunucusundan iki dosya alır: o an çalışan paketin `release.json` dosyası ve sağlık kaydı.
2. İş paketin derleme numarasını okur. Sonra o derlemenin Jenkins arşivindeki `release.json` dosyasını alır.
3. Sunucudaki kopya arşivdeki kopyayla aynı olmalıdır. Değilse iş durur.
4. İş taşıma denetimini koşar.
5. İş onay düğmesinde bekler. Beklerken bir Jenkins ajanını tutmaz.
6. Onaydan sonra iş 1. adımdan 4. adıma kadar denetimi yeniden koşar. Önceki ortam bu arada değiştiyse iş durur.
7. İş arşivdeki kopyayı hedef ortama dağıtır. Kopyada dağıtım dosyaları da vardır.

Böylece sunucu yalnız hangi paketin çalıştığını söyler. Dağıtılan dosyalar Jenkins'in kendi arşivinden gelir. Ele geçen bir alt ortam sunucusu prod'a başka bir imaj taşıtamaz.

Jenkins arşivi son 100 derlemeyi tutar. Daha eski bir paket taşınamaz.

Dağıtım dosyası olmadan arşivlenmiş eski bir paket de taşınamaz. Bu paketi yeniden derleyin.

Taşıma denetimi `deploy/release.py` dosyasındadır. Denetim şu durumlarda taşımayı reddeder:

- Paket dosyasının biçimi bozuksa. Örneğin derleme numarası tam sayı değilse.

- Paket önceki ortamda çalışan paket değilse.
- Önceki ortamın sağlık kaydı bu paket için yoksa.
- Bir ortam atlanıyorsa. Örneğin beta'dan doğrudan prod'a geçilemez.
- Paket hedef ortamın kuralına uymuyorsa. Örneğin rc eksik parça kabul etmez.

Düğmeye herkes basamaz. beta düğmesine `atonota-deployers` grubu basar. rc ve prod düğmesine `atonota-release-managers` grubu basar. rc, prod ile aynı sunucudadır. Ayrıntı ["Anahtar kuralı" bölümündedir](#anahtar-kuralı).

### Yeni derleme eskisini geçer

Ana dala yeni bir push gelebilir. O sırada eski derleme bir düğmede bekleyebilir. Yeni derleme alpha'ya geçince eski derleme durur. Bunu Jenkins'in `milestone` adımı yapar.

Eski bir paketi taşımak gerekirse `promote.Jenkinsfile` işini kullanın. Bu iş önceki ortamda o an çalışan paketi taşır.

### Aynı ortama iki dağıtım olmaz

Her ortamın bir kilidi vardır. Örneğin `atonota-beta`. İki iş aynı ortama aynı anda dağıtım yapamaz.

## Veritabanı taşıma, yedek ve geri dönüş

### Dağıtım sırası

Sunucudaki `deploy/remote/apply` betiği arka uç paketini şu sırayla kurar:

1. Betik paketi "bekleyen sürüm" bağına yazar. Bağın adı `backend-pending` olur. Sonra paketin dosyalarını kopyalar.
2. Betik yeni imajları indirir. Eski sürüm bu sırada çalışmaya devam eder.
3. Betik siteleri bakım kipine alır. Sonra veri yazan bütün süreçleri durdurur. Bu süreçler Frappe ön yüzü, işçiler, soket sunucusu, Keycloak ve eşitleme servisidir.
4. Betik yedek alır. Yedekte kiracı siteleri, Keycloak veritabanı ve eşitleme servisinin veritabanı vardır. Bu sırada hiçbir süreç veri yazmaz. Bu yüzden yedekten sonra veri kaybolmaz.
5. Betik yeni Keycloak'ı başlatır. Keycloak kendi veritabanını açılışta günceller.
6. Betik her site için `bench migrate` komutunu koşar.
7. Betik bütün servisleri başlatır. Servisler sağlıklı olunca bakım kipini kapatır.
8. Betik ön vekilin ayarını yazar ve yeniden yükler.
9. Betik "şu anki sürüm" bağını yeni pakete çevirir. Sonra "bekleyen sürüm" bağını siler.

Bir adım başarısız olursa betik durur. Yeni paket "şu anki sürüm" olmaz.

Betik her adımda paketin `phase` dosyasına aşamanın adını yazar. Geri dönüş bu adı okur. Aşamalar sırasıyla şunlardır: `preparing`, `pulling`, `stopping`, `backing-up`, `migrating`, `migrated`, `starting` ve `done`.

prod ve rc sunucu dışı yedek ister. Yedeğin ayar dosyası yoksa betik bakım kipine girmeden durur.

Bir paket bekleyen sürümken yeni paket kurulmaz. Önce bekleyen paket geri alınır.

Aynı paket yeniden taşınabilir. Bu yalnız paket `preparing` ya da `pulling` aşamasında kaldıysa olur. O aşamalarda eski sürüm hâlâ çalışır.

Paket `stopping` aşamasına geçtiyse yeniden taşıma reddedilir. Eski sürüm o noktada durmuştur. Yedek de alınmış olabilir. Bu durumda iş durur ve kararı bir kişi verir. Kişinin üç seçeneği vardır: `rollback`, `rollback-restore` ya da `resume`.

Aşama hiçbir zaman geriye yazılmaz. Örneğin `migrating` aşaması `preparing` olamaz. Bu kuralı `remote/common.sh` dosyası uygular. Geri dönüş bir paketi bitirince aşamayı `abandoned` ya da `rolled-back` yapar. Bundan sonra aynı paket baştan taşınabilir.

İlk kurulumda çalışan sürüm yoktur. Bu durumda betik yalnız `ATONOTA_FIRST_INSTALL=1` ile çalışır. İlk kurulum adımları devir notundadır.

### Taşıma kuralı

Veritabanı değişikliği iki sürüme yayılır. Bu kurala "genişlet, sonra daralt" denir.

1. Yeni sürüm yalnız ekler. Örneğin yeni alan ekler. Eski alanı silmez.
2. Eski kod yeni tabloda da çalışır.
3. Eski alan bir sonraki sürümde silinir.

Bir örnek verelim. Bir alanın adı değişecekse önce yeni alan eklenir. Eski alan bir sonraki sürümde kalkar.

Bu kural tutarsa geri dönüşte veritabanını geri yüklemek gerekmez.

### Yedek

- Yedek her arka uç dağıtımından önce alınır.
- Yedek sunucuda `/srv/atonota/<ortam>/backups/<zaman>/` klasörüne yazılır.
- Yedek klasöründe bir `SHA256SUMS` dosyası vardır. Geri yükleme önce bu özetleri denetler.
- Sunucu dışı kopya Hetzner Object Storage'a gider. Kopyayı `rclone` aracı yapar.
- rc ve prod'da sunucu dışı kopya zorunludur.
- Yedeği bir dağıtım ya da bir kişi başlatır.
- Proje sahibi 26 Kasım 2026 Perşembe günü sunucularda düzenli yedeği onayladı. Düzenli yedeği DevOps sorumlusu sunucuda kurar. Bugün depoda düzenli yedek kurulumu yoktur.
- Geliştirme Mac'inde zamanlanmış iş kurulmaz.

Elle yedek almak için DevOps sorumlusu sunucuda şu komutu çalıştırır:

```sh
/srv/atonota/prod/bin/backup prod /srv/atonota/prod/backend-current
```

### Geri dönüş

Geri dönüşün komutu şudur:

```sh
rollback <ortam> <backend|web> [--failed <paket kimliği>] [--restore-backup]
```

Komutun seçenekleri şunlardır:

| Seçenek | Ne yapar |
| --- | --- |
| `--failed <paket kimliği>` | Yalnız bu paketi geri alır. Jenkins bir dağıtım başarısız olunca bu seçeneği kullanır. |
| Seçenek yok | Bir kişi geri dönüş istedi. Bekleyen paket varsa o geri alınır. Yoksa şu anki paket önceki pakete döner. |
| `--restore-backup` | Geri alınan paketten önceki yedeği de geri yükler. Yalnız arka uçta çalışır. |

Jenkins yalnız başarısız olan paketi geri alır. Sağlıklı çalışan paket hiç geri alınmaz. Kurallar şunlardır:

1. Başarısız paket bekleyen sürüm değilse ve şu anki sürüm de değilse hiçbir şey yapılmaz. Örneğin dosya kopyası yarıda kaldıysa çalışan paket olduğu gibi kalır.
2. Başarısız paket şu anki sürümse ve sağlık kaydı varsa hiçbir şey yapılmaz.
3. Başarısız paket şu anki sürümse ve sağlık kaydı yoksa paket geri alınır. Bu durum sağlık denetimi başarısız olunca oluşur.

Bekleyen bir paket ulaştığı aşamaya göre geri alınır:

| Aşama | Veritabanı | Geri dönüş ne yapar |
| --- | --- | --- |
| `preparing`, `pulling` | Değişmedi | Hiçbir şey yapmaz. Eski paket zaten çalışıyor. |
| `stopping`, `backing-up` | Değişmedi | Eski paketi yeniden başlatır. Bakım kipini kapatır. Yedeği geri yüklemez. |
| `migrating` | Yarıda kalmış olabilir | `--restore-backup` varsa yedeği geri yükler. Yoksa ortam bakım kipinde kalır ve komut hata verir. Kararı bir kişi verir. Kişi taşımayı elle bitirebilir. Sonra `resume` ile devam eder. |
| `migrated`, `starting` | Yeni şemada | Eski paketi başlatır. Taşıma kuralı sayesinde eski kod yeni şemada çalışır. |

Yedek yoksa veritabanı geri yüklenmez. Bu durumda komut hiçbir servisi durdurmaz. Ortam olduğu gibi açık kalır. Komut hatayı açıkça yazar.

Geri alınan paket `backend-failed` bağına yazılır. Bu paket hiç "önceki sürüm" olmaz. Bu yüzden ikinci bir geri dönüş başarısız pakete dönemez. İkinci geri dönüşü bir kişi elle seçer.

alpha'da Jenkins yedeği de kendiliğinden geri yükler. Öteki ortamlarda Jenkins yalnız imajları geri döndürür. Yedeği geri yükleme kararını DevOps sorumlusu verir. Bunun için `promote.Jenkinsfile` işinde `rollback-restore` seçilir.

`--restore-backup` yedekten sonra yazılan veriyi siler. prod'da önce bu kaybı onaylayın. Sonra komutu çalıştırın.

### Yarıda kalan taşımayı sürdürmek

Bazen `bench migrate` yarıda kalır. Kişi sorunu elle çözebilir. Örneğin bozuk bir kaydı düzeltir. Sonra taşımayı sürdürmek için `promote.Jenkinsfile` işinde `resume` seçilir.

`resume` şu sırayla çalışır:

1. Sunucu bekleyen paketin kendi `apply` betiğini `--resume` seçeneğiyle çalıştırır.
2. Paket `migrating` aşamasındaysa betik `bench migrate` komutunu yeniden koşar. Komut biten adımları atlar.
3. Paket `migrated` ya da `starting` aşamasındaysa taşıma atlanır.
4. Betik bütün servisleri başlatır ve bakım kipini kapatır.
5. Betik bağları çevirir. Bekleyen paket şu anki sürüm olur. Eski paket önceki sürüm olur.
6. Jenkins sağlık denetimini koşar. Denetim başarısız olursa paket geri alınır.

`resume` hiçbir servisi durdurmaz ve yeni yedek almaz. Paketin `backup-before` dosyası olduğu gibi kalır. Bu yüzden sonra yine `rollback-restore` yapılabilir.

`resume` yalnız `migrating`, `migrated` ve `starting` aşamalarında çalışır. Paket yedekten önce durduysa `resume` reddedilir. Bu durumda `rollback` eski sürümü başlatır.

## Sırlar

Depoda sır yoktur. Sırlar iki yerde durur:

| Yer | İçinde ne var | Kim yazar |
| --- | --- | --- |
| Jenkins kimlik bilgileri | Her ortamın kendi SSH anahtarı (`atonota-deploy-ssh-<ortam>`) ve `atonota-registry` GHCR belirteci | DevOps sorumlusu |
| Sunucuda `/etc/atonota/<ortam>/<servis>.env` | Veritabanı parolaları, Keycloak istemci sırları, SMTP parolası | DevOps sorumlusu |

Sunucudaki sır dosyaları şunlardır:

- `tenant.env` ve `tenant-db.env` dosyaları kiracı sitesinin ve MariaDB'nin sırlarını tutar.
- `keycloak.env` ve `keycloak-db.env` dosyaları Keycloak'ın ve PostgreSQL'in sırlarını tutar.
- `identity-sync.env` dosyası eşitleme servisinin sırlarını tutar.
- `press.env` dosyası Press'in sırlarını tutar. Press servisleri bu dosyayı okur.
- `offsite.env` dosyası sunucu dışı yedeğin `rclone` adresini tutar.
- `/etc/atonota/edge.env` dosyası sertifika uyarısının gideceği e-posta adresini tutar.

Her dosyanın izni `0600` olur. Dosyanın sahibi o ortamın kullanıcısıdır. Örneğin alpha'nın dosyalarının sahibi `deploy-alpha` olur. Docker Compose bu dosyaları dağıtım kullanıcısıyla okur. Bu yüzden sahip `root` olamaz.

Jenkins uygulama sırlarını hiç görmez. Jenkins yalnız sunucuya bağlanır ve imaj yükler. Böylece Jenkins'in ele geçmesi veritabanı parolasını açmaz.

Dağıtım kullanıcıları `docker` grubundadır. Bu grup sunucuda root yetkisine denktir. Bu yüzden asıl sınır sunucudur. prod ve rc kendi sunucusundadır. alpha ve beta aynı sunucuyu paylaşır. Bu iki ortamın kullanıcıları ayrıdır. İki kullanıcı da o sunucuda root yetkisine denktir.

Bu yüzden beta onayı bir süreç adımıdır, güvenlik sınırı değildir. Ana dala yazan biri Jenkins dosyasını değiştirebilir. Değişen dosya alpha aşamasında beta anahtarını kullanabilir. alpha kullanıcısı beta'nın sağlık kaydını da yazabilir. Sonra paket beta'da denenmeden rc'ye taşınabilir. Bu yolu iki kural daraltır. rc onayı yine gerekir. Arşiv karşılaştırması da yine çalışır. beta'yı ayrı sunucuya taşımak bu açığı kapatır.

Alt ortamın sunucusu üst ortamda komut çalıştıramaz. Bunu üç kural sağlar:

1. Sunucuda Jenkins anahtarı durmaz. Jenkins anahtarı ajan yönlendirmesi olmadan kullanır.
2. Jenkins sunucudan aldığı dosyayı komuta koymadan önce denetler. Uzak komutun her sözcüğü tırnaklanır.
3. Taşınan paket Jenkins arşivinden gelir. Sunucudaki kopya yalnız karşılaştırılır.

Frappe'nin geri yükleme komutu veritabanı kök parolasını komut satırında ister. Sunucudaki öteki kullanıcılar bu satırı `ps` ile göremez. Bunun için `/proc` dizini `hidepid=invisible` seçeneğiyle bağlanır. Ayrıntı devir notundadır.

`hidepid` yalnız `docker` grubunda olmayan kullanıcıları korur. `docker` grubundaki kullanıcı bir konteyner açıp sunucunun bütün süreçlerini görebilir. Bu yüzden ayar, aynı sunucudaki öteki ortamın kullanıcısına karşı işe yaramaz. Bu iki ortam için sınır yine sunucudur.

Her ortamın sırları ayrıdır. alpha'nın parolası prod'da kullanılmaz.

## Üretim ayarları

Bu bölüm E-4 engelinin çözümüdür. Her sır dosyasının bir anahtar listesi vardır.

### Listeler nerede

Listeler `deploy/settings/` klasöründedir. Her listenin adı `<servis>.production.env.example` biçimindedir.

Listede gerçek değer yoktur. Her satırda anahtar adı ve değerin biçimi vardır. Örnek:

```text
ATONOTA_SITE_TENANT1_SECRET=<kiracı tarayıcı istemcisi sırrı, en az 32 karakter>
```

`<` ile `>` arasındaki metin yer tutucudur. Yer tutucu, gerçek değerin yerine yazılan açıklamadır.

Bir değerin tamamı `<` ile `>` arasındaysa denetim onu yer tutucu sayar. Örneğin `<noreply@alan-adi.example>` reddedilir. Bu değeri `noreply@alan-adi.example` biçiminde yazın.

| Liste | Sunucudaki yeri | Ne zaman gerekir |
| --- | --- | --- |
| `tenant` | `/etc/atonota/<ortam>/tenant.env` | Her arka uç dağıtımında |
| `tenant-db` | `/etc/atonota/<ortam>/tenant-db.env` | Her arka uç dağıtımında |
| `tenant-site` | Her kiracı sitesinin `site_config.json` dosyası | Her arka uç dağıtımında |
| `keycloak` | `/etc/atonota/<ortam>/keycloak.env` | Her arka uç dağıtımında |
| `keycloak-db` | `/etc/atonota/<ortam>/keycloak-db.env` | Her arka uç dağıtımında |
| `identity-sync` | `/etc/atonota/<ortam>/identity-sync.env` | Her arka uç dağıtımında |
| `press` | `/etc/atonota/<ortam>/press.env` | Pakette Press imajı varsa ve `ATONOTA_PRESS_ENABLED=1` ise |
| `press-site` | Press sitesinin `site_config.json` dosyası | Bugün denetlenmez. Press sitesi açılınca denetime girer (E-2) |
| `offsite` | `/etc/atonota/<ortam>/offsite.env` | rc ve prod'da her zaman. Öteki ortamlarda dosya varsa |
| `edge` | `/etc/atonota/edge.env` | Her arka uç dağıtımında |

Keycloak listesinin asıl dosyası `identity/keycloak/production.env.example` dosyasıdır. `settings/` klasöründeki Keycloak listesi bu dosyaya bağdır. Böylece tek liste vardır.

Bir yorum satırı listedeki anahtarın kuralını söyleyebilir:

- `[isteğe bağlı]` etiketli anahtar boş kalabilir.
- `[sabit]` etiketli anahtarın değeri listedeki değerle aynı olur. Örneğin `ATONOTA_SSL_REQUIRED=all` böyledir.
- Etiketsiz anahtar zorunludur.

Bazı site ayarlarının kuralı ortama göre değişir. Bu kurallar `deploy/remote/settings.py` dosyasındaki `ENV_SITE_FIXED` tablosundadır.

- `identity_keycloak_only` ayarı listede `[isteğe bağlı]` yazılıdır. alpha ve beta ortamında ayar kapalı kalabilir.
- rc ve prod ortamında bu ayarın değeri `1` olmalıdır (G-163, AJA-422).
- Değer `1` değilse ya da ayar yazılmamışsa rc ve prod dağıtımı durur. Çalışan sürüm değişmez.
- Hata iletisi ayarın adını ve beklenen değeri yazar. İleti sitedeki değeri yazmaz.

### Sırlar nereye konur

Sırlar yalnız sunucuda durur. Depoya, Jenkins'e ve sohbet kayıtlarına yazılmaz.

DevOps sorumlusu her ortam için şu adımları uygular:

1. Sunucuda `/etc/atonota/<ortam>/` klasörünü açar.
2. Her liste için listedeki adla bir dosya yazar. Örneğin `keycloak.env` yazar.
3. Her yer tutucunun yerine gerçek değeri yazar. Değerde `$` işareti varsa değeri tek tırnağa alır. Örnek: `KC_DB_PASSWORD='ab$cd'`. Docker Compose tırnaksız değerdeki `$` işaretini değişken sayar.
4. Dosyanın iznini `0600` yapar. Dosyanın sahibi `deploy-<ortam>` kullanıcısı olur.
5. Kiracı sitesinin ayarlarını sitenin içinde yazar. Örnek komut: `bench --site <site> set-config keycloak_client_id site-tenant1`.

Aynı değerin iki yerde durduğu anahtarlar vardır. Örneğin `KC_DB_PASSWORD` ile `POSTGRES_PASSWORD` aynıdır. Listedeki yorum bu eşleri söyler.

### Dağıtım eksik ayarı nasıl yakalar

Jenkins sırları görmez. Bu yüzden denetimi sunucudaki `remote/apply` betiği yapar.

1. Betik önce sır dosyalarını paketteki listelerle karşılaştırır. Bunu `remote/settings.py` yapar.
2. Bir dosya yoksa ya da bir anahtar eksikse betik durur. Sunucuda hiçbir şey değişmez.
3. Betik yeni imajları indirir. Eski sürüm bu sırada çalışmaya devam eder.
4. Betik yeni kiracı imajıyla her sitenin `site_config.json` dosyasını okur. Bunu `remote/site-probe.py` yapar.
5. Bir site ayarı eksikse ya da `[sabit]` değerden farklıysa betik durur. Eski sürüm durdurulmaz ve çalışmaya devam eder.

Üretimde dört ayar kapalı kalır. Bunlar `developer_mode`, `mobile_allow_development_http`, `server_script_enabled` ve `allow_tests` ayarlarıdır. Ayarları hiç eklemeyin veya sayı olarak `0` yazın. Sunucu betikleri için bu kural ortak bench ayarına da uygulanır. Ortak bench ayarı, aynı kurulumu paylaşan siteleri etkiler. Frappe bazı denetimlerde metin olarak yazılan `"0"` değerini açık sayar.

Kiracı uygulaması, geliştirme kipi kapalıyken sistem konsolu isteklerini reddeder. Test izni kapalıyken uygulama test modüllerine giden istekleri reddeder.

Site denetimi imajın giriş betiğini çalıştırmaz. Giriş betiği ortak birimdeki `assets` bağını yeniden kurar. Eski sürüm o birimi kullanır.

Betik eksik anahtarın adını ve dosyanın yolunu yazar. Değeri hiçbir zaman yazmaz. Örnek çıktı:

```text
settings: /etc/atonota/prod/keycloak.env: KC_DB_PASSWORD (missing)
remote: settings of prod are incomplete; nothing changed; fill the settings, then deploy again
```

Betik şu durumları da reddeder:

- Değer yer tutucu olarak kalmışsa.
- `[sabit]` etiketli değer farklıysa.
- Değerde tırnaksız ya da çift tırnaklı `$` işareti varsa.
- Ortamın sır dosyasının izni `0600` değilse.

Site denetimi kapsayıcıdan yalnız anahtar adlarını alır. `[sabit]` değerleri kapsayıcının içinde karşılaştırılır. Sitenin değerleri kapsayıcıdan çıkmaz.

Press sitesinin ayarları bugün denetlenmez. Press imajı vardır, ama Press sitesi hiçbir ortamda açılmadı (E-2). Elle kurulan Press bir ortam değildir ("Bugünkü durum" bölümü). Site açılınca `press-site` listesi denetime eklenir.

Paket listeleri kendi commit'inden taşır. Böylece rc, alpha'da kullanılan listeyle denetlenir.

### Acil yönetici girişi

`identity_keycloak_only` ayarı kiracı sitesinde yerel girişi kapatır. Değer `1` ise yalnız Keycloak ile giriş açılır.

rc ve prod ortamlarında değer `1` olmalıdır. Dağıtım betiği her kiracı sitesinde bu değeri denetler. Değer `1` değilse rc ya da prod dağıtımı durur. Eski sürüm çalışmaya devam eder. alpha ve beta ortamlarında bu denetim yoktur.

Keycloak çalışmazsa DevOps sorumlusu değeri kısa süre `0` yapabilir. Böylece yerel yönetici girişi açılır. Bu iş acil yönetici girişidir.

Acil iş bitince DevOps sorumlusu değeri yeniden `1` yapar. Değer `0` kalırsa sonraki rc ya da prod dağıtımı durur. Bu kural ayarın unutulmasını önler.

Acil girişin adımları [kimlik belgesindeki "Geri açma yolu" bölümündedir](../../apps/platform_core/platform_core/identity/README.md#geri-açma-yolu).

### Listenin eksiksiz kalması

`deploy/tests/test_settings.py` dosyası kodu tarar. Kodda okunan bir ayar listede yoksa test düşer. Tarananlar şunlardır:

- Keycloak realm dosyasındaki `${...}` yer tutucuları,
- Keycloak eklentilerinin ayarları,
- identity-sync servisinin `config.py` dosyası,
- `platform_core`, `hrms_tr` ve `press_tr` uygulamalarının site ayarı okumaları,
- `stack.yaml`, `edge.yaml` ve sunucu betiklerindeki değişkenler.

Kod ayarları başka bir adla da okuyabilir. Örneğin `from frappe import conf as c` satırı `c` adını verir. `cfg = frappe.get_site_config()` satırı da `cfg` adını verir. Tarama bu adları da izler.

Kod bir ayarı değişken adıyla okuyabilir. Tarama bu adı kaynak koddan çözer. Örneğin modül sabitini, döngüdeki listeyi ve işlevin çağrılarını okur. Tarama bir adı çözemezse test düşer.

Test, sır taşıyan her anahtarın değerinin yer tutucu olduğunu da denetler.

## Kabul ölçütleri

Jenkins her dağıtımdan sonra `deploy/bin/health` betiğini çalıştırır. Betik, sunucudaki durumu ve dışarıdan gelen HTTPS yanıtlarını denetler.

Arka uç için şu denetimler geçmelidir:

1. Sunucu bu paketi "şu anki sürüm" olarak bildirir. Bütün konteynerler sağlıklıdır.
2. `https://<Keycloak>/realms/platform/.well-known/openid-configuration` yanıt verir. Yanıttaki `issuer` değeri ortamın Keycloak adresidir.
3. `https://<Keycloak>/admin/` adresi 404 döner.
4. Kiracı kapsayıcısı çalışan ortamda betik, her kiracı için kapsayıcı içinden `/api/method/ping` isteği yapar. Yanıt 200 ve `pong` olmalıdır. Ön vekil üzerinden gelen misafir isteği her ortamda boş gövdeli 404 almalıdır.
5. Her kiracıda oturumsuz `/panel` isteği `/login` sayfasına yönlenir.
6. Pakette Press imajı varsa ve `ATONOTA_PRESS_ENABLED=1` ise `https://<Press>/api/method/ping` adresi `pong` döner. Öteki durumda denetim `not_run` yazar.
7. Sertifika geçerlidir. `curl` geçersiz sertifikada hata verir.

Arayüz için şu denetim geçmelidir:

1. Arayüzün ana betiği her kiracıda `/panel/assets/` yolundan gelir.

Denetim geçince betik sunucuya sağlık kaydı yazar. Sonraki ortama taşıma bu kaydı ister.

Bu denetimler giriş akışını sınamaz. Giriş akışını beta'da test ekibi elle sınar. Gerçek servislerle uçtan uca test bir engeldir (E-9).

## Karar sitesiyle çelişkiler

Proje kaydı karar sitesinden önce gelir. Şu çelişkileri buldum:

| No | Karar sitesi | Bugünkü durum | Öneri |
| --- | --- | --- | --- |
| Ç-1 | P0: Press Frappe v15 ve Python 3.11 üzerinde | Backend Frappe 16 ve Python 3.14 kullanır (D-15) | P0 metni Frappe 16 ve Python 3.14 olarak düzeltilir |
| Ç-2 | P0 ve Rail 1: Route 53 bölgesi, NS devri ve joker sertifika | DNS GoDaddy'dedir. MVP'de Route 53 yoktur | MVP'de GoDaddy kaydı ve ad başına sertifika kullanılır. Route 53 kararı Press sunucu kurma akışı çalışınca yeniden açılır |
| Ç-3 | Adlar `<marka>.com.tr`. `panel.` Press'in adıdır | Marka adı `<BRAND_DOMAIN>`. Panel kiracının `/panel` yoludur | Rail 1 tablosu bu belgedeki harita ile değiştirilir |
| Ç-4 | P0: "Press staging ve prod" | Dört ortam vardır: alpha, beta, rc ve prod | "staging" yerine beta ve rc yazılır |
| Ç-5 | Yol haritası X-02 üç ortam sayar: Colima geliştirme, staging ve prod | Colima yalnız geliştirme içindir. Canlıda dört ortam vardır | X-02 dört ortamla yazılır |
| Ç-6 | Dağıtım hattı P1 içinde kurulur | Jenkins hattı canlıya çıkıştan önce gerekir | Dağıtım hattı P0'a alınır |
| Ç-7 | O-1: "Alan adının kayıt yeri doğrulanmadı" | Proje sahibi DNS'in GoDaddy'de olduğunu söyledi | O-1 notu "GoDaddy" olarak güncellenir |
| Ç-8 | P0: offsite yedek ve izleme uyarıları | Zamanlanmış iş yasağı yalnız geliştirme Mac'i içindir | Proje sahibi 26 Kasım 2026 Perşembe günü sunucularda düzenli yedeği onayladı (E-7) |
| Ç-9 | `ci.yml` PR kapısı | Kapı yalnız siteyi ve `press-ai` paketini sınıyordu | Bu iş dağıtım testlerini kapıya ekledi. Backend testleri yine yalnız Jenkins'te koşar |

Bu belge karar sitesini değiştirmedi. Düzeltmeleri orkestratör ayrı bir işle yapar.

## Canlıya çıkışın önündeki engeller

| No | Engel | Önerilen çözüm | Sahibi |
| --- | --- | --- | --- |
| E-1 | Press'in sunucu kurma akışı Frappe 16'da çalışmıyor. 23 Kasım 2026 Pazartesi günü üretim imajında ansible-core 2.21.6 yerel bir oyunu çalıştırdı. Gerçek sunucu kurma denenmedi | MVP'de Press sunucu kurmaz. DevOps sorumlusu ilk kurulumda `deploy/host/hardening.yml` dosyasını çalıştırır. Kiracı sitesini DevOps sorumlusu ilk kurulumda elle açar. Kurma akışı hazırlık sunucusunda ayrıca sınanır | press-tr işi ve DevOps sorumlusu |
| E-2 | Press üretim imajı yazıldı ve Colima'da denendi ([Press imajı belgesi](press-imaji.md)). Press yalnız `ATONOTA_PRESS_ENABLED=1` olan ortamda açılır. Anahtar bütün ortamlarda bugün 0'dır. `remote/backup` Press sitesini yedekler (CC-P176). Press açıkken `remote/apply` Press sitesinde de `bench migrate` çalıştırır. `remote/restore` iki Press veritabanını geri yükler. Yedekte Press dosyası yoksa geri yükleme hiçbir şeyi değiştirmeden durur (CC-P181). Kalan iş şudur: `remote/site-probe.py` Press sitesinin ayarlarını denetlemez. Press'in migrate adımı Press'in kendi denetimi için internetten chromedriver indirmeye çalışır. İmaj sunucuda ve amd64'te denenmedi. Telegram yaması (0004) Press'in uyarılarını kapatır. Uyarı yalnız hata kaydına düşer. Örneğin bir sunucu düşerse kimse uyarıyı görmez | press-tr işi betiklere Press sitesini ekler. Ekleme bitmeden `release.py` rc ve prod'da anahtarı reddeder. Sunucudaki `remote/apply` de aynı kuralı yeniden denetler. Press açılmadan önce başka bir uyarı kanalı belirlenir. Kanal belirlenmeden hiçbir ortamda `ATONOTA_PRESS_ENABLED=1` yazılmaz. DevOps sorumlusu Press sitesini alpha'da elle açar. Açılışta üç denemeyi yapar. Press Keycloak'a genel adresle ulaşmalıdır (`keycloak_internal_url` boştur). `press-web` identity-sync'e `press-identity` ağından ulaşmalıdır. Masa Tailscale'den açılmalı ve birkaç ekran çalışmalıdır. `press_tr`, yolun yöntemini adlandırmayan `cmd` alanını reddeder (O-55). Bir ekran bu yüzden bozulursa ekran ve istek bu satıra yazılır. Sonucu bu satıra yazar | press-tr işi ve DevOps sorumlusu. Uyarı kanalının sahibi DevOps sorumlusudur |
| E-3 | Arka uç tarafı hazır. `/panel` sayfası Vite listesini okur ve `/panel/assets/` dosyalarını yükler. Arayüz henüz bu adrese göre ayarlanmadı | atonota-web işi altı ayar yapar. (1) Yönlendiricinin kök yolu `/panel` olur. (2) Ant Design `ConfigProvider` nonce'u `csp-nonce` öğesinin `.nonce` özelliğinden alır. (3) Küçük dosyalar `data:` adresine çevrilmez. Gerekirse `build.assetsInlineLimit: 0` verilir. (4) Kök öğenin kimliği `root` olur. (5) `public/` klasörü kullanılmaz. Ön vekil `/panel/<ad>` adresini sunmaz. (6) Yerel derleme de `--base=/panel/ --manifest` kullanır. Jenkins bu seçenekleri zaten verir. Ayrıca atonota-web işi tarayıcıda politika ihlali olup olmadığını denetler. Örneğin `setAttribute('style', ...)` ile yazılan stil engellenir | atonota-web işi |
| E-4 | Çözüldü. Listeler `deploy/settings/` klasöründedir. Dağıtım eksik ayarda durur ("Üretim ayarları" bölümü). Gerçek değerleri sunucuya yazmak kaldı | DevOps sorumlusu sırları sunucuya yazar | DevOps sorumlusu |
| E-5 | CI'da güvenlik kapısı yok (O-29) | `docs/handoff/ci-security.md` işleri Jenkins kapılarına eklenir | DevOps sorumlusu |
| E-6 | identity-sync testleri CI'da koşmuyor | Testler Jenkins kapılarına eklenir | DevOps sorumlusu |
| E-7 | Proje sahibi 26 Kasım 2026 Perşembe günü karar verdi. Frappe zamanlayıcısı ve düzenli yedek sunucularda açıktır. Geliştirme Mac'inde zamanlanmış iş kurulmaz. Sunucuda kurulum henüz yapılmadı. Çalışma durumu doğrulanmadı | DevOps sorumlusu zamanlayıcıyı sunucuda `COMPOSE_PROFILES=scheduler` ile açar. Düzenli yedeği de sunucuda kurar. Sorumlu, ayrı sunucu işinde sonucu doğrular. Bu görev yalnız kaynak payını hesaplar | DevOps sorumlusu |
| E-8 | Üretim işçi sayısı ölçülmedi | DevOps sorumlusu rc'de yük ölçer. `ATONOTA_GUNICORN_WORKERS` değerini ölçümle seçer | DevOps sorumlusu |
| E-9 | Gerçek servislerle uçtan uca test yok | Uçtan uca test beta'da gerçek Keycloak ve kiracıyla koşar | integration-e2e işi |
| E-10 | Dört Press sunucusu ve `b3d` makinesi var. Jenkins `b3d` makinesinde kurulu, ama Jenkins GitHub'a ve Press'e bağlı değil. Jenkins'te dört iş tanımlı, ama dağıtım anahtarları eklenmedi. MVP testleri `b3d` makinesinde koşar. GHCR hesabının durumu bilinmiyor ("Bugünkü durum" bölümü, 3 Aralık 2026) | Devir notundaki adımlar uygulanır. Jenkins işleri hat dosyasını `atonota/corecore` deposundan okur | DevOps sorumlusu |
| E-11 | GoDaddy'nin `*.app.alpha` gibi çok katlı joker kaydı kabul ettiği doğrulanmadı | Kayıt girilirken denenir. Kabul edilmezse her kiracı için ayrı A kaydı girilir | Alan adı sorumlusu |
| E-12 | E-posta aktarma sunucusu seçilmedi (G-47) | SMTP sağlayıcısı seçilir. Sırlar `keycloak.env` dosyasına yazılır | DevOps sorumlusu |
| E-13 | Arayüz ve arka uç ayrı taşınır. Bir ortamda uyumsuz ikili oluşabilir | Bir ortamda önce arka uç taşınır. Arayüz arka ucun sözleşmesini aşmaz | Orkestratör |
| E-14 | Gerçek müşteri verisi için karar yoktur. KVKK aktarım bildirimi ve VERBİS kaydı da bitmedi | prod ortamına yalnız deneme verisi girer (26 Kasım 2026). Gerçek veri için önce proje sahibi karar verir. Sonra hukuk onayı alınır | Hukuk ve ürün sahibi |
| E-15 | Üretim imajları Mac'te arm64 ile denendi. Hetzner sunucuları amd64 olabilir | `build-release` bütün imajları `linux/amd64` için derler. arm64 derleme ajanı QEMU öykünmesiyle derler. Sunucular amd64 olur. arm64 sunucu seçilirse önce Go bağımlılıkları sabitlenir. Ayrıntı [Press imajı belgesindedir](press-imaji.md) | DevOps sorumlusu |
| E-16 | identity-sync üretimde yalnız iç ağda HTTP ile açılır. Üç bağlantı bu servise ulaşmalıdır. Bunlar Keycloak olayları, telefonun oturum kapatma isteği ve Press'in silme isteğidir. Press'in silme isteği 23 Kasım 2026 Pazartesi günü çözüldü. `press-web` ile identity-sync ayrı bir ağı paylaşır. Ağın adı `press-identity` olur. Bu ağda yalnız bu iki servis vardır. Ağın internete çıkışı yoktur (`internal: true`). `identity_sync_url` değeri `http://identity-sync:6115` olur. Gerekçe şudur. identity-sync internete açılsaydı silme ve oturum kapatma uçları da açılırdı. identity-sync `press-internal` ağına girseydi Press'in Redis'ine ulaşırdı. O Redis parolasızdır. Ayrı ağ yalnız gereken bağlantıyı açar. Ters yön de kapalı bir ağdır. identity-sync, Press'e `identity-press` ağından ulaşır (O-55). Bunu `test_press_image.py` denetler. Diğer iki bağlantı için geçerli değer henüz yok. Bunlar `KC_SPI_EVENTS_LISTENER__WEBHOOK__URL` ve `mobile_identity_sync_url` değerleridir. İkisi HTTPS ister | Keycloak olayları ve telefon isteği için iç ağda TLS tasarlanır. Başka bir yol da vardır. Ön vekilde yalnız iç ağa açık bir ad açılır. identity-sync hiçbir yolda internete açılmaz | identity-sync işi ve DevOps sorumlusu |

## Neler sınandı

- `deploy/tests/test_release.py` dosyası paket kurallarını ve taşıma denetimini sınar.
- `deploy/tests/test_remote.py` dosyası sunucu betiklerini sınar. Test sahte bir `docker` komutu kullanır. Test dağıtım sırasını, bağları ve geri dönüşü denetler. Test Linux'ta koşar.
- Geri dönüş testleri her aşamadaki hatayı ayrı sınar. Örneğin eksik dosya, imaj indirme hatası, yedek hatası, yarım taşıma ve sağlık hatası sınanır.
- Aynı paketin yeniden taşınması sınanır. Yarım taşımada yeniden taşıma reddedilir. Bekleyen bağ kalır ve sonraki paket kurulmaz. `resume` yolu iki aşamadan ayrı sınanır.
- `deploy/tests/test_jenkins_side.py` dosyası Jenkins tarafını sınar. Test sahte `ssh` ve `scp` komutları kullanır. Test uzak komutun tırnaklandığını denetler. Test Jenkins dosyalarının anahtar ve aşama kurallarını da denetler.
- Sunucuya giden her dosyanın paketten geldiği sınanır. Değişmiş, eksik ya da başka commit'ten gelen dağıtım dosyası iş bağlanmadan reddedilir.
- Üretim kiracı imajı yerelde derlendi. İçinde `panel.bundle.css` ve `panel-focus.bundle.js` dosyaları var.
- Jenkins dosyaları Jenkins'in kendi denetleyicisinden geçti.
- `deploy/tests/test_settings.py` dosyası listelerin eksiksiz olduğunu ve sunucu denetimini sınar.
- Sunucu betiği testleri eksik sır dosyasını, eksik anahtarı ve eksik site ayarını sınar. Eksik sırda hiçbir `docker` komutu çalışmaz. Eksik site ayarında eski sürüm durmaz.
- `/panel` sayfası yerel Frappe web sürecinde denendi. Sayfa Vite listesindeki dosyaları yükledi. Liste yokken yer tutucu göründü.

Şunlar sınanmadı:

- Gerçek sunucuda dağıtım.
- Gerçek veritabanında geri yükleme.
- Keycloak ve identity-sync imajlarının üretim derlemesi.
- Ön vekilin gerçek sertifika alması.
- Gerçek Jenkins'te onay, saklanan kopya ve arşivden kopya alma adımları. Jenkins denetleyicisi yalnız sözdizimini sınar.
