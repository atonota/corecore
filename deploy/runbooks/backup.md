# Yedekleme runbook'u

Bu belge bir ortamın yedeğini almayı ve yedeği denetlemeyi anlatır. Gereksinim G-114'tür.

## Amaç

Yedek, veriyi kayıptan korur. Yedekte şu parçalar vardır:

- her kiracı sitesinin veritabanı ve dosyaları,
- Keycloak veritabanı,
- eşitleme servisinin veritabanı,
- Press veritabanının dökümü,
- Press Agent veritabanının dökümü.

Press dökümleri yalnız Press açık olan ortamda alınır. Döküm, veritabanının dosyaya yazılmış kopyasıdır.

Press dökümleri GPG ile şifrelenir. GPG, dosyayı bir anahtar çiftiyle şifreleyen araçtır. Herkese açık anahtar sunucudadır. Gizli anahtar sunucuda durmaz.

Her Press dökümünün yanında bir özet dosyası vardır. Dosyanın adı dökümün adına `.sha256` eklenerek oluşur. Örneğin `press-db.sql.gpg.sha256` böyledir.

Yedeği `deploy/remote/backup` betiği alır. Betik her yedeğe bir `SHA256SUMS` dosyası yazar. Bu dosya dosyaların özetini tutar.

## Hedefler

Hedefler G-114 gereksinimindendir. Bu hedefler henüz ölçülmedi.

- Kiracı verisi için RPO en çok 24 saattir. RPO, kaybedilebilecek en uzun veri süresidir.
- Press ve Keycloak için RPO en çok 1 saattir. `deploy/compose/stack.yaml` içinde `tenant-db` ikili günlüğü (binlog) açıktır. `deploy/remote/binlog-backup` betiği mühürlenen ikili günlük dosyalarını şifreleyip sunucu dışı depoya kopyalar.
- RTO en çok 8 saattir. RTO, hizmetin geri gelmesi için geçen en uzun süredir.

## Görev sahibi

DevOps sorumlusu bu runbook'un sahibidir. DevOps sorumlusu kıdemli bir DevOps mühendisidir. Sunucudaki her adımı o yapar.

## Ön koşullar

1. DevOps sorumlusu sunucuya `deploy` kullanıcısıyla bağlanabilir.
2. Ortamın `tenant-web` ve `keycloak-db` container'ları çalışır.
3. rc ve prod için `/etc/atonota/<ortam>/offsite.env` dosyası vardır. Dosyanın anahtarları `deploy/settings/offsite.production.env.example` dosyasındadır.
4. `offsite.env` dosyasında `ATONOTA_IDENTITY_BACKUP_RECIPIENT` anahtarı vardır. Değer, GPG genel anahtarının 40 karakterlik parmak izidir. Bu anahtar yoksa yedek durur. O zaman sunucu dışı depoya hiçbir dosya gitmez.
5. Sunucuda yalnız GPG genel anahtarı bulunur. Özel anahtarı yedek sorumlusu saklar. Özel anahtarı Git'e ve günlüğe yazmayın.
6. Diskte yedek için yer vardır. `DiskSpaceLow` uyarısı açıksa önce yer açın.
7. Press açıksa `/etc/atonota/<ortam>/press-backup.env` dosyası vardır. Dosyanın anahtarları `deploy/settings/press-backup.production.env.example` dosyasındadır.
8. Press açıksa yedek anahtarının herkese açık parçası `deploy` kullanıcısının GPG anahtarlığındadır.

## Adımlar

1. Sunucuda ortamın şu anki sürüm klasörünü bulun. Klasör `/srv/atonota/<ortam>/backend-current` bağıdır.
2. Yedeği başlatın. Örnek komut prod içindir:

   ```sh
   /srv/atonota/prod/bin/backup prod /srv/atonota/prod/backend-current
   ```

