# DNS kayıt taslağı: corecore.dev ve idpass.dev

Bu belge DNS kayıtlarının taslağıdır. Belge 30 Kasım 2026 Pazartesi günü yazıldı.
Kaynak iş AJA-4475 kaydıdır. Üst iş AJA-4455 kaydıdır.

DNS, alan adını sunucu adresine bağlayan kayıt sistemidir.
Taslak henüz uygulanmadı. Hiçbir DNS kaydı değişmedi.

## Uygulama sırası

Kayıtlar şu sırayla açılır:

1. Hüseyin Cengiz taslağı kesinleştirir. Bilinmeyen değerleri Hüseyin Cengiz yazar.
2. Asistan Hüseyin GoDaddy'ye girer. Asistan Hüseyin kesin kayıtları GoDaddy'ye girer.
3. Hüseyin Cengiz sonucu doğrular. Her adın doğru sunucuya gittiğini Hüseyin Cengiz denetler.

## Kaynaklar

- `docs/dagitim/ortamlar.md` belgesindeki "Alan adı haritası" tablosu.
- `deploy/release.py` dosyasındaki `load_environments` işlevi.
- `docs/dagitim/ortamlar.md` belgesindeki "Hetzner yerleşimi" tablosu.

## Kurallar

- Alt alan adı düzeni bugünkü gibi kalır. Yalnız taban alan adı değişir.
- Ürünün taban alan adı `corecore.dev` adresidir.
- Kimlik ürününün alan adı `idpass.dev` adresidir.
- Sunucu adresini ve IP değerini Hüseyin Cengiz belirler. Bu belge değer uydurmaz.
- Tablodaki "A" kaydı adı IPv4 adresine bağlar.
- IPv6 açılırsa aynı ad için "AAAA" kaydı da eklenir. Bu kararı Hüseyin Cengiz verir.

## Ürün kayıtları: prod

| Tür | Ad | Değer | Ortam | Not |
| --- | --- | --- | --- | --- |
| A | `corecore.dev` | Hüseyin Cengiz belirler | prod | Tanıtım sayfasının adresidir. Prod sunucusuna gider. |
| A | `press.corecore.dev` | Hüseyin Cengiz belirler | prod | Press adresidir. Prod sunucusuna gider. |
| A | `*.app.corecore.dev` | Hüseyin Cengiz belirler | prod | Kiracı bölgesidir. Bu kayıt joker kayıttır. |
| A | `demo.app.corecore.dev` | Hüseyin Cengiz belirler | prod | İlk kiracıdır. Joker kayıt bu adı da kapsar. |
| A | `ci.corecore.dev` | Hüseyin Cengiz belirler | ortak | Jenkins adresidir. Yalnız GitHub bildirimini alır. |

Joker kayıt, bir bölgedeki bütün adları tek kayıtla karşılar.
Örneğin `*.app.corecore.dev` kaydı `demo.app.corecore.dev` adını da karşılar.
Hüseyin Cengiz ayrı kaydı gereksiz bulursa `demo.app.corecore.dev` satırını siler.

## Ürün kayıtları: deneme ortamları

alpha ve beta ortamları aynı deneme sunucusunu paylaşır. rc ortamının kendi sunucusu vardır.

| Tür | Ad | Değer | Ortam | Not |
| --- | --- | --- | --- | --- |
| A | `alpha.corecore.dev` | Hüseyin Cengiz belirler | alpha | alpha ortamının temel adıdır. |
| A | `press.alpha.corecore.dev` | Hüseyin Cengiz belirler | alpha | alpha Press adresidir. |
| A | `*.app.alpha.corecore.dev` | Hüseyin Cengiz belirler | alpha | alpha kiracı bölgesidir. |
| A | `demo.app.alpha.corecore.dev` | Hüseyin Cengiz belirler | alpha | alpha ilk kiracısıdır. Joker kayıt bu adı da kapsar. |
| A | `beta.corecore.dev` | Hüseyin Cengiz belirler | beta | beta ortamının temel adıdır. |
| A | `press.beta.corecore.dev` | Hüseyin Cengiz belirler | beta | beta Press adresidir. |
| A | `*.app.beta.corecore.dev` | Hüseyin Cengiz belirler | beta | beta kiracı bölgesidir. |
| A | `demo.app.beta.corecore.dev` | Hüseyin Cengiz belirler | beta | beta ilk kiracısıdır. Joker kayıt bu adı da kapsar. |
| A | `rc.corecore.dev` | Hüseyin Cengiz belirler | rc | rc ortamının temel adıdır. |
| A | `press.rc.corecore.dev` | Hüseyin Cengiz belirler | rc | rc Press adresidir. |
| A | `*.app.rc.corecore.dev` | Hüseyin Cengiz belirler | rc | rc kiracı bölgesidir. |
| A | `demo.app.rc.corecore.dev` | Hüseyin Cengiz belirler | rc | rc ilk kiracısıdır. Joker kayıt bu adı da kapsar. |

## Kimlik kayıtları: idpass.dev

| Tür | Ad | Değer | Ortam | Not |
| --- | --- | --- | --- | --- |
| A | `login.idpass.dev` | Hüseyin Cengiz belirler | prod | Giriş ekranının adresidir. |
| A | `api.idpass.dev` | Hüseyin Cengiz belirler | prod | Program geçidinin adresidir. |
| A | alpha kimlik adresi | Hüseyin Cengiz belirler | alpha | Ad henüz belirlenmedi. Notu aşağıda okuyun. |
| A | beta kimlik adresi | Hüseyin Cengiz belirler | beta | Ad henüz belirlenmedi. Notu aşağıda okuyun. |
| A | rc kimlik adresi | Hüseyin Cengiz belirler | rc | Ad henüz belirlenmedi. Notu aşağıda okuyun. |

### Deneme ortamlarının kimlik adları için not

Proje sahibi yalnız iki kimlik adresi belirledi. Bu adresler `login.idpass.dev` ve `api.idpass.dev` adresidir.
Deneme ortamlarının kimlik adları için karar yoktur.
Bu yüzden belge bu adları uydurmaz. Adları ve değerleri Hüseyin Cengiz belirler.

## Bu belgenin dışında kalanlar

- Kod, klasör, komut ve ortam değişkeni adları bu belgeyle değişmez.
- Marka ayar dosyası ve sürüm betiği bu belgeyle değişmez.
- Kodun ürettiği giriş adresi bugün eski biçimdedir. Kodu değiştirme kararı ayrı bir iştir.
- Eski ad `atonota.net` adresidir. Eski adın kayıtları bu taslağın konusu değildir.
- Bu belgede şifre, anahtar ve başka gizli bilgi yoktur.
