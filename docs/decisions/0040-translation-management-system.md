# Karar notu 0040. Çeviri yönetim sistemi

Not 27 Aralık 2026 Pazar günü yazıldı. Bu bir T-2 notudur. T-2, yeni araç için karar notu isteyen kuraldır.

Proje sahibi 27 Aralık 2026 Pazar günü Weblate'i onayladı. Karar, proje kaydında D-18 maddesidir. Weblate henüz kurulmadı.

## İhtiyaç

Çeviri yönetim sistemi, çevirmenin metni tarayıcıda çevirdiği araçtır. Araç çeviri belleğini ve terim sözlüğünü de tutar.

Araç dört işi yapmalıdır:

1. Çevirmen Keycloak ile girer.
2. Araç depodaki dil dosyalarını okur.
3. Çeviri depoya PR olarak gelir.
4. Bir kişi PR'ı inceler ve birleştirir.

Bugün depoda üç tür dil dosyası vardır:

- `translations/tr.csv`: 4 dosya
- `locale/tr.po`: 1 dosya
- `messages_*.properties`: 6 dosya

Frappe'de hazır bir çeviri yönetim sistemi bulunmaz. Kapsam `docs/standards/gilt-kapsami.md` dosyasının 9. bölümündedir.

## Seçenekler

Bilgiler 27 Aralık 2026 Pazar günü resmî depolardan ve belgelerden okundu.

| Konu | Weblate | Pontoon |
| --- | --- | --- |
| Lisans | GPL-3.0 [1] | BSD-3-Clause [2] |
| Son sürüm | 2026.12.2, 11 Aralık 2026 Cuma [3] | v2026.12.22, 22 Aralık 2026 Salı [4] |
| Keycloak girişi | Belgede var. Hesabı değişmeyen `sub` kimliğiyle eşler [5] | Belgede var. Üç ayar ister [6] |
| CSV | Okur [7] | Desteklenen dosya listesinde yok [8] |
| PO ve properties | Okur [9] | Okur [8] |
| Depoya gönderim | GitHub PR'ı açabilir [10] | Dala doğrudan `git push` yapar [11] |
| Kurulum | Resmî Docker imajı ve kurulum belgesi var [12] | Belge Google Cloud kurulumunu anlatır. Başka yere uyarlamak gerekir [6] |
| En az kaynak | 3 GB bellek, 2 çekirdek, 1 GB disk [13] | Belgede sayı bulunamadı |
| Zamanlanmış iş | Celery beat kullanır [14] | Saatte en az bir eşitleme önerir [6] |

## Karar

Weblate seçildi. Üç neden vardır:

1. Weblate çeviriyi PR olarak gönderir. Bu, deponun inceleme kuralına uyar.
2. Weblate üç dosya türünü de destekler.
3. Weblate kendi sunucumuz için resmî imaj ve yükseltme adımları verir.

Pontoon'un lisansı daha serbesttir. Ama Pontoon PR açmaz ve CSV okumaz. Bu iki eksik için ek kod yazmak gerekir.

## Lisansın etkisi

Weblate ayrı bir sunucuda ayrı bir program olarak çalışır. Kodu ürüne girmez ve müşteriye dağıtılmaz. Bu yüzden ürünün MIT lisansını değiştirmesi beklenmez.

Weblate'in kodunu değiştirip dağıtırsak GPL-3.0 koşulları uygulanır. Bu yüzden Weblate'in kodunu değiştirmeyin. Bu bölüm hukuk görüşü değildir.

## Kurulumdan önceki iki konu

### CSV biçimi

Depodaki `tr.csv` satırları üç alan taşır: kaynak, çeviri ve bağlam. Dosyalarda başlık satırı yoktur.

Weblate'in basit CSV türü iki alan ister. Başlıksız öteki türde alan sırası farklıdır [7]. Bu yüzden dosyaların olduğu gibi okunması beklenmez.

Önerilen yol, CSV dosyalarını önce PO biçimine taşımaktır. Bu iş `gilt-kapsami.md` dosyasındaki GILT 8 işidir. PO ve properties dosyaları beklemeden denenebilir.

CC-P425 bu taşımayı yaptı. Sunucu çevirileri artık `<uygulama>/locale/<dil>.po` dosyalarındadır. Bağlam `msgctxt` satırında durur. Satırlar bölünmez. Weblate bileşeninde satır bölmeyi kapatın. Böylece değişen çeviri yalnız kendi satırını değiştirir. Taslak dosyaları (`translations/drafts/*.csv`) Frappe tarafından okunmaz. Onlar bu taşımanın dışındadır.

