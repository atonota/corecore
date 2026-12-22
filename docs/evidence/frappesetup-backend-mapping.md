# Eski backend dalındaki commit'lerin eşlemesi

Bu not AJA-4563 işinin sonucudur. Not 22 Aralık 2026 Salı günü yazıldı.

## Neden

Ürün kodu eskiden `karacaismail/frappesetup` deposundaydı. Kod artık bu depodadır. Eski deponun `backend` dalında hâlâ commit'ler var. Hiçbir commit sessizce kaybolmamalı. Bu not her commit için bir karar verir.

## Ölçülen durum

- Eski deponun `backend` dalının ucu `93c38026` commit'idir.
- Eski deponun `main` dalının ucu `212c24cd` commit'idir.
- Bu deponun `main` dalının ucu `a3a3b7b3` commit'idir.

Eşleme şu commit'leri kapsar:

- `main..backend` aralığındadır.
- Birleştirme commit'i değildir.
- `backend/` klasörüne dokunur.

Bu koşula 1160 commit uyar.

## Yöntem

1. Bir betik her commit'in yazdığı dosya içeriklerini aldı.
2. Betik bu içerikleri bu deponun bütün geçmişinde aradı.
3. Bütün içerikler bulunursa commit "taşınmış" sayıldı.
4. Kalan 91 commit elle incelendi.
5. Her commit'in yaması bu deponun `main` dalında denendi. Sonuç tablodaki "Yama" sütunundadır.

Bazı yamalar "çakışır" sonucunu verdi. Bu yamaların dosyaları bu depoda sonradan değişti. Bu commit'ler doğrudan aktarılamaz. Taşıyan kişi değişikliği yeniden yazar.

Commit başlıkları aynen alıntılandı. Tek istisna `58e8dbc9` commit'idir. Başlığı D-13 kararının yasakladığı adı taşır. JSON dosyasında bu ad `[D-13 adı çıkarıldı]` ile değiştirildi.

## Sonuç

| Karar | Commit sayısı |
| --- | --- |
| Taşınmış | 1088 |
| Taşınacak | 64 |
| Eski | 8 |
| Toplam | 1160 |

Taşınacak ve eski commit'lerin 13 tanesi kimlik koduna dokunur. Kimlik kodu `identity/`, `platform_core/identity/` ve `libs/oidc_verify/` klasörleridir.

Tam liste [frappesetup-backend-mapping.json](frappesetup-backend-mapping.json) dosyasındadır. `deploy/tests/test_frappesetup_backend_mapping.py` testi listeyi denetler. Test her commit'in tek bir kararı olduğunu sınar.

## Sıradaki iş

Taşınacak commit'ler gruplara ayrıldı. Her grup ayrı bir PR ile taşınır. Her PR olağan kapılardan geçer. Önce beyaz etiket ve kiracı yönetim yolları grubu taşınır. Bu grup kullanıcının gördüğü adresleri değiştirir.

Eski commit'ler silinmez. Eski dal da silinmez. Kayıt bu notta kalır.

## Açık commit'ler

### Beyaz etiket ve kiracı yönetim yolları (2 ile 9 Aralık 2026 arası)

