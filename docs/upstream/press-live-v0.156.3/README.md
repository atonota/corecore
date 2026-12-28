# Canlı Press'teki yerel değişiklikler

Canlı Press paneli v0.156.3 sürümünü kullanır. Bu klasör, panele elle yapılan dört değişikliği herkese açar.

Kaynak sürüm `v0.156.3` etiketidir. Etiketin commit kodu `28e6e503e1cf0de6d47635202f496838222f354c` şeklindedir.

| Değişiklik | Amacı |
| --- | --- |
| `0001-poll-backup-jobs.patch` | Yedek işinin sonucunu her denetimde sorar |
| `0002-order-by-without-functions.patch` | Yeni Frappe'nin reddettiği rastgele sıralamayı Python'a taşır |
| `0003-show-release-version.patch` | Panelde gerçek Press sürümünü gösterir |
| `0004-frappe-16-builds-and-settings.patch` | Frappe 16 uygulamalarının kurulmasını ve üç ekran hatasını düzeltir |

Dosyalarla canlı kod arasında iki fark vardır:

- Kod yorumlarının başındaki ad `Local` olarak değiştirildi.
- Panelin GitHub'a kaydettiği uygulamanın adı `Press` olarak değiştirildi.

## Nasıl denenir

Bu depodaki hiçbir imaj bu dosyaları uygulamaz. Press'in temiz bir kopyasında ad sırasıyla deneyin:

```bash
git apply --check 0001-poll-backup-jobs.patch
git apply 0001-poll-backup-jobs.patch
```

Öteki üç dosyada aynı iki adımı yineleyin.

## Lisans

Press, AGPL-3.0 lisanslıdır. Bu değişiklikler Press kodundan türer. Bu yüzden onlar da AGPL-3.0 lisanslıdır.
