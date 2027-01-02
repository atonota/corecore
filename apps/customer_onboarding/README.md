# Müşteri başlangıç adımları

`customer_onboarding`, yeni müşteri şirketinin başlangıç adımlarını izler (CC-P446).
Uygulama çekirdeğin dışındadır. Kendini `sdk_modules` kancasıyla SDK modülü olarak bildirir.
Modülün adı `customer_onboarding.steps` olur.

## Adımları ürün sahibi tanımlar

Ürün sahibi adımları site ayarındaki `customer_onboarding_steps` listesine yazar:

```json
[
  {"id": "first_user", "title": "Invite the first user", "doctype": "User", "company_field": null,
   "filters": {"user_type": "System User", "name": ["not in", ["Administrator", "Guest"]]},
   "owner_role": "Onboarding Manager", "wait_days": 3},
  {"id": "first_record", "title": "Add the first customer", "doctype": "Customer", "company_field": null,
   "owner_role": "Onboarding Manager", "wait_days": 3},
  {"id": "first_invoice", "title": "Submit the first invoice", "doctype": "Sales Invoice",
   "submitted": true, "owner_role": "Accounts Manager", "wait_days": 5}
]
```

- `doctype` adımı tamamlayan kayıt türüdür.
- `company_field` şirket alanıdır. Varsayılanı `company` olur. `null` bütün siteyi sayar.
- `submitted` doğruysa yalnız onaylanmış kayıt sayılır. Taslak fatura adımı tamamlamaz.
- `owner_role` adımın sorumlusudur. `wait_days` bekleme sınırıdır.

## Adımı gerçek kayıt tamamlar

Şirketin ilk uygun kaydı oluşunca adım kendiliğinden tamamlanır.
Kullanıcı adımı işaretleyemez. Modülde işaretleme eylemi yoktur.
Frappe'nin `Onboarding Step` kaydı bütün site için tutulur ve kullanıcı işaretler. Bu yüzden şirket ayrımı yapamaz.
Modül kendi kaydını tutmaz. Müşteri ana kaydını çoğaltmaz.
Bekleyen adım, önceki son tamamlanmadan ya da şirketin açılışından beri bekler.
Modül müşteriye ileti göndermez ve zamanlanmış iş kurmaz.

## Eylemler

Site, `customer_onboarding` uygulamasını `sdk_enabled_apps` listesine ekler.
Masa kullanıcısı (`System User`) `platform_core.api.app_modules.call_action` ucunu çağırır.
`module` değeri `customer_onboarding.steps` olur.

- `company_steps`: İstekteki `company` değerinin adımlarını verir. Değer yoksa kullanıcının varsayılan şirketi kullanılır.
  Kullanıcı şirketi okuyamıyorsa istek reddedilir.
- `waiting_steps`: Sınırı geçmiş bekleyen adımları listeler.
  Liste yalnız kullanıcının okuyabildiği şirketleri içerir. Kullanıcı adımın sorumlu rolünü ya da `System Manager` rolünü taşımalıdır.

Misafir kullanıcı reddedilir.

## Test

```bash
(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p446 -v)
```