### Zamanlanmış iş

Weblate kendi bakım işlerini Celery beat ile yürütür. D-16 kararı yalnız Frappe zamanlayıcısına ve düzenli yedeğe izin verir. Proje sahibi Weblate için ek izin verdi (D-18).

İzin yalnız Weblate'in iç bakımını kapsar. Depoya gönderim elle başlatılır. Bunun için "Push on commit" ayarını kapatın.

## Kurulum koşulları

DevOps sorumlusu şu koşullarla kurar:

1. Weblate'i b3d dışında bir sunucuya kurar. Araç 1 GB'tan çok bellek ister.
2. İmajı sürümüyle ve özetiyle sabitler.
3. Keycloak'ta ayrı bir istemci açar. Hesap kimliği `sub` olur.
4. Yerel parola girişini ve herkese açık kaydı kapatır.
5. GitHub erişimini yalnız ilgili depoya açar. Erişim içerik yazma ve PR açma yetkisi taşır.
6. Sırları yalnız sunucudaki sır dosyasına yazar.
7. PostgreSQL veritabanını ve Weblate veri klasörünü yedeğe ekler.

## Bakım

- DevOps sorumlusu yeni sürümü önce deneme kurulumunda dener.
- Her yükseltmeden önce veritabanı yedeği alır [15].
- Sürüm notlarında güvenlik düzeltmesi varsa yükseltmeyi öne alır.

## Kabul

1. Çevirmen Keycloak ile girer. Yetkisiz hesap projeyi göremez.
2. Bir PO çevirisi depoya PR olarak gelir.
3. PR yalnız değişen çeviri satırını taşır.
4. Weblate `main` dalına doğrudan yazamaz.
5. Yedek boş bir kuruluma geri yüklenir. Bellek ve sözlük görünür.

## Geri dönüş

Çevirilerin asıl kopyası depodadır. Weblate kapanırsa ürün çalışmaya devam eder.

1. Çeviri belleğini TMX dosyası olarak indirin [16]. TMX, çeviri belleği için ortak dosya biçimidir.
2. Açık çeviri PR'larını kapatın.
3. GitHub erişimini ve Keycloak istemcisini kapatın.
4. Sunucuyu kapatın.

## Denenmeyenler

Weblate ve Pontoon kurulmadı. Keycloak girişi ve PR gönderimi bu depoda denenmedi.

## Kaynaklar

1. [Weblate lisansı](https://github.com/WeblateOrg/weblate/blob/main/LICENSE)
2. [Pontoon lisansı](https://github.com/mozilla/pontoon/blob/main/LICENSE)
3. [Weblate sürümleri](https://github.com/WeblateOrg/weblate/releases)
4. [Pontoon sürümleri](https://github.com/mozilla/pontoon/releases)
5. [Weblate giriş belgesi](https://docs.weblate.org/en/latest/admin/auth.html)
6. [Pontoon kurulum belgesi](https://github.com/mozilla/pontoon/blob/main/documentation/docs/dev/deployment.md)
7. [Weblate CSV belgesi](https://docs.weblate.org/en/latest/formats/csv.html)
8. [Pontoon proje belgesi](https://github.com/mozilla/pontoon/blob/main/documentation/docs/admin/adding-new-project.md)
9. [Weblate PO belgesi](https://docs.weblate.org/en/latest/formats/gettext.html) ve [Java properties belgesi](https://docs.weblate.org/en/latest/formats/java.html)
10. [Weblate GitHub belgesi](https://docs.weblate.org/en/latest/admin/code-hosting.html)
11. [Pontoon Git kodu](https://github.com/mozilla/pontoon/blob/main/pontoon/sync/repositories/git.py)
12. [Weblate Docker belgesi](https://docs.weblate.org/en/latest/admin/install/docker.html)
13. [Weblate donanım belgesi](https://github.com/WeblateOrg/weblate/blob/main/docs/admin/install/steps/hw.rst)
14. [Weblate kurulum belgesi](https://docs.weblate.org/en/latest/admin/install.html)
15. [Weblate yükseltme belgesi](https://docs.weblate.org/en/latest/admin/upgrade.html)
16. [Weblate çeviri belleği belgesi](https://docs.weblate.org/en/latest/admin/memory.html)
