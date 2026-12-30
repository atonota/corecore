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

## e-Fatura ve e-Arşiv

Muhasebe ekibi satış faturasını onaylayınca uygulama bir e-belge gönderir.
e-Fatura ve e-Arşiv, Gelir İdaresine giden elektronik belgelerdir.
Sağlayıcı (entegratör) belgeyi Gelir İdaresine iletir.

- Müşteride “Registered for E-Invoice” seçiliyse ve vergi numarası (VKN) 10 haneliyse uygulama e-Fatura gönderir.
- Öteki durumda uygulama e-Arşiv gönderir. 11 haneli kişi numarası VKN sayılmaz.
- Uygulama belge kimliğini (ETTN), türü ve durumu faturaya yazar.
- Bu alanları yalnız sistem yazar. Alan ekranda salt okunurdur. Alanı değiştiren kayıt isteğini sunucu reddeder.
- XML ve PDF dosyaları faturaya özel ek olarak kaydedilir.

Sağlayıcı arayüzü `press_tr_finance/e_document/provider.py` dosyasındaki `EDocumentProvider` sınıfıdır.
Arayüz belge gönderme, durum sorma ve PDF alma işlerini tanımlar.
Uygulamada yalnız sahte sağlayıcı (`FakeProvider`) vardır. Sahte sağlayıcı ağa bağlanmaz.

Sahte sağlayıcıyı site ayarıyla açın:

```bash
bench --site cc-p211.localhost set-config press_tr_finance_provider fake
```

Sahte sağlayıcı yalnız `developer_mode` ya da `press_tr_finance_trial_site` ayarı açık olan sitede çalışır.
Canlı sitede bu ayarlar kapalıdır. Orada uygulama sahte belge göndermez.
İade faturası (`is_return`) henüz e-belge olarak gönderilmez. Sunucu onayı açık bir hatayla reddeder.

Ayar yoksa uygulama belge göndermez. Hata denemek için `press_tr_finance_fake_fail` ayarını `1` yapın.

### Yeniden deneme kuyruğu

Uygulama ETTN değerini onaylama işleminde kaydeder. Gönderim, onay kaydı tamamlanınca başlar.
Uygulama sağlayıcıyı çağırmadan önce “Sending” durumunu, deneme numarasını ve ETTN değerini kaydeder.
Sağlayıcı belgeyi reddederse ve fatura bu denemeden önce “Pending” ise durum “Pending” olur.
Bu dönüş yalnız deneme numarası değişmediyse olur. Sonraki bir deneme sürüyorsa durum “Sending” kalır.
Sağlayıcının verdiği durum “Sent”, “Cancelled” ya da “Rejected” değilse durum “Sending” kalır.
Öteki her hatada durum “Sending” kalır. Sağlayıcı belgeyi almış olabilir. Bu durumda iptal durur.
Örneğin bağlantı cevap gelmeden koparsa ya da durum veya PDF sorusu hata verirse böyle olur.
Uygulama XML ve PDF dosyalarını kaydetmeden önce satırı kilitler ve yeniden okur.
Paralel bir denemenin sonucunu ezmez ve dosyaları ikinci kez kaydetmez.
Onaydan sonraki gönderimde çıkan hata kullanıcıya gösterilmez. Hata günlüğe yazılır ve fatura kuyrukta kalır.
“Pending” ve “Sending” durumundaki faturalar kuyruğu oluşturur.
Kuyruğu zamanlanmış bir iş çalıştırmaz. Kuyruğu elle başlatın:

```bash
bench --site cc-p211.localhost execute press_tr_finance.api.e_document.retry_e_documents
```

Aynı işlem `POST /api/method/press_tr_finance.api.e_document.retry_e_documents` ucunda çalışır.
`invoice` alanı verilirse yalnız o fatura denenir.
Alan verilmezse işlem son denemesi en eski olan 100 faturayı dener. Kalan faturalar sonraki çalıştırmayı bekler.
Bir faturanın hatası, örneğin yetki hatası, turu durdurmaz. O fatura sonuçta “Failed” olur ve hata günlüğe yazılır.
Yeniden deneme aynı ETTN değerini kullanır ve belgeyi bir kez gönderir.
Kullanıcının faturada onaylama izni ve şirketi okuma izni olmalıdır. Onaylama da bu iki izni denetler.

### Satış faturasının iptali

e-Belgesi gönderilmiş satış faturasını sistem iptal ettirmez.
Önce e-belgeyi sağlayıcıda iptal edin ya da reddedin. Sonra satış faturasını iptal edin.
İptal sırasında uygulama sağlayıcıya belgenin durumunu sorar.
Durum “Cancelled” ya da “Rejected” ise iptal sürer.
Durum “Sending” ise iptal yine durur. Önce kuyruğu yeniden deneyin.
Belge hiç gönderilmediyse iptal serbesttir. Durum “Dropped” olur ve fatura kuyruktan çıkar.

Sahte sağlayıcı belgeleri yalnız bellekte tutar. Deneme sitesinde her istek yeni bir sahte sağlayıcı açar.
Bu yüzden deneme sitesinde gönderilmiş faturanın iptali hep durur.

## Test

Testleri depo kökünden çalıştırın:

```bash
python3.14 -B -m unittest apps/press_tr_finance/tests/test_cc_p210.py
python3.14 -B -m unittest apps/press_tr_finance/tests/test_cc_p211.py
```