Bu grubun kararı “Taşınacak” oldu. Bu testler corecore'da yok. 0021 ve 0024 karar notları da yok. corecore'da bu numaralar başka notlara ait. Notlar yeni numara alır.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `1affe973` | 2 Aralık 2026 | hayır | temiz uygulanır | Karar notu 0024: idp pass hesap yönetimi iki yerde yapılır (AJA-5794) |
| `1e102622` | 2 Aralık 2026 | evet | çakışır | Beyaz etiket: kiracı yönetim adresleri testi, yeni yollar henüz yok (AJA-5545) |
| `219f8744` | 2 Aralık 2026 | hayır | çakışır | Beyaz etiket: kiracı 404 ve hata sayfaları ürün şablonunu kullanır (AJA-5546) |
| `34b270f6` | 2 Aralık 2026 | evet | çakışır | Kiracı istemcisi testleri iki dönüş adresini bekler (AJA-5434) |
| `3a3f4e1d` | 2 Aralık 2026 | hayır | çakışır | Kimlik sunucusu: hesap konsolu dış adreste kapandı, karar notu 0021 (AJA-5428) |
| `3acf8243` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı testi çift .html ekli yönetim yollarını dener, dış adres henüz 404 almıyor (AJA-5426) |
| `4d9fed35` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı testi .html ekli yönetim yollarını dener, dış adres henüz 404 almıyor (AJA-5426) |
| `6d8ca985` | 2 Aralık 2026 | evet | çakışır | Beyaz etiket: çatının beş bilgi çerezi yanıta yazılmaz (AJA-5430) |
| `71e0e5f4` | 2 Aralık 2026 | evet | çakışır | Kimlik eşitleme: davet e-postası panele dönmeli, düşen test (AJA-5447) |
| `79c946f3` | 2 Aralık 2026 | hayır | temiz uygulanır | Kimlik sunucusu: hesap konsolu dış adreste 404 almalı, düşen test (AJA-5428) |
| `8721c5f4` | 2 Aralık 2026 | evet | çakışır | Beyaz etiket: giriş adresleri yansız yola taşındı (AJA-5434) |
| `8b5cc874` | 2 Aralık 2026 | hayır | çakışır | Karar notu 0024: hassas işlerin tam listesi ayrı bölüm oldu (AJA-5873) |
| `8d5e9442` | 2 Aralık 2026 | hayır | temiz uygulanır | Beyaz etiket: hata sayfaları testi, sayfalar henüz yok (AJA-5546) |
| `a2bb78b4` | 2 Aralık 2026 | hayır | temiz uygulanır | Edge: kiracı yönetim yolları testi, dış adres henüz 404 almıyor (AJA-5426) |
| `a8cc3b3f` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı sitesinde /app ve /desk yalnız Tailscale'den açılır (AJA-5426) |
| `c1247adc` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı testi boşluk, denetim karakteri, ; ve # yollarını dener, dış adres henüz 404 almıyor (AJA-5426) |
| `c5dc1025` | 2 Aralık 2026 | evet | çakışır | Beyaz etiket: giriş adresleri testi, yeni yollar henüz yok (AJA-5434) |
| `cdf77f8a` | 2 Aralık 2026 | evet | çakışır | Kimlik eşitleme: davet e-postası kiracının paneline döner (AJA-5447) |
| `d753ce1c` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı dış adresinde birden çok .html ekli yönetim yolları da 404 alır (AJA-5426) |
| `e646a524` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı dış adresinde boşluk, denetim karakteri, ; ve # taşıyan yollar 404 alır (AJA-5426) |
| `edef49b3` | 2 Aralık 2026 | evet | temiz uygulanır | Canlı kimlik testi yeni dönüş adresini bekler (AJA-5434) |
| `f92d66b8` | 2 Aralık 2026 | evet | çakışır | Beyaz etiket: kiracı yönetim uçları yansız yoldan çağrılır (AJA-5545) |
| `fb10d9a7` | 2 Aralık 2026 | hayır | çakışır | Edge: kiracı dış adresinde .html ekli yönetim yolları da 404 alır (AJA-5426) |
| `c19bf493` | 9 Aralık 2026 | hayır | çakışır | AJA-6409: Edge panelin dört iç adresini yansız adla sunar |
| `d73309c5` | 9 Aralık 2026 | hayır | temiz uygulanır | AJA-6409: Panelin yansız yolları için kırmızı test |

### Devir notları (AJA-142, AJA-5159)

Bu grubun kararı “Taşınacak” oldu. DNS, yedek ve sır notları corecore'da yok. Öteki notlarda yazışma kanalı bölümü yok.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `2e548964` | 23 Kasım 2026 | hayır | çakışır | Devir notları: veri güvencesi, hazırlıkta uçtan uca sınama, kapasite, güvenlik açıkları, yayın ve dağıtım |
| `90cfbad6` | 23 Kasım 2026 | hayır | temiz uygulanır | DNS, yedek ve sır yönetimi devir notlarını yaz |
| `de079cd1` | 23 Kasım 2026 | hayır | çakışır | AJA-142 hazırlık sunucusu devir notlarını ekle |
| `c81c7df5` | 24 Kasım 2026 | hayır | çakışır | Yedek ve DNS devir notlarını QA bulgularına göre düzelt |
| `e788be1f` | 25 Kasım 2026 | hayır | çakışır | Hazırlık sunucusu notuna ilk kurulum adımlarını ekle |
| `179e0d5c` | 1 Aralık 2026 | hayır | çakışır | Devir notlarına yazışma kanalı bölümünü ekle (AJA-5159) |
| `46e5ce91` | 1 Aralık 2026 | hayır | temiz uygulanır | Devir notlarına yazışma kanalı bölümünü ekle (AJA-5159) |
| `8c2777de` | 1 Aralık 2026 | hayır | çakışır | Devir notlarına yazışma kanalı bölümünü ekle (AJA-5159) |

