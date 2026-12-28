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
(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p379 -v)
```
