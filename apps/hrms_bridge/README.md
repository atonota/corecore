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
sdk_modules = [
	{
		"name": "hr_profile",
		"version": "1.0.0",
		"actions": ["hr_capabilities", "payroll_summary", "employee_onboarding_steps", "start_employee_onboarding"],
		"module_class": "hrms_bridge.profile.HrProfileModule",
	}
]
```

Site, `hrms_bridge` uygulamasını `sdk_enabled_apps` listesine ekler.
`platform_core.api.app_modules.call_action` ucu bugün yalnız oturum açmış masa kullanıcısına (`System User`) açıktır.
Panel kullanıcısına (`Website User`) açma işi CW-P163 vardiya ekranının parçasıdır ve bu pakette açılmaz.
Masa kullanıcısı ucu çağırırken `module` değerine `hrms_bridge.hr_profile`, `action` değerine `hr_capabilities`, `payroll_summary`, `employee_onboarding_steps` ya da `start_employee_onboarding` verir.

Yanıt kurulu sürümleri, aralıkları ve lisansları verir.
`hrms` modülü ya da aboneliği sitede kapalıysa yetenek listelenmez.
Uygulama açıksa, ilgili kayıt türü sitede varsa ve kullanıcı onu okuyabiliyorsa `shift_assignment`, `leave_allocation`, `leave_application` ve `employee_onboarding` yetenekleri listelenir.
`start_employee_onboarding` şablondan çalışan görevlerini tek kez oluşturur ve mevcut IDPass bağlantısını korur.
`Employee` kaydı tek başına giriş hesabı açmaz ve giriş yetkisi vermez (CC-P672).
İzni olmayan kullanıcı boş liste alır ya da reddedilir. Misafir kullanıcı reddedilir.

## Bordro özeti

`payroll_summary` eylemi oturumdaki kullanıcının bordro özetini verir (CC-P674).
Kaynak, Frappe HR'ın `Salary Slip` kayıt türüdür. Bordroyu `Payroll Entry` ve `Salary Structure` ile Frappe HR hesaplar.
Köprü ücret hesaplamaz. Gönderilmiş son 12 bordronun tutarlarını değiştirmeden verir.

- Köprü yalnız `user_id` alanı oturumdaki kullanıcı olan çalışanı okur.
- Kayıtlar `frappe.get_list` ile okunur. Bu yüzden kayıt ve kullanıcı izinleri uygulanır.
- Başka çalışanın bordrosu yanıta girmez. Bütün bordroları okuyabilen İK kullanıcısı da yalnız kendisininkini görür.
- `Salary Slip` okuma izni olmayan kullanıcı `permission` nedeniyle boş yanıt alır.
- Köprü arama işlevi ve yapay zekâ aracı eklemez. Bordro kayıt türleri yapay zekânın genel yazma araçlarına kapalıdır.

## İzin bakiyesi ve onay akışı

`hrms_bridge.leave_approval` modülü izin bakiyesini Frappe HR onay akışına bağlar (CC-P671).
Bakiye okuması hazır `get_leave_details` ve `get_leave_balance_on` işlevlerini kullanır.
Adaptör onaydan önce 1. düzey `status` yazma iznini, kendi iznini onaylama yasağını, atanmış onaylayıcıyı, sürüm bilgisini ve kalan bakiyeyi doğrular.
İptal edilen onaylı başvuru bakiyeyi geri getirir. Yetersiz bakiyede ve yetkisiz onayda kayıt değişmez.
`suggest_leave_decision` modele kişisel veri göndermez ve kayıt yazmaz.

## Departman değişikliği

`employee_department` eylemi çalışanın departmanını Employee Transfer kayıtlarından okur (CC-P675).
`module.call` ucu `employee` ve isteğe bağlı `on_date` değerini alır. Tarih verilmezse bugün kullanılır.
Yalnız onaylı ve tarihi gelmiş aktarım departmanı değiştirir. Taslak ya da ileri tarihli aktarım bugünkü yanıtı değiştirmez.
Yanıttaki `history` eski atamaları korur. Kullanıcı Employee kaydını okuyamıyorsa istek reddedilir.

## Vardiya atama

`assign_shift` eylemi Frappe HR üzerinden bir vardiya atar (CC-P669).
Parametreler `employee`, `shift_type`, `start_date` ve isteğe bağlı `end_date` olur.

- Kullanıcının `shift_assignment` yeteneği listelenmeli ve `Shift Assignment` oluşturma izni olmalıdır.
- Çalışan, kullanıcının şirketlerinden birine bağlı olmalıdır. Başka şirketin çalışanı reddedilir.
- Gece vardiyası tek kayıtla atanır. Yanıttaki `shift_end` ertesi günü gösterir.
- Aynı istek ikinci kez gelirse mevcut kayıt döner ve `created` değeri `false` olur.
- Çakışan atamayı HRMS reddeder. Karar HR Settings içindeki `allow_multiple_shift_assignments` ayarına göre verilir.

## Giriş çıkıştan puantaj

Puantajı HRMS hesaplar (CC-P670). Köprü `hrms_bridge.attendance` modülünü bildirir. Modülün iki eylemi vardır:

- `record_checkin`, bir `Employee Checkin` kaydı yazar. Aynı kayıt yeniden gelirse eski kaydı döndürür.
- `mark_shift_attendance`, vardiya türünün `process_auto_attendance` yöntemini çalıştırır.

Vardiya türünde otomatik puantaj açık olmalıdır. Giriş ve çıkış yalnız kayıt türünden okunmalıdır.
Sıralı giriş ayarında HRMS son kaydı çıkış sayar. Bu yüzden eksik çıkış tahmini mesai yazabilir. Köprü bu ayarı reddeder.
Kaydı yazma ve puantaj izni Frappe rol izinlerinden gelir. Köprü zamanlanmış iş kurmaz.

## Test

```bash
(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p660 platform_core.tests.test_cc_p669 platform_core.tests.test_cc_p670 platform_core.tests.test_cc_p671 platform_core.tests.test_cc_p672 platform_core.tests.test_cc_p673 platform_core.tests.test_cc_p674 platform_core.tests.test_cc_p675 -v)
```

Test iki tenant kullanır. Biri HRMS profillidir, öteki yalnız CRM kurar.
Gerçek Frappe HR sitesi bu testte yoktur. Kurulum ayrı deneme sitesinde sınanmalıdır.

## Ayrılış ve idpass iptal talebi

Üyeliğin tek sahibi idpass'tir. `hrms_bridge.separation` onaylanan ayrılıştan iptal talebi türetir (CC-P673).
Taslak, iptal edilmiş ya da gelecek tarihli ayrılış talep üretmez. Talep yalnız sitenin kuruluşundaki üyeliği adlandırır.
Durum, üyelik açıkken `requested`, `identity-sync` kapatınca `completed` olur. Ucu yalnız `System Manager` çağırır.