3. Betik son satırda yedek klasörünü yazar. Bu yolu not edin.
4. Betik hata verirse çıktıyı okuyun. Sorunu giderip komutu yeniden çalıştırın.
5. `tenant-db` ikili günlük kopyasını almak için `deploy/remote/binlog-backup` betiğini çalıştırın. Örnek komut prod içindir:

   ```sh
   /srv/atonota/prod/bin/binlog-backup prod
   ```

6. Belirli bir saate geri dönüş denemesini yerel ortamda `deploy/binlog_backup.py` ile çalıştırın. Canlı sunucuya bağlanmayın.

Düzenli yedek sunucuda açıktır. Proje sahibi bunu 26 Kasım 2026 Perşembe günü onayladı (D-16). Düzenli yedeği DevOps sorumlusu sunucuda kurar. Depoda düzenli yedek kurulumu yoktur.

## Doğrulama

1. Yedek klasörüne girin. Şu komutu çalıştırın: `sha256sum --quiet --check SHA256SUMS`. Komut hiçbir şey yazmamalıdır.
2. Klasörde `release-id` dosyası olmalıdır. Kimlik dosyaları şifreli olmalıdır. Dosya adları `keycloak.dump.gpg` ve `identity-sync.sqlite3.gpg` olur.
3. Her kiracı sitesi için `tenant/<site>` klasörü olmalıdır.
4. Press açıksa klasörde `press-db.sql.gpg` ve `press-agent.sqlite3.gpg` dosyaları olmalıdır. İki dosyanın `.sha256` özet dosyası da olmalıdır.
5. rc ve prod için sunucu dışı kopyayı denetleyin. Betik bunu `rclone check` ile kendisi yapar. Çıktıda hata olmamalıdır.
6. İzleme sistemi `BackupMissing`, `OffsiteBackupMissing` ve `BinlogBackupStalled` uyarılarını kapalı göstermelidir.

## Depoda olmayan parçalar

Şu parçalar G-114'te geçer ama depoda henüz yoktur:

- imaj deposunun (Registry) yedeği,
- izleme sistemine son başarılı yedek zamanını yazan ölçüm.

Bu parçalar devir notundadır: `docs/handoff/g113-g114-monitoring-backup.md`.

## Kimlik yedeğini geri yükleme

`deploy/remote/restore` şifreli kimlik dosyalarını kendisi açar. Açılmış veri diske yazılmaz. Veri doğrudan container'a gider.

1. DevOps sorumlusu yedek özel anahtarını geri yüklemeden önce GPG anahtar halkasına alır.
2. Betik veritabanına dokunmadan önce iki dosyayı da açmayı dener.
3. Dosya açılmazsa betik durur. Bu durumda Keycloak ve eşitleme verisi değişmez.
Press ve Press Agent dökümleri CC-P176 işiyle depoya girdi. Geri yükleme adımları aşağıdadır.

## Press dökümlerini geri yükleme

`deploy/remote/restore` betiği Press dökümlerini de yükler. Betik önce iki dökümün özetini denetler. Sonra dökümleri açar. Özet tutmazsa betik hiçbir veritabanını değiştirmez. Döküm açılmazsa da hiçbir veritabanını değiştirmez.

Boş bir ortamda sıra şöyledir:

1. DevOps sorumlusu ortamı kurar ve Press sitesini açar.
2. DevOps sorumlusu Press Agent'ı durdurur.
3. DevOps sorumlusu yedek anahtarının gizli parçasını geçici bir GPG klasörüne alır.
4. DevOps sorumlusu `deploy/remote/restore` betiğini çalıştırır.
5. Betik son satırlarda site ve abonelik sayısını yazar. DevOps sorumlusu bu sayıları eski ortamla karşılaştırır.
6. DevOps sorumlusu geçici GPG klasörünü siler.

Site yedeğinin şifrelenmesi G-49 işidir. Şifrenin canlı denemesi `deploy/live/backup_encryption.py` betiğindedir.
