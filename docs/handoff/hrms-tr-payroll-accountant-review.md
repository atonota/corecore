# G-108 mali müşavir teyidi devri

Bu not [AJA-122](/AJA/issues/AJA-122) ve [AJA-7176](/AJA/issues/AJA-7176) işlerine aittir. Dal adı `pc/hrms-payroll-scenarios` olur.
Bu notu mali müşavir ve kiracı sitesinin yetkili kişisi kullanır.
Mali müşavir teyidi yapılmadı. G-108 bu teyit olmadan tamamlandı sayılmaz.

## Hazırlanan kod

- Kod aylık bordroyu brütten nete hesaplar.
- Kod kıdem tazminatını, ihbar süresini ve yıllık izin gününü hesaplar.
- Kodda yasal sayı yoktur. Depoda da yasal değer yoktur.
- Testlerdeki sayılar uydurma deneme verisidir.
- Değer doğrulanmamışsa hesap sonucu “Provisional” olur. Bu sonuç kesin değildir.

Ayrıntı [karar 0027 belgesindedir](../decisions/0027-hrms-tr-payroll-parameters.md).

## Mali müşavirin doğrulayacağı değerler

Aşağıdaki tablo hiçbir değer vermez. Değeri mali müşavir resmî kaynaktan alır.
Oranlar birin kesri olarak girilir. Örneğin yüzde 5 için 0,05 yazılır.

| Anahtar | Anlamı | Tür |
| --- | --- | --- |
| `social_security_employee_rate` | SGK primi işçi payı oranı | Tek değer |
| `unemployment_employee_rate` | İşsizlik sigortası işçi payı oranı | Tek değer |
| `social_security_employer_rate` | SGK primi işveren payı oranı | Tek değer |
| `unemployment_employer_rate` | İşsizlik sigortası işveren payı oranı | Tek değer |
| `social_security_base_floor` | Prime esas kazancın aylık alt sınırı | Tek değer |
| `social_security_base_ceiling` | Prime esas kazancın aylık tavanı | Tek değer |
| `stamp_duty_rate` | Ücret ödemesinin damga vergisi oranı | Tek değer |
| `minimum_wage_gross` | Aylık brüt asgari ücret | Tek değer |
| `income_tax_rate` | Gelir vergisi oranı. Eşik, dilimin alt sınırıdır. | Kademeli |
| `severance_pay_ceiling` | Kıdem tazminatı tavanı | Tek değer |
| `severance_minimum_service_years` | Kıdem hakkı için en az hizmet yılı | Tek değer |
| `severance_days_per_service_year` | Her hizmet yılı için ödenen gün sayısı | Tek değer |
| `notice_period_weeks` | İhbar süresi, hafta olarak. Eşik, tam hizmet ayıdır. | Kademeli |
| `annual_leave_days` | Yıllık izin günü. Eşik, tam hizmet yılıdır. | Kademeli |
| `annual_leave_young_age_limit` | Genç çalışan kuralının üst yaş sınırı | Tek değer |
| `annual_leave_senior_age_limit` | Yaşlı çalışan kuralının alt yaş sınırı | Tek değer |
| `annual_leave_age_minimum_days` | Yaş kuralındaki en az izin günü | Tek değer |

## Mali müşavirin doğrulayacağı formüller

Mali müşavir her maddeyi “doğru” ya da “yanlış” diye işaretler. Yanlış maddede doğru kuralı yazar.

1. Prime esas kazanç, brüt ücret ile tavandan küçük olanıdır.
2. SGK ve işsizlik işçi payları prime esas kazançtan hesaplanır.
3. Gelir vergisi matrahı, brüt ücretten iki işçi payı düşülerek bulunur.
4. Gelir vergisi, yıl içinde biriken matraha göre dilimlerden hesaplanır.
5. Asgari ücret istisnası, asgari ücretlinin aynı ay ödeyeceği vergi kadardır.
6. İstisna, asgari ücretin kendi birikmiş matrahına göre hesaplanır.
7. Damga vergisi brüt ücretten hesaplanır. Asgari ücretin damga vergisi bu tutardan düşülür.
8. Net ücret, brüt ücretten iki işçi payı, gelir vergisi ve damga vergisi düşülerek bulunur.
9. İşveren maliyeti, brüt ücrete iki işveren payı eklenerek bulunur.
10. Her tutar iki haneye yuvarlanır. Yarım kuruş yukarı yuvarlanır.
11. Kıdem tazminatı, tavanı aşmayan aylık brüt ücretten hesaplanır.
12. Kıdemde artan günler 365 güne bölünerek oranlanır.
13. Kıdem tazminatından yalnız damga vergisi düşülür.
14. İhbar tazminatı, aylık brüt ücretin 30'a bölümüyle günlük ücretten hesaplanır.
15. Yaş kuralı yalnız izin hakkı kazanmış çalışanın gününü yükseltir.
16. Yaş, hesabın yapıldığı gündeki tam yaştır.

## Açık kalan parçalar

- Mali müşavir değerleri ve formülleri doğrulamadı.
- Eksik ay çalışması hesaplanmaz. Brüt ücret alt sınırın altındaysa hesap durur.
- Fazla mesai, yan ödeme, teşvik ve engelli indirimi hesaplanmaz.
- Emekli çalışanın primi hesaplanmaz.
- İhbar tazminatının gelir ve damga vergisi hesaplanmaz.
- Kıdem ücretine eklenen yan ödemeler hesaplanmaz. Çağıran taraf ücreti hazır verir.
- Kıdem hakkını doğuran çıkış nedenini kod denetlemez.
- Hesap HTTP ucuna ve “Salary Slip” kaydına bağlı değildir.
- E-bildirge dışa aktarımı, resmî tatiller ve Türkçe izin türleri yoktur.
- Kayıt türleri gerçek sitede kurulup denenmedi. Bu deneme `hrms_tr` test sitesi ister.

## Yetkili kişinin adımları

Bu adımlar mali müşavir teyidinden sonra uygulanır. Adımlar yalnız test sitesinde denenir.

1. “System Manager” rolüyle oturum açın.
2. Yeni bir “HRT Payroll Parameter Set” kaydı açın.
3. Kayda dönemin adını ve ilk geçerlilik gününü yazın.
4. Tablodaki her anahtar için bir satır ekleyin.
5. Kademeli anahtarda her kademe için ayrı satır ekleyin.
6. Mali müşavirin onayladığı satırda durumu “Verified” yapın.
7. Aynı satırın “Source” alanına resmî kaynağı yazın. Örneğin tebliğin tarihini ve sayısını yazın.
8. Kaydı kaydedin.

Değer yıl içinde değişirse yeni bir kayıt açın. Eski kaydın son geçerlilik gününü doldurun.

## Doğrulama

Yetkili kişi bir deneme bordrosu hesaplatır. Sonuç “Final” ise bütün değerler doğrulanmıştır.
Sonuç “Provisional” ise hesap doğrulanmamış anahtarları listeler. Yetkili kişi bu anahtarları mali müşavire sorar.

Gerçek okurla denenmedi.
