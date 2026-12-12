# Mimari karar: HRMS TR bordro hesabı yasal değerleri ayar kaydından okur

- Durum: kabul edildi. Mali müşavir teyidi açıktır.
- Tarih: 6 Aralık 2026 Pazar.
- Kaynak: [AJA-122](/AJA/issues/AJA-122) ve [AJA-7176](/AJA/issues/AJA-7176).
- Yazan: Team A Full Stack Developer.
- Gereksinim: G-108.

## 1. Karar

1. Kod yalnız formülü tutar. Kodda yasal sayı yoktur.
2. Yasal değerler “HRT Payroll Parameter Set” kaydında durur. Örneğin SGK tavanı bu kayıttadır.
3. Uygulama bu kayıt için hazır değer taşımaz. Değerleri kiracı sitesinde yetkili kişi girer.
4. Her satır “Unverified” durumuyla başlar. Bu durum, değerin doğrulanmadığını gösterir.
5. Mali müşavir değeri onaylayınca yetkili kişi satırı “Verified” yapar. Bu satırda kaynak yazmak zorunludur.
6. Hesap, okuduğu değerlerden biri doğrulanmamışsa sonucu “Provisional” yapar. Bu sonuç geçicidir.
7. Hesap, okuduğu bütün değerler doğrulanmışsa sonucu “Final” yapar. Bu sonuç kesindir.
8. Hesap gereken değeri bulamazsa durur. Hesap eksik değer yerine sıfır kullanmaz.

## 2. Gerekçe

Yasal değerler her yıl değişir. Bazı değerler yıl içinde de değişir.
Bu işte mali müşavir teyidi alınamadı. Bu yüzden depoya değer yazmak, doğrulanmamış bilgiyi doğru gibi göstermek olurdu.
Sıfır değerli hazır satır da yanlış bordro üretirdi. Bu yüzden uygulama satır taşımaz.

## 3. Yapı

| Parça | Dosya | Görev |
| --- | --- | --- |
| Değer kümesi | `hrms_tr/payroll_parameters.py` | Değerleri tutar. Doğrulanmamış değerleri bildirir. |
| Aylık bordro | `hrms_tr/payroll.py` | Brütten nete hesap yapar. İşveren maliyetini verir. |
| Kıdem ve ihbar | `hrms_tr/severance.py` | Kıdem tazminatını ve ihbar süresini hesaplar. |
| İzin hak edişi | `hrms_tr/leave_entitlement.py` | Yıllık izin gününü hesaplar. |
| Kayıt okuma | `hrms_tr/payroll_settings.py` | Tarihe uyan kaydı okur. Kaydı kaydetmeden önce denetler. |

İlk dört dosya Frappe gerektirmez. Senaryo testleri bu yüzden site olmadan çalışır.
Kayıt okuma, oturum sahibinin okuma iznini denetler. Kaydı yalnız “System Manager” rolü değiştirir.
Frappe kayıttaki her değişikliği izler.

Bir anahtar tek değer ya da kademeli değer tutar. Kademeli değerde eşik, kademenin alt sınırıdır.
Örneğin `income_tax_rate` anahtarında eşik, yıl içinde biriken vergi matrahıdır.

## 4. Kapsam dışı kalanlar

- Bu iş HTTP ucu açmaz. Bu iş HRMS “Salary Slip” kaydına da bağlanmaz.
- Karar 0008, HRMS'in bordro taslağı yollarını kapalı tutar. Bu karar o yolları açmaz.
- Eksik ay, fazla mesai, yan ödeme ve teşvik hesabı yoktur.
- İhbar tazminatının gelir vergisi hesabı yoktur.
- Resmî tatil ve izin türü kayıtları yoktur.
- Mali müşavir formülü ve değerleri henüz doğrulamadı.

Mali müşavirin denetim listesi [devir notundadır](../handoff/hrms-tr-payroll-accountant-review.md).

## 5. Testler

Testlerdeki sayılar uydurma deneme verisidir. Bu sayılar yasal değer değildir.
Örneğin testteki oran 0,10 ve tavan 5000 değeridir.

```sh
python3.14 -B -m unittest discover -s dev/tests -p test_hrms_tr_payroll.py
```

Bu komut 49 testi site olmadan çalıştırır. GitHub CI aynı testleri `dev-tests` işinde çalıştırır.
