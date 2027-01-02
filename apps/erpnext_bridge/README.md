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
- `get_consolidated_financial_statement`: ERPNext `Consolidated Financial Statement` raporunu grup şirketinde sütunları birleştirmeden (`accumulated_in_group_company = 0`) çalıştırır, yalnız izinli bağlı şirketlerin toplamını hesaplar ve eksik bağlı şirket yetkisinde yanıltıcı grup toplamı üretmez (CC-P677).

## Ekip doluluğu doğrulama ucu (CC-P443)

- `verify_team_occupancy`: Şirketin iş takvimi (`PLT Work Calendar`), ERPNext `Project`, `Task`, `Task Depends On` ve onaylı `Timesheet` kayıtları ile kuruluysa Frappe HR izin ve vardiya kayıtlarını yetkiye göre okuyarak çalışanları puanlamadan ekip doluluğunu doğrular; süresi yazılmamış görevleri sıfır saymaz ve ayrı bildirir.

## CRM fırsatının kazanılması (CC-P389)

Frappe CRM 16.11, fırsattan açılan teklif siparişe çevrilip kesinleşince fırsatı kazanılmış yapar.
Bu kural `crm.integrations.erpnext.deal_outcomes` modülündedir. Kural "ERPNext CRM Settings" içinde `close_deals_from_erpnext` açılınca çalışır.
Köprü bu ayarı kurulumda ve güncellemede siteye bir kez yazar. İlk Won ve Lost aşamasını seçer. Kayıp nedeni olarak `Other` seçilir.
Site ayarı sonra kapatırsa köprü ayarı yeniden açmaz. CRM kurulu değilse ya da ERPNext başka sitedeyse köprü ayara dokunmaz.
Fırsata bağlı olmayan sipariş hiçbir fırsatı değiştirmez. İptal edilen teklif fırsatı kazanılmış yapmaz.
Kod `erpnext_bridge/crm_deals.py` dosyasında, test `platform_core/tests/test_cc_p389.py` dosyasındadır.

## Ürün reçetesi okuma ucu (CC-P685)

- `get_bill_of_materials`: Ürünün etkin ERPNext ürün reçetesini (`BOM`) bütün seviyeleriyle yetkiye göre okur. Miktarı ve birimi ERPNext'teki gibi döndürür. Reçeteyi kopyalamaz. Pasif reçeteyi reddeder. Pasif alt reçeteyi açmaz ve `inactive_bom` alanında bildirir.

## Nakit akışı okuma ucu (CC-P680)

- `get_cash_flow`: Şirketin nakit akışını ERPNext yerleşik `Cash Flow` raporundan dönem dönem okur. Gerçekleşen tutarlar raporun bölüm toplamlarından ayrı hesap yapılmadan alınır ve `basis: realized` taşır.
- Tahsil edilmemiş fatura gerçekleşen nakde girmez. Açık faturaların vadeleri ayrı `forecast` listesinde `basis: forecast` ile döner.
- Kod `erpnext_bridge/cash_flow.py` dosyasında, test `platform_core/tests/test_cc_p680.py` dosyasındadır.

## Kupon ve kampanya önceliği (CC-P702)

Teklif, satış siparişi ve satış faturası isteği `coupon_code` alanını taşıyabilir.
Köprü kodu ERPNext belgesinin `coupon_code` alanına yazar. İndirimi hesaplamaz.
Kampanya (Promotional Scheme) ile kupon çakışırsa ERPNext fiyat kuralı önceliği geçerli olur.
Süresi dolmuş kuponu ERPNext doğrulamada reddeder. Bu durumda belge ve işlem kaydı yazılmaz.
Aynı işlem anahtarı ikinci belge ve ikinci indirim açmaz.
Test `platform_core/tests/test_cc_p702.py` dosyasındadır.
