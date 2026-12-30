# Press finans uygulaması

`press_tr_finance` operasyon sitesine kurulur. Operasyon sitesi ERPNext 16 çalıştırır.
Kod MIT lisanslıdır.

Press ödenmiş faturayı `create-fc-invoice` adıyla gönderir.
Uygulama bu adı `override_whitelisted_methods` kancasıyla kendi işlevine bağlar.
İşlevin yolu `press_tr_finance.api.invoice.create_fc_invoice` şeklindedir.

Uygulama şu işleri yapar:

- Uygulama takım, adres ve fatura bilgisini JSON metni olarak alır.
- Uygulama her Press takımı için bir müşteri açar.
- Uygulama her Press faturası için en çok bir belge açar.
- Aynı fatura ikinci kez gelirse uygulama ilk belgenin adını döner.
- Uygulama belgeleri taslak olarak bırakır. Muhasebe ekibi belgeyi inceler ve onaylar.

Olay ve belge eşlemesi `contracts/press_tr_finance-events.md` dosyasındadır.

## Kurulum sonrası ayar

Sistem yöneticisi “PTF Settings” kaydını açar ve şu alanları doldurur:

1. “Company” alanında şirketi seçin.
2. “Sales Item” alanında satış kalemini seçin.
3. Kredi yüklemesi gelecekse “Credit Top-up Document Type” alanını seçin.

“Credit Top-up Document Type” alanı ilk kurulumda boştur.
Alan boşken gelen kredi yüklemesi reddedilir. Uygulama hiçbir belge yazmaz.
Uygulama kredi yüklemesinin vergi yorumunu seçmez. Bu seçim muhasebe ekibinindir.

## Test

Testleri depo kökünden çalıştırın:

```bash
python3.14 -B -m unittest apps/press_tr_finance/tests/test_cc_p210.py
```
