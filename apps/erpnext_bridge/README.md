# ERPNext köprüsü

`erpnext_bridge`, şirket sitesindeki modülleri ERPNext 16 ile bağlar (CC-P379).
Uygulama yalnız ERPNext kurulu sitelere kurulur. `required_apps` listesinde `erpnext` vardır.

Çekirdek yalnız sözleşmeyi bilir. Sözleşme `platform_core.sdk.business_documents` modülündedir.
Bu uygulama `hooks.py` dosyasında şu kancayı tanımlar:

```python
business_document_gateway = "erpnext_bridge.gateway.ErpnextDocumentGateway"
```

Sözleşmedeki kayıt türleri ERPNext belgelerine şöyle bağlanır:

| Tür | ERPNext belgesi |
| --- | --- |
| `customer` | Customer |
| `supplier` | Supplier |
| `quotation` | Quotation |
| `sales_order` | Sales Order |
| `purchase_order` | Purchase Order |
| `sales_invoice` | Sales Invoice |
| `purchase_invoice` | Purchase Invoice |
| `payment` | Payment Entry |

Köprü belgeyi yalnız taslak olarak açar. Belgeyi onaylamaz.
Her işlem anahtarı için bir `ERB Operation` kaydı tutulur. Kaydın adı anahtarın kendisidir.
Aynı anahtar yeniden gelirse köprü yeni belge açmaz. İlk belgenin adını döndürür.
Köprü ERPNext kodunu kopyalamaz. Yalnız Frappe belge arayüzünü çağırır.

Testi depo kökünden çalıştırın:

```bash
(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p379 platform_core.tests.test_cc_p383 platform_core.tests.test_cc_p384 -v)
```

## Satınalma dönüşüm uçları (CC-P383)

Uygulama tedarikçi teklif isteğinden alış faturasına giden uçları `erpnext_bridge.api.purchasing` modülünde açar. Uçların OpenAPI sözleşmesi `contracts/erpnext_bridge.openapi.yaml` dosyasındadır:

- `create_request_for_quotation`: Tedarikçiye ileti göndermeden tek teklif isteği taslağı açar.
- `decide_request_for_quotation`: Yalnız insan oturumundan onay veya ret alır. Onaylanmayan istekte tedarikçiye ileti gitmez.
- `create_supplier_quotation_from_rfq`: Onaylı teklif isteğini ERPNext `make_supplier_quotation_from_rfq` işleviyle tedarikçi teklifi taslağına çevirir.
- `create_purchase_order_from_quotation`: Onaylı tedarikçi teklifini ERPNext `make_purchase_order` işleviyle aynı kalemlerle tek alış siparişi taslağına çevirir.
- `create_purchase_invoice_from_order`: Onaylı alış siparişini ERPNext `make_purchase_invoice` işleviyle `update_stock = 0` olarak alış faturası taslağına çevirir. Stok miktarı değişmez ve mal kabul belgesi açılmaz.
- `submit_purchasing_document`: Yalnız tedarikçi teklifi, alış siparişi ve stoksuz alış faturasını onaylar.

## Fatura, ödeme ve cari hesap okuma uçları (CC-P384)

Uygulama şirketin kendi ERPNext muhasebesindeki fatura, ödeme ve cari hesap özetlerini `erpnext_bridge.api.accounting` modülünde yetkiye göre okur:

- `get_party_account_summary`: Müşteri veya tedarikçi cari hesap özetini ERPNext yerleşik `Accounts Receivable Summary` ve `Accounts Payable Summary` raporlarından ayrı hesap yapmadan okur; para birimini ve dönemi yanıta yazar.
- `list_invoices`: Şirket, cari ve belge yetkisini denetleyerek onaylı satış ve alış faturası özetlerini okur.
- `list_payments`: Şirket, cari ve ödeme kaydı yetkisini denetleyerek onaylı ödeme kayıtlarını ve eşleşen faturaları okur.

## Ekip doluluğu doğrulama ucu (CC-P443)

- `verify_team_occupancy`: Şirketin iş takvimi (`PLT Work Calendar`), ERPNext `Project`, `Task`, `Task Depends On` ve onaylı `Timesheet` kayıtları ile kuruluysa Frappe HR izin ve vardiya kayıtlarını yetkiye göre okuyarak çalışanları puanlamadan ekip doluluğunu doğrular; süresi yazılmamış görevleri sıfır saymaz ve ayrı bildirir.
