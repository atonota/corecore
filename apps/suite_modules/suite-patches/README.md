# Suite yama dizisi

Bu klasör Suite modüllerinin deneme yamalarını tutar.
`deploy/images/tenant-trial.Dockerfile` dosyasındaki `suite-modules-trial` hedefi bu yamaları uygular.
Varsayılan deneme paketi ve canlı paket bu yamaları kullanmaz.
Suite sürümü `66a0209221d1eaee26042cdaadda8d26ff3a6f1a` commit koduyla sabittir.

| Yama | Amacı |
| --- | --- |
| `0001-mail-list-headers.patch` | Stalwart 1.3.2 sunucusundaki postanın açılmasını sağlar. |
| `0002-core-sign-in-rules.patch` | corecore'un giriş bağlantısı ve parola kurallarını korur. |
| `0003-archived-file-space.patch` | Silinip yeniden açılan hesabın kapatılabilmesini sağlar. |

Bir yama tam uymazsa derleme durur. Her yamanın başında kaldırma koşulu yazılıdır.

Yamalar Suite kodundan satır taşır. Bu yüzden modülün klasöründe durur ve AGPL-3.0 lisanslıdır.
