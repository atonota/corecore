# Frappe HR profili

`hrms_bridge`, Frappe HR kurulu şirket sitesinde İK yeteneklerini listeler (CC-P660).
Frappe HR ile HRMS aynı uygulamadır. Teknik adı `hrms` olur.
Frappe HR, ERPNext ister. Bu yüzden profil ayrı bir sitede kurulur.

## Kurulum sınırı

- Yalnız bu uygulamanın `required_apps` listesinde `erpnext` ve `hrms` vardır.
- Çekirdek ERPNext ya da HRMS istemez. HRMS olmayan sitede CRM ve üyelik çalışır.
- Köprü HRMS kodunu kopyalamaz ve HRMS tablosunu okumaz. Yalnız Frappe arayüzünü kullanır.

## Sürüm ve lisans denetimi

Kurulumdan önce `before_install` kancası iki uygulamayı denetler:

| Uygulama | Desteklenen sürüm | Beklenen lisans |
| --- | --- | --- |
| `hrms` | `>=16.0.0,<17.0.0` (version-16) | GPL-3.0 |
| `erpnext` | `>=16.0.0,<17.0.0` (version-16) | GPL-3.0 |

Sürüm `<uygulama>.__version__` değerinden okunur. Lisans uygulamanın `app_license` kancasından okunur.
Sürüm aralık dışındaysa ya da lisans farklıysa kurulum durur.

## Yetenek listesi

Köprü SDK modülünü `sdk_modules` kancasıyla bildirir:

```python
sdk_modules = [{"name": "hr_profile", "version": "1.0.0", "actions": ["capabilities"],
	"module_class": "hrms_bridge.profile.HrProfileModule"}]
```

Site, `hrms_bridge` uygulamasını `sdk_enabled_apps` listesine ekler.
Oturum açmış kullanıcı `platform_core.api.app_modules.call_action` ucunu çağırır.
`module` değeri `hrms_bridge.hr_profile`, `action` değeri `capabilities` olur.

Yanıt kurulu sürümleri, aralıkları ve lisansları verir.
`Shift Assignment` kayıt türü varsa ve kullanıcı onu okuyabiliyorsa `shift_assignment` yeteneği listelenir.
İzni olmayan kullanıcı boş liste alır. Misafir kullanıcı reddedilir.

## Test

```bash
(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p660 -v)
```

Test iki tenant kullanır. Biri HRMS profillidir, öteki yalnız CRM kurar.
Gerçek Frappe HR sitesi bu testte yoktur. Kurulum ayrı deneme sitesinde sınanmalıdır.
