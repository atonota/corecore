# Kural uyumunu inceleme yorumuna yazın

QA, işi deneyen kişidir. Committer, dalı inceleyen ve birleştirme kararını yazan kişidir. QA ve Committer kendi inceleme yorumlarında kural uyum listesini doldurur. Yalnız Committer birleştirir.

PR, bir dalı başka bir dala katma isteğidir. CI, GitHub'ın her PR için koştuğu otomatik denetimdir. ProPR, PR'ları inceleyen uygulamadır. Bu depo ProPR incelemesini kullanır. PR'ı karar betiğinin yazdığı komutla Committer birleştirir.

## İnceleme adımları

İnceleyen kişi şu adımları izler:

1. İş tanımını ve geliştiricinin ilk yorumunu okuyun.
2. Değişen dosyaları inceleyin.
3. Bu dosyalara uygulanan kural listesini doğrulayın.
4. Her kuralın işteki karşılığını denetleyin.
5. Her satıra kural kodunu ve sonucu yazın.
6. Her satıra kanıtı veya eksikliği ekleyin.
7. İncelenen son commit kimliğini yazın.
8. PR `main` dalına açıldı mı? CI geçti mi? Cevabı yoruma yazın.
9. Birleştirme kararını gerekçesiyle yazın.
10. Karar olumluysa Committer karar betiğini çalıştırır. Betiğin yazdığı komutu aynen çalıştırır.
11. Committer her PR'da commit kimliğini denetler. Bu adım ProPR kuralının gereğidir. Kural `PROJECT-RECORD.md` dosyasındadır.
    - Her commit'in yazarı `karacaismail` olmalı.
    - Her commit'in committer'ı da `karacaismail` olmalı.
    - Tek istisna GitHub'ın son birleşme commit'idir. Bu commit'in committer alanında GitHub yazar.
    - Kimliği şu komutla görün: `git log --format='%h %an %cn' <ana dal>..<PR dalı>`.
    - Başka bir kimlik varsa dal birleşmez. Committer işi gerekçesiyle geri verir.

Commit, Git içindeki değişiklik kaydıdır. QA ve Committer aynı son commit'i inceler. Geliştirici yeni commit eklerse etkilenen kurallar yeniden incelenir.

## Standart akış

Bu akış AJA-1548 kararından gelir. Her iş aşağıdaki sırayla ilerler.

1. Geliştirici işi yerel dalda yapar. Dal güncel `origin/main` ucundan açılır.
2. Geliştirici önce düşen testi yazar. Sonra kodu yazar.
3. Geliştirici dalı GitHub'a gönderir. Sonra `main` dalına PR açar.
4. GitHub CI koşar.
5. PR açılınca Committer ya da geliştirici PR'a `propr` etiketini ekler.
6. Aynı kişi PR'a `/review` yorumu yazar.
7. ProPR incelemesi biter. İnceleme sonucu PR'da görünür.
8. Geliştirici bulguları düzeltir. Düzeltmeyi aynı dala gönderir.
9. QA bundan sonra başlar. QA ve Committer kural uyum listesini doldurur.
10. Committer karar betiğini çalıştırır. Betik tek bir karar ve rol yazar.
11. Hiçbir ajan `main` dalına doğrudan push etmez. Yalnız Committer birleştirir.

### QA öncesi kontrol

- [ ] PR'a `/review` yorumu yazıldı ve ProPR incelemesi bitti.

QA, yorumu ve inceleme sonucunu PR'da arar. Biri eksikse QA işi geliştiriciye geri verir. Geliştirici bir bulguyu düzeltmezse nedenini PR'a yazar.

## İnceleme turu kuralları

Bu bölüm `kurallar.md` 1.2.9 sürümünden gelir. Kuralların sahibi "Team SAFe RTE" ajanıdır. Business Owner kuralları 4 Aralık 2026 Cuma günü onayladı.

Tur, ProPR'ın bir PR'da yaptığı tek incelemedir. Bulgu, incelemenin yazdığı sorundur. P0 en ağır bulgudur. P3 en hafif bulgudur.

### R-2. Düzeltmeler toplanır

1. Geliştirici bir turun bulgularını birlikte düzeltir.
2. Aynı commit için yeniden inceleme başlatılmaz.
3. Aynı engel sürüyorsa ekip mevcut kaydı kullanır.

Geliştirici her gönderimden sonra yeni inceleme istemez. Örneğin bir tur 4 bulgu yazdı. Geliştirici dört bulguyu da düzeltir. Sonra dalı bir kez gönderir.

### R-1. İnceleme turu sınırı

1. Karar betiği geçmiş turları sayar.
2. Üçüncü turda yalnız P3 bulgusu kalırsa yeni tur açılmaz. Geliştirici bu bulguları ayrı işe yazar.
3. Dördüncü turda ciddi bulgu sürerse "Team SAFe RTE" engeli inceler.

### Geçmiş turları denetleme

Geliştirici düzeltmeye başlamadan önce geçmiş turları şu komutla görür:

