# Press finans olayları ve belge eşlemesi

Bu belge Press ile operasyon sitesi arasındaki sözleşmedir. Kaynak görev CC-P210'dur.
İlgili gereksinimler SA-19, SA-41 ve G-22'dir.

Operasyon sitesi, şirketin kendi ERPNext sitesidir. Press faturalarının muhasebe belgesi orada açılır.
Bu işi `press_tr_finance` uygulaması yapar.

## Uç

Press ödenmiş faturayı şu adrese gönderir:

```
POST /api/method/create-fc-invoice
```

Press bu çağrıyı `Invoice.create_invoice_on_frappeio` içinde yapar.
Frappe bu adı `override_whitelisted_methods` kancasında arar.
Kanca adı şu işleve bağlar: `press_tr_finance.api.invoice.create_fc_invoice`.
Uç yalnız `POST` kabul eder. Misafir kullanıcı ucu çağıramaz.

## İstek

İstek gövdesi form verisidir. Üç alanın her biri bir JSON metnidir.

| Alan | İçerik | Zorunlu |
| --- | --- | --- |
| `team` | Press `Team` kaydının `as_json()` çıktısı | evet |
| `address` | Press `Address` kaydının `as_json()` çıktısı | hayır |
| `invoice` | Press `Invoice` kaydının `as_json()` çıktısı | evet |

Uygulama şu alanları okur:

- `team.name` takımın adıdır. Müşteri bu adla eşlenir.
- `team.billing_name` müşterinin görünen adıdır.
- `address.address_line1`, `city`, `state`, `pincode` ve `country` fatura adresidir.
- `invoice.name` Press fatura adıdır. Bu ad iş anahtarıdır.
- `invoice.type` olayın türünü belirler.
- `invoice.status` değeri `Paid` olmalıdır.
- `invoice.currency`, `items`, `total`, `amount_paid` ve `total_discount_amount` tutarlardır.

## Olay ve belge eşlemesi

| Press olayı | `invoice.type` | Açılan belge |
| --- | --- | --- |
| Abonelik faturası ödendi | `Subscription` | `Sales Invoice` |
| Hizmet faturası ödendi | `Service` | `Sales Invoice` |
| Özet fatura ödendi | `Summary` | `Sales Invoice` |
| İş ortaklığı ücreti ödendi | `Partnership Fees` | `Sales Invoice` |
| Kredi yüklemesi ödendi | `Prepaid Credits` | “PTF Settings” içindeki seçim |

Kredi yüklemesinin belge türünü sistem yöneticisi seçer.
Seçim “Credit Top-up Document Type” alanındadır.
Alan `Sales Invoice` ya da `Payment Entry` olabilir. Alanın varsayılanı boştur.

Uygulama kredi yüklemesinin vergi yorumunu seçmez. Bu karar muhasebe ekibinindir.

Belgeler taslak olarak açılır. Muhasebe ekibi belgeyi inceler ve onaylar.

`Sales Invoice` belgesi şu bilgileri taşır:

- Her Press fatura satırı bir belge satırı olur.
- Satırın kalemi “PTF Settings” içindeki “Sales Item” alanından gelir.
- `po_no` alanı Press fatura adını taşır.
- Fatura para birimi şirketin para birimiyse kur 1 olur.

`Payment Entry` belgesi müşteriden alınan ödemedir.
Tutar `invoice.amount_paid` değeridir.
Para “Credit Top-up Account” alanındaki hesaba girer.
`reference_no` alanı Press fatura adını taşır.

## Yanıt

Başarılı yanıt açılan belgenin adıdır. Press bu adı `frappe_invoice` alanına yazar.

```json
{"message": "ACC-SINV-2026-00001"}
```

## Tekrar gelen fatura

Her Press faturası en çok bir belge üretir.
Uygulama her alınan fatura için bir “PTF Press Invoice” kaydı yazar.
Kaydın adı Press fatura adıdır. `press_invoice` alanı tekildir.

1. Aynı fatura ikinci kez gelirse uygulama yeni belge açmaz.
2. Uygulama ilk belgenin adını döner.
3. İki istek aynı anda gelirse ikinci kayıt tekillik hatası alır.
4. Bu durumda uygulama kendi yazdıklarını geri alır. Uygulama ilk belgenin adını döner.

Press `Idempotency-Key` başlığı göndermez. Bu uçta iş anahtarı Press fatura adıdır.
Kayıt süresiz saklanır. 24 saatlik anahtar süresi bu uca uygulanmaz.

## Hatalar

Uygulama hata durumunda hiçbir belge yazmaz.
Hata `frappe.ValidationError` ya da `frappe.PermissionError` olur.

| Durum | Sonuç |
| --- | --- |
| Kredi yüklemesinin belge türü seçilmemiş | Doğrulama hatası. İleti “PTF Settings” kaydını anar. |
| Fatura `Paid` durumunda değil | Doğrulama hatası |
| `invoice.type` eşlemede yok | Doğrulama hatası |
| Şirket ya da satış kalemi seçilmemiş | Doğrulama hatası |
| `Payment Entry` için hesap seçilmemiş | Doğrulama hatası |
| Alan JSON nesnesi değil | Doğrulama hatası |
| Fatura başka bir takımın | Doğrulama hatası |
| Çağıran kullanıcının belge açma izni yok | İzin hatası |

## Yetki

Press, operasyon sitesindeki bir entegrasyon kullanıcısının API anahtarıyla çağırır.
Uygulama izni Frappe'nin belge izinleriyle denetler.

- Kullanıcı “PTF Press Invoice” kaydını okuyabilmeli ve açabilmeli.
- Kullanıcı açılacak belge türünü açabilmeli.
- Kullanıcı “Customer” ve “Address” kaydı açabilmeli.

“Accounts Manager” rolü “PTF Press Invoice” kaydını açabilir.
