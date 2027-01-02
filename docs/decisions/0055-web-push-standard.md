# Karar notu 0055: Standart Web Push gönderimi

Karar tarihi 31 Aralık 2026 Perşembe günüdür. Bu not CC-P432 işi içindir.

## İhtiyaç

Tarayıcı bildirimi yalnız kapalı ve sahte sağlayıcıyla çalışıyordu.
Gerçek push hizmeti iki şey ister. İleti aes128gcm ile şifrelenmelidir (RFC 8291).
İstek VAPID ile imzalanmalıdır (RFC 8292). VAPID, gönderen sunucuyu tanıtan imzadır.

## Seçenekler

| Seçenek | Sonuç |
| --- | --- |
| `pywebpush` paketini eklemek | Reddedildi. Yeni paket ve yeni bağımlılık zinciri getirir. |
| `cryptography` ile ince sağlayıcı yazmak | Seçildi. Paket Frappe 16 ile zaten kuruludur. |

`cryptography` Apache-2.0 ya da BSD lisanslıdır. Bakımını Python Cryptographic Authority yapar.
Bu iş `platform_core` bağımlılık listesine yeni paket eklemez. Sürümü Frappe belirler.

## Uygulama

- `web_push_provider` değeri `standard` olunca `StandardWebPushProvider` çalışır.
- İmza anahtarı site ayarındaki `web_push_vapid_private_key` değeridir. Değer base64url biçiminde 32 baytlık P-256 özel anahtarıdır.
- İletişim adresi `web_push_vapid_subject` değeridir. Değer `mailto:` ya da `https://` ile başlar.
- Anahtar ya da adres yoksa push kapalı kalır. Uygulama içi bildirim ve e-posta çalışmaya devam eder.
- İstek `safe_fetch` üzerinden gider. Yönlendirme kapalıdır ve yalnız açık HTTPS adresine bağlanılır.
- Push hizmeti 404 ya da 410 dönerse abonelik silinir.

## Geri dönüş

`web_push_provider` ayarı silinirse push yeniden kapanır. Veri modeli değişmez.