### G-128 kaynak defteri denetleyicisi (AJA-537 ile AJA-3107 arası)

Bu grubun kararı “Taşınacak” oldu. corecore'daki denetleyici daha basit. Bu sıkılaştırmalar corecore'da yok. `dev/source_ledger.py` dosyası da yok. Mimar ya taşır ya da eski sayar.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `0170cd47` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 JSON kaçış dizisiyle gizlenen (doğrulandı) işareti ve bozuk JSON için düşen test (AJA-557) |
| `0c8b8af7` | 24 Kasım 2026 | hayır | çakışır | G-128: denetleyicide açıklayıcı değişken adları |
| `0d9d99eb` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 satır tarihi için düşen test (AJA-537, 4. bulgu) |
| `102ca61d` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 görünmez karakterli (doğrulandı) işareti için düşen test (AJA-555) |
| `1b4961a7` | 24 Kasım 2026 | hayır | çakışır | G-128: ters bölü, kodlu bölü ve görünmez karakterli GitHub yolu reddedilir (AJA-552) |
| `36d18c27` | 24 Kasım 2026 | hayır | çakışır | G-128: taban yalnız küçülür, 12 dosya ve 63 işaret tavanı (AJA-537, 3. bulgu) |
| `3f2e2071` | 24 Kasım 2026 | hayır | çakışır | G-128: görünmez karakter (Cf ve Default_Ignorable) işaret aramasında da silinir (AJA-555) |
| `3f48041b` | 24 Kasım 2026 | hayır | çakışır | G-128: GitHub kaynağı yalnız commit kodu ya da sürüm etiketiyle geçer (AJA-537, 1. bulgu) |
| `48b5f640` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 hareketli dal kuralı için düşen test (AJA-537, 1. bulgu) |
| `4d9abe94` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 Markdown kodu ve HTML ile gizlenen (doğrulandı) işareti için düşen test (AJA-571) |
| `4e1db792` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 işaret araması için düşen test (AJA-537, 2. bulgu) |
| `72d12518` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 kaynak defteri denetimi için düşen test |
| `7ad8a607` | 24 Kasım 2026 | hayır | çakışır | G-128: denetim yalnız satır sonundan böler, Zl, Zp ve Cc karakterleri işaret aramasında silinir (AJA-562) |
| `85ee5cb9` | 24 Kasım 2026 | hayır | çakışır | G-128: satır kendi doğrulama tarihini taşıyabilir (AJA-537, 4. bulgu) |
| `87eae115` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 ters bölü, kodlu bölü ve görünmez karakter için düşen test (AJA-552) |
| `9882a4de` | 24 Kasım 2026 | hayır | çakışır | G-128: requirements.json çözülerek aranır, JSON kaçış dizisi işareti gizleyemez, bozuk JSON hata verir (AJA-557) |
| `a275f1ea` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 satır ayıran karakterle gizlenen (doğrulandı) işareti için düşen test (AJA-562) |
| `a944bd43` | 24 Kasım 2026 | hayır | çakışır | G-128: işaret araması harf büyüklüğüne duyarsız, atıf işaretin kendi parantezinde (AJA-537, 2. bulgu) |
| `bdc51de8` | 24 Kasım 2026 | hayır | çakışır | G-128: Markdown okurun gördüğü metin olarak aranır, HTML yorumu, etiket, karakter kodu ve vurgu işareti (doğrulandı) işaretini gizleyemez (AJA-571) |
| `cce1324a` | 24 Kasım 2026 | hayır | çakışır | G-128: nokta parçalı GitHub bağlantısı reddedilir (AJA-550) |
| `d80eede1` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 nokta parçalı GitHub bağlantısı için düşen test (AJA-550) |
| `dbcc0b45` | 24 Kasım 2026 | hayır | temiz uygulanır | G-128: kaynak defteri denetleyicisi ve atıfsız işaret tabanı |
| `ef0db68e` | 24 Kasım 2026 | hayır | çakışır | Test: G-128 taban dosyası yalnız küçülebilir, düşen test (AJA-537, 3. bulgu) |
| `0e45412c` | 26 Kasım 2026 | hayır | çakışır | Test: G-128 defter tarihi site biçiminde okunur, KD-06A numarası ve proje belgesi türü için düşen test (AJA-1152) |
| `2e1ba4f6` | 26 Kasım 2026 | hayır | çakışır | G-128: defter tarihi site biçiminde okunur, KD-06A numarası ve proje belgesi türü tanınır, backend satırları kendi tarihini taşır (AJA-1152) |
| `1504d04c` | 29 Kasım 2026 | hayır | çakışır | G-128 açıklama dili için test ekle (AJA-3107) |
| `fab19fcd` | 29 Kasım 2026 | hayır | çakışır | G-128 kod açıklamalarını İngilizce yaz (AJA-3107) |