```bash
python3 -I <metaops>/birlestirme/pr_karar.py review <sahip/depo> --pr <numara>
```

Komut inceleme başlatmaz. Komut yalnız geçmiş turları gösterir.

## Birleştirme kuralı

Bu bölüm `kurallar.md` 1.0.2 sürümünden gelir. Kural dosyası metaops deposunda `birlestirme/kurallar.md` yolundadır. Aşağıdaki `<metaops>`, bu deponun yerel klasörüdür. Kullanıcı kuralları 29 Kasım 2026 Pazar günü onayladı.

Yalnız Committer birleştirir. Committer karar betiğinin yazdığı komutu aynen çalıştırır. Betiği şu komutla çalıştırın:

```bash
python3 -I <metaops>/birlestirme/pr_karar.py <sahip/depo> --pr <numara>
```

- Betik "gh ile birleştir" derse Committer betiğin yazdığı `gh` komutunu çalıştırır.
- Betik "dalı güncelle" derse dal yerelde `git merge origin/main` ile güncellenir. GitHub'ın "Update branch" düğmesi kullanılmaz.
- Betik başka bir rol yazarsa iş o role verilir.
- Betik karar veremezse PR "Team SAFe RTE" ajanına gider.

## `auto-merge` etiketi

Etiket, PR'a konan kısa bir işarettir.

1. QA PR'ı dener. QA geçince Committer PR'ı inceler.
2. Committer onay verince PR'a `auto-merge` etiketi koyar.
3. Etiket kabulün işaretidir. Yeni commit gelince kabul düşer.

Etiket QA ve Committer onayından önce konmaz.

Backend deposunda CI vardır. CI her PR'da koşar. Toplayıcı denetimin adı `build-and-test` olur. CI kırmızıyken ya da sürerken PR birleşmez. Etiket konmuş olsa da bu kural geçerlidir. CI işi AJA-1528 kapsamındadır.

Birleştirme kapıları birleştirmenin parçasıdır. Ajan dalı kendisi birleştirirse bu kapılar koşmaz. Örneğin CI denetimi atlanır.

Müşteri bu kararı 27 Kasım 2026 Cuma günü verdi.

## Yorum şablonu

İnceleyen kişi yorumda adını veya görevini belirtir. İncelenen dalı, commit kimliğini ve iş bağlantısını yazar. Sonra şu listeyi doldurur:

| Kural kodu | Kaynak dosya | Sonuç | Kanıt veya gerekçe |
| --- | --- | --- | --- |
| İşteki mevcut kod | Kodun tanımlı olduğu dosya | Uygunluk sonucu | Dosya, test sonucu veya eksik bilgi |

Sonuçlar şu anlamlara gelir:

| Sonuç | Anlamı |
| --- | --- |
| uygun | İnceleyen kişi kuralın karşılandığını kanıtla doğruladı. |
| uygun değil | İnceleyen kişi kurala aykırılık buldu. |
| denetlenmedi | Kural için yeterli inceleme veya kanıt yok. |
| kapsam dışı | Kural değişen işi kapsamıyor. Gerekçe aynı satırdadır. |

**Bir satır “uygun değil” ise dal birleşmez.** Committer birleştirmeyi durdurur. QA veya Committer işi gerekçesiyle geliştiriciye geri verir. Geliştirici düzeltince ilgili inceleme tekrarlanır.

“Denetlenmedi” sonucu da birleştirmeyi durdurur. “Kapsam dışı” sonucunun gerekçesini QA ve Committer doğrular. Eksik kural satırı varsa inceleme tamamlanmış sayılmaz.

## Somut örnek

Bu örnek gerçek bir inceleme sonucu değildir. Örnekte kullanıcı hedef kaydı seçer. Kod bu kayıt için izin denetimini atlar.

QA şu satırı yazar:

| Kural kodu | Kaynak dosya | Sonuç | Kanıt veya gerekçe |
| --- | --- | --- | --- |
| G-4 | [frappe-python-standartlari.md](https://github.com/karacaismail/frappesetup/blob/backend/docs/standartlar/frappe-python-standartlari.md) | uygun değil | Kullanıcının seçtiği kayıtta `ignore_permissions=True` kullanılıyor. |

Committer aynı aykırılığı kendi yorumuna yazar. Committer bu PR'ı birleştirmez. Geliştirici izin atlamasını düzeltir. QA düzeltmeyi yeniden dener.

## Otomatik denetimin sınırı

`deploy/tests/test_review_template.py` bu şablonu ve süreç belgelerini denetler. Test, belgelerdeki bağlantıların depoda var olan dosyaya gittiğini doğrular. Test, görev yorumlarını veya gerçek kod uyumunu denetlemez.

QA ve Committer gerçek uyumu ayrıca inceler. Yalnız testin geçmesi birleştirme onayı değildir.

Depo kökünde şu komutu çalıştırın:

```bash
python3 -I -m unittest discover -s deploy/tests -p test_review_template.py
```

CI aynı klasörü `deploy-tests` denetiminde koşar.
