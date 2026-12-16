# HRMS TR yetki tablosu (G-104)

Bu tablo izin talebi kayıtları içindir. Kayıt türünün adı “Leave Application” şeklindedir.

Tabloda çalışan kaydı ve gizlenen modüller de vardır. Yapay zekâ aracının yetkisi de bu tabloya bağlıdır.

Tablonun makine biçimi `hrms_tr/tests/test_permission_matrix.py` dosyasındadır. Tabloyu değiştirirseniz o dosyayı da değiştirin.

## Roller

Uygulama üç rol profili kurar:

- “HRT Employee” çalışan profilidir.
- “HRT Manager” yönetici profilidir. Bu profilde çalışan rolü de vardır.
- “HRT Admin” insan kaynakları yöneticisi profilidir. Bu profilde çalışan rolü de vardır.

Bu rollerin hiçbiri masaüstü erişimi vermez. Kullanıcılar web sitesi kullanıcısı olarak kalır.

## Kim hangi kaydı görür

Yöneticinin ekibi çalışan kaydındaki “reports_to” alanından çıkar. Ekibe dolaylı bağlı kişiler de girer.

| Profil | Gördüğü izin talepleri |
| --- | --- |
| HRT Employee | Yalnız kendi talepleri |
| HRT Manager | Kendi talepleri ve kendisine bağlı herkesin talepleri |
| HRT Admin | Sitedeki bütün talepler |
| HRMS TR rolü yok | Hiçbir talep |

## Kim ne yapabilir

Tablo taslak durumundaki bir talep içindir.

| Profil | Kayıt | Okur | Değiştirir | Onaylar | İptal eder |
| --- | --- | --- | --- | --- | --- |
| HRT Employee | Kendi talebi | Evet | Evet | Hayır | Hayır |
| HRT Employee | Başkasının talebi | Hayır | Hayır | Hayır | Hayır |
| HRT Manager | Ekibindeki talep | Evet | Evet | Evet | Hayır |
| HRT Manager | Başka ekipteki talep | Hayır | Hayır | Hayır | Hayır |
| HRT Admin | Her talep | Evet | Evet | Evet | Evet |

Yönetici kendi talebini okur ve değiştirir. Kendi talebini onaylayamaz. Bu kural `hrms_tr/leave.py` dosyasındadır.

Üç profil de yeni talep açabilir. HRMS TR rolü olmayan kişi talep açamaz.

## Hassas alanlar

Alanlar düzeylere ayrılır. Düzey, alanı kimin okuyacağını belirler.

- 0. düzey talebin genel alanlarıdır.
- 1. düzeyde “status” alanı vardır. Bu alan talebin onay durumudur.
- 2. düzeyde “leave_balance” alanı vardır. Bu alan izin bakiyesidir.

| Profil | Okuduğu düzeyler | Yazdığı düzeyler |
| --- | --- | --- |
| HRT Employee | 0, 1 | 0 |
| HRT Manager | 0, 1, 2 | 0, 1 |
| HRT Admin | 0, 1, 2 | 0, 1 |

Herkes 1. düzeyi okur. Bu izin HRMS'in standart “All” satırından gelir. Frappe bu satırı ilk özel izin satırıyla birlikte kopyalar.

Çalışan kendi talebinin onay durumunu görür. Çalışan bu durumu değiştiremez. Bu yüzden kendi talebini onaylayamaz. Çalışan izin bakiyesini de göremez.

## Çalışan kaydı ve maaş alanı

Çalışan kaydının türü “Employee” türüdür. Maaş alanının adı “ctc” şeklindedir.

Kişisel alanlar 1. düzeydedir. Maaş alanı da 1. düzeydedir.

| Profil | Çalışan kaydını okur | Maaş alanını okur |
| --- | --- | --- |
| HRT Employee | Hayır | Hayır |
| HRT Manager | Hayır | Hayır |
| HRT Admin | Evet | Evet |
| Tenant Admin | Evet | Hayır |
| Tenant Admin Assistant | Evet | Hayır |
| HRMS TR rolü yok | Hayır | Hayır |

