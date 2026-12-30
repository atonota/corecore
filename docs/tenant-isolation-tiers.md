# Kiracı yalıtım kademeleri

Bu belge G-147 gereksinimini anlatır. Görev kodu CC-P358'dir.

Kiracı, platformda kendi sitesi olan şirkettir.
Yalıtım kademesi, kiracının öteki kiracılardan ne kadar ayrı çalıştığını gösterir.

## Kademe nerede tutulur

Her kiracının bir “Site” kaydı vardır.
press_tr bu kayda “Requested Isolation Tier” alanını ekler. Alanın kod adı `ptr_requested_isolation_tier` olur.
Alan, operatörün bu kiracı için istediği kademeyi tutar.
Alan, kademenin kurulduğunu kanıtlamaz. Kanıt, “Deneme sonucu” bölümündeki gerçek denemedir.
Alan 1, 2 ya da 3 değerini alır.
Alan boş kalırsa sistem 1. kademeyi yazar.
Başka bir değer girilirse sistem kaydı reddeder.
Kademeyi yalnız “Press Ops Admin” rolündeki operatör değiştirir. Öteki kullanıcıların değişikliği reddedilir.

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

`deploy/tenant_isolation.py` betiği yerel deneme kapsayıcısında 2. kademe bench'ini kurar.
Komut satırı yalnız 2. kademeyi kabul eder.
Betik kapsayıcıya yalnız `docker --context colima exec -i <kapsayıcı>` ile ulaşır.
Kapsayıcının adı `fs-cc-p358-<hizmet>-<sıra>` kalıbına uymalıdır. Örnek: `fs-cc-p358-bench-1`.
ssh, uzak sunucu ve boş ad reddedilir.

Betik ilk yazmadan önce iki kiracıyı birlikte denetler.
Bench klasörü, `site_config.json`, veritabanı kullanıcısı ya da veritabanı zaten varsa betik hiçbir şey yazmadan durur.
Böylece eski şifreleme anahtarı ve eski veritabanı parolası değişmez.
Veritabanı denetimi yönetici kullanıcısıyla çalışır. Yönetici parolası yanlış ya da boşsa betik yine yazmadan durur.
Dosya denetiminde yalnız 0 kodu “var”, boş hata çıktılı 1 kodu “yok” sayılır.
`docker exec` başka bir sonuç verirse betik hata verir ve hiçbir şey yazmaz.
Betik şu adımları uygular:

1. Kiracı için ayrı sistem kullanıcısı açar.
2. Bench klasörünü yalnız bu kullanıcıya açar.
3. Site ayar dosyasını 0600 izniyle yazar.
4. Ayrı veritabanını ve ayrı veritabanı kullanıcısını açar. Var olan kullanıcının parolasını değiştirmez.
5. Bu kullanıcıya yalnız kendi veritabanında yetki verir.
6. Kiracıya yeni bir şifreleme anahtarı üretir.

Parolalar süreç argümanında görünmez.
SQL komutları MariaDB istemcisine stdin üzerinden gider.
Parola, 0600 izinli geçici seçenek dosyasında durur. Dosya her çağrıdan sonra silinir.

Betik sonra iki kiracıyı dener:

1. Her kiracı önce kendi ayar dosyasını ve veritabanını açar. Açamazsa deneme düşer.
2. Birinci kiracı ikinci kiracının ayar dosyasını okumayı ve veritabanına bağlanmayı dener.
3. İkinci kiracı da aynı denemeyi birinci kiracıya karşı yapar.

Yalnız açık ret “denied” sayılır.
Eksik dosya ve bilinmeyen veritabanı “error” olur. Bu sonuç da denemeyi düşürür.
Herhangi bir deneme reddedilmezse betik 1 koduyla çıkar.
Süreç ve konteyner ayrımını betik denemez. Raporda bu iki alan `not_checked` yazar.

Betik yalnız yerel `*.localhost` sitelerini kabul eder.
Betik müşteri sunucusuna bağlanmaz.
3. kademe sunucusunu DevOps sorumlusu kurar. Betik bu sunucuyu açmaz.

## Deneme sonucu

Durum: `not_run`.

Neden: Bu PR'ın hazırlandığı ortamda Docker ve Colima kurulu değildir.
`docker --context colima` komutu burada çalışmaz. Tek kullanımlık kapsayıcı açılamadı.
Bu yüzden gerçek deneme yapılmadı. Burada tarih, sürüm ve JSON çıktısı yoktur.
Sonuç uydurulmadı.

Denemeyi Colima kurulu bir makinede şu komutla çalıştırın:

```bash
TENANT_DB_ROOT_PASSWORD=... python3 deploy/tenant_isolation.py \
  --first-site a.localhost --second-site b.localhost \
  --bench-container fs-cc-p358-bench-1 --db-container fs-cc-p358-db-1 --result result.json
```

Sonra bu bölüme şunları yazın: “Tarih:” satırı, “Sürümler:” satırında Colima, Docker ve MariaDB sürümleri ve `result.json` içeriği.
JSON içeriğini `json` dilli kod bloğuna koyun. Test bu bloğu okur ve biçimini denetler.

## Testler

Testler `deploy/tests/test_cc_p358.py` dosyasındadır.

- CC-P358-A: 2. kademedeki kiracı öteki kiracının dosyasını okumayı dener. Erişim reddedilir.
- CC-P358-B: 2. kademedeki kiracı öteki kiracının veritabanına bağlanmayı dener. Bağlantı reddedilir.

Testler sunucuyu ve MariaDB sunucusunu sahte nesnelerle temsil eder.
Sahte sunucu dosya iznini çekirdekle aynı kurala göre denetler.
Sahte MariaDB kullanıcıları ve yetkileri MariaDB gibi tutar.
