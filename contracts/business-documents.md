# Satış ve alış kayıtları sözleşmesi

Bu sözleşme modüllerin iş uygulamasından kayıt istemesini tanımlar (CC-P379).
Kod `apps/platform_core/platform_core/sdk/business_documents.py` dosyasındadır.
Çekirdek yalnız bu sözleşmeyi bilir. ERPNext bağlantısı `apps/erpnext_bridge` uygulamasındadır.

## İstek

`BusinessDocuments.create_draft(kind, operation_key, values, module=...)` çağrısı dört bilgi alır:

| Bilgi | Kural |
| --- | --- |
| `kind` | Kayıt türü. Aşağıdaki tablodan biri olur. |
| `operation_key` | İşlem anahtarı. Küçük harfli UUID 4 olur. |
| `values` | Türün alanları. Sözleşme dışı alan reddedilir. |
| `module` | İsteyen modülün teknik adı. |

| Tür | Zorunlu alanlar | Seçimli alanlar |
| --- | --- | --- |
| `customer` | `party_name` | `party_type` (`company`, `individual`), `tax_id` |
| `supplier` | `party_name` | `tax_id` |
| `quotation` | `customer`, `items` | `company`, `currency`, `coupon_code`, `valid_until` |
| `sales_order` | `customer`, `items`, `delivery_date` | `company`, `currency`, `coupon_code` |
| `purchase_order` | `supplier`, `items`, `schedule_date` | `company`, `currency` |
| `sales_invoice` | `customer`, `items` | `company`, `currency`, `coupon_code`, `due_date`, `posting_date`, `remarks` |
| `purchase_invoice` | `supplier`, `items` | `company`, `currency`, `due_date`, `posting_date`, `bill_no`, `remarks` |
| `payment` | `direction` (`receive`, `pay`), `party_kind` (`customer`, `supplier`), `party`, `amount`, `account` | `company`, `reference`, `posting_date`, `remarks` |

Kalem satırı `item_code` ve `qty` alanlarını taşır. `rate` ve `description` seçimlidir.
`coupon_code` alanı kupon kodunu iş uygulamasına iletir (CC-P702).
İndirimi iş uygulaması hesaplar. Modül indirim oranı ya da fiyat kuralı gönderemez.
Tutar ve miktar ondalık sayı metnidir. Tarih `2026-12-28` biçimindedir.

## Yanıt

Yanıt `DraftReceipt` nesnesidir. `name` alanı açılan kaydın adıdır.
`replayed` değeri kaydın önceki bir istekte açıldığını gösterir.

## Tek kayıt kuralı

- Aynı anahtar ve aynı değerler ikinci kayıt açmaz. İlk kaydın adı döner.
- Aynı anahtar başka değerlerle gelirse istek reddedilir.
- Değerlerin özeti SHA-256 ile alınır. Özet tür ve düzenlenmiş değerlerden oluşur.
- Bağlantı anahtar kaydını ve belgeyi aynı işlemde yazar. Eşzamanlı ikinci istek ilk belgeyi alır.

## Hatalar

| Hata | `reason` | HTTP durumu | Anlamı |
| --- | --- | --- | --- |
| `BusinessDocumentRequestError` | `operation_key_missing` | 417 | Anahtar yok ya da biçimi yanlış. |
| `BusinessDocumentRequestError` | `invalid_request` | 417 | Değerler sözleşmeye uymuyor. |
| `OperationKeyReusedError` | `operation_key_reused` | 422 | Anahtar başka değerlerle kullanılmış. |
| `BusinessBackendUnavailableError` | `backend_not_installed` | 503 | Sitede ERPNext kurulu değil. |
| `BusinessBackendUnavailableError` | `backend_ambiguous` | 503 | Sitede birden çok bağlantı kurulu. |

Hiçbir hata durumunda kayıt yazılmaz. ERPNext olmayan site çalışmaya devam eder.
