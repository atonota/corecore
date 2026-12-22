# G-55 veritabanı sunucusu ayarı, binlog ve denetim günlüğü

Bu not canlı adımları anlatır. Adımları kıdemli DevOps sorumlusu uygular.
Adımlar önce yetkili deneme ortamında denenir.
Bu ayarlar henüz gerçek sunucuda denenmedi.

## Kaynaklar

- Sabit ayarlar `dev/db_server_settings.json` dosyasında durur.
- Hesap betiği `dev/db_server_settings.py` dosyasıdır.
- Betik işçi sayılarını `dev/worker_sizing.json` dosyasından okur. Bu dosya G-50 dosyasıdır.
- Testler `dev/tests/test_db_server_settings.py` dosyasındadır.
- Geri dönüş tatbikatı `dev/binlog_drill.py` dosyasıdır.

Betikler yalnız Python'un kendi parçalarını kullanır. Hesap betiği ağa çıkmaz.

## Ayarlar

Ayar dosyası şu değerleri taşır:

- Performans şeması açıktır.
- Fiziksel yedek açıktır.
- Binlog 7 gün saklanır. Bu bir başlangıç değeridir.
- Binlog dizinleme açıktır.
- Denetim günlüğü açıktır. Günlük yalnız yazma işlerini tutar.
- Denetim günlüğü 365 gün saklanır.
- Bellek ayırıcı jemalloc olur.
- Geçici tablo sınırı 64 MiB olur.
- Yavaş sorgu eşiği 1 saniye olur. Press yavaş sorgu günlüğünü zaten açar. MariaDB eşiği varsayılan olarak 10 saniyedir. Bu bir deneme değeridir (G-149).

Yalnız yazma işi şu demektir: Günlük okuma sorgularını yazmaz. Günlük tablo değişikliğini ve veri değişikliğini yazar.

## İki hesaplı değer

Bellek havuzu sunucunun belleğine göre hesaplanır.

- Hedef, belleğin yüzde 65'idir.
- Değer 128 MiB'lik parçalara yuvarlanır.
- Sonuç yüzde 60 ile yüzde 70 arasında kalır.
- Bellek bu aralığa sığmayacak kadar küçükse betik durur.

Bağlantı üst sınırı işçi sayısından hesaplanır.

1. Betik her bench için en çok web işçisini thread sayısıyla çarpar.
2. Betik buna en çok arka plan işçisini ekler.
3. Betik her bench için zamanlayıcıya 1 bağlantı ekler.
4. Betik bu toplamı bench sayısıyla çarpar.
5. Betik sonuca 50 bağlantılık pay ekler.

Değerleri şu komut gösterir. Örnekte sunucunun belleği 16 GiB'tır. Sunucuda 2 bench vardır.

```sh
python3 -I dev/db_server_settings.py --ram-gib 16 --benches 2
```

Çıktının iki bölümü vardır. `database_server` bölümü sunucu kaydının alanlarıdır. `mariadb_system_variables` bölümü sistem değişkenleridir.

## Canlı adımlar

1. Sunucunun belleğini ve bench sayısını öğrenin.
2. Komutu bu iki değerle koşun.
3. Çıktıdaki alanları sunucu kaydına yazın.
4. Sistem değişkenlerini aynı kaydın değişken tablosuna yazın.
5. Sunucuda `SHOW GLOBAL VARIABLES` çıktısını alın.
6. Çıktıyı betiğin değerleriyle karşılaştırın.
7. Sonucu görev kaydına yazın. Parola ve bağlantı bilgisini yazmayın.

## Doğrulanmamış noktalar

- Alan adları gereksinim metninden alındı. Kurulu sürümün alan adları canlıda doğrulanmadı.
- Bellek sınırı alanları için değer seçilmedi. Değerler yük ölçümünden sonra seçilir. Bu ölçüm G-149 işidir.
- Yedek sunucuya kopya kurulumu bu işin dışında kaldı.
- Binlog saklama günü için müşteri kararı yoktur. 7 gün başlangıç değeridir.

## Binlog'dan geri dönüş tatbikatı

Tatbikat yalnız geliştirme Mac'inde koşar. Tatbikat sunucuya ve çalışan geliştirme yığınına dokunmaz.

Tatbikat şu adımları yapar:

1. Betik geçici bir veritabanı kapsayıcısı açar. Kapsayıcının ağı yoktur.
2. Betik ilk satırları yazar ve tam yedek alır.
3. Betik yeni satırlar yazar ve bazı satırları değiştirir. Bu işler son saatin işlerini temsil eder.
4. Betik tablonun durumunu kaydeder. Sonra veritabanını siler. Bu adım kazayı temsil eder.
5. Betik yedeği geri yükler.
6. Betik binlog'u kazadan hemen önceki noktaya kadar yeniden oynatır.
7. Betik bütün satırları kimlik sırasıyla okur. Satırları kaydettiği satırlarla tek tek karşılaştırır. Satırlar aynıysa sonuç "pass" olur.
8. Betik kendi açtığı kapsayıcıyı ve verisini her durumda siler.

Betik kapsayıcıyı açılışta aldığı kimlikle siler. Kapsayıcı açılamazsa betik hiçbir kapsayıcıyı silmez.

Betik Docker'a her çağrıda yerel Colima profilini açıkça verir. Varsayılan profil `colima-factory` profilidir. `FS_COLIMA_PROFILE=default` ya da `--profile default` ile `colima` profili seçilir.

Tatbikatı şu komutla koşun:

```sh
python3 -I dev/binlog_drill.py --result sonuc.json
```

Komut "pass" sonucunda 0 koduyla çıkar. Öteki sonuçlarda 1 koduyla çıkar.
