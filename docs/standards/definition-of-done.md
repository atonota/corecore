# Bir işi ne zaman “Bitti” yapabilirsiniz?

PO, takımın işlerini tanımlayan ürün sorumlusudur. PO işi kapatmadan önce kabul ölçütlerini ve inceleme kanıtlarını denetler. **Kural uyumu denetlenmeyen iş “Bitti” olmaz.**

## Kapatma koşulları

PO şu koşulların tamamını doğrular:

1. İş tanımı geçerli kural dosyalarını belirtir.
2. Geliştiricinin ilk yorumu uygulanacak kural kodlarını belirtir.
3. Geliştirici kabul ölçütlerinin sonucunu kanıtıyla yazar.
4. QA kendi inceleme yorumuna kural uyum listesini ekler.
5. Committer kendi inceleme yorumuna kural uyum listesini ekler.
6. İki liste de incelenen son commit kimliğini belirtir.
7. Geçerli kuralların bütün satırlarında “uygun” sonucu vardır.
8. “Kapsam dışı” satırlarının gerekçesini QA ve Committer doğrular.
9. Kural değişikliği varsa müşterinin kararı kayıtlıdır.

QA, işi deneyen kişidir. Committer dalı inceler ve onay verir. Commit, Git içindeki değişiklik kaydıdır.

Bir koşul eksikse PO işi kapatmaz. PO eksik kanıtı veya düzeltmeyi ilgili kişiden ister. PO yalnız geliştiricinin “tamamlandı” yorumuna dayanarak işi kapatmaz.

## Birleştirme

PR, bir dalı ana dala katma isteğidir. ProPR, PR'ları inceleyen uygulamadır. Bu depoda ProPR yalnız inceleme yapar. CI, GitHub'da kendiliğinden koşan testlerdir.

Bir dal şu sırayla ana dala girer:

1. Geliştirici dalı GitHub'a gönderir.
2. Geliştirici `main` dalına PR açar.
3. GitHub CI kendiliğinden koşar.
4. ProPR PR'ı inceler. Geliştirici ProPR bulgularını düzeltir. Ayrıntı aşağıdaki bölümdedir.
5. QA PR'ı dener.
6. QA geçince Committer PR'ı inceler ve `auto-merge` etiketini koyar. Committer göreve “birleştirmeye hazır” yazar.
7. Committer karar betiğini çalıştırır. Betik tek bir karar ve rol yazar.

Yalnız Committer birleştirir. Committer karar betiğinin yazdığı komutu aynen çalıştırır. Aşağıdaki `<metaops>`, metaops deposunun yerel klasörüdür. Betiği şu komutla çalıştırın:

```bash
python3 -I <metaops>/birlestirme/pr_karar.py <sahip/depo> --pr <numara>
```

Şu kurallar da geçerlidir:

- Hiçbir ajan `main` dalına doğrudan push etmez.
- Betik "dalı güncelle" derse dal yerelde `git merge origin/main` ile güncellenir. GitHub'ın "Update branch" düğmesi kullanılmaz.
- Betik karar veremezse PR "Team SAFe RTE" ajanına gider.

Bu bölüm `kurallar.md` 1.0.2 sürümünden gelir. Kullanıcı kuralları 29 Kasım 2026 Pazar günü onayladı. Ayrıntı [inceleme şablonundadır](review-template.md).

## QA'dan önce ProPR incelemesi

Her PR, QA'dan önce ProPR yapay zekâ incelemesinden geçer. Sıra şöyledir:

1. PR açılınca Committer ya da geliştirici PR'a `propr` etiketini ekler.
2. Aynı kişi PR'a `/review` yorumu yazar.
3. ProPR incelemesi biter. İnceleme sonucu PR'da görünür.
4. Geliştirici bulguları düzeltir. Düzeltmeyi aynı dala gönderir.
5. QA bundan sonra başlar.

`/review` yorumundan önce PR'a `propr` etiketi eklenir. ProPR yalnız etiketli PR'ları işler. Etiket yoksa ProPR `/review` yorumunu görmez.

`propr` etiketi `auto-merge` etiketinden ayrıdır. Bu adımda `auto-merge` etiketini eklemeyin.

QA, ProPR incelemesi bitmeden denemeye başlamaz. PR'da `/review` yorumu yoksa QA işi geliştiriciye geri verir.
QA, PR'da ProPR inceleme sonucunu da arar. İnceleme sonucu yoksa QA işi geliştiriciye geri verir.

Geliştirici bir bulguyu düzeltmezse nedenini PR'a yazar. Örnek: "Bulgu yanlış, çünkü bu dosya test verisidir."

Kaynak: müşteri kararı, 28 Kasım 2026 Cumartesi (AJA-2151). Etiket adımı aynı gün eklendi (AJA-2159).

## Kabul edilen kanıt

Kural uyumunun kanıtı, [inceleme yorumundaki uyum listesidir](review-template.md). PO kapanış yorumuna QA ve Committer yorumlarının bağlantılarını yazar. PO dal adını ve incelenen commit kimliğini de ekler.

Test kaydı, gerçek komutu ve sonucu içerir. Çalıştırılmayan kontrol açıkça belirtilir. Zorunlu kontrol çalıştırılmadıysa iş “Bitti” olmaz.

Bir listede “uygun değil” veya “denetlenmedi” varsa dal birleşmez. Eksik liste de birleştirmeyi durdurur. Yeni commit gelirse etkilenen kuralların incelemesi yenilenir.

## Somut örnek

Bu örnek gerçek bir teslimin kanıtı değildir. Örnekte geliştirici kayıt güncelleme testinin geçtiğini yazar. Ancak QA yorumunda G-4 satırı yoktur.

G-4, Frappe içindeki Python kodunun kuralıdır. Kuralın kaynağı [görev şablonunda](task-template.md) yazılıdır. Bu kural izin denetimini atlayan kullanımları sınırlar. PO kuralın incelendiğini doğrulayamadığı için işi kapatmaz.

QA ve Committer G-4 uyumunu kanıtıyla kendi yorumlarına yazar. Diğer koşullar da sağlanırsa PO işi “Bitti” yapar.

## Belge denetiminin sınırı

Otomatik belge denetimi, gerçek işin tamamlandığını kanıtlamaz. Denetim görev yorumlarını okumaz. PO inceleme yorumlarını ayrıca kontrol eder.

Bu süreç için gerçek okur denemesi önerilir. Gerçek okurla denenmedi.

