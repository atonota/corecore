# Kiracı yalıtım kademeleri

Bu belge G-147 gereksinimini anlatır. Görev kodu CC-P358'dir.

Kiracı, platformda kendi sitesi olan şirkettir.
Yalıtım kademesi, kiracının öteki kiracılardan ne kadar ayrı çalıştığını gösterir.

## Kademe nerede tutulur

Her kiracının bir “Site” kaydı vardır.
press_tr bu kayda “Isolation Tier” alanını ekler. Alanın kod adı `ptr_isolation_tier` olur.
Alan 1, 2 ya da 3 değerini alır.
Alan boş kalırsa sistem 1. kademeyi yazar.
Başka bir değer girilirse sistem kaydı reddeder.

## Kademeler

1. Paylaşımlı bench: Bütün siteler aynı bench süreçlerinde çalışır.
2. Ayrı bench: Kiracının kendi bench'i, veritabanı kullanıcısı ve şifreleme anahtarı olur.
3. Ayrı sunucu: Kiracının kendi sunucusu, ağı ve sırları olur.

Bench, Frappe sitelerini çalıştıran klasör ve süreç grubudur.

## Her kademede ne paylaşılır

<!-- Bu tabloyu deploy/tenant_isolation.py içindeki markdown_table() üretir. -->

| Kademe | Süreç | Konteyner | Dosya | Ağ | Sır |
| --- | --- | --- | --- | --- | --- |
| 1. Paylaşımlı bench | Paylaşılır | Paylaşılır | Paylaşılır | Paylaşılır | Paylaşılır |
| 2. Ayrı bench, ayrı veritabanı kullanıcısı, ayrı şifreleme anahtarı | Ayrı | Ayrı | Ayrı | Paylaşılır | Ayrı |
| 3. Ayrı sunucu, ayrı ağ, ayrı sırlar | Ayrı | Ayrı | Ayrı | Ayrı | Ayrı |

Sütunların anlamı şöyledir:

- Süreç sütunu siteyi çalıştıran Frappe süreçlerini gösterir.
- Konteyner sütunu bu süreçlerin çalıştığı konteyneri gösterir.
- Dosya sütunu bench klasörünü, site ayarını ve özel dosyaları gösterir.
- Ağ sütunu konteynerin bağlı olduğu ağı gösterir.
- Sır sütunu veritabanı parolasını ve şifreleme anahtarını gösterir.

1. kademede Frappe her siteye ayrı veritabanı kullanıcısı verir.
Yine de bütün siteler aynı sistem kullanıcısıyla çalışır.
Bu yüzden her site öteki sitenin ayar dosyasını okuyabilir.
Sırlar bu nedenle paylaşılmış sayılır.

2. kademede kiracılar aynı sunucuda ve aynı ağda kalır.
Her kiracının ayrı sistem kullanıcısı olur.
Bench klasörünü yalnız bu kullanıcı açabilir. Klasörün izni 0700 olur.

## Kurulum ve denetim

`deploy/tenant_isolation.py` betiği 2. kademe bench'ini kurar.
Betik şu adımları uygular:

1. Kiracı için ayrı sistem kullanıcısı açar.
2. Bench klasörünü yalnız bu kullanıcıya açar.
3. Site ayar dosyasını 0600 izniyle yazar.
4. Ayrı veritabanını ve ayrı veritabanı kullanıcısını açar.
5. Bu kullanıcıya yalnız kendi veritabanında yetki verir.
6. Kiracıya yeni bir şifreleme anahtarı üretir.

Betik sonra iki kiracıyı birbirine karşı dener.
Birinci kiracı ikinci kiracının ayar dosyasını okumayı dener.
Birinci kiracı ikinci kiracının veritabanına bağlanmayı da dener.
İki deneme de reddedilmezse betik 1 koduyla çıkar.

Betik yalnız yerel `*.localhost` sitelerini kabul eder.
Betik müşteri sunucusuna bağlanmaz.
3. kademe sunucusunu DevOps sorumlusu kurar. Betik bu sunucuyu açmaz.

## Testler

Testler `deploy/tests/test_cc_p358.py` dosyasındadır.

- CC-P358-A: 2. kademedeki kiracı öteki kiracının dosyasını okumayı dener. Erişim reddedilir.
- CC-P358-B: 2. kademedeki kiracı öteki kiracının veritabanına bağlanmayı dener. Bağlantı reddedilir.

Testler sunucuyu ve MariaDB sunucusunu sahte nesnelerle temsil eder.
Sahte sunucu dosya iznini çekirdekle aynı kurala göre denetler.
Sahte MariaDB kullanıcıları ve yetkileri MariaDB gibi tutar.
