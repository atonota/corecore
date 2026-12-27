# G-113 uyarı kurallarının promtool denetimi

Denetim 27 Aralık 2026 Pazar günü yerelde yapıldı. Hiçbir sunucuya bağlanılmadı.

`promtool`, Prometheus'un kural dosyalarını denetleyen aracıdır. Araç resmî Prometheus imajından çalıştırıldı. İmaj ağ erişimi kapalı koştu.

## Sonuç

İki dosyada hata ve uyarı çıkmadı. Kural dosyalarını değiştirmek gerekmedi.

- Commit: `ac7a052e`
- İmaj: `prom/prometheus:v3.17.0`
- İmaj özeti: `sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c`

## Komut

```sh
docker --context colima run --rm --network none \
  -v "$PWD/deploy/monitoring/prometheus:/rules:ro" \
  --entrypoint promtool prom/prometheus:v3.17.0 \
  check rules --lint=all /rules/alerts.rules.json /rules/capacity.rules.json
```

## Çıktı

```text
$ promtool --version
promtool, version 3.17.0 (branch: HEAD, revision: 09044a3c117f4690a75518ae0ef591a9c7181939)
  build date:       20261211-08:27:38
  go version:       go1.27.4
  platform:         linux/arm64
  tags:             netgo,builtinassets

$ promtool check rules --lint=all alerts.rules.json capacity.rules.json
Checking /rules/alerts.rules.json
  SUCCESS: 20 rules found

Checking /rules/capacity.rules.json
  SUCCESS: 6 rules found

exit=0
```

## Denetimin göstermediği bir açık

`promtool check rules` yalnız yazımı denetler. Uyarının doğru anda çaldığını göstermez.

Bu yüzden `promtool test rules` ile iki ek deneme yapıldı:

| Deneme | Sonuç |
| --- | --- |
| Yedek ölçümü var, ama 27 saat eski | `BackupMissing` çalar |
| Yedek ölçümü 48 saat boyunca hiç yok | `BackupMissing` ve `OffsiteBackupMissing` çalmaz |

Commit `ac7a052e` içinde `deploy/remote/backup` bu iki ölçümü yazmaz. Bu yüzden uyarının sessiz olması yedeğin alındığını göstermez.

Düzeltme [açık PR 728'dedir](https://github.com/atonota/corecore/pull/728). O PR ölçümü yazar ve eksik ölçüm için uyarı ekler. Bu yüzden kurallar burada ikinci kez değiştirilmedi.