### Kimlik teması yorum çevirisi (AJA-1474)

Bu grubun kararı “Taşınacak” oldu. corecore teması identity adıyla yeniden kuruldu. Temada Türkçe yorum hâlâ var.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `23a62c4e` | 27 Kasım 2026 | evet | çakışır | Yorum çevirisi: backend/identity yorumları İngiliz İngilizcesi oldu (AJA-1474) |

### Liste sorgusu sınırı (AJA-1330, AJA-3470)

Bu grubun kararı “Taşınacak” oldu. `dev/tests/test_list_query_limits.py` dosyası corecore'da yok.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `0211df7e` | 27 Kasım 2026 | evet | temiz uygulanır | Liste sınırı: get_all çağrılarına sınır ya da gerekçe (AJA-1330) |
| `4da5ed67` | 30 Kasım 2026 | evet | çakışır | Düzeltme: çift çeviri satırı silindi, üç liste sorgusuna sınır nedeni yazıldı (AJA-3470) |

### İzin çifti ve sayfa girdisi düzeltmesi

Bu grubun kararı “Taşınacak” oldu. Düzeltme corecore'da görülmedi. Taşıyan kişi önce AJA-7175 işiyle karşılaştırır.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `c460e4c3` | 27 Kasım 2026 | hayır | çakışır | İzin çiftlerinin sırasını ve sayfa girdisini düzelt |

### Güvenlik onay özetleri

Bu grubun kararı “Eski” oldu. Onay özeti koddan üretilir. Kod taşınınca özet corecore'da yeniden üretilir. Eski özet corecore koduna uymaz.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `1bc4dcea` | 24 Kasım 2026 | evet | çakışır | G-163: çıkış yenileme belirtecini silmeli testi (önce düşer), çeviri adı ve platform onay özeti |
| `27bb77c0` | 24 Kasım 2026 | hayır | çakışır | G-163: Bandit B105 istisnaları, kimlik oturum denetimi alan adları ve sahte test belirteçleri |
| `fc30d3ad` | 24 Kasım 2026 | hayır | çakışır | Semgrep onay özetini yenile: platform_core, decision_api.py satır 105 (bağımsız güvenlik incelemesi AJA-366) |
| `71bc3475` | 1 Aralık 2026 | hayır | çakışır | Güvenlik: Platform Core Semgrep onay özeti yenilendi (AJA-5371) |
| `058e9c44` | 2 Aralık 2026 | hayır | çakışır | Güvenlik: Platform Core Semgrep onay özeti yenilendi (AJA-5784) |
| `5b2fd62b` | 2 Aralık 2026 | hayır | çakışır | Güvenlik kapısı: kiracı yönetim yolu testinin 9 Bandit bulgusuna istisna kaydı (AJA-5720) |
| `947a56f7` | 2 Aralık 2026 | hayır | çakışır | Güvenlik: Platform Core Semgrep onay özeti backend ucuyla yenilendi (AJA-5958) |
| `a8653bdf` | 2 Aralık 2026 | hayır | çakışır | Güvenlik kapısı: hesap konsolu testinin 9 Bandit bulgusuna istisna kaydı (AJA-5634) |

### Büyük dosya temizliği (AJA-1329)

