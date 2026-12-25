# Yerel dosya yedeği komutu için HTTP ucu açılmaz

Karar tarihi 22 Aralık 2026 Salı günüdür. Bu karar G-48 kapsamındadır. Karar AJA-2411 işinde yazıldı.

Bu not D-9 kuralının bir istisnasıdır. Kararı işi yapan ajan verdi. Proje sahibi kararı değiştirebilir.

## Kural

D-9 kuralı, elle başlatılan her komut için bir HTTP ucu ister.
HTTP ucu, bir programın ağ üzerinden çağırdığı sunucu adresidir.

Bu karar tek bir komutu bu kuralın dışında tutar.
`dev/upload_backup.py` komutu için yeni HTTP ucu yazılmaz.

## Komutun işi

Komut bir sitenin yüklenen dosyalarını yerel diske kopyalar.
Komut yalnız `public/files` ve `private/files` klasörlerini kopyalar.
Komut bu kopyayı yeni bir klasöre geri de yükler.

## Gerekçe

1. Komut yalnız geliştirme bilgisayarında çalışır. Komut sunucuya bağlanmaz.
2. Komut dosya sisteminde çalışır. Komut site kaydını ve veritabanını okumaz.
3. Bir HTTP ucu gizli dosyaları ağa açardı. Bu, gizli dosya sınırını zayıflatırdı.
4. Sunucudaki tam yedeği Press yapar. Yapay zekâ o yedeği Press'in var olan uçlarıyla yönetir. Bu uçlar [0022 numaralı kararda](0022-backup-tools-without-http-endpoint.md) yazar.

## Kapsam dışı

- Sunucudaki yedek ve geri yükleme bu kararda yoktur. Bu iş [yükleme yedeği devir notundadır](../handoff/upload-backup.md).
- Bu karar başka komutlara istisna vermez.
