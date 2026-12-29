# Felaket kurtarma runbook'u

Bu belge bir sunucu tümüyle kaybolunca ne yapılacağını anlatır. Felaket kurtarmanın kısa adı DR'dir. Gereksinim G-114'tür.

## Amaç

Sunucu, disk ya da veri merkezi kaybolabilir. Bu durumda ortam yeni bir sunucuda kurulur. Veri, sunucu dışı yedekten geri gelir.

Hedef RTO en çok 8 saattir. RTO, hizmetin geri gelmesi için geçen en uzun süredir. Bu hedef henüz bir tatbikatla ölçülmedi.

## Görev sahibi

DevOps sorumlusu bu runbook'un sahibidir. Sunucu, ağ ve geri yükleme adımlarını DevOps sorumlusu yapar.

Adres değişirse DNS kaydını alan adı sorumlusu günceller. Önce DevOps sorumlusu kaydın türünü, adını ve değerini yazar. Sonra alan adı sorumlusu kaydı GoDaddy'de girer.

## Ön koşullar

1. Sunucu dışında bir yedek vardır. Bu yedek rc ve prod için zorunludur.
2. DevOps sorumlusu Object Storage kovasını okuyabilir. Erişim bilgisi yalnız sunucudadır.
3. Son sağlam sürüm paketi Jenkins'te ya da sunucu dışında vardır.
4. Sunucunun gizli ayar dosyaları ayrı bir güvenli yerde saklanır. Bu dosyalar Git'e girmez.
5. Kimlik yedeğinin gizli GPG anahtarı ayrı güvenli yerdedir. Sunucu dışındaki silme defteri kopyası bu anahtarla açılır.

## Adımlar

1. Olayı kaydedin. Kaybın başladığı zamanı yazın.
2. Yeni sunucuyu açın. Sunucuyu `docs/dagitim/ortamlar.md` belgesine göre hazırlayın.
3. Gizli ayar dosyalarını `/etc/atonota/<ortam>/` klasörüne geri koyun.
4. Son sağlam sürüm paketini ilk kurulum olarak kurun. İlk kurulum `ATONOTA_FIRST_INSTALL=1` ister.
5. Son sağlam yedeği Object Storage'dan sunucuya indirin. Örnek: `rclone copy offsite:<kova>/<ortam>/<zaman> /srv/atonota/<ortam>/backups/<zaman>`.
6. Kimlik yedeğinin gizli GPG anahtarını geçici bir klasöre aktarın. Silme defteri, biten hesap silmelerini tutan ayrı kayıttır. `deploy/remote/backup` betiği defteri tarihli yedek klasörüne koymaz. Betik defteri Object Storage'da `<ortam>/deletion-ledger` klasörüne şifreli kopyalar.
7. Yedeği `deploy/remote/restore` betiğiyle geri yükleyin. Betik önce `SHA256SUMS` özetlerini denetler. Yerel defter yoksa betik `<ortam>/deletion-ledger` içinden en yeni kopyayı alır. Sonra kopyanın şifresini açar. Veriler yüklenince betik bakım kipini açık tutar. Betik yedek saatinden sonraki silmeleri `replay-deletions` komutuyla uygular. Bu adım düşerse betik durur ve bakım kipi açık kalır. Sorunu çözmeden bakım kipini kapatmayın.
8. Geçici GPG klasörünü silin.
9. Adres değiştiyse DNS kaydını güncelleyin. Bu adımı alan adı sorumlusu yapar.
10. Kalan servisleri başlatın. Sonra bakım kipini kapatın.

## Doğrulama

1. Dış sağlık denetimini çalıştırın: `deploy/bin/health <ortam> <sürüm klasörü>`.
2. `deploy/monitoring/uptime-checks.json` dosyasındaki bütün denetimler başarılı olmalıdır.
3. Örnek bir kiracı sitesine girin. Son yedekteki bir kaydı açın.
4. Yedekten sonra silinen hesabın kapalı kaldığını doğrulayın.
5. Keycloak ile giriş yapın. Giriş başarılı olmalıdır.
6. Kaybın başladığı zamanla hizmetin döndüğü zamanı yazın. Aradaki süre RTO hedefinden kısa olmalıdır.

## Tatbikat

DR tatbikatı her çeyrekte bir kez yapılır. Bu sıklık G-114'ün ürün kuralıdır.

- Tatbikat yalnız deneme ortamında yapılır. Canlı veriye dokunulmaz.
- Bir tatbikat Press'in kaybını da içerir.
- DevOps sorumlusu sonucu yazar. Sonuçta ölçülen RTO ve bulunan eksikler olur.
- Tatbikat elle başlar. Depoda zamanlanmış tatbikat kurulmaz.
