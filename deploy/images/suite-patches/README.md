# Suite yama dizisi

Bu klasör Suite deneme imajının yamalarını tutar. İmajı `../suite-trial.Dockerfile` derler.
Suite sürümü `66a0209221d1eaee26042cdaadda8d26ff3a6f1a` commit koduyla sabittir.

| Yama | Amacı |
| --- | --- |
| `0001-mail-list-headers.patch` | Stalwart 1.3.2 sunucusundaki postanın açılmasını sağlar. |
| `0002-core-sign-in-rules.patch` | corecore'un giriş bağlantısı ve parola kurallarını korur. |
| `0003-archived-file-space.patch` | Silinip yeniden açılan hesabın kapatılabilmesini sağlar. |

Bir yama tam uymazsa derleme durur. Her yamanın başında kaldırma koşulu yazılıdır.

## Frappe parçaları

`add_frappe_parts.py`, Suite'in istediği birkaç parçayı Frappe 17'den Frappe 16 kaynağına ekler.
En büyük parça `frappe.storage` paketidir. Dosyalar sabit bir Frappe commit'inden gelir.
Beklenen satır yerinde yoksa betik durur. Frappe 16 bu paketi kendisi taşırsa betik hiçbir şey yapmaz.

Betik Frappe'nin kendi zamanlanmış listesine iki satır ekler. Bu satırlar da Frappe 17'den gelir.
Biri geçici dosyaları, öteki kullanılmayan dosyaları temizler.

## Lisans

Suite, AGPL-3.0 lisanslıdır. Üç yama Suite kodundan türer. Bu yüzden yamalar da AGPL-3.0 lisanslıdır.
Deponun öteki kodunun lisansı değişmez.
