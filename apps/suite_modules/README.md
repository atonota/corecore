# Suite modülleri

`suite_modules`, Frappe Suite ürünlerini corecore'un modülleri olarak çalıştırır.
Ürünler posta, takvim, dosyalar, belgeler, tablolar, sunumlar, çizimler ve görüntülü görüşmedir.

corecore ana sistemdir. Suite ayrı bir uygulama olarak onun yanına kurulur.
Suite'in kodu bu depoda durmaz. Karar notu `docs/decisions/0055-suite-modules-trial.md` dosyasındadır.

## Modül ne yapar?

| Dosya | İşi |
| --- | --- |
| `products.py` | Suite'i sekiz ürüne ayırır. Hangi adresin hangi ürüne ait olduğunu bilir. |
| `gate.py` | Kapalı ürünün adreslerini reddeder. Yalnız idpass girişi açıksa Suite'in kendi girişini kapatır. |
| `people.py` | Suite'in her yeni kişiye rol vermesini durdurur. Eski hesapların kapatılabilmesini sağlar. |
| `person.py` | Suite sayfasına kimin girdiğini söyler. Çerezi tarayıcıya açmaz. “Panele dön” bağlantısını ekler. |
| `mailbox.py` | Var olan kişiye posta kutusu açar. İkinci kişi ya da parola oluşturmaz. |

## Uçlar

Panel uçları `platform_core.api.app_modules.call` üzerinden çağırır. Modülün adı `suite_modules` olur.

| İşlem | Kim çağırabilir? | Sonuç |
| --- | --- | --- |
| `list_products` | Girişli kişi | Suite rolü varsa açık ürünleri, yoksa boş liste döndürür. |
| `set_product_state` | Sistem ayarlarını değiştirebilen System Manager | Bir ürünü açar ya da kapatır. Ürünün verisi silinmez. |
| `open_mailbox` | Kullanıcıyı ve posta isteğini düzenleyebilen System Manager | Suite User rolü olan kişiye posta kutusu açar. |

Suite yalnız etkin Suite Admin hesabına ve Administrator hesabına posta kutusu açma izni verir.
Bu işlem için ayrıca System Manager rolü gerekir.

Kapalı ürünler sitenin `closed_suite_products` ayarındadır. Ayar bozuksa bütün ürünler kapanır.
Drive kapanırsa belgeler, tablolar, sunumlar ve çizimler de kapanır. Posta kapanırsa takvim de kapanır.

## Kurulum sırası

Uygulamaları şu sırayla kurun. Sıra yanlışsa kurulum durur.

1. `platform_core`
2. `suite_modules`
3. `suite`

## Test

Frappe gerektirmeyen testleri uygulama klasöründen çalıştırın:

```bash
(cd apps/suite_modules && python3.14 -B -m unittest suite_modules.tests.test_products suite_modules.tests.test_person suite_modules.test_gate suite_modules.test_mailbox)
```

`test_people` gerçek bir sitede çalışır. Sitede Suite kurulu olmalıdır:

```bash
bench --site <site> run-tests --module suite_modules.tests.test_people
```

## Lisans

Bu klasör AGPL-3.0 lisanslıdır. Tam metin [LICENSE](LICENSE) dosyasındadır.
`suite-patches` klasöründeki yamalar da bu lisansa girer.

Deponun öteki kodu MIT lisanslıdır. MIT lisanslı koda bu klasörden ya da Suite'ten kod kopyalamayın.