Çalışan kendi çalışan kaydını da okuyamaz. Bu yüzden maaş alanı çalışana hiç dönmez.

## Gizlenen modüller

Uygulama “HRT Modules” adlı bir modül profili kurar. Modül profilinin Frappe'deki adı “Module Profile” şeklindedir.

Bu profil ERPNext'in 20 modülünü gizler. Örneğin “Accounts”, “Stock” ve “Selling” modülleri gizlenir.

“Setup” modülü açık kalır. Çalışan, şirket ve bölüm kayıtları bu modüldedir. HRMS modüllerinin hiçbiri gizlenmez.

Gizlenen modüllerin listesi `hrms_tr/module_profile.json` dosyasındadır. Kurulum adımı `hrms_tr/module_profiles.py` dosyasındadır.

Kurulum adımı profili yalnız yoksa açar. Var olan profili değiştirmez. Böylece yöneticinin sitede yaptığı değişiklik korunur.

Kurulum adımı profili hiçbir kullanıcıya atamaz. Profili kullanıcıya yönetici atar.

## Yapay zekâ aracı (G-105)

Uygulamanın bir aracı vardır. Aracın adı `approve_leave` adıdır. Araç açık bir izin talebini onaya önerir.

Her araç şu bilgileri bildirir:

- Açıklama. Açıklamanın Türkçesi `translations/tr.csv` dosyasındadır.
- Yetki. Aracı yalnız “HRT Manager” ve “HRT Admin” rolleri görür.
- Ücret. `billable` değeri aracın ücretli olup olmadığını söyler. Bu araç ücretsizdir.
- Yıkıcılık. `destructive` değeri aracın kayıt değiştirdiğini söyler.
- Önizleme. Araç önce değişikliği gösterir. Kayıt insan onayından sonra değişir.

Aracı kimin kullanabileceğini “Kim ne yapabilir” tablosu belirler. Onaylama yetkisi olmayan kişi aracı da kullanamaz. Kişi kendi talebini araçla da onaylayamaz.

Her aracın bir altın dosyası vardır. Altın dosya, aracın sabit örnek çıktısıdır. Dosyalar `hrms_tr/tests/golden` klasöründedir.

## Ertelenen parça

Karar 0006 bir parçayı erteler. Parça, erişim kuralı kaydındaki `app` alanıdır. Bu alan kuralın hangi uygulamadan geldiğini söyler.

Alan `platform_core` uygulamasının kayıt türündedir. Bu yüzden alanı erişim motoru işi ekler. HRMS TR bu alan olmadan da çalışır. HRMS TR kendi kurallarını kurulum dosyasındaki adlarıyla bulur ve kaldırır.

Ayrıntı `docs/decisions/0006-access-rule.md` dosyasının 18. bölümündedir.

## Kiracı yöneticisi

Kiracı yöneticisi erişim kurallarını ve alan düzeylerini değiştirebilir (G-98). Değişiklikten sonra bu tablo o sitede geçerli olmaz.

## Testler

Dört test grubu tabloyu korur.

1. `MatrixFixtureTest` tabloyu uygulamanın kurulum dosyalarıyla karşılaştırır. Bu test Frappe olmadan da çalışır.
2. `PermissionMatrixIntegrationTest` her kişiyle oturum açar. Frappe'nin verdiği cevabı tabloyla karşılaştırır. Bu test için HRMS TR kurulu bir test sitesi gerekir.

3. `test_module_profiles.py` modül profilinin kurulum adımını dener.
4. `test_tool_contract.py` her aracı altın dosyasıyla karşılaştırır. Tablodaki her kişiyle aracı da dener.

Test sitesinde şu komutu çalıştırın:

```sh
PANE_PORT=<port> backend/dev/bin/test hrms_tr --module hrms_tr.tests.test_permission_matrix
```
