# G-48 yerel dosya yedeği

Betik, bir sitenin açık ve gizli yüklemelerini yerel diske kopyalar.
Siteler dosyaları `public/files` ve `private/files` klasörlerinde tutar.
Yedek bu iki klasörü içerir.

## Yerel deneme

1. Geçici bir site klasörü kullanın.
2. Deneme boyunca yükleme ve silme işlemlerini durdurun.
3. Yedek ve geri dönüş için yeni klasör adları seçin.
4. Aşağıdaki komutları depo kökünden çalıştırın.

```sh
python3 dev/upload_backup.py backup /local/test.localhost /local/upload-backup
python3 dev/upload_backup.py restore /local/upload-backup /local/restored
python3.14 -B -m unittest discover -s dev/tests -p test_upload_backup.py
```

`/local` yerine kendi deneme klasörünüzün yolunu yazın.
Hedef klasör zaten varsa betik hiçbir şey yazmadan durur.
Test, açık ve gizli dosyaların SHA-256 özetlerini karşılaştırır.
SHA-256 özeti, dosya içeriğinden hesaplanan bir koddur.

## Sunucuya devir

DevOps sorumlusu yedeklemeyi ve geri dönüşü geçici bir sunucuda doğrular.
Sunucudaki tam site yedeği için mevcut dağıtım akışını kullanır.
Bu akış `deploy/remote/backup` betiğini çağırır.
Betik, dosyaları da almak için `bench backup --with-files` komutunu kullanır.
DevOps sorumlusu, geri dönen açık ve gizli dosyaların özetlerini karşılaştırır.

Yerel betik, veritabanını ve site ayarlarını kopyalamaz.
Yerel denemede sahte dosyalar kullanın.
Gerçek dosyaların yedeğinde G-49 şifreleme koşulunu uygulayın.
S3 nesne deposu denemesi P2 işidir.

Komut için HTTP ucu yoktur. Gerekçe [0029 numaralı karardadır](../decisions/0029-upload-backup-tool-without-http-endpoint.md).
