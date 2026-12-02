# Yedek araçları için HTTP ucu açılmaz

Karar tarihi 29 Kasım 2026 Pazar günüdür. Bu karar G-37 kapsamındadır.

Bu not D-9 kuralının bir istisnasıdır. Kararı Team A PO verdi. Proje sahibi kararı değiştirebilir.

## Kural

D-9 kuralı, elle başlatılan her komut için bir HTTP ucu ister.
HTTP ucu, bir programın ağ üzerinden çağırdığı sunucu adresidir.

Bu karar iki komutu bu kuralın dışında tutar:

1. `deploy/backup_export.py` komutu için yeni HTTP ucu yazılmaz.
2. `deploy/restore_drill.py` komutu için yeni HTTP ucu yazılmaz.

## Dışa aktarım aracının gerekçesi

`deploy/backup_export.py` müşterinin şifreli yedeğini indirir.

1. Araç müşterinin kendi bilgisayarında çalışır. Araç kimliği ve anahtarı yerel dosyalardan okur.
2. Araç Press'in var olan HTTP uçlarını çağırır. Bu uçlar `press.api.site.backups` ve `press.api.site.get_backup_link` uçlarıdır. Yapay zekâ aynı işi bu iki uçla yapabilir.
3. Araç şifre çözme anahtarını ağa göndermez. Araç anahtarı yalnız aynı bilgisayardaki GnuPG programına verir. GnuPG, şifreli dosyaları açan programdır. Müşteri, anahtarın yedeği açtığını kendi bilgisayarında görür. Bir sunucu ucu bu yerel denetimin yerini tutmaz.
4. [Dışa aktarım sözleşmesi](../contracts/backup-export.md) panel bağlantısını devir işi sayar. Panel bağlantısı bu teslimin dışındadır.

## Geri yükleme denemesinin gerekçesi

`deploy/restore_drill.py` yerel yığında geri yükleme denemesi yapar. Yerel yığın, geliştirme bilgisayarındaki kapsayıcılardır.

- Komut geliştirme bilgisayarında Docker Compose çalıştırır. Docker Compose, kapsayıcıları açan araçtır.
- Komut kapsayıcıda site kurar ve site siler. Bu işler veritabanının yönetici parolasını kullanır.
- Bir HTTP ucu bu yetkiyi ağa açardı.
- Komut sunucuya bağlanmaz. Komut yalnız `tenant1.localhost` ve `test-*.localhost` sitelerini kabul eder.

## Kapsam dışı

- Panelden yedek indirme bu kararda yoktur. Bu iş [sunucu devir notundadır](../handoff/backup-restore.md).
- Sunucudaki geri yükleme denemesi bu kararda yoktur. Bu iş de aynı devir notundadır.
- Bu karar başka komutlara istisna vermez.
