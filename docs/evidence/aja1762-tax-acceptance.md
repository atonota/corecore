# Vergi işinin kabul denemesi (AJA-1762)

Bu belge AJA-1731 vergi işinin kabul denemesini kaydeder. Deneme 22 Aralık 2026 Salı günü yapıldı.

Test dosyası `apps/platform_core/platform_core/tests/test_tax_acceptance.py` dosyasıdır. Dosya fiyat, satın alma, dışa aktarma ve iade kodunu birlikte çalıştırır. Bütün oranlar ve ülke kodları kurgusaldır.

## Testi çalıştırma

Testi deponun kökünden Python 3.14 ile çalıştırın:

```bash
python3.14 -B -I -m unittest discover -s apps/platform_core/platform_core/tests -t apps/platform_core -p 'test_tax*.py' -v
```

## Yedi testin sonucu

| Test | Kaynak iş | Denenen konu | Sonuç |
| --- | --- | --- | --- |
| 1 | AJA-1756 | Fiyat, satın alma ve iade sonucu ortak sözleşmeye uyar. | geçti |
| 2 | AJA-1757 | Örnek sepet net 135.00, vergi 18.00, toplam 153.00 verir. | geçti |
| 3 | AJA-1761 | Her satır 320 piksel ekran için kısa metin anahtarı taşır. | geçti |
| 4 | AJA-1757 | Dil tutarı değiştirmez. Ülke değişince vergi yeniden hesaplanır. | geçti |
| 5 | AJA-1758 | Aynı iş anahtarıyla gelen iade bir kez kaydedilir. | geçti |
| 6 | AJA-1759 | Servis kapalıyken ve geç kalınca satın alma durur. | önce kaldı, düzeltmeden sonra geçti |
| 7 | AJA-1760 | Ekran, belge ve muhasebe kaydı aynı tutarı gösterir. | geçti |

İş anahtarı, aynı isteğin iki kez kaydedilmesini önleyen kimliktir.

## Ekran, belge ve muhasebe tutarı

Test 7 üç yeri aynı sepetle karşılaştırır. Üç yerde de net 135.00, vergi 18.00 ve toplam 153.00 çıktı.

- Ekran, fiyat sonucunun toplamını gösterir.
- Belge, dondurulmuş faturadır. Faturanın dışa aktarılan CSV dosyası da aynı toplamı verir.
- Muhasebe kaydı, iadenin kayıt satırıdır. İki satırın iadesi faturanın toplamına eşittir.

## Bulgular

1. **Gecikme nedeni üretilmiyordu.** Sözleşme `TAX_SERVICE_TIMEOUT` neden kodunu tanımlar. Kod bu nedeni hiç üretmiyordu. Servis geç kalınca da `TAX_SERVICE_UNAVAILABLE` yazılıyordu. Test 6 bu yüzden kaldı.
   - Düzeltmede `quote` ve `purchase` işlevlerine `rules_timed_out` seçeneği eklendi.
   - Seçenek açıksa satırın nedeni `TAX_SERVICE_TIMEOUT` olur. Satın alma yine durur. Vergi sıfır yazılmaz.
   - Seçenek açıkken kural tablosu da verilirse işlev hata verir.
2. **Kaybolan yanıt güvenlidir.** Satın alma aynı anahtar ve aynı fatura numarasıyla yeniden gelebilir. Bu durumda tek fatura kalır. İade için de tek muhasebe kaydı kalır.
3. **Vergi testleri GitHub CI'da koşmuyor.** Bu testler `platform_core` testleridir. CI dosyasına göre bu testleri Jenkins koşar. Bu deneme Jenkins sonucunu görmedi.

## Çalıştırılmayan denetimler

- **320 piksel telefon ve 260 piksel yan panel ekranı:** not_run. Ekran kodu `corecore-web` deposundadır. AJA-1761 işinin PR'ı orada açıktır. PR'ın numarası 94'tür. Bu PR'ın WebKit testinin bir parçası 13 Aralık 2026 Pazar günü kaldı.
- **Fatura adresi ve vergi numarası testi (`test_billing_identity.py`, AJA-1779):** not_run. Test Frappe sitesi ister. Bu denemede Frappe sitesi açılmadı.