Bu grup elle incelendi. Grubun kararı “Taşınmış” oldu. Aynı konu başlığıyla corecore geçmişinde var.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `9706890d` | 27 Kasım 2026 | hayır | çakışır | Test: büyük dosya temizliği turda sınırlı iş işler (AJA-1329) |
| `d199f596` | 27 Kasım 2026 | hayır | çakışır | Büyük dosya temizliği parça parça çalışır (AJA-1329) |

### G-160 üyelik ve kurumsal giriş (AJA-363, AJA-391)

Bu grup elle incelendi. Grubun kararı “Taşınmış” oldu. İş kimliği corecore geçmişinde ve dosyalarında var. Dosyalar sonra corecore'da değişti.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `ab2ca8df` | 24 Kasım 2026 | evet | çakışır | G-160: rol dosyası kiracıyla sınırlandı, kuruluş kimliği tanımlandı (AJA-391) |
| `d5519905` | 24 Kasım 2026 | evet | çakışır | G-160: üyelik kaydı, kurumsal giriş rolü ve onay denetimi (AJA-363) |

### G-163 güçlü giriş ve oturum kapanışı

Bu grup elle incelendi. Grubun kararı “Taşınmış” oldu. Dosyalar corecore'da aynı yolda var. corecore dosyaları sonraki işlerle değiştirdi.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `04107191` | 24 Kasım 2026 | evet | çakışır | G-163 madde 1: yönetici her girişte güçlü anahtar gösterir, TOTP yetmez |
| `3a77dc4b` | 24 Kasım 2026 | evet | çakışır | G-163 madde 1: yönetici oturumu yalnız acr=admin ile açılır |
| `52c273ba` | 24 Kasım 2026 | evet | çakışır | G-163 inceleme bulguları testleri (önce düşer) |
| `58a5a3f4` | 24 Kasım 2026 | evet | çakışır | G-163 madde 1 ve 2: mevcut testler yeni giriş kuralına uyar |
| `971ce8da` | 24 Kasım 2026 | evet | çakışır | G-163 madde 1 testleri: ret sayfası, e-posta bağlantısı ve kayıt adımı denetimleri (önce düşer) |
| `a4fce9ad` | 24 Kasım 2026 | evet | çakışır | G-163 madde 3 testi (önce düşer): Keycloak oturumu kapanınca Frappe oturumu kapanır |
| `a5ff15dd` | 24 Kasım 2026 | evet | çakışır | G-163 madde 3: Keycloak oturumu kapanınca Frappe oturumu da kapanır |
| `a62a2d34` | 24 Kasım 2026 | evet | çakışır | G-163 madde 1 testleri: yönetici güçlü anahtar adımı ve yalnız geçiş anahtarı olan kullanıcı (önce düşer) |
| `a8dbf062` | 24 Kasım 2026 | evet | çakışır | G-163 madde 1 testi (önce düşer): yönetici yalnız acr=admin ile oturum açar |
| `d159712f` | 24 Kasım 2026 | evet | çakışır | G-163 madde 2 testi (önce düşer): hassas işlem taze ve güçlü giriş ister |
| `e056decc` | 24 Kasım 2026 | evet | çakışır | G-163 madde 2: hassas işlemler taze ve güçlü giriş ister |
| `faba1d55` | 24 Kasım 2026 | evet | çakışır | G-163 inceleme bulguları düzeltildi |

### Yanıt başlığı temizliği (AJA-5429)

Bu grup elle incelendi. Grubun kararı “Taşınmış” oldu. corecore'daki deploy/compose/Caddyfile aynı kuralı AJA-5429 ve AJA-6985 notuyla taşıyor.

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `32ecaf6e` | 2 Aralık 2026 | hayır | çakışır | Edge: çatı adını taşıyan yanıt başlıkları ve Link başlığı silinir (AJA-5429) |
| `bf7a7859` | 2 Aralık 2026 | hayır | çakışır | Edge: çatı adını taşıyan yanıt başlıklarının testi yazıldı, kural henüz yok (AJA-5429) |

### Özet sorgusu sınırı ve bayi listesi

Bu grup elle incelendi. Grubun kararı “Taşınmış” oldu. corecore'daki AJA-7175 işi aynı değişikliği yaptı (7036004e).

| Commit | Tarih | Kimlik | Yama | Konu |
| --- | --- | --- | --- | --- |
| `3a0077a6` | 27 Kasım 2026 | hayır | çakışır | Özet sorgularını sınırla ve bayi listesini sayfalara böl |

